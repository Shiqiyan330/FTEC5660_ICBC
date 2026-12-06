"""Issue a new paired-gold review sheet or a supplement linked to an original return."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from typing import Literal

from pydantic import Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_atomic_paired import (
    Citation, ClaimKey, Cohort, Digest, Record, SchemaVersion, _indexed, _parse, _strict_json_pairs,
)
from scripts.prepare_atomic_paired_cohort import CohortError, _pinned_digest, prepare_cohort


Role = Literal["review_a", "review_b", "adjudication"]
SUPPLEMENT_FIELDS = ("objective_fact", "evidence_sufficient", "numeric", "recalculation_required", "required_evidence_groups")
REVIEWER_TEMPLATE_IDS = {"review_a": "reviewer_a", "review_b": "reviewer_b"}


class SupplementRow(ClaimKey):
    claim_sha256: Digest
    objective_fact: bool | None
    evidence_sufficient: bool | None
    numeric: bool | None
    recalculation_required: bool | None
    required_evidence_groups: list[list[Citation]] | None


class Supplement(Record):
    schema_version: SchemaVersion
    case_role: Role
    cohort_sha256: Digest
    review_return_sha256: Digest
    rows: list[SupplementRow] = Field(min_length=1)


def blank_supplement(*, cohort, expected_cohort_sha256, role, review_return_sha256):
    cohort_sha256 = _pinned_digest(cohort, expected_cohort_sha256, "cohort")
    approved = _parse(Cohort, cohort)
    _indexed(approved.rows, lambda row: row.key)
    return Supplement(
        schema_version=1, case_role=role, cohort_sha256=cohort_sha256, review_return_sha256=review_return_sha256,
        rows=[
            SupplementRow(
                atomic_claim_id=claim.atomic_claim_id, report_sha256=claim.report_sha256, claim_sha256=claim.claim_sha256,
                **dict.fromkeys(SUPPLEMENT_FIELDS),
            )
            for claim in approved.rows
        ],
    )


def extended_blank_slots(*, cohort, expected_cohort_sha256, role, blank_slots, expected_slots_sha256,
                         corpus, expected_corpus_sha256):
    _pinned_digest(cohort, expected_cohort_sha256, "cohort")
    approved = _parse(Cohort, cohort)
    rebuilt, _ = prepare_cohort(
        frozen_slots=blank_slots, expected_slots_sha256=expected_slots_sha256,
        corpus=corpus, expected_corpus_sha256=expected_corpus_sha256, split=approved.case_split,
    )
    if rebuilt != approved:
        raise CohortError("cohort_frozen_slots_mismatch")
    rows = []
    for text in blank_slots.decode("utf-8-sig").split("\n"):
        if not text.strip():
            continue
        row = json.loads(text, object_pairs_hook=_strict_json_pairs)
        if role in REVIEWER_TEMPLATE_IDS:
            correct_role = row.get("reviewer_id") == REVIEWER_TEMPLATE_IDS[role] and "adjudicator_id" not in row
        elif role == "adjudication":
            correct_role = "reviewer_id" not in row and "adjudicator_id" in row and row["adjudicator_id"] is None
        else:
            correct_role = False
        if not correct_role:
            raise CohortError("blank_template_role_mismatch")
        if any(row.get(field) is not None for field in SUPPLEMENT_FIELDS):
            raise CohortError("blank_template_fields_already_populated")
        rows.append(json.dumps(row | dict.fromkeys(SUPPLEMENT_FIELDS), ensure_ascii=False))
    return ("\n".join(rows) + "\n").encode("utf-8"), len(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--cohort-sha256", required=True)
    parser.add_argument("--role", choices=("review_a", "review_b", "adjudication"), required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--review-return-sha256", help="approved original return hash for an additive JSON supplement")
    mode.add_argument("--blank-slots", type=Path, help="an original blank role sheet to extend into a new JSONL copy")
    parser.add_argument("--blank-slots-sha256")
    parser.add_argument("--corpus", type=Path)
    parser.add_argument("--corpus-sha256")
    parser.add_argument("--output", type=Path, required=True, help="new reviewer template path")
    args = parser.parse_args()
    inline_settings = (args.blank_slots_sha256, args.corpus, args.corpus_sha256)
    if args.blank_slots is not None and not all(inline_settings):
        parser.exit(2, "blank_slots_requires_slot_and_corpus_pins\n")
    if args.blank_slots is None and any(inline_settings):
        parser.exit(2, "blank_slot_settings_require_blank_slots\n")
    try:
        inputs = {"cohort": args.cohort.read_bytes(), "expected_cohort_sha256": args.cohort_sha256, "role": args.role}
        if args.blank_slots is not None:
            content, count = extended_blank_slots(
                **inputs, blank_slots=args.blank_slots.read_bytes(), expected_slots_sha256=args.blank_slots_sha256,
                corpus=args.corpus.read_bytes(), expected_corpus_sha256=args.corpus_sha256,
            )
        else:
            supplement = blank_supplement(**inputs, review_return_sha256=args.review_return_sha256)
            content = (supplement.model_dump_json(indent=2) + "\n").encode("utf-8")
            count = len(supplement.rows)
        with args.output.open("xb") as handle:
            handle.write(content)
    except CohortError as exc:
        parser.exit(2, f"{exc}\n")
    except (OSError, ValueError):
        parser.exit(2, "cannot_read_validate_or_write_blank_review_template\n")
    print(json.dumps({"claim_count": count, "template_sha256": sha256(content).hexdigest()}))


if __name__ == "__main__":
    main()
