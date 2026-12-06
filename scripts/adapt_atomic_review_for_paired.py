"""Normalize complete v2 verifier artifacts for offline matched-coverage scoring."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.evaluate_atomic_paired import Citation, Cohort, NormalizedRun, _strict_json_pairs, claim_fingerprint, report_anchor_locator


_HEX = re.compile(r"[0-9a-f]{64}")
_CELL = re.compile(r"[A-Z]{1,3}([1-9][0-9]{0,6})")
_PDF_COORDINATES = "pymupdf_unrotated_points_top_left"


def _require_digest(value):
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        raise ValueError("invalid_sha256")
    return value


def _require_pin(content, expected):
    if sha256(content).hexdigest() != _require_digest(expected):
        raise ValueError("input_sha256_mismatch")


def _structural_locator(kind, fields):
    if kind == ".pdf":
        locator = {"kind": "pdf_page", "page": fields.get("page")}
        if "bbox" in fields:
            if fields.get("coordinate_system") != _PDF_COORDINATES:
                return None
            locator.update(kind="pdf_region", bbox=fields["bbox"])
        return locator
    if kind == ".docx":
        if "paragraph" in fields:
            return {"kind": "docx_paragraph", "paragraph": fields["paragraph"]}
        return {"kind": "docx_cell", **{part: fields.get(part) for part in ("table", "row", "column")}}
    if kind == ".xlsx":
        sheet = fields.get("sheet")
        if "cell" in fields:
            return {"kind": "xlsx_cell", "sheet": sheet, "cell": fields["cell"]}
        return {"kind": "xlsx_row", "sheet": sheet, "row": fields.get("row")}
    return None


def _citation(source_sha256, locator):
    if locator is None:
        return None
    try:
        # JSON-mode validation matches the evaluator's wire format for PDF bbox arrays.
        return Citation.model_validate_json(json.dumps({"source_sha256": source_sha256, "locator": locator}))
    except (ValueError, TypeError):
        return None


def _original_citation(identifier, item, documents, source_hashes):
    if not isinstance(item, dict) or item.get("evidence_id") != identifier:
        return None
    content = item.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    file_name = item.get("source_file")
    location = item.get("location")
    if not isinstance(file_name, str) or not isinstance(location, dict):
        return None
    digest = documents.get(file_name)
    if digest not in source_hashes or location.get("document_id") != digest:
        return None
    extension = Path(file_name).suffix.lower()
    return _citation(digest, _structural_locator(extension, location))


def _trace_ids(result):
    reported = result["calculation_trace_ids"]
    if not isinstance(reported, list) or len(set(reported)) != len(reported):
        raise ValueError("invalid_calculation_trace_ids")
    calculation = result.get("calculation")
    recorded = [] if calculation is None else [
        _require_digest(record["tool_run_id"])
        for record in calculation.values() if isinstance(record, dict) and record.get("tool_run_id")
    ]
    if reported != recorded:
        raise ValueError("calculation_trace_reference_mismatch")
    return reported


def _workbook_cells(result, cited, documents):
    calculation = result.get("calculation") or {}
    observation = calculation.get("observation") or {}
    if not result["calculation_trace_ids"]:
        return []
    # These are the coordinates of values the verifier actually used. Its other formula dependencies
    # remain in the raw artifact for the output auditors.
    locations = [observation.get("locator"), *(
        source.get("locator") for source in observation.get("inputs", {}).values()
    )]
    cited_rows = {
        (entry.source_sha256, entry.locator.sheet, entry.locator.row)
        for entry in cited if entry.locator.kind == "xlsx_row"
    }
    exact = []
    for location in locations:
        if not isinstance(location, dict):
            continue
        source = location.get("document_id")
        cell = location.get("cell")
        match = _CELL.fullmatch(cell) if isinstance(cell, str) else None
        digest = location.get("document_sha256")
        sheet = location.get("sheet")
        if (isinstance(source, str) and Path(source).suffix.lower() == ".xlsx"
                and documents.get(source) == digest and isinstance(sheet, str) and match
                and (digest, sheet, int(match[1])) in cited_rows):
            if entry := _citation(digest, {"kind": "xlsx_cell", "sheet": sheet, "cell": cell}):
                exact.append(entry)
    return exact


def _row(result, report, documents, cohort_row, evidence):
    digest = documents[report]
    anchor = result["anchor"]
    if (anchor["document_sha256"] != digest or anchor["filename"] != report
            or claim_fingerprint(result["quote"]) != cohort_row.claim_sha256):
        raise ValueError("claim_does_not_match_frozen_cohort")
    if (cohort_row.report_anchor is not None
            and report_anchor_locator(anchor) != cohort_row.report_anchor.model_dump(mode="json")):
        raise ValueError("claim_anchor_does_not_match_frozen_cohort")
    ids = result["evidence_ids"]
    if not isinstance(ids, list) or any(not isinstance(value, str) or not value.strip() for value in ids):
        raise ValueError("invalid_evidence_ids")
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate_final_evidence_id")
    trace_ids = _trace_ids(result)
    allowed_hashes = set(cohort_row.source_sha256s)
    cited = [_original_citation(identifier, evidence.get(identifier), documents, allowed_hashes) for identifier in ids]
    entries = [entry for entry in cited if entry is not None]
    input_cells = _workbook_cells(result, entries, documents)
    citations = list(dict.fromkeys(entries))
    return {
        "report_sha256": digest, "atomic_claim_id": cohort_row.atomic_claim_id,
        "decision": result["decision"], "priority": None,
        "citations": [entry.model_dump(mode="json") for entry in citations],
        "calculation_input_citations": [entry.model_dump(mode="json") for entry in dict.fromkeys(input_cells)],
        "unresolved_citation_count": cited.count(None), "calculation_trace_ids": trace_ids,
    }


def adapt(cohort_bytes, executions, *, cohort_sha256, execution_policy_sha256):
    """Normalize `(approved raw bytes, approved SHA-256)` pairs without changing verdicts."""
    _require_pin(cohort_bytes, cohort_sha256)
    json.loads(cohort_bytes, object_pairs_hook=_strict_json_pairs)
    cohort = Cohort.model_validate_json(cohort_bytes)
    expected = {row.key: row for row in cohort.rows}
    if len(expected) != len(cohort.rows):
        raise ValueError("duplicate_cohort_claim")
    output = {}
    fingerprints = set()
    raw_digests = set()
    for content, digest in executions:
        _require_pin(content, digest)
        if digest in raw_digests:
            raise ValueError("duplicate_raw_run")
        raw_digests.add(digest)
        run = json.loads(content, object_pairs_hook=_strict_json_pairs)
        if (run.get("schema_version") != "2.0" or run.get("complete") is not True
                or run.get("extraction_errors") != [] or run["metrics"]["usage"].get("budget_denials", 0)):
            raise ValueError("complete_v2_run_required")
        fingerprints.add(_require_digest(run["pipeline_fingerprint"]))
        report = run["report"]
        documents = run["document_sha256"]
        document_hash = _require_digest(documents[report])
        source_hashes = {_require_digest(value) for name, value in documents.items() if name != report}
        if document_hash in source_hashes:
            raise ValueError("evidence_contains_report_bytes")
        for result in run["results"]:
            if result["reason_code"] == "model_budget_exhausted":
                raise ValueError("complete_v2_run_required")
            key = document_hash, " ".join(result["atomic_claim_id"].split()).casefold()
            if key not in expected or key in output:
                raise ValueError("unexpected_or_duplicate_prediction")
            cohort_row = expected[key]
            if source_hashes != set(cohort_row.source_sha256s):
                raise ValueError("source_set_does_not_match_frozen_cohort")
            output[key] = _row(result, report, documents, cohort_row, run["evidence"])
    if len(fingerprints) != 1 or output.keys() != expected.keys():
        raise ValueError("paired_evaluation_requires_one_fingerprint_and_complete_cohort")
    artifact = {
        "schema_version": 1, "version": "v2", "complete": True,
        "cohort_sha256": cohort_sha256, "execution_policy_sha256": _require_digest(execution_policy_sha256),
        "pipeline_fingerprint": fingerprints.pop(), "raw_run_sha256": sorted(raw_digests),
        "rows": [output[key] for key in sorted(output)],
    }
    return NormalizedRun.model_validate_json(json.dumps(artifact))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--cohort-sha256", required=True)
    parser.add_argument("--execution-policy-sha256", required=True)
    parser.add_argument("--run", action="append", nargs=2, metavar=("FILE", "SHA256"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        runs = [(Path(filename).read_bytes(), digest) for filename, digest in args.run]
        artifact = adapt(args.cohort.read_bytes(), runs, cohort_sha256=args.cohort_sha256,
                         execution_policy_sha256=args.execution_policy_sha256)
        content = (artifact.model_dump_json(indent=2) + "\n").encode()
        with args.output.open("xb") as destination:
            destination.write(content)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        parser.exit(2, f"Atomic run normalization failed ({type(error).__name__}).\n")
    print(f"Normalized {len(artifact.rows)} atomic results. SHA-256 {sha256(content).hexdigest()}")


if __name__ == "__main__":
    main()
