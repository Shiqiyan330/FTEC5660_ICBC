"""Check that pinned human retrieval labels cover exactly the approved cohort."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_atomic_paired import PDFRegion, _strict_json_pairs
from scripts.evaluate_retrieval_ablation import validate_gold
from scripts.export_retrieval_position_index import _cohort_reports
from scripts.prepare_atomic_paired_cohort import CohortError, _pinned_digest
from scripts.prepare_mandatory_counter_evidence import _approved_cohort, _position_ids


def check_gold(*, cohort, cohort_pin, corpus, corpus_pin, position_index, position_index_pin, gold, gold_pin):
    approved, _, digest = _approved_cohort(cohort, cohort_pin)
    pins = {name: _pinned_digest(data, expected, name) for name, data, expected in (
        ("corpus", corpus, corpus_pin), ("position_index", position_index, position_index_pin), ("gold", gold, gold_pin),
    )}
    reports = _cohort_reports(approved, corpus)
    by_report = {row["report_id"]: row["sha256"] for row in reports}
    locations = _position_ids(position_index, digest, set(by_report.values()))
    page_limits = {row["sha256"]: row["pdf_pages"] for row in reports}
    if any(not isinstance(citation.locator, PDFRegion) or citation.locator.page > page_limits[citation.source_sha256]
           for citation in locations):
        raise CohortError("position_index_pdf_location_mismatch")
    exact = {item: citation.source_sha256 for citation, items in locations.items() for item in items}
    if set(exact.values()) != set(by_report.values()):
        raise CohortError("position_index_corpus_coverage_mismatch")
    pages = {
        f"{Path(row['file_name']).stem}-p{page}": row["sha256"]
        for row in reports for page in range(1, row["pdf_pages"] + 1)
    }
    try:
        queries = validate_gold(json.loads(gold, object_pairs_hook=_strict_json_pairs))
    except (TypeError, ValueError) as exc:
        raise CohortError("invalid_retrieval_gold") from exc
    claims = {row.atomic_claim_id: row for row in approved.rows}
    if len(claims) != len(approved.rows) or claims.keys() != {row.query_id for row in queries}:
        raise CohortError("retrieval_gold_query_coverage_mismatch")
    for row in queries:
        claim = claims[row.query_id]
        sources = set(claim.source_sha256s)
        if (row.split != approved.case_split or row.issuer_id != claim.issuer_id
                or by_report.get(row.report_id) not in sources):
            raise CohortError("retrieval_gold_report_identity_mismatch")
        precise = set(row.exact_relevance or {}) | set(row.mandatory_counter_evidence or ())
        precise.update(item for group in row.required_evidence_groups or () for item in group)
        if any(exact.get(item) not in sources for item in precise):
            raise CohortError("retrieval_gold_unapproved_exact_id")
        if any(pages.get(item, exact.get(item)) not in sources for item in row.relevance):
            raise CohortError("retrieval_gold_unapproved_broad_id")
    return {
        "case_split": approved.case_split, "queries": len(queries), "reports": len(reports), "cohort_sha256": digest,
        "input_sha256": pins, "queries_with_positive_broad_labels": sum(any(row.relevance.values()) for row in queries),
        "queries_with_positive_exact_labels": sum(any((row.exact_relevance or {}).values()) for row in queries),
        "queries_with_mandatory_counter_labels": sum(bool(row.mandatory_counter_evidence) for row in queries),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = ("cohort", "corpus", "position_index", "gold")
    for field in inputs:
        name = field.replace("_", "-")
        parser.add_argument(f"--{name}", type=Path, required=True)
        parser.add_argument(f"--{name}-sha256", required=True)
    args = parser.parse_args()
    try:
        artifacts = {}
        for field in inputs:
            artifacts[field] = getattr(args, field).read_bytes()
            artifacts[f"{field}_pin"] = getattr(args, f"{field}_sha256")
        summary = check_gold(**artifacts)
        print(json.dumps(summary, indent=2))
    except CohortError as exc:
        parser.exit(2, f"{exc}\n")
    except OSError:
        parser.exit(2, "cannot_read_paired_retrieval_gold_inputs\n")


if __name__ == "__main__":
    main()
