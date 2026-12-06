"""Freeze one paired-evaluation cohort from pinned, blank review slots and a pinned corpus."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import sys

from pydantic import TypeAdapter

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_atomic_paired import Cohort, Digest, _identity, _strict_json_pairs, claim_fingerprint, report_anchor_locator


_DIGEST = TypeAdapter(Digest)
_SPLITS = ("development", "calibration", "blind")
_OPTIONAL_IDENTITY = {
    "annual_report_sha256": "sha256", "issuer_id": "issuer_id", "split": "split",
    "fiscal_year_end": "fiscal_year_end",
}
_TEMPLATE_REVIEWERS = ("reviewer_a", "reviewer_b")
_SLOT_IDENTITY = {
    "atomic_claim_id", "report_id", "report_sha256", "claim_document_sha256", "claim_text", "anchor", "reviewer_id",
    *_OPTIONAL_IDENTITY,
}
_CELL_FIELDS = ("table", "row", "column")


class CohortError(ValueError):
    """Metadata-only error suitable for CLI output."""


def _pinned_digest(payload, expected, name):
    actual = sha256(payload).hexdigest()
    if actual != expected:
        raise CohortError(f"{name}_fingerprint_mismatch")
    return actual


def _name(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError("invalid identifier")
    return value


def _corpus_reports(payload):
    reports = {}
    issuer_splits = {}
    source_digests = set()
    try:
        rows = json.loads(payload.decode("utf-8-sig"), object_pairs_hook=_strict_json_pairs)["reports"]
        if not isinstance(rows, list) or not rows:
            raise ValueError
        for row in rows:
            report_id = _identity(_name(row["report_id"]))
            issuer_id = _identity(_name(row["issuer_id"]))
            split = row["split"]
            digest = _DIGEST.validate_python(row["sha256"], strict=True)
            if (report_id in reports or digest in source_digests or split not in _SPLITS
                    or issuer_splits.setdefault(issuer_id, split) != split):
                raise ValueError
            reports[report_id] = row
            source_digests.add(digest)
    except (KeyError, TypeError, ValueError) as exc:
        raise CohortError("invalid_corpus_manifest") from exc
    return reports, source_digests


def _docx_anchor(anchor, report_sha256):
    if not isinstance(anchor, dict) or set(anchor) - {"filename", "document_sha256", "paragraph", *_CELL_FIELDS}:
        raise ValueError("invalid DOCX anchor fields")
    filename = _name(anchor["filename"])
    path = PureWindowsPath(filename)
    if path.name != filename or path.suffix.lower() != ".docx" or anchor["document_sha256"] != report_sha256:
        raise ValueError("anchor does not identify the frozen DOCX")
    paragraph = anchor.get("paragraph")
    cell = [anchor.get(field) for field in _CELL_FIELDS]
    if paragraph is not None and all(value is None for value in cell):
        indices = [paragraph]
    elif paragraph is None:
        indices = cell
    else:
        raise ValueError("mixed paragraph and cell anchor")
    if any(type(value) is not int or value < 1 for value in indices):
        raise ValueError("invalid DOCX anchor indices")
    return filename, report_anchor_locator(anchor)


def prepare_cohort(*, frozen_slots, expected_slots_sha256, corpus, expected_corpus_sha256, split):
    """Return the scorer's Cohort and a readiness summary without review content."""
    if split not in _SPLITS:
        raise CohortError("invalid_split")
    input_hashes = {
        "frozen_slots": _pinned_digest(frozen_slots, expected_slots_sha256, "frozen_slots"),
        "corpus": _pinned_digest(corpus, expected_corpus_sha256, "corpus"),
    }
    reports, source_digests = _corpus_reports(corpus)
    expected_report_ids = {key for key, report in reports.items() if report["split"] == split}
    try:
        lines = frozen_slots.decode("utf-8-sig").split("\n")
    except UnicodeError as exc:
        raise CohortError("invalid_frozen_slots_encoding") from exc

    rows = []
    claim_ids = set()
    document_owners = {}
    report_documents = {}
    report_counts = Counter()
    for line, text in enumerate(lines, 1):
        if not text.strip():
            continue
        try:
            slot = json.loads(text, object_pairs_hook=_strict_json_pairs)
            claim_id = _name(slot["atomic_claim_id"])
            report_id = _identity(_name(slot["report_id"]))
            report = reports[report_id]
            report_sha256 = _DIGEST.validate_python(slot["report_sha256"], strict=True)
            markdown_sha256 = _DIGEST.validate_python(slot["claim_document_sha256"], strict=True)
            claim_sha256 = claim_fingerprint(slot["claim_text"])
            filename, anchor = _docx_anchor(slot["anchor"], report_sha256)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise CohortError(f"invalid_frozen_slot at line {line}") from exc

        extra_fields = slot.keys() - _SLOT_IDENTITY
        if (any(slot.get(key) is not None for key in ("decision", "serious_if_wrong", "reason"))
                or slot.get("evidence") not in (None, [])
                or ("reviewer_id" in slot and slot["reviewer_id"] not in _TEMPLATE_REVIEWERS)
                or any(slot[key] not in (None, [], {}) for key in extra_fields)):
            raise CohortError(f"nonblank_review_slot at line {line}")
        if (report_id not in expected_report_ids or slot["report_id"] != report["report_id"]
                or any(key in slot and (field not in report or slot[key] != report[field])
                       for key, field in _OPTIONAL_IDENTITY.items())):
            raise CohortError(f"frozen_slot_report_mismatch at line {line}")
        documents = report_sha256, markdown_sha256, filename
        if (report_sha256 in source_digests or document_owners.setdefault(report_sha256, report_id) != report_id
                or report_documents.setdefault(report_id, documents) != documents):
            raise CohortError(f"frozen_slot_document_mismatch at line {line}")
        claim_identity = _identity(claim_id)
        if claim_identity in claim_ids:
            raise CohortError(f"duplicate_frozen_claim at line {line}")
        claim_ids.add(claim_identity)
        report_counts[report_id] += 1
        rows.append({
            "atomic_claim_id": claim_id, "report_sha256": report_sha256, "issuer_id": report["issuer_id"],
            "claim_sha256": claim_sha256, "source_sha256s": [report["sha256"]], "report_anchor": anchor,
        })

    if not rows:
        raise CohortError("empty_frozen_slots")
    cohort = Cohort.model_validate({"schema_version": 1, "case_split": split, "rows": rows})
    report_count = len(report_counts)
    issuer_count = len({_identity(row.issuer_id) for row in cohort.rows})
    per_report = sorted(report_counts.values())
    full_split = report_counts.keys() == expected_report_ids
    blind_minimum_met = (
        len(rows) >= 150 and report_count >= 10 and issuer_count >= 5 and per_report[0] >= 15
    ) if split == "blind" else None
    summary = {
        "case_split": split, "claim_count": len(rows), "report_count": report_count, "issuer_count": issuer_count,
        "claim_counts_per_report": per_report, "expected_report_count": len(expected_report_ids),
        "covers_corpus_split": full_split, "blind_sample_size_met": blind_minimum_met,
        "sample_ready": full_split and (split != "blind" or blind_minimum_met),
        "input_sha256": input_hashes,
    }
    return cohort, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen-slots", type=Path, required=True, help="original blank JSONL role sheet")
    parser.add_argument("--frozen-slots-sha256", required=True, help="independently supplied blank sheet hash")
    parser.add_argument("--corpus", type=Path, required=True, help="original corpus manifest")
    parser.add_argument("--corpus-sha256", required=True, help="independently supplied corpus manifest hash")
    parser.add_argument("--split", choices=_SPLITS, required=True)
    parser.add_argument("--output", type=Path, required=True, help="new Cohort JSON path")
    args = parser.parse_args()
    try:
        cohort, summary = prepare_cohort(
            frozen_slots=args.frozen_slots.read_bytes(), expected_slots_sha256=args.frozen_slots_sha256,
            corpus=args.corpus.read_bytes(), expected_corpus_sha256=args.corpus_sha256, split=args.split,
        )
    except CohortError as exc:
        parser.exit(2, f"{exc}\n")
    except (OSError, ValueError):
        parser.exit(2, "cannot_read_or_validate_cohort_inputs\n")

    content = (cohort.model_dump_json(indent=2) + "\n").encode("utf-8")
    try:
        with args.output.open("xb") as handle:
            handle.write(content)
    except FileExistsError:
        parser.exit(2, "cohort_output_exists\n")
    except OSError:
        parser.exit(2, "cannot_write_cohort_output\n")
    summary.update(cohort_frozen=True, cohort_sha256=sha256(content).hexdigest())
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
