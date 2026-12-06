"""Replay v1 BM25 and all three semantic stages for a hash-approved paired case."""

import argparse
import json
import os
import sys
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, ValidationError
from pypdf.errors import PyPdfError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from case_security import CaseLimits, PolicyError
from case_security.budgeted_model import ENDPOINT, MODEL, BudgetError, BudgetedModel, ModelRequestError
from case_security.model_budget_ledger import MAX_BUDGET_CNY, BudgetLedgerError, ModelBudgetLedger
from claim_verification import (
    EvidenceSelectionPipeline, JudgementPipeline, QuestionSearchPipeline, RetrieverAdapter,
    ReviewPipeline, VerificationPipeline,
)
from scripts.adapt_legacy_review_for_paired import (
    SEMANTIC_MODE, SEMANTIC_TRANSPORT_VERSION, AdapterError, ApprovedMapping, Digest, _approved_model,
)
from scripts.evaluate_atomic_paired import Policy, Record
from scripts.replay_legacy_lexical_for_paired import TOP_K, _prepare_replay, _run_payload


MODE = SEMANTIC_MODE
MAX_OUTPUT_TOKENS = 600
STAGE_PREFIX = {
    "selection": "选择真正能支持、反驳或解释缺口的证据。",
    "judgement": "根据证据和代码检查判断 claim 和每个 review_question",
    "review": "独立复核核验结果。",
}
CONTRACT_PREFIX = "\n输出协议："
BudgetAmount = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]*)(?:\.[0-9]{1,6})?$", max_length=9)]


class SemanticApproval(Record):
    schema_version: Literal[1]
    data_classification: Literal["public_or_synthetic"]
    execution_policy_sha256: Digest
    cohort_sha256: Digest
    v1_pipeline_fingerprint: Digest
    query_manifest_sha256: Digest
    query_mapping_sha256: Digest
    report_sha256: Digest
    source_document_sha256: dict[str, Digest] = Field(min_length=1)
    model: Literal["deepseek-v4-flash"]
    max_output_tokens: Literal[600]
    max_payload_items: Literal[128, 640]
    max_paid_calls: int = Field(ge=1)
    paid_budget_cny: BudgetAmount
    paid_ledger_cap_cny: BudgetAmount


class _ClaimTransport:
    """Bridge the unchanged legacy prompts to the case policy at each stage."""

    def __init__(self, model, claim_id, receipts):
        self.model = model
        self.claim_id = claim_id
        self.receipts = receipts
        self.failure = None

    def invoke(self, stage, prompt):
        if self.failure:
            raise AdapterError("legacy_semantic_stopped")
        if self.receipts and self.receipts[-1]["claim_id"] == self.claim_id and self.receipts[-1]["stage"] == stage:
            # invoke_json appends response-derived validation errors on retries.
            self.failure = {"claim_id": self.claim_id, "stage": stage, "code": "invalid_model_response"}
            raise AdapterError("invalid_model_response")

        receipt = {"claim_id": self.claim_id, "stage": stage}
        self.receipts.append(receipt)
        calls, reserved = self.model.calls, self.model.reserved_cny
        prompt_tokens, completion_tokens = self.model.prompt_tokens, self.model.completion_tokens
        try:
            instructions, delimiter, serialized = prompt.partition("\n")
            if not delimiter or not instructions.startswith(STAGE_PREFIX[stage]):
                raise AdapterError("legacy_prompt_boundary_mismatch")
            try:
                data, end = json.JSONDecoder().raw_decode(serialized)
            except ValueError:
                raise AdapterError("legacy_prompt_boundary_mismatch") from None
            contract = serialized[end:]
            if not isinstance(data, dict) or not contract.startswith(CONTRACT_PREFIX):
                raise AdapterError("legacy_prompt_boundary_mismatch")
            return self.model.invoke_data(instructions + contract, data, purpose=stage)
        except (AdapterError, BudgetError, BudgetLedgerError, ModelRequestError, PolicyError) as exc:
            self.failure = {**receipt, "code": str(exc)}
            raise
        finally:
            receipt.update(
                calls=self.model.calls - calls,
                reservation_cny=str(self.model.reserved_cny - reserved),
                prompt_tokens=self.model.prompt_tokens - prompt_tokens,
                completion_tokens=self.model.completion_tokens - completion_tokens,
            )


class _StageModel:
    def __init__(self, transport, stage):
        self.transport = transport
        self.stage = stage

    def invoke(self, prompt):
        return self.transport.invoke(self.stage, prompt)


def replay(*, manifest_bytes, mapping_bytes, expected_mapping_sha256, policy_bytes, expected_policy_sha256,
           approval_bytes, expected_approval_sha256, source_root, report, sources, output,
           ledger_path, ledger_cap_cny, budget_cny, max_calls, trace=False, client=None):
    approval = _approved_model(SemanticApproval, approval_bytes, expected_approval_sha256, "semantic_approval")
    paired = _approved_model(Policy, policy_bytes, expected_policy_sha256, "policy")
    mapping = _approved_model(ApprovedMapping, mapping_bytes, expected_mapping_sha256, "mapping")
    if (
        approval.execution_policy_sha256 != paired.execution_policy_sha256
        or approval.cohort_sha256 != paired.cohort_sha256
        or approval.cohort_sha256 != mapping.cohort_sha256
        or approval.v1_pipeline_fingerprint != paired.v1_pipeline_fingerprint
        or approval.query_manifest_sha256 != mapping.manifest_sha256
        or approval.query_mapping_sha256 != expected_mapping_sha256
        or approval.report_sha256 != mapping.report_sha256
        or approval.source_document_sha256 != mapping.source_document_sha256
    ):
        raise AdapterError("semantic_approval_case_mismatch")
    if (
        MODEL != approval.model
        or MAX_OUTPUT_TOKENS != approval.max_output_tokens
        or max_calls != approval.max_paid_calls
        or budget_cny != Decimal(approval.paid_budget_cny)
        or ledger_cap_cny != Decimal(approval.paid_ledger_cap_cny)
        or not 0 < budget_cny <= ledger_cap_cny <= MAX_BUDGET_CNY
    ):
        raise AdapterError("semantic_approval_limits_mismatch")
    if Path(output).exists():
        raise AdapterError("semantic_output_already_exists")

    mapping, case_policy, requests, searcher = _prepare_replay(
        manifest_bytes=manifest_bytes, mapping_bytes=mapping_bytes, expected_mapping_sha256=expected_mapping_sha256,
        source_root=source_root, report=report, sources=sources, endpoints=(ENDPOINT,),
        limits=CaseLimits(max_payload_items=approval.max_payload_items),
    )
    ledger = ModelBudgetLedger(ledger_path, cap_cny=ledger_cap_cny)
    key = "" if client is not None else os.environ.get("DEEPSEEK_API_KEY")
    if key is None or (client is None and not key.strip()):
        raise AdapterError("semantic_api_key_unavailable")
    model = BudgetedModel(
        case_policy, api_key=key, budget_cny=budget_cny, max_calls=max_calls,
        max_output_tokens=MAX_OUTPUT_TOKENS, client=client, ledger=ledger,
    )

    # Claim the output exclusively before the first provider call.
    with Path(output).open("xb") as output_file:
        search = QuestionSearchPipeline(RetrieverAdapter(searcher), top_k=TOP_K)
        receipts, results = [], []
        failure = None
        for request in requests:
            transport = _ClaimTransport(model, request.claim_id, receipts)
            pipeline = VerificationPipeline(
                search, EvidenceSelectionPipeline(_StageModel(transport, "selection")),
                JudgementPipeline(_StageModel(transport, "judgement")),
                ReviewPipeline(_StageModel(transport, "review")), include_trace=trace,
            )
            result = pipeline.invoke(request)
            if transport.failure or result.review.llm_errors:
                failure = transport.failure or {
                    "claim_id": request.claim_id, "stage": "pipeline", "code": "legacy_pipeline_stage_failed",
                }
                break
            results.append(result.model_dump(mode="json"))

        payload = _run_payload(
            mapping, expected_mapping_sha256, requests, searcher, results,
            trace=trace, mode=MODE, model_enabled=True, complete=failure is None,
        )
        payload["run_provenance"].update(
            semantic_approval_sha256=expected_approval_sha256,
            paired_policy_sha256=expected_policy_sha256,
            execution_policy_sha256=approval.execution_policy_sha256,
            v1_pipeline_fingerprint=approval.v1_pipeline_fingerprint,
            transport_version=SEMANTIC_TRANSPORT_VERSION,
            model_transport="provider" if client is None else "injected",
            max_payload_items=approval.max_payload_items,
            max_output_tokens=MAX_OUTPUT_TOKENS,
            max_paid_calls=max_calls,
            shared_ledger_cap_cny=str(ledger_cap_cny),
        )
        payload.update(usage=model.usage(), stage_receipts=receipts, failure=failure)
        encoded = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        output_file.write(encoded)
    return payload, sha256(encoded).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-approved-semantic", action="store_true", required=True)
    for artifact in ("manifest", "mapping", "policy", "approval"):
        parser.add_argument(f"--{artifact}", type=Path, required=True)
        if artifact != "manifest":
            parser.add_argument(f"--{artifact}-sha256", required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--report", required=True, help="original report path within the source root")
    parser.add_argument("--source", action="append", required=True, help="approved PDF or XLSX path within the source root")
    parser.add_argument("--paid-budget-cny", type=Decimal, required=True)
    parser.add_argument("--max-paid-calls", type=int, required=True)
    parser.add_argument("--paid-budget-ledger", type=Path, required=True)
    parser.add_argument("--paid-ledger-cap-cny", type=Decimal, required=True)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--output", type=Path, required=True, help="new legacy run JSON, including any partial failure")
    args = parser.parse_args()
    try:
        payload, output_sha256 = replay(
            manifest_bytes=args.manifest.read_bytes(),
            mapping_bytes=args.mapping.read_bytes(), expected_mapping_sha256=args.mapping_sha256,
            policy_bytes=args.policy.read_bytes(), expected_policy_sha256=args.policy_sha256,
            approval_bytes=args.approval.read_bytes(), expected_approval_sha256=args.approval_sha256,
            source_root=args.source_root, report=args.report, sources=args.source, trace=args.trace,
            output=args.output, ledger_path=args.paid_budget_ledger, ledger_cap_cny=args.paid_ledger_cap_cny,
            budget_cny=args.paid_budget_cny, max_calls=args.max_paid_calls,
        )
    except ValidationError:
        parser.error("invalid_legacy_semantic_artifact")
    except PyPdfError:
        parser.error("invalid_legacy_evidence_pdf")
    except (BudgetLedgerError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({
        "mode": MODE, "raw_run_sha256": output_sha256, "part_count": payload["part_count"],
        "complete": payload["complete"], "failure": payload["failure"], "usage": payload["usage"],
    }))
    return 0 if payload["complete"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
