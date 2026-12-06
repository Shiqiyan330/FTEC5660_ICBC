"""Replay scoped v1 BM25 retrieval and deterministic verdict fallback offline."""

import argparse
import json
import sys
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PureWindowsPath

import pandas as pd
from pydantic import ValidationError
from pypdf import PdfReader
from pypdf.errors import PyPdfError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from case_security import CaseLimits, CasePolicy
from claim_verification import (
    EvidenceSelectionPipeline, JudgementPipeline, QuestionSearchPipeline, RetrieverAdapter,
    ReviewPipeline, VerificationPipeline,
)
from provenance_search.loaders import _table_evidence
from provenance_search.models import Evidence
from provenance_search.searcher import EvidenceSearcher, _tokens
from query_extraction.models import QueryManifest
from scripts.adapt_legacy_review_for_paired import (
    LEGACY_BASELINE_COMMIT, AdapterError, ApprovedMapping, _approved_model, _unique_index,
)
from scripts.evaluate_atomic_paired import _identity
from scripts.run_verification_pipeline import _request


BASELINE_COMMIT = LEGACY_BASELINE_COMMIT
MODE = "v1_offline_lexical_fallback"
TOP_K = 20


class _ZeroDenseScores:
    """Keep the existing searcher path with a zero similarity and a zero dense weight."""

    def embed_documents(self, texts):
        return [[1.0] for _ in texts]

    def embed_query(self, text):
        return [-1.0]


def _evidence_from_bytes(name, payload):
    path = Path(name)
    if path.suffix.lower() == ".xlsx":
        for sheet, frame in pd.read_excel(BytesIO(payload), sheet_name=None).items():
            yield from _table_evidence(path, frame.fillna("").to_dict("records"), sheet)
    elif path.suffix.lower() == ".pdf":
        reader = PdfReader(BytesIO(payload))
        if reader.is_encrypted:
            raise AdapterError("encrypted_legacy_evidence_pdf")
        for number, page in enumerate(reader.pages, 1):
            text = (page.extract_text() or "").strip()
            if text:
                yield Evidence(f"{path.stem}-p{number}", text, name, "pdf", {"page": number})
    else:
        raise AdapterError("unsupported_legacy_evidence_format")


def _review_evidence(item, policy):
    identifiers = [item.evidence_id, item.source_file]
    if "sheet" in item.location:
        identifiers.append(item.location["sheet"])
    if any(policy.review_text(value).text != value for value in identifiers):
        raise AdapterError("legacy_evidence_locator_requires_review")
    text = policy.review_text(item.content).text if item.content.strip() else ""
    return replace(item, content=text)


def _check_projection(manifest, mapping, report):
    report_type = report.suffix.lower().lstrip(".")
    if (manifest.report.get("reviewed") is not True or report_type not in {"docx", "pdf"}
            or not isinstance(manifest.report.get("report_id"), str)
            or manifest.report.get("file_name") != report.name or manifest.report.get("file_type") != report_type):
        raise AdapterError("legacy_projection_report_mismatch")
    pairs = set()
    part_ids = _unique_index(manifest.parts, lambda part: part.part_id, "duplicate_legacy_projection_part")
    for part in part_ids.values():
        if (len(part.queries) != 1 or part.queries[0].top_k != TOP_K or part.location.type != report_type
                or PureWindowsPath(part.location.file).parts != report.parts
                or getattr(part.location, "document_sha256", None) != mapping.report_sha256):
            raise AdapterError("invalid_legacy_projection_part")
        pairs.add((part.part_id, part.queries[0].query_id))
    mapped = _unique_index(mapping.mappings, lambda row: (row.part_id, row.question_id),
                           "duplicate_legacy_mapped_question")
    _unique_index(mapping.mappings, lambda row: _identity(row.atomic_claim_id), "duplicate_legacy_mapped_claim")
    if pairs != mapped.keys():
        raise AdapterError("legacy_projection_mapping_inventory_mismatch")


def _prepare_replay(*, manifest_bytes, mapping_bytes, expected_mapping_sha256, source_root, report, sources,
                    endpoints=(), limits=CaseLimits()):
    mapping = _approved_model(ApprovedMapping, mapping_bytes, expected_mapping_sha256, "mapping")
    manifest = _approved_model(QueryManifest, manifest_bytes, mapping.manifest_sha256, "manifest")
    _check_projection(manifest, mapping, PureWindowsPath(report))
    source_paths = _unique_index(sources, lambda value: PureWindowsPath(value).name.casefold(),
                                 "duplicate_legacy_source_filename")
    by_name = {PureWindowsPath(path).name: path for path in source_paths.values()}
    if by_name.keys() != mapping.source_document_sha256.keys():
        raise AdapterError("legacy_source_inventory_mismatch")
    if (mapping.report_sha256 in mapping.source_document_sha256.values()
            or len(set(mapping.source_document_sha256.values())) != len(by_name)):
        raise AdapterError("legacy_source_must_be_independent")
    policy = CasePolicy(manifest.report["report_id"], source_root, [report, *by_name.values()],
                        allowed_endpoints=endpoints, limits=limits)
    if sha256(policy.read_file(report)).hexdigest() != mapping.report_sha256:
        raise AdapterError("legacy_report_sha256_mismatch")
    requests = [_request(part.model_dump()) for part in manifest.parts]
    for request, part in zip(requests, manifest.parts, strict=True):
        for text in (part.content, request.claim, request.review_questions[0].text):
            if policy.review_text(text).text != text:
                raise AdapterError("legacy_query_requires_review")

    evidence = []
    for name, expected_sha256 in mapping.source_document_sha256.items():
        payload = policy.read_file(by_name[name])
        if sha256(payload).hexdigest() != expected_sha256:
            raise AdapterError("legacy_source_sha256_mismatch")
        evidence.extend(_review_evidence(item, policy) for item in _evidence_from_bytes(name, payload))
    _unique_index(evidence, lambda item: item.evidence_id, "duplicate_legacy_evidence_id")
    if not any(_tokens(item.content) for item in evidence):
        raise AdapterError("no_legacy_searchable_evidence")

    searcher = EvidenceSearcher(_ZeroDenseScores(), dense_weight=0.0)
    searcher.add(evidence)
    return mapping, policy, requests, searcher


def _run_payload(mapping, mapping_sha256, requests, searcher, results, *, trace, mode, model_enabled, complete):
    return {
        "manifest": "query-manifest.json",
        "evidence_count": len(searcher.evidence),
        "part_count": len(results),
        "expected_part_count": len(requests),
        "results": results,
        "complete": complete,
        "llm_enabled": model_enabled,
        "candidate_policy": {"internal_top_k_per_question": TOP_K, "selected_min": 5, "selected_max": 10,
                             "display_top_k": 5},
        "trace_enabled": trace,
        "run_provenance": {
            "mode": mode, "legacy_baseline_commit": BASELINE_COMMIT,
            "report_sha256": mapping.report_sha256, "source_document_sha256": mapping.source_document_sha256,
            "query_manifest_sha256": mapping.manifest_sha256, "query_mapping_sha256": mapping_sha256,
            "cohort_sha256": mapping.cohort_sha256, "local_reviewed_evidence_text": True,
        },
    }


def replay(*, manifest_bytes, mapping_bytes, expected_mapping_sha256, source_root, report, sources, trace=False):
    mapping, _, requests, searcher = _prepare_replay(
        manifest_bytes=manifest_bytes, mapping_bytes=mapping_bytes, expected_mapping_sha256=expected_mapping_sha256,
        source_root=source_root, report=report, sources=sources,
    )
    pipeline = VerificationPipeline(
        QuestionSearchPipeline(RetrieverAdapter(searcher), top_k=TOP_K),
        EvidenceSelectionPipeline(),
        JudgementPipeline(),
        ReviewPipeline(),
        include_trace=trace,
    )
    results = [pipeline.invoke(request).model_dump(mode="json") for request in requests]
    return _run_payload(mapping, expected_mapping_sha256, requests, searcher, results,
                        trace=trace, mode=MODE, model_enabled=False, complete=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--mapping", type=Path, required=True)
    parser.add_argument("--mapping-sha256", required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--report", required=True, help="original report path within the source root")
    parser.add_argument("--source", action="append", required=True, help="approved PDF or XLSX path within the source root")
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--output", type=Path, required=True, help="new legacy replay JSON")
    args = parser.parse_args()
    try:
        payload = replay(
            manifest_bytes=args.manifest.read_bytes(), mapping_bytes=args.mapping.read_bytes(),
            expected_mapping_sha256=args.mapping_sha256, source_root=args.source_root, report=args.report,
            sources=args.source, trace=args.trace,
        )
        encoded = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        with args.output.open("xb") as output:
            output.write(encoded)
        print(json.dumps({"mode": MODE, "raw_run_sha256": sha256(encoded).hexdigest(), "part_count": payload["part_count"]}))
    except ValidationError:
        parser.error("invalid_legacy_replay_artifact")
    except PyPdfError:
        parser.error("invalid_legacy_evidence_pdf")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
