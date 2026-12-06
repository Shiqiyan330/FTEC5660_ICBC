"""Issue and adjudicate independent, Cohort-bound reviews of mandatory counter-evidence."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

from pydantic import Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_atomic_paired import (
    Citation, ClaimKey, Cohort, Digest, Name, Record, ReviewRoles, SchemaVersion, _indexed, _parse,
)
from scripts.prepare_atomic_paired_cohort import CohortError, _pinned_digest
from scripts.prepare_atomic_paired_gold_supplement import Role


_ROLES = {"review_a": "reviewer_a_id", "review_b": "reviewer_b_id", "adjudication": "adjudicator_id"}
_EXACT_KINDS = {"pdf_region", "docx_paragraph", "docx_cell", "xlsx_cell"}


class CounterReviewRow(ClaimKey):
    claim_sha256: Digest
    mandatory_counter_evidence: list[Citation] | None


class CounterReview(Record):
    schema_version: SchemaVersion
    cohort_sha256: Digest
    case_role: Role
    reviewer_id: Name
    rows: list[CounterReviewRow] = Field(min_length=1)


class Position(Record):
    evidence_id: Name
    citation: Citation


class PositionIndex(Record):
    schema_version: SchemaVersion
    cohort_sha256: Digest
    positions: list[Position]


def _approved_cohort(payload, expected):
    digest = _pinned_digest(payload, expected, "cohort")
    try:
        cohort = _parse(Cohort, payload)
        claims = _indexed(cohort.rows, lambda row: row.key)
    except (TypeError, ValueError) as exc:
        raise CohortError("invalid_counter_cohort") from exc
    return cohort, claims, digest


def _claim_identity(claim):
    return {
        "report_sha256": claim.report_sha256, "atomic_claim_id": claim.atomic_claim_id, "claim_sha256": claim.claim_sha256,
    }


def blank_review(*, cohort, expected_cohort_sha256, role, reviewer_id):
    approved, _, digest = _approved_cohort(cohort, expected_cohort_sha256)
    return CounterReview(
        schema_version=1, cohort_sha256=digest, case_role=role, reviewer_id=reviewer_id,
        rows=[CounterReviewRow(**_claim_identity(claim), mandatory_counter_evidence=None) for claim in approved.rows],
    )


def _checked_review(payload, claims, cohort_sha256, role, reviewer):
    try:
        review = _parse(CounterReview, payload)
        rows = _indexed(review.rows, lambda row: row.key)
    except (TypeError, ValueError) as exc:
        raise CohortError(f"{role}_invalid_counter_review") from exc
    if review.cohort_sha256 != cohort_sha256 or review.case_role != role or review.reviewer_id != reviewer:
        raise CohortError(f"{role}_counter_review_binding_mismatch")
    if rows.keys() - claims.keys() or (role != "adjudication" and rows.keys() != claims.keys()):
        raise CohortError(f"{role}_counter_review_coverage_mismatch")
    for key, row in rows.items():
        claim = claims[key]
        if _claim_identity(row) != _claim_identity(claim):
            raise CohortError(f"{role}_counter_review_identity_mismatch")
        citations = row.mandatory_counter_evidence or []
        if len(set(citations)) != len(citations) or any(
            citation.source_sha256 not in claim.source_sha256s or citation.locator.kind not in _EXACT_KINDS
            for citation in citations
        ):
            raise CohortError(f"{role}_duplicate_imprecise_or_unapproved_counter_position")
    return rows


def _position_ids(payload, digest, sources):
    try:
        index = _parse(PositionIndex, payload)
        _indexed(index.positions, lambda entry: entry.evidence_id)
    except (TypeError, ValueError) as exc:
        raise CohortError("invalid_counter_position_index") from exc
    if index.cohort_sha256 != digest:
        raise CohortError("counter_position_index_cohort_mismatch")
    positions = defaultdict(list)
    for entry in index.positions:
        citation = entry.citation
        if citation.source_sha256 not in sources or citation.locator.kind not in _EXACT_KINDS:
            raise CohortError("counter_position_index_has_imprecise_or_unapproved_position")
        positions[citation].append(entry.evidence_id)
    return positions


def _resolve_positions(citations, positions):
    mapped, unmapped = [], []
    for citation in citations:
        if positions is None:
            reason = "position_index_absent"
        else:
            ids = positions.get(citation, [])
            if len(ids) == 1:
                mapped.append(ids[0])
                continue
            reason = "ambiguous_exact_position" if ids else "exact_position_absent"
        unmapped.append({"citation": citation.model_dump(mode="json"), "reason": reason})
    return mapped, unmapped


def assemble(*, cohort, expected_cohort_sha256, roles, reviews, position_index=None):
    """Return provenance, a complete reviewed-location artifact if ready, and pending review reasons."""
    approved, claims, digest = _approved_cohort(cohort, expected_cohort_sha256)
    if not {"review_a", "review_b"} <= reviews.keys() <= _ROLES.keys():
        raise CohortError("both_independent_counter_reviews_required")
    review_pins = {role: _pinned_digest(payload, pin, role) for role, (payload, pin) in reviews.items()}
    rows = {
        role: _checked_review(payload, claims, digest, role, getattr(roles, _ROLES[role]))
        for role, (payload, _) in reviews.items()
    }
    index_pin = None
    positions = None
    if position_index is not None:
        payload, pin = position_index
        index_pin = _pinned_digest(payload, pin, "position_index")
        positions = _position_ids(payload, digest, {source for claim in approved.rows for source in claim.source_sha256s})

    pending, findings = [], []
    counts = dict(agreement=0, adjudicated=0, required_positions=0, mapped_positions=0, unmapped_positions=0)
    for key, claim in claims.items():
        left, right = (rows[role][key].mandatory_counter_evidence for role in ("review_a", "review_b"))
        third = rows.get("adjudication", {}).get(key)
        adjudicated = third.mandatory_counter_evidence if third else None
        reasons = [f"{role}_incomplete" for role, finding in (("review_a", left), ("review_b", right)) if finding is None]
        disagreed = not reasons and set(left) != set(right)
        if adjudicated is not None and not disagreed:
            raise CohortError("counter_adjudication_without_independent_disagreement")
        if disagreed and adjudicated is None:
            reasons.append("independent_adjudication_required")
        if reasons:
            pending.append({**_claim_identity(claim), "reasons": reasons})
            continue
        citation_list = adjudicated if disagreed else left
        mapped, unmapped = _resolve_positions(citation_list, positions)
        counts["adjudicated" if disagreed else "agreement"] += 1
        counts["required_positions"] += len(citation_list)
        counts["mapped_positions"] += len(mapped)
        counts["unmapped_positions"] += len(unmapped)
        findings.append({
            **_claim_identity(claim),
            "ratings": [
                {"reviewer_id": getattr(roles, _ROLES[role]), "mandatory_counter_evidence": [
                    citation.model_dump(mode="json") for citation in finding
                ]}
                for role, finding in (("review_a", left), ("review_b", right))
            ],
            "adjudication": None if not disagreed else {
                "reviewer_id": roles.adjudicator_id,
                "mandatory_counter_evidence": [citation.model_dump(mode="json") for citation in adjudicated],
            },
            "mapped_evidence_ids": mapped, "unmapped_evidence": unmapped,
        })

    provenance = {"cohort_sha256": digest, "review_sha256s": review_pins, "position_index_sha256": index_pin}
    summary = {
        **provenance, **counts, "case_split": approved.case_split, "claim_count": len(approved.rows),
        "pending_review_count": len(pending), "review_complete": not pending,
        "all_positions_mapped": not pending and counts["unmapped_positions"] == 0,
    }
    complete = None if pending else {
        "schema_version": 1, "source": "independent_mandatory_counter_review", **provenance,
        "case_split": approved.case_split, "roles": roles.model_dump(mode="json"), "rows": findings,
    }
    return summary, complete, pending


def _output(path, value):
    content = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with path.open("xb") as handle:
        handle.write(content)
    return sha256(content).hexdigest()


def _optional_file(args, name):
    path, pin = getattr(args, name), getattr(args, f"{name}_sha256")
    if (path is None) != (pin is None):
        raise CohortError(f"{name}_and_pin_required_together")
    return None if path is None else (path.read_bytes(), pin)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    blank = modes.add_parser("blank", help="issue a separate blank JSON reviewer sheet")
    resolve = modes.add_parser("assemble", help="check two returns and optional adjudication and location index")
    for mode in (blank, resolve):
        mode.add_argument("--cohort", type=Path, required=True)
        mode.add_argument("--cohort-sha256", required=True)
    blank.add_argument("--role", choices=tuple(_ROLES), required=True)
    blank.add_argument("--reviewer-id", required=True)
    blank.add_argument("--output", type=Path, required=True)
    for name in ("review-a", "review-b", "adjudication", "position-index"):
        required = name in ("review-a", "review-b")
        resolve.add_argument(f"--{name}", type=Path, required=required)
        resolve.add_argument(f"--{name}-sha256", required=required)
    for arg in ("reviewer-a-id", "reviewer-b-id", "adjudicator-id"):
        resolve.add_argument(f"--{arg}", required=True)
    out = resolve.add_mutually_exclusive_group()
    out.add_argument("--output", type=Path, help="new completed reviewed-location file")
    out.add_argument("--pending-output", type=Path, help="new clean pending-review diagnostic")
    args = parser.parse_args()
    try:
        inputs = {"cohort": args.cohort.read_bytes(), "expected_cohort_sha256": args.cohort_sha256}
        if args.mode == "blank":
            template = blank_review(**inputs, role=args.role, reviewer_id=args.reviewer_id)
            print(json.dumps({
                "claim_count": len(template.rows), "template_sha256": _output(args.output, template.model_dump(mode="json")),
            }))
            return
        roles = ReviewRoles(**{field: getattr(args, field) for field in _ROLES.values()})
        reviews = {role: item for role in _ROLES if (item := _optional_file(args, role)) is not None}
        summary, complete, pending = assemble(
            **inputs, roles=roles, reviews=reviews, position_index=_optional_file(args, "position_index"),
        )
        if args.pending_output:
            summary["pending_sha256"] = _output(args.pending_output, pending)
        if args.output and complete is not None:
            summary["reviewed_locations_sha256"] = _output(args.output, complete)
        print(json.dumps(summary, indent=2))
    except CohortError as exc:
        parser.exit(2, f"{exc}\n")
    except (OSError, ValueError):
        parser.exit(2, "cannot_read_validate_or_write_counter_review\n")
    if args.output and complete is None:
        parser.exit(1, "mandatory_counter_review_pending\n")


if __name__ == "__main__":
    main()
