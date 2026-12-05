"""Preflight two local role returns and freeze tri-state evaluation gold after adjudication."""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from claim_verification.atomic import Anchor
from claim_verification.calibration import Gold, Rating, _digest, _identifier, _reviewed


_IDENTITY = ("report_id", "report_sha256", "claim_document_sha256", "claim_text", "anchor")
_OPTIONAL_IDENTITY = ("annual_report_sha256", "issuer_id", "split")
_RELATIONS = {"supports", "refutes", "background", "insufficient"}


class ReviewError(ValueError):
    """Metadata-only error safe to show without displaying review content."""


def _rows(payload, role):
    records = {}
    for line, text in enumerate(payload.decode("utf-8-sig").splitlines(), 1):
        if not text.strip():
            continue
        try:
            record = json.loads(text)
            identifier = _identifier(record["atomic_claim_id"])
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ReviewError(f"{role}_invalid_row at line {line}") from exc
        if identifier in records:
            raise ReviewError(f"{role}_duplicate_claim at line {line}")
        records[identifier] = record
    return records


def _blank(row):
    return all(row.get(key) is None for key in ("decision", "serious_if_wrong", "reason")) and not row.get("evidence")


def _rating(row, reviewer, role):
    try:
        rating = Rating(reviewer_id=reviewer, decision=row.get("decision"), serious_if_wrong=row.get("serious_if_wrong"))
    except ValueError as exc:
        raise ReviewError(f"{role}_incomplete_rating") from exc
    if not isinstance(row.get("reason"), str) or not row["reason"].strip():
        raise ReviewError(f"{role}_missing_reason")
    evidence = row.get("evidence")
    if not isinstance(evidence, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("relation"), str) or item["relation"] not in _RELATIONS
        for item in evidence
    ):
        raise ReviewError(f"{role}_invalid_evidence")
    required_relation = {"Verified": "supports", "Contradicted": "refutes"}.get(rating.decision)
    if required_relation and not any(item["relation"] == required_relation for item in evidence):
        raise ReviewError(f"{role}_missing_evidence_for_decision")
    return rating


def _match(frozen, returned, role, *, partial=False):
    if returned.keys() - frozen.keys() or (not partial and frozen.keys() - returned.keys()):
        raise ReviewError(f"{role}_claim_set_mismatch")
    for identifier, row in returned.items():
        expected = frozen[identifier]
        keys = (*_IDENTITY, *(key for key in _OPTIONAL_IDENTITY if key in expected))
        # Compare as JSON so an altered boolean cannot match the frozen integer anchor.
        current = [row.get(key) for key in ("atomic_claim_id", *keys)]
        original = [expected[key] for key in ("atomic_claim_id", *keys)]
        if json.dumps(current, sort_keys=True) != json.dumps(original, sort_keys=True):
            raise ReviewError(f"{role}_frozen_identity_mismatch")


def _reports(corpus):
    result = {}
    issuer_splits = {}
    for row in json.loads(corpus)["reports"]:
        identifier = _identifier(row["report_id"])
        issuer, split = _identifier(row["issuer_id"]), row["split"]
        if identifier in result:
            raise ReviewError("corpus_duplicate_report")
        if split not in {"development", "calibration", "blind"} or issuer_splits.setdefault(issuer, split) != split:
            raise ReviewError("invalid_corpus_split_assignment")
        result[identifier] = row
    return result


def prepare_gold(*, frozen_slots, expected_slots_sha256, corpus, review_a, reviewer_a_id, review_b, reviewer_b_id,
                 adjudication=None, adjudicator_id=None):
    """Return a metadata summary, optional evaluator gold, and the pending claim IDs."""
    expected_slots_sha256 = _digest(expected_slots_sha256)
    if sha256(frozen_slots).hexdigest() != expected_slots_sha256:
        raise ReviewError("frozen_slots_fingerprint_mismatch")
    if (adjudication is None) != (adjudicator_id is None):
        raise ReviewError("adjudication_and_adjudicator_required_together")
    reviewers = [reviewer_a_id, reviewer_b_id]
    if adjudicator_id is not None:
        reviewers.append(adjudicator_id)
    if len({_identifier(person) for person in reviewers}) != len(reviewers):
        raise ReviewError("independent_role_ids_required")
    if review_a == review_b:
        raise ReviewError("independent_review_files_required")

    supplied = {"frozen_slots": frozen_slots, "corpus": corpus, "review_a": review_a, "review_b": review_b}
    reports = _reports(corpus)
    frozen = _rows(frozen_slots, "frozen_slots")
    if len(frozen) < 3:
        raise ReviewError("frozen_slots_need_at_least_three_claims")
    for row in frozen.values():
        if not _blank(row) or not all(key in row for key in _IDENTITY):
            raise ReviewError("invalid_frozen_slot")
        report = reports.get(_identifier(row["report_id"]))
        anchor = Anchor.model_validate(row["anchor"])
        if (report is None or row["report_id"] != report["report_id"]
                or anchor.document_sha256 != _digest(row["report_sha256"])
                or any(row[key] != report[canonical] for key, canonical in (
                    ("annual_report_sha256", "sha256"), ("issuer_id", "issuer_id"), ("split", "split"),
                ) if key in row)):
            raise ReviewError("frozen_slot_report_mismatch")
        _digest(row["claim_document_sha256"])
        if not isinstance(row["claim_text"], str) or not row["claim_text"].strip():
            raise ReviewError("invalid_frozen_claim_text")

    a, b = _rows(review_a, "review_a"), _rows(review_b, "review_b")
    _match(frozen, a, "review_a")
    _match(frozen, b, "review_b")
    ratings = {key: [_rating(a[key], reviewer_a_id, "review_a"), _rating(b[key], reviewer_b_id, "review_b")]
               for key in frozen}
    disputes = {key for key, (left, right) in ratings.items()
                if (left.decision, left.serious_if_wrong) != (right.decision, right.serious_if_wrong)}
    resolutions = {}
    if adjudication is not None:
        supplied["adjudication"] = adjudication
        third = _rows(adjudication, "adjudication")
        _match(frozen, third, "adjudication", partial=True)
        for key, row in third.items():
            if _blank(row):
                continue
            if key not in disputes:
                raise ReviewError("adjudication_on_agreed_claim")
            resolutions[key] = _rating(row, adjudicator_id, "adjudication")

    pending = [row["atomic_claim_id"] for key, row in frozen.items() if key in disputes - resolutions.keys()]
    labels = []
    for key, row in frozen.items():
        report = reports[_identifier(row["report_id"])]
        labels.append({
            "issuer_id": report["issuer_id"], "report_id": row["report_id"], "report_sha256": row["report_sha256"],
            "atomic_claim_id": row["atomic_claim_id"], "split": report["split"], "ratings": ratings[key],
            "adjudication": resolutions.get(key),
        })
    gold = None
    split_counts = {}
    for row in labels:
        split_counts[row["split"]] = split_counts.get(row["split"], 0) + 1
    if not pending:
        gold = Gold(source="independent_human_review", labels=labels)
        for split in split_counts:
            _reviewed(gold.labels, [label for label in gold.labels if label.split == split], prediction_split=split)
    summary = {
        "ready_for_gold": gold is not None,
        "claim_count": len(frozen),
        "report_count": len({row["report_id"] for row in labels}),
        "issuer_count": len({row["issuer_id"] for row in labels}),
        "split_counts": split_counts,
        "agreement_count": len(frozen) - len(disputes),
        "adjudicated_count": len(resolutions),
        "pending_adjudication_count": len(pending),
        "input_sha256": {name: sha256(data).hexdigest() for name, data in supplied.items()},
    }
    return summary, gold, pending


def _write_new(path, data):
    with path.open("xb") as handle:
        handle.write(data)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Use pseudonymous role IDs assigned by the coordinator. Without output flags, print only counts and "
               "file fingerprints. Gold excludes claims, source excerpts, and adjudication reasons. Retain original "
               "returns separately. This command does not open source documents, assess evidence, or run predictions.",
    )
    parser.add_argument("--frozen-slots", type=Path, required=True, help="original blank JSONL role sheet")
    parser.add_argument("--frozen-slots-sha256", required=True, help="sheet hash from frozen package checksums")
    parser.add_argument("--corpus", type=Path, default=ROOT / "research/hk_annual_report_corpus.json")
    parser.add_argument("--review-a", type=Path, required=True)
    parser.add_argument("--reviewer-a-id", required=True)
    parser.add_argument("--review-b", type=Path, required=True)
    parser.add_argument("--reviewer-b-id", required=True)
    parser.add_argument("--adjudication", type=Path)
    parser.add_argument("--adjudicator-id")
    parser.add_argument("--pending-output", type=Path, help="create a local JSON list of pending claim IDs")
    parser.add_argument("--gold-output", type=Path, help="create a local evaluator gold JSON once review is complete")
    args = parser.parse_args()
    try:
        summary, gold, pending = prepare_gold(
            frozen_slots=args.frozen_slots.read_bytes(), expected_slots_sha256=args.frozen_slots_sha256,
            corpus=args.corpus.read_bytes(), review_a=args.review_a.read_bytes(), reviewer_a_id=args.reviewer_a_id,
            review_b=args.review_b.read_bytes(), reviewer_b_id=args.reviewer_b_id,
            adjudication=args.adjudication.read_bytes() if args.adjudication else None,
            adjudicator_id=args.adjudicator_id,
        )
        if args.pending_output:
            _write_new(args.pending_output, (json.dumps(pending, ensure_ascii=False, indent=2) + "\n").encode())
        if args.gold_output and gold:
            payload = (gold.model_dump_json(indent=2, exclude_none=True) + "\n").encode()
            _write_new(args.gold_output, payload)
            summary["gold_sha256"] = sha256(payload).hexdigest()
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        # File paths, evidence and model-validation values stay in the coordinator's workspace.
        detail = str(exc) if isinstance(exc, ReviewError) else type(exc).__name__
        parser.exit(2, f"Review preflight failed ({detail})\n")
    print(json.dumps(summary, sort_keys=True, indent=2))
    if args.gold_output and not gold:
        parser.exit(1, "Gold remains pending independent adjudication.\n")


if __name__ == "__main__":
    main()
