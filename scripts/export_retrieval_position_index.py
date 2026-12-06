"""Export exact production PDF locations for a pinned, unlabeled retrieval cohort."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from case_security.policy import CasePolicy
from provenance_search.layout import load_layout_file
from scripts.evaluate_atomic_paired import Citation, PDFRegion
from scripts.prepare_atomic_paired_cohort import CohortError, _corpus_reports, _pinned_digest
from scripts.prepare_mandatory_counter_evidence import Position, PositionIndex, _approved_cohort


def _cohort_reports(cohort, corpus):
    reports, _ = _corpus_reports(corpus)
    approved = {row["sha256"]: row for row in reports.values() if row["split"] == cohort.case_split}
    selected = set()
    for claim in cohort.rows:
        for digest in claim.source_sha256s:
            if digest not in approved or approved[digest]["issuer_id"] != claim.issuer_id:
                raise CohortError("cohort_source_or_issuer_mismatch")
            selected.add(digest)
    if selected != approved.keys():
        raise CohortError("cohort_corpus_split_coverage_mismatch")

    names = set()
    for row in approved.values():
        name = row.get("file_name")
        if (not isinstance(name, str) or PureWindowsPath(name).name != name
                or PureWindowsPath(name).suffix.lower() != ".pdf" or name.casefold() in names
                or any(type(row.get(key)) is not int or row[key] < 1 for key in ("size_bytes", "pdf_pages"))):
            raise CohortError("invalid_corpus_pdf_metadata")
        names.add(name.casefold())
    return sorted(approved.values(), key=lambda row: row["report_id"])


def _pdf_positions(report, source_policy):
    filename = report["file_name"]
    source = source_policy.read_file(filename)
    digest = _pinned_digest(source, report["sha256"], "source_pdf")
    if len(source) != report["size_bytes"]:
        raise CohortError("source_pdf_size_mismatch")
    entries = load_layout_file(filename, approved_bytes=source)
    pages = [entry.location["page"] for entry in entries if entry.location["layout_type"] == "page_image"]
    if pages != list(range(1, report["pdf_pages"] + 1)):
        raise CohortError("source_pdf_page_count_mismatch")

    positions = []
    excluded_regions = 0
    for entry in entries:
        loc = entry.location
        if loc["layout_type"] == "page_image":
            continue
        if (loc["layout_type"] not in {"text_block", "footnote", "table_row"}
                or loc["coordinate_system"] != "pymupdf_unrotated_points_top_left"
                or loc["document_id"] != digest or not 1 <= loc["page"] <= report["pdf_pages"]):
            raise CohortError("unexpected_pdf_layout_location")
        x0, y0, x1, y1 = loc["bbox"]
        if not (0 <= x0 < x1 <= round(loc["page_width"], 3)
                and 0 <= y0 < y1 <= round(loc["page_height"], 3)):
            excluded_regions += 1
            continue
        region = PDFRegion(kind="pdf_region", page=loc["page"], bbox=(x0, y0, x1, y1))
        positions.append(Position(evidence_id=entry.evidence_id, citation=Citation(source_sha256=digest, locator=region)))
    if not positions:
        raise CohortError("source_pdf_has_no_exact_locations")
    return positions, excluded_regions


def export_index(*, cohort, cohort_sha256, corpus, corpus_sha256, source_root, pymupdf_version):
    approved, _, digest = _approved_cohort(cohort, cohort_sha256)
    _pinned_digest(corpus, corpus_sha256, "corpus")
    reports = _cohort_reports(approved, corpus)
    try:
        import pymupdf
    except ImportError as exc:
        raise CohortError("pymupdf_layout_dependency_missing") from exc
    if getattr(pymupdf, "__version__", None) != pymupdf_version or not hasattr(pymupdf, "open"):
        raise CohortError("pymupdf_layout_version_mismatch")

    source_policy = CasePolicy("retrieval-position-index", source_root, [row["file_name"] for row in reports])
    positions = []
    excluded_regions = 0
    for report in reports:
        report_positions, excluded = _pdf_positions(report, source_policy)
        positions.extend(report_positions)
        excluded_regions += excluded
    if len({row.evidence_id for row in positions}) != len(positions):
        raise CohortError("duplicate_retrieval_position_id")
    counts = Counter(row.citation for row in positions)
    index = PositionIndex(schema_version=1, cohort_sha256=digest, positions=positions)
    return index, {
        "cohort_sha256": digest, "corpus_sha256": corpus_sha256, "pymupdf_version": pymupdf_version,
        "case_split": approved.case_split, "source_count": len(reports), "claim_count": len(approved.rows),
        "physical_pages": sum(row["pdf_pages"] for row in reports), "exact_positions": len(positions),
        "excluded_invalid_regions": excluded_regions, "ambiguous_exact_positions": sum(n > 1 for n in counts.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("cohort", "corpus", "source-root", "output"):
        parser.add_argument(f"--{field}", type=Path, required=True)
    for field in ("cohort-sha256", "corpus-sha256", "pymupdf-version"):
        parser.add_argument(f"--{field}", required=True)
    args = parser.parse_args()
    try:
        index, summary = export_index(
            cohort=args.cohort.read_bytes(), cohort_sha256=args.cohort_sha256,
            corpus=args.corpus.read_bytes(), corpus_sha256=args.corpus_sha256,
            source_root=args.source_root, pymupdf_version=args.pymupdf_version,
        )
        content = (index.model_dump_json() + "\n").encode("utf-8")
        with args.output.open("xb") as handle:
            handle.write(content)
        summary["position_index_sha256"] = sha256(content).hexdigest()
        print(json.dumps(summary, indent=2))
    except CohortError as exc:
        parser.exit(2, f"{exc}\n")
    except FileExistsError:
        parser.exit(2, "position_index_output_exists\n")
    except (KeyError, OSError, RuntimeError, ValueError):
        parser.exit(2, "cannot_export_retrieval_position_index\n")


if __name__ == "__main__":
    main()
