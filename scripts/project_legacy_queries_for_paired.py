"""Project one reviewed legacy query per frozen atomic claim without using gold labels.

Blind cases must omit evidence bindings and approvals. Other splits record the
presence of reviewer assistance in the source manifest without passing it to v1.
"""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path, PureWindowsPath

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from case_security import CasePolicy
from claim_verification.atomic import report_segments
from query_extraction.models import Claim, Location, QueryManifest, QuerySpec, ReportPart
from scripts.adapt_legacy_review_for_paired import AdapterError, ApprovedMapping, _approved_model, _unique_index
from scripts.evaluate_atomic_paired import Cohort, _identity, claim_fingerprint, report_anchor_locator
from scripts.run_atomic_verification import CaseManifest


def _encode(model):
    return (json.dumps(model.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def project(*, case_manifest_bytes, expected_case_manifest_sha256, cohort_bytes, expected_cohort_sha256, source_root):
    """Return the exact legacy query manifest and adapter mapping bytes for a single report."""
    case = _approved_model(CaseManifest, case_manifest_bytes, expected_case_manifest_sha256, "case_manifest")
    cohort = _approved_model(Cohort, cohort_bytes, expected_cohort_sha256, "cohort")
    has_review_assistance = any((case.value_refs, case.bindings, case.transaction_approvals,
                                 case.note_issuance_approvals))
    if cohort.case_split == "blind" and has_review_assistance:
        raise AdapterError("blind_projection_requires_unassisted_case_manifest")
    if not case.claims:
        raise AdapterError("empty_case_claim_inventory")
    policy = CasePolicy(case.case_id, source_root, [case.report, *case.sources])
    report = policy.read_file(case.report)
    report_sha256 = sha256(report).hexdigest()
    claims = _unique_index(case.claims, lambda claim: _identity(claim.atomic_claim_id), "duplicate_case_claim")
    scoped = _unique_index(
        (row for row in cohort.rows if row.report_sha256 == report_sha256),
        lambda row: row.key[1], "duplicate_cohort_claim",
    )
    if scoped.keys() != claims.keys():
        raise AdapterError("case_cohort_claim_inventory_mismatch")

    source_paths = _unique_index(case.sources, lambda name: PureWindowsPath(name).name.casefold(),
                                 "duplicate_legacy_source_filename")
    source_digests = {
        PureWindowsPath(name).name: sha256(policy.read_file(name)).hexdigest() for name in source_paths.values()
    }
    cohort_sources = {digest for row in scoped.values() for digest in row.source_sha256s}
    if (len(set(source_digests.values())) != len(source_digests)
            or set(source_digests.values()) != cohort_sources
            or report_sha256 in cohort_sources):
        raise AdapterError("case_cohort_source_inventory_mismatch")

    try:
        segments = {segment.anchor: segment.text for segment in report_segments(report, case.report)}
    except (ImportError, RuntimeError, ValueError) as exc:
        raise AdapterError("case_report_native_text_unavailable") from exc
    report_path = PureWindowsPath(case.report)
    report_type = report_path.suffix.lower().lstrip(".")
    parts = []
    mappings = []
    for index, (identity, claim) in enumerate(claims.items(), 1):
        frozen = scoped[identity]
        text = segments.get(claim.anchor)
        if (text is None or claim.quote not in text
                or claim.quote not in policy.review_text(text).text
                or policy.review_text(claim.quote).text != claim.quote
                or policy.review_text(claim.question).text != claim.question):
            raise AdapterError("case_claim_quote_or_anchor_mismatch")
        if claim_fingerprint(claim.quote) != frozen.claim_sha256:
            raise AdapterError("case_cohort_statement_fingerprint_mismatch")
        anchor = claim.anchor.model_dump(mode="json", exclude_none=True)
        if frozen.report_anchor is not None and report_anchor_locator(anchor) != frozen.report_anchor.model_dump(mode="json"):
            raise AdapterError("case_cohort_anchor_mismatch")
        part_id, question_id = f"part_{index:03d}", f"query_{index:03d}_1"
        anchor["file"] = anchor.pop("filename")
        parts.append(ReportPart(
            part_id=part_id, type="structured" if claim.numeric_claim else "unstructured",
            content=claim.quote, location=Location(type=report_type, **anchor),
            claim=Claim(statement=claim.quote),
            queries=[QuerySpec(query_id=question_id, text=claim.question, top_k=20)],
        ))
        mappings.append({"part_id": part_id, "question_id": question_id, "atomic_claim_id": frozen.atomic_claim_id})
    manifest_bytes = _encode(QueryManifest(
        report={
            "report_id": case.case_id, "file_name": report_path.name, "file_type": report_type,
            "chunk_count": len(segments), "reviewed": True,
            "case_split": cohort.case_split, "case_manifest_has_review_assistance": has_review_assistance,
        },
        parts=parts,
    ))
    mapping_bytes = _encode(ApprovedMapping(
        schema_version="1.0", manifest_sha256=sha256(manifest_bytes).hexdigest(),
        cohort_sha256=expected_cohort_sha256, report_sha256=report_sha256,
        source_document_sha256=source_digests, mappings=mappings,
    ))
    return manifest_bytes, mapping_bytes


def _write_projection(directory, files):
    directory.mkdir()
    written = []
    try:
        for filename, data in files.items():
            path = directory / filename
            with path.open("xb") as output:
                written.append(path)
                output.write(data)
    except OSError:
        for path in written:
            path.unlink()
        directory.rmdir()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case-manifest", type=Path, required=True)
    parser.add_argument("--case-manifest-sha256", required=True)
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--cohort-sha256", required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True, help="new directory for this report's query projection")
    args = parser.parse_args()
    try:
        manifest, mapping = project(
            case_manifest_bytes=args.case_manifest.read_bytes(),
            expected_case_manifest_sha256=args.case_manifest_sha256,
            cohort_bytes=args.cohort.read_bytes(), expected_cohort_sha256=args.cohort_sha256,
            source_root=args.source_root,
        )
        _write_projection(args.output_dir, {"query-manifest.json": manifest, "query-mapping.json": mapping})
        print(json.dumps({
            "case_manifest_sha256": args.case_manifest_sha256, "cohort_sha256": args.cohort_sha256,
            "manifest_sha256": sha256(manifest).hexdigest(), "mapping_sha256": sha256(mapping).hexdigest(),
        }))
    except ValidationError:
        parser.error("invalid_legacy_query_projection")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
