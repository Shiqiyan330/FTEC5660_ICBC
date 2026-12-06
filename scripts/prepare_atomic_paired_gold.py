"""Assemble offline paired gold from pinned human reviews of the approved source documents."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path, PureWindowsPath
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_atomic_paired import (
    Cohort, Gold, GoldAssessment, ReviewRoles, _finding, _identity, _indexed, _parse, _resolve, _strict_json_pairs,
    _validate_gold,
)
from scripts.prepare_atomic_paired_cohort import CohortError, _SLOT_IDENTITY, _corpus_reports, _pinned_digest, prepare_cohort
from scripts.prepare_atomic_paired_gold_supplement import REVIEWER_TEMPLATE_IDS, SUPPLEMENT_FIELDS, Supplement


_IDENTITY_FIELDS = _SLOT_IDENTITY - {"reviewer_id"}
_FINDING_FIELDS = ("decision", *SUPPLEMENT_FIELDS)
_SOURCE_FORMATS = {"pdf_region": ".pdf", "docx_paragraph": ".docx", "docx_cell": ".docx", "xlsx_cell": ".xlsx"}


def _review_rows(payload, role):
    rows = {}
    try:
        lines = payload.decode("utf-8-sig").split("\n")
    except UnicodeError as exc:
        raise CohortError(f"{role}_invalid_encoding") from exc
    for index, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line, object_pairs_hook=_strict_json_pairs)
            key = row["report_sha256"], _identity(row["atomic_claim_id"])
            if key in rows:
                raise ValueError
            rows[key] = row
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            raise CohortError(f"{role}_invalid_or_duplicate_row at line {index}") from exc
    return rows


def _identity_json(row):
    return json.dumps({key: row[key] for key in _IDENTITY_FIELDS & row.keys()}, sort_keys=True)


def _match_rows(rows, frozen, role, *, partial=False):
    if rows.keys() - frozen.keys() or (not partial and rows.keys() != frozen.keys()):
        raise CohortError(f"{role}_cohort_coverage_mismatch")
    if any(_identity_json(row) != _identity_json(frozen[key]) for key, row in rows.items()):
        raise CohortError(f"{role}_frozen_identity_mismatch")


def _verify_documents(documents, cohort, frozen, corpus):
    reports = {row.report_sha256: frozen[row.key]["anchor"]["filename"] for row in cohort.rows}
    sources = {source for row in cohort.rows for source in row.source_sha256s}
    corpus_reports, _ = _corpus_reports(corpus)
    expected_types = {
        row["sha256"]: PureWindowsPath(row["file_name"]).suffix.lower()
        for row in corpus_reports.values() if row["sha256"] in sources and isinstance(row.get("file_name"), str)
    }
    expected = reports.keys() | sources
    observed = {}
    for name, payload in documents:
        digest = file_digest(payload, "sha256").hexdigest()
        filename = PureWindowsPath(name).name
        suffix = PureWindowsPath(filename).suffix.lower()
        if (digest in observed or digest not in expected or suffix not in _SOURCE_FORMATS.values()
                or (digest in expected_types and expected_types[digest] != suffix)
                or (digest in reports and reports[digest] != filename)):
            raise CohortError("unapproved_or_duplicate_document")
        observed[digest] = suffix
    if observed.keys() != expected:
        raise CohortError("approved_document_coverage_mismatch")
    return observed


def _rating(row, claim, reviewer_id, raw_role, document_types):
    role_field = "adjudicator_id" if raw_role == "adjudication" else "reviewer_id"
    template_id = REVIEWER_TEMPLATE_IDS.get(raw_role)
    supplied = row.get(role_field)
    if not isinstance(supplied, str) or _identity(supplied) not in {template_id, _identity(reviewer_id)}:
        raise CohortError(f"{raw_role}_reviewer_role_mismatch")
    if any(field not in row for field in _FINDING_FIELDS):
        raise CohortError(f"{raw_role}_missing_explicit_finding_fields")
    data = {field: row[field] for field in _FINDING_FIELDS} | {"reviewer_id": reviewer_id}
    try:
        # The JSON contract takes arrays for PDF coordinates and preserves strict scalar types.
        assessment = GoldAssessment.model_validate_json(json.dumps(data))
        _validate_gold(assessment, claim)
        for group in assessment.required_evidence_groups:
            if any(document_types[ref.source_sha256] != _SOURCE_FORMATS[ref.locator.kind] for ref in group):
                raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise CohortError(f"{raw_role}_invalid_finding_or_locator") from exc
    return assessment


def _blank_adjudication(row):
    return all(
        row[key] in (None, [], {}) for key in row.keys() - _IDENTITY_FIELDS - {"adjudicator_id"}
    )


def _apply_supplements(supplements, returns, approved, digests):
    claims = {row.key: row for row in approved.rows}
    for role, (payload, expected_digest) in supplements.items():
        if role not in returns:
            raise CohortError("supplement_without_original_return")
        digest = _pinned_digest(payload, expected_digest, f"{role}_supplement")
        try:
            supplement = _parse(Supplement, payload)
            rows = _indexed(supplement.rows, lambda row: row.key)
        except (KeyError, TypeError, ValueError) as exc:
            raise CohortError(f"{role}_invalid_supplement") from exc
        if (supplement.case_role != role or supplement.cohort_sha256 != digests["cohort"]
                or supplement.review_return_sha256 != digests[role]):
            raise CohortError(f"{role}_supplement_binding_mismatch")
        for key, row in rows.items():
            claim = claims.get(key)
            if claim is None or claim.atomic_claim_id != row.atomic_claim_id or claim.claim_sha256 != row.claim_sha256:
                raise CohortError(f"{role}_supplement_claim_mismatch")
            additions = row.model_dump(mode="json", include=set(SUPPLEMENT_FIELDS), exclude_none=True)
            if not additions:
                continue
            original = returns[role].get(key)
            if original is None or original.get("decision") is None:
                raise CohortError(f"{role}_supplement_without_original_finding")
            if any(original.get(field) is not None and original[field] != value for field, value in additions.items()):
                raise CohortError(f"{role}_supplement_conflicts_with_original_finding")
            returns[role][key] = original | {field: value for field, value in additions.items() if original.get(field) is None}
        digests[f"{role}_supplement"] = digest


def prepare_paired_gold(*, cohort, expected_cohort_sha256, frozen_slots, expected_slots_sha256,
                        corpus, expected_corpus_sha256, documents, review_a, expected_review_a_sha256, reviewer_a_id,
                        review_b, expected_review_b_sha256, reviewer_b_id, adjudicator_id,
                        adjudication=None, expected_adjudication_sha256=None, supplements=None):
    """Return a metadata summary, the complete Gold if available, and pending dispute identifiers."""
    if (adjudication is None) != (expected_adjudication_sha256 is None):
        raise CohortError("adjudication_and_pin_required_together")
    supplied = {
        "cohort": (cohort, expected_cohort_sha256),
        "review_a": (review_a, expected_review_a_sha256),
        "review_b": (review_b, expected_review_b_sha256),
    }
    if adjudication is not None:
        supplied["adjudication"] = (adjudication, expected_adjudication_sha256)
    digests = {role: _pinned_digest(payload, pin, role) for role, (payload, pin) in supplied.items()}
    if len(set(digests.values())) != len(digests):
        raise CohortError("independent_review_files_required")
    try:
        approved = _parse(Cohort, cohort)
        roles = ReviewRoles(
            reviewer_a_id=reviewer_a_id, reviewer_b_id=reviewer_b_id, adjudicator_id=adjudicator_id,
        )
    except (TypeError, ValueError) as exc:
        raise CohortError("invalid_cohort_or_nonindependent_roles") from exc
    rebuilt, frozen_summary = prepare_cohort(
        frozen_slots=frozen_slots, expected_slots_sha256=expected_slots_sha256,
        corpus=corpus, expected_corpus_sha256=expected_corpus_sha256, split=approved.case_split,
    )
    if rebuilt != approved:
        raise CohortError("cohort_frozen_slots_mismatch")
    frozen = _review_rows(frozen_slots, "frozen_slots")
    digests.update(frozen_summary["input_sha256"])
    returns = {
        role: _review_rows(payload, role) for role, (payload, _) in supplied.items() if role != "cohort"
    }
    for role, rows in returns.items():
        _match_rows(rows, frozen, role, partial=role == "adjudication")
    if supplements:
        _apply_supplements(supplements, returns, approved, digests)
    document_types = _verify_documents(documents, approved, frozen, corpus)
    third = returns.get("adjudication", {})

    labels = []
    pending = []
    agreement = resolved = 0
    for claim in approved.rows:
        key = claim.key
        a = _rating(returns["review_a"][key], claim, roles.reviewer_a_id, "review_a", document_types)
        b = _rating(returns["review_b"][key], claim, roles.reviewer_b_id, "review_b", document_types)
        a_finding, b_finding = _finding(a), _finding(b)
        changed = [field for field in _FINDING_FIELDS if a_finding[field] != b_finding[field]]
        adjudicated = None
        if key in third and not _blank_adjudication(third[key]):
            if not changed:
                raise CohortError("adjudication_on_agreed_finding")
            adjudicated = _rating(third[key], claim, roles.adjudicator_id, "adjudication", document_types)
            resolved += 1
        if not changed:
            agreement += 1
        elif adjudicated is None:
            pending.append({
                "report_sha256": claim.report_sha256, "atomic_claim_id": claim.atomic_claim_id,
                "disputed_fields": changed,
            })
            continue
        labels.append({
            "report_sha256": claim.report_sha256, "atomic_claim_id": claim.atomic_claim_id,
            "claim_sha256": claim.claim_sha256, "ratings": (a, b), "adjudication": adjudicated,
        })

    gold = None
    if not pending:
        gold = Gold(
            schema_version=1, source="independent_human_review", cohort_sha256=digests["cohort"],
            roles=roles, labels=labels,
        )
        for label in gold.labels:
            _resolve(label, roles)
    summary = {
        "ready_for_gold": gold is not None, "case_split": approved.case_split, "claim_count": len(approved.rows),
        "document_count": len(document_types), "agreement_count": agreement, "adjudicated_count": resolved,
        "pending_adjudication_count": len(pending), "input_sha256": digests,
        "approved_document_sha256s": sorted(document_types),
    }
    return summary, gold, pending


def _opened_documents(paths):
    for path in paths:
        with path.open("rb") as document:
            yield path.name, document


def _new_file(path, payload):
    with path.open("xb") as handle:
        handle.write(payload)


def _read_supplements(args):
    supplements = {}
    for role in ("review_a", "review_b", "adjudication"):
        path = getattr(args, f"{role}_supplement")
        digest = getattr(args, f"{role}_supplement_sha256")
        if (path is None) != (digest is None):
            raise CohortError(f"{role}_supplement_and_pin_required_together")
        if path is not None:
            supplements[role] = path.read_bytes(), digest
    return supplements


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Each reviewed row needs explicit decision, objective_fact, evidence_sufficient, numeric, "
               "recalculation_required, and required_evidence_groups. Each group is an array of "
               "{source_sha256, locator} citations. Preserve frozen row identity. Gold assembly checks source "
               "fingerprints and locator structure. Human reviewers assess the evidence and calculate any results.",
    )
    for argument in ("cohort", "frozen-slots", "corpus", "review-a", "review-b", "adjudication"):
        required = argument != "adjudication"
        parser.add_argument(f"--{argument}", type=Path, required=required)
        parser.add_argument(f"--{argument}-sha256", required=required, help="digest from the custodian's approval")
    for role in ("review-a", "review-b", "adjudication"):
        parser.add_argument(f"--{role}-supplement", type=Path, help="optional additive finding supplement")
        parser.add_argument(f"--{role}-supplement-sha256", help="digest of the approved supplement return")
    parser.add_argument("--reviewer-a-id", required=True)
    parser.add_argument("--reviewer-b-id", required=True)
    parser.add_argument("--adjudicator-id", required=True)
    parser.add_argument("--document", type=Path, action="append", required=True, help="each approved report and source")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--gold-output", type=Path, help="new Gold JSON after complete agreement or adjudication")
    output.add_argument("--pending-output", type=Path, help="new JSON with dispute identifiers and field names")
    args = parser.parse_args()
    if (args.adjudication is None) != (args.adjudication_sha256 is None):
        parser.exit(2, "adjudication_and_pin_required_together\n")
    try:
        with_documents = _opened_documents(args.document)
        try:
            summary, gold, pending = prepare_paired_gold(
                cohort=args.cohort.read_bytes(), expected_cohort_sha256=args.cohort_sha256,
                frozen_slots=args.frozen_slots.read_bytes(), expected_slots_sha256=args.frozen_slots_sha256,
                corpus=args.corpus.read_bytes(), expected_corpus_sha256=args.corpus_sha256, documents=with_documents,
                review_a=args.review_a.read_bytes(), expected_review_a_sha256=args.review_a_sha256,
                reviewer_a_id=args.reviewer_a_id,
                review_b=args.review_b.read_bytes(), expected_review_b_sha256=args.review_b_sha256,
                reviewer_b_id=args.reviewer_b_id, adjudicator_id=args.adjudicator_id,
                adjudication=args.adjudication.read_bytes() if args.adjudication else None,
                expected_adjudication_sha256=args.adjudication_sha256,
                supplements=_read_supplements(args),
            )
        finally:
            with_documents.close()
        if args.pending_output:
            _new_file(args.pending_output, (json.dumps(pending, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        if args.gold_output and gold is not None:
            content = (gold.model_dump_json(indent=2, exclude_none=True) + "\n").encode("utf-8")
            _new_file(args.gold_output, content)
            summary["gold_sha256"] = sha256(content).hexdigest()
    except CohortError as exc:
        parser.exit(2, f"{exc}\n")
    except (OSError, TypeError, ValueError):
        parser.exit(2, "cannot_read_validate_or_write_paired_gold\n")
    print(json.dumps(summary, indent=2))
    if args.gold_output and gold is None:
        parser.exit(1, "gold_pending_independent_adjudication\n")


if __name__ == "__main__":
    main()
