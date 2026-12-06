"""Adapt frozen v1 question verdicts for paired atomic evaluation."""

import argparse
from decimal import Decimal, InvalidOperation
import json
import re
import sys
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from claim_verification.models import EvidenceRecord, QuestionJudgement, ReviewRecord, VerificationResult
from query_extraction.models import QueryManifest
from scripts.evaluate_atomic_paired import (
    Citation, Cohort, NormalizedRun, Policy, V1Execution, _identity, _strict_json_pairs, claim_fingerprint,
    report_anchor_locator,
)


Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Identifier = Annotated[str, Field(pattern=r"\S")]
DECISIONS = {"supported": "Verified", "refuted": "Contradicted"}
LEGACY_BASELINE_COMMIT = "78f7bcccbaf2bc0d86f51f2ec406752ecb08e830"
SEMANTIC_MODE = "v1_bm25_semantic"
SEMANTIC_TRANSPORT_VERSION = "legacy_split_roles_one_attempt_v1"
SEMANTIC_STAGES = ("selection", "judgement", "review")


class AdapterError(ValueError):
    """The legacy artifacts cannot be used for a paired evaluation."""


class MappingRow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    part_id: Identifier
    question_id: Identifier
    atomic_claim_id: Identifier


class ApprovedMapping(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["1.0"]
    manifest_sha256: Digest
    cohort_sha256: Digest
    report_sha256: Digest
    source_document_sha256: dict[Identifier, Digest] = Field(min_length=1)
    mappings: list[MappingRow] = Field(min_length=1)


class LegacyReview(ReviewRecord):
    llm_errors: list[str]


class LegacyResult(VerificationResult):
    review: LegacyReview
    question_results: list[QuestionJudgement]
    evidence: list[EvidenceRecord]


class LegacyRun(BaseModel):
    model_config = ConfigDict(strict=True)

    complete: bool
    part_count: int
    expected_part_count: int
    results: list[LegacyResult]
    llm_enabled: bool | None = None
    run_provenance: dict[str, Any] = Field(default_factory=dict)
    usage: dict[str, Any] = Field(default_factory=dict)
    stage_receipts: list[dict[str, Any]] = Field(default_factory=list)
    failure: dict[str, Any] | None = None


def _approved_model(model, payload, expected_digest, name):
    digest = sha256(payload).hexdigest()
    if not re.fullmatch(r"[a-f0-9]{64}", expected_digest) or not compare_digest(digest, expected_digest):
        raise AdapterError(f"{name}_sha256_mismatch")
    try:
        json.loads(payload, object_pairs_hook=_strict_json_pairs)
        return model.model_validate_json(payload, strict=True)
    except (UnicodeError, ValueError) as exc:
        raise AdapterError(f"invalid_{name}") from exc


def _unique_index(rows, key, error):
    index = {}
    for row in rows:
        value = key(row)
        if value in index:
            raise AdapterError(error)
        index[value] = row
    return index


def _locator(evidence, source_digests):
    filename = evidence.source_file
    if not filename or filename not in source_digests or not evidence.content.strip():
        return None
    location = evidence.location
    digest = source_digests[filename]
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf" and evidence.source_type == "pdf" and location.keys() == {"page"}:
        page = location["page"]
        if type(page) is int and page >= 1:
            return Citation(source_sha256=digest, locator={"kind": "pdf_page", "page": page})
    if suffix == ".xlsx" and evidence.source_type == "table" and location.keys() == {"sheet", "row"}:
        sheet, row = location["sheet"], location["row"]
        if isinstance(sheet, str) and sheet.strip() and type(row) is int and 2 <= row <= 1_048_576:
            return Citation(source_sha256=digest, locator={"kind": "xlsx_row", "sheet": sheet, "row": row})
    return None


def _check_manifest_claim(part, frozen):
    if frozen.report_anchor is None:
        return
    location = part.location.model_dump(mode="json")
    try:
        locator = report_anchor_locator(location)
        native_anchor = type(frozen.report_anchor).model_validate_json(json.dumps(locator))
    except (KeyError, ValidationError) as exc:
        raise AdapterError("legacy_manifest_cohort_anchor_mismatch") from exc
    location_fields = {"file", "type", "document_sha256"} | (locator.keys() - {"kind"})
    expected_type = "pdf" if locator["kind"] == "pdf_report_block" else "docx"
    if (native_anchor != frozen.report_anchor or location.keys() != location_fields
            or location["type"] != expected_type or location["document_sha256"] != frozen.report_sha256):
        raise AdapterError("legacy_manifest_cohort_anchor_mismatch")
    statement = (part.claim.statement if part.claim is not None else None) or part.content
    if not statement.strip() or claim_fingerprint(statement) != frozen.claim_sha256:
        raise AdapterError("legacy_manifest_cohort_statement_mismatch")


def _v1_execution(run, parts, mapping, mapping_sha256, policy, policy_sha256):
    provenance = run.run_provenance
    mode = provenance.get("mode")
    if mode is None:
        return V1Execution(mode="v1_historical", transport="unrecorded")
    if mode == "v1_offline_lexical_fallback" and run.llm_enabled is False:
        return V1Execution(mode=mode, transport="offline")
    if mode != SEMANTIC_MODE:
        raise AdapterError("unrecognized_legacy_execution_mode")

    expected = {
        "legacy_baseline_commit": LEGACY_BASELINE_COMMIT,
        "execution_policy_sha256": policy.execution_policy_sha256,
        "paired_policy_sha256": policy_sha256,
        "v1_pipeline_fingerprint": policy.v1_pipeline_fingerprint,
        "cohort_sha256": mapping.cohort_sha256,
        "query_mapping_sha256": mapping_sha256,
        "query_manifest_sha256": mapping.manifest_sha256,
        "report_sha256": mapping.report_sha256,
        "source_document_sha256": mapping.source_document_sha256,
        "transport_version": SEMANTIC_TRANSPORT_VERSION,
    }
    approval_digest = provenance.get("semantic_approval_sha256")
    transport = provenance.get("model_transport")
    if (
        any(provenance.get(key) != value for key, value in expected.items())
        or not isinstance(approval_digest, str) or re.fullmatch(r"[a-f0-9]{64}", approval_digest) is None
        or run.llm_enabled is not True or run.failure is not None
        or transport not in ("provider", "injected")
    ):
        raise AdapterError("legacy_semantic_provenance_mismatch")
    stages = [(receipt.get("claim_id"), receipt.get("stage"), receipt.get("calls")) for receipt in run.stage_receipts]
    expected_stages = [(part_id, stage, 1) for part_id in parts for stage in SEMANTIC_STAGES]
    if stages != expected_stages or run.usage.get("calls") != len(stages) or run.usage.get("budget_denials") != 0:
        raise AdapterError("legacy_semantic_stage_receipts_mismatch")
    try:
        reserved = sum(Decimal(receipt["reservation_cny"]) for receipt in run.stage_receipts)
        matching_reservations = reserved.is_finite() and 0 < reserved == Decimal(run.usage["reserved_cny"])
        matching_usage = all(
            sum(receipt[key] for receipt in run.stage_receipts) == run.usage[key]
            for key in ("prompt_tokens", "completion_tokens")
        )
    except (InvalidOperation, KeyError, TypeError, ValueError):
        matching_reservations = matching_usage = False
    if not matching_reservations or not matching_usage:
        raise AdapterError("legacy_semantic_usage_mismatch")
    if transport == "provider" and not (
        run.usage["prompt_tokens"] > 0 and run.usage["completion_tokens"] > 0 and run.usage.get("reported_models")
    ):
        raise AdapterError("legacy_semantic_provider_receipt_missing")
    return V1Execution(mode=mode, transport=transport)


def _adapt_case(*, mapping_bytes, expected_mapping_sha256, manifest_bytes, legacy_run_bytes,
                expected_legacy_run_sha256, policy, policy_sha256, claims_by_report):
    mapping = _approved_model(ApprovedMapping, mapping_bytes, expected_mapping_sha256, "mapping")
    manifest = _approved_model(QueryManifest, manifest_bytes, mapping.manifest_sha256, "manifest")
    run = _approved_model(LegacyRun, legacy_run_bytes, expected_legacy_run_sha256, "legacy_run")
    if mapping.cohort_sha256 != policy.cohort_sha256:
        raise AdapterError("mapping_cohort_sha256_mismatch")
    if manifest.report.get("reviewed") is not True:
        raise AdapterError("legacy_manifest_not_reviewed")
    if not run.complete or run.part_count != run.expected_part_count or run.part_count != len(manifest.parts):
        raise AdapterError("incomplete_legacy_run")
    if any("/" in name or "\\" in name for name in mapping.source_document_sha256):
        raise AdapterError("invalid_legacy_source_filename")
    if mapping.report_sha256 in mapping.source_document_sha256.values():
        raise AdapterError("legacy_evidence_must_be_independent")

    parts = _unique_index(manifest.parts, lambda part: part.part_id, "duplicate_manifest_part")
    results = _unique_index(run.results, lambda result: result.claim_id, "duplicate_legacy_part")
    if parts.keys() != results.keys():
        raise AdapterError("legacy_part_inventory_mismatch")
    execution = _v1_execution(run, parts, mapping, expected_mapping_sha256, policy, policy_sha256)
    if policy.require_provider_v1 and not execution.provider_semantic:
        raise AdapterError("legacy_provider_semantic_required")

    by_question = _unique_index(mapping.mappings, lambda row: (row.part_id, row.question_id),
                                "duplicate_mapped_question")
    by_atomic = _unique_index(mapping.mappings, lambda row: (mapping.report_sha256, _identity(row.atomic_claim_id)),
                              "duplicate_mapped_atomic_claim")
    cohort_claims = claims_by_report.get(mapping.report_sha256, {})
    if by_atomic.keys() != cohort_claims.keys():
        raise AdapterError("mapping_cohort_claim_inventory_mismatch")
    cohort_sources = {digest for row in cohort_claims.values() for digest in row.source_sha256s}
    if set(mapping.source_document_sha256.values()) != cohort_sources:
        raise AdapterError("mapping_cohort_source_inventory_mismatch")
    question_ids = {
        part_id: _unique_index(part.queries, lambda query: query.query_id, "duplicate_manifest_question")
        for part_id, part in parts.items()
    }
    expected_pairs = {(part_id, question_id) for part_id, ids in question_ids.items() for question_id in ids}
    if by_question.keys() != expected_pairs:
        raise AdapterError("mapping_question_inventory_mismatch")

    predictions = []
    for part_id, ids in question_ids.items():
        result = results[part_id]
        if result.review.llm_errors:
            raise AdapterError("legacy_run_contains_pipeline_errors")
        questions = _unique_index(result.question_results, lambda question: question.question_id,
                                  "duplicate_legacy_question")
        if questions.keys() != ids.keys():
            raise AdapterError("legacy_question_inventory_mismatch")
        evidence = _unique_index(result.evidence, lambda item: item.evidence_id, "duplicate_legacy_evidence")
        for question_id in ids:
            question = questions[question_id]
            mapped = by_question[part_id, question_id]
            frozen = cohort_claims[mapping.report_sha256, _identity(mapped.atomic_claim_id)]
            _check_manifest_claim(parts[part_id], frozen)
            decision = DECISIONS.get(question.status, "Abstain")
            if len(set(question.evidence_ids)) != len(question.evidence_ids):
                raise AdapterError("duplicate_legacy_citation")
            locators = [
                _locator(evidence[evidence_id], mapping.source_document_sha256) if evidence_id in evidence else None
                for evidence_id in question.evidence_ids
            ]
            resolved = [locator for locator in locators if locator is not None]
            if len(set(resolved)) != len(resolved):
                raise AdapterError("duplicate_legacy_citation_location")
            predictions.append({
                "report_sha256": mapping.report_sha256,
                "atomic_claim_id": frozen.atomic_claim_id,
                "decision": decision,
                "citations": resolved,
                "unresolved_citation_count": len(locators) - len(resolved),
                "calculation_trace_ids": [],
            })
    return mapping.report_sha256, predictions, execution


def adapt_many(*, cases, policy_bytes, expected_policy_sha256, cohort_bytes):
    policy = _approved_model(Policy, policy_bytes, expected_policy_sha256, "policy")
    cohort = _approved_model(Cohort, cohort_bytes, policy.cohort_sha256, "cohort")
    claims_by_report = {}
    for row in cohort.rows:
        claims = claims_by_report.setdefault(row.report_sha256, {})
        if row.key in claims:
            raise AdapterError("duplicate_cohort_claim")
        claims[row.key] = row
    cases_by_report = {}
    for case in cases:
        report, predictions, execution = _adapt_case(
            **case, policy=policy, policy_sha256=expected_policy_sha256, claims_by_report=claims_by_report,
        )
        if report in cases_by_report:
            raise AdapterError("duplicate_legacy_report")
        cases_by_report[report] = (case["expected_legacy_run_sha256"], predictions, execution)
    if cases_by_report.keys() != claims_by_report.keys():
        raise AdapterError("legacy_report_inventory_mismatch")

    raw_runs, rows, executions = [], [], set()
    for report in sorted(cases_by_report):
        digest, predictions, execution = cases_by_report[report]
        raw_runs.append(digest)
        rows.extend(predictions)
        executions.add(execution)
    if len(set(raw_runs)) != len(raw_runs):
        raise AdapterError("duplicate_legacy_raw_run")
    if len(executions) != 1:
        raise AdapterError("mixed_legacy_execution_modes")
    return NormalizedRun(
        schema_version=1, version="v1", complete=True, cohort_sha256=policy.cohort_sha256,
        pipeline_fingerprint=policy.v1_pipeline_fingerprint, execution_policy_sha256=policy.execution_policy_sha256,
        raw_run_sha256=raw_runs, rows=rows, v1_execution=executions.pop(),
    ).model_dump(mode="json")


def adapt(*, policy_bytes, expected_policy_sha256, cohort_bytes, **case):
    return adapt_many(cases=[case], policy_bytes=policy_bytes, expected_policy_sha256=expected_policy_sha256,
                      cohort_bytes=cohort_bytes)


def _read_case(manifest, run, run_digest, mapping, mapping_digest):
    return {
        "manifest_bytes": Path(manifest).read_bytes(),
        "legacy_run_bytes": Path(run).read_bytes(),
        "expected_legacy_run_sha256": run_digest,
        "mapping_bytes": Path(mapping).read_bytes(),
        "expected_mapping_sha256": mapping_digest,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, help="frozen v1 reviewed query manifest for a single report")
    parser.add_argument("--legacy-run", type=Path)
    parser.add_argument("--legacy-run-sha256")
    parser.add_argument("--mapping", type=Path)
    parser.add_argument("--mapping-sha256")
    parser.add_argument("--case", nargs=5, action="append", metavar=("MANIFEST", "RUN", "RUN_SHA256", "MAP", "MAP_SHA256"),
                        help="repeat once for each report in the frozen cohort")
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--policy-sha256", required=True)
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="path for a new paired baseline JSON file")
    args = parser.parse_args()
    single_case = (args.manifest, args.legacy_run, args.legacy_run_sha256, args.mapping, args.mapping_sha256)
    if (args.case and any(value is not None for value in single_case)) or (
        not args.case and any(value is None for value in single_case)
    ):
        parser.error("provide repeated --case groups or all five single-report inputs")
    try:
        cases = [_read_case(*values) for values in (args.case or [single_case])]
        payload = adapt_many(
            cases=cases, policy_bytes=args.policy.read_bytes(), expected_policy_sha256=args.policy_sha256,
            cohort_bytes=args.cohort.read_bytes(),
        )
        encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        with args.output.open("xb") as output:
            output.write(encoded)
        print(json.dumps({
            "cases": [
                {
                    "mapping_sha256": case["expected_mapping_sha256"],
                    "manifest_sha256": sha256(case["manifest_bytes"]).hexdigest(),
                    "legacy_run_sha256": case["expected_legacy_run_sha256"],
                }
                for case in sorted(cases, key=lambda case: case["expected_legacy_run_sha256"])
            ],
            "policy_sha256": args.policy_sha256,
            "cohort_sha256": payload["cohort_sha256"],
            "normalized_run_sha256": sha256(encoded).hexdigest(),
        }))
    except ValidationError:
        parser.error("invalid_normalized_legacy_run")
    except (AdapterError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
