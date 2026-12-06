"""Verify atomic claims supplied in an approved case file or extracted from its report."""

import argparse
from hmac import compare_digest
import json
import os
import sys
import time
from dataclasses import asdict, replace
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from case_security import CasePolicy, PolicyError
from case_security.budgeted_model import ENDPOINT, BudgetedModel, BudgetError, ModelRequestError
from case_security.model_budget_ledger import BudgetLedgerError, ModelBudgetLedger
from case_security.restricted_pdf import RestrictedPdfAccess
from claim_verification.atomic import AtomicClaim, decompose_segment, report_segments
from claim_verification.atomic_pipeline import AtomicVerifier, NumericBinding, TERM_VERSION, _locatable
from claim_verification.calibration import CalibrationError, CalibrationRouter, runtime_fingerprint
from claim_verification.financial_tools import FinancialToolError, FinancialTools, NumericLocator, PdfValueRef, WorkbookSource
from claim_verification.pdf_note_issuance import PdfNoteIssuanceApproval
from claim_verification.pdf_transactions import PdfTransactionApproval
from provenance_search import ColQwenEncoder, LayoutEvidenceSearcher, UtilityReranker, load_layout_file
from provenance_search.dense import LocalE5Embedder
from provenance_search.statement_scope import MAX_STATEMENT_SCOPE_BYTES, PrimaryStatementScope, StatementScopeError


class CaseManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    report: str
    sources: list[str] = Field(min_length=1, max_length=20)
    data_classification: str = "restricted"
    claims: list[AtomicClaim] = Field(default_factory=list)
    value_refs: dict[str, NumericLocator] = Field(default_factory=dict)
    bindings: dict[str, NumericBinding] = Field(default_factory=dict)
    transaction_approvals: dict[str, PdfTransactionApproval] = Field(default_factory=dict)
    note_issuance_approvals: dict[str, PdfNoteIssuanceApproval] = Field(default_factory=dict)

    def fingerprint(self) -> str:
        fields = self.model_dump(mode="json")
        if not self.transaction_approvals:
            del fields["transaction_approvals"]
        if not self.note_issuance_approvals:
            del fields["note_issuance_approvals"]
        payload = json.dumps(fields, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return sha256(payload.encode("utf-8")).hexdigest()


class CaseReplayError(ValueError):
    """An invalid local replay can be reported without exposing case material."""


def _review_location(value, policy):
    if isinstance(value, str):
        return policy.review_text(value).text if value.strip() else value
    if isinstance(value, dict):
        return {key: _review_location(item, policy) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_review_location(item, policy) for item in value]
    return value


def _index_record(item):
    return {
        "evidence_id": item["evidence_id"],
        "source_file": item["source_file"],
        "source_type": item["source_type"],
        "location": {key: val for key, val in item["location"].items() if key != "retrieval"},
        "content": item.get("content", ""),
    }


def _case_evidence(sources, policy):
    for name, content in sources.items():
        for entry in load_layout_file(name, approved_bytes=content):
            text = policy.review_text(entry.content).text if entry.content else ""
            for identifier in (entry.evidence_id, name):
                if policy.review_text(identifier).text != identifier:
                    raise PolicyError("source_locator_requires_review")
            yield replace(entry, content=text, source_file=name,
                          location=_review_location(entry.location, policy))


def human_review_next_check(reason_code):
    directions = {
        "numeric_binding_missing": "Check the original disclosure and confirm the entity, period, unit, and scope "
                                   "before approving a value binding.",
        "prospective": "Assess the outlook or recommendation separately from the historical facts.",
        "framework_or_term_unmapped": "Confirm the applicable accounting or legal definition.",
        "transaction_amount_needs_review": "Confirm that the amounts refer to the same payment and check the payer, "
                                           "recipient, currency, and transaction date.",
        "mandatory_review_unavailable": "Review the counter-evidence for this high-materiality claim before deciding.",
    }
    if reason_code.startswith("note_issuance_"):
        return ("Confirm the note class, amount header, currency, and actual issuance date in the report "
                "and the independent issuer disclosure.")
    return directions.get(reason_code, "Review the original claim, source material, and decision reason.")


def _review_handoff(result, located, candidate_ids, counter_candidate_ids, ranked_evidence):
    by_id = {entry["evidence_id"]: entry for entry in located if _locatable(entry) and entry.get("content")}

    def ranked(identifiers, *, records=by_id, probe_key=None, limit=3):
        candidates = []
        for rank, identifier in enumerate(identifiers, 1):
            if (entry := records.get(identifier)) is None or not _locatable(entry) or not entry.get("content"):
                continue
            probe = entry["location"].get("retrieval", {}).get(probe_key) if probe_key else None
            if probe_key and probe is None:
                continue
            location = {key: entry["location"][key] for key in (
                "page", "bbox", "coordinate_system", "sheet", "row", "cell", "paragraph", "table", "column",
            ) if key in entry["location"]}
            text = entry["content"]
            candidates.append({
                "evidence_id": identifier, "rank": rank, "source_file": entry["source_file"], "location": location,
                "excerpt": text[:600], "excerpt_truncated": len(text) > 600,
                **({"probe": probe} if probe_key else {}),
            })
            if len(candidates) == limit:
                break
        return candidates

    targeted = ranked(candidate_ids, probe_key="note_evidence_probe")
    guarantee_groups = {}
    for direction, entries in ranked_evidence.items():
        records = {entry["evidence_id"]: entry for entry in entries}
        group = ranked(records, records=records, probe_key="guarantee_evidence_probe", limit=4)
        if group:
            guarantee_groups[direction] = group
    return {
        "claim_id": result.atomic_claim_id,
        "claim_anchor": result.anchor,
        "claim_text": result.quote,
        "reason_code": result.reason_code,
        "next_check": human_review_next_check(result.reason_code),
        "candidates_for_review": ranked(candidate_ids),
        "counter_query_candidates_for_review": ranked(counter_candidate_ids),
        **({"note_evidence_candidates_for_review": targeted} if targeted else {}),
        **({"guarantee_evidence_candidates_for_review": guarantee_groups} if guarantee_groups else {}),
    }


def run(manifest, source_root, *, model_for=None, visual=None, dense=None, rerank=False, reflection=True,
        limit=None, retrieval_results=None, review_handoffs=None, calibration_artifact=None, calibration_sha256=None,
        approved_pdf_manifest_sha256=None, pdf_page_bm25=False, statement_scope_bytes=None,
        approved_statement_scope_sha256=None, note_evidence_probes=False, guarantee_evidence_scope=None,
        preserve_workbook_ranks=False, restricted_pdf_access=None, allow_native_pdf_model=False):
    manifest_sha256 = manifest.fingerprint()
    pdf_refs = [ref for ref in manifest.value_refs.values() if isinstance(ref, PdfValueRef)]
    transactions = manifest.transaction_approvals
    note_issuances = manifest.note_issuance_approvals
    native_pdf_report = Path(manifest.report).suffix.lower() == ".pdf"
    restricted_native = native_pdf_report and manifest.data_classification == "restricted"
    if native_pdf_report and (not manifest.claims or not approved_pdf_manifest_sha256
                              or not compare_digest(approved_pdf_manifest_sha256, manifest_sha256)):
        raise CaseReplayError("Native PDF reports require approved anchored claims and the approved manifest SHA-256")
    if restricted_pdf_access is not None and not restricted_native:
        raise CaseReplayError("Restricted PDF authorization requires a restricted native PDF report")
    if restricted_native:
        if type(restricted_pdf_access) is not RestrictedPdfAccess:
            raise CaseReplayError("Restricted native PDF replay requires operator authorization in an offline worker")
        if rerank or any(option is not None for option in (
            model_for, visual, dense, calibration_artifact, calibration_sha256,
            statement_scope_bytes, approved_statement_scope_sha256,
        )):
            raise PolicyError("restricted_pdf_requires_lexical_retrieval")
        restricted_pdf_access.validate_inputs(source_root, manifest.report, manifest.sources)
    elif native_pdf_report and (manifest.data_classification != "public_or_synthetic"
                                or (model_for is not None and not allow_native_pdf_model)
                                or visual is not None or calibration_artifact is not None):
        raise CaseReplayError("Native PDF report replay requires an approved public or synthetic local text case")
    if preserve_workbook_ranks and rerank:
        raise CaseReplayError("Workbook rank preservation requires the original fusion ordering")
    if (pdf_refs or transactions) and (not manifest.claims or not approved_pdf_manifest_sha256
                                       or not compare_digest(approved_pdf_manifest_sha256, manifest_sha256)):
        raise ValueError("PDF disclosure bindings require approved anchored claims and the approved manifest SHA-256")
    if transactions.keys() & manifest.bindings.keys() or not transactions.keys() <= {
        claim.atomic_claim_id for claim in manifest.claims
    }:
        raise ValueError("Each reviewed transaction must bind exclusively to an approved claim")
    if note_issuances and (
        not native_pdf_report
        or note_issuances.keys() & (manifest.bindings.keys() | transactions.keys())
        or not note_issuances.keys() <= {claim.atomic_claim_id for claim in manifest.claims}
    ):
        raise CaseReplayError("Each reviewed issuance must bind exclusively to an approved native PDF claim")
    if transactions and (model_for is not None or visual is not None or calibration_artifact is not None):
        raise ValueError("Reviewed transactions require local text-only execution without calibration")
    if manifest.data_classification != "public_or_synthetic":
        if model_for is not None:
            raise PolicyError("paid_evaluation_not_authorized")
        if visual is not None:
            raise PolicyError("visual_evaluation_not_authorized")
    calibration_supported = model_for is None and visual is None and not transactions and not native_pdf_report
    pipeline_settings = {
        "model": "disabled" if model_for is None else "remote",
        "visual": None if visual is None else getattr(visual, "cache_identity", "enabled"),
        "dense": None if dense is None else dense.identity,
        "rerank": rerank, "reflection": reflection,
    }
    if pdf_page_bm25:
        pipeline_settings["pdf_page_bm25"] = True
    if native_pdf_report:
        pipeline_settings["native_pdf_report"] = True
    if restricted_native:
        pipeline_settings["restricted_native_pdf"] = True
    if transactions:
        pipeline_settings["reviewed_pdf_transactions"] = True
    if note_issuances:
        pipeline_settings["reviewed_pdf_note_issuances"] = True
    if note_evidence_probes:
        pipeline_settings["note_evidence_probes"] = True
    if guarantee_evidence_scope is not None:
        entity, scoped_digest = guarantee_evidence_scope
        entity = " ".join(entity.split()).casefold()
        guarantee_evidence_scope = (entity, scoped_digest)
        pipeline_settings["guarantee_evidence_scope"] = guarantee_evidence_scope
    if preserve_workbook_ranks:
        pipeline_settings["preserve_workbook_ranks"] = True
    if (statement_scope_bytes is None) != (approved_statement_scope_sha256 is None):
        raise ValueError("A primary statement scope requires its operator-approved SHA-256")
    if approved_statement_scope_sha256 is not None:
        pipeline_settings["statement_scope_sha256"] = approved_statement_scope_sha256
    pipeline_fingerprint = runtime_fingerprint(pipeline_settings)
    router = None
    if calibration_artifact is not None or calibration_sha256 is not None:
        if not calibration_supported:
            raise ValueError("Calibration release requires the local text-only case path")
        if calibration_artifact is None or calibration_sha256 is None:
            raise ValueError("Calibration requires an artifact and an operator-approved SHA-256")
        router = CalibrationRouter.load(calibration_artifact, expected_sha256=calibration_sha256,
                                        pipeline_fingerprint=pipeline_fingerprint)
    # Model access is scoped independently from the directory in which case artifacts live.
    policy = CasePolicy(manifest.case_id, source_root, [manifest.report, *manifest.sources],
                        allowed_endpoints=(ENDPOINT,) if model_for else ())
    for ref in pdf_refs:
        metadata = (ref.entity, ref.metric, ref.raw_value, ref.row_label.text, ref.period_header.text,
                    ref.unit_header.text, ref.scope_header.text)
        if any(policy.review_text(value).text != value for value in metadata):
            raise PolicyError("pdf_value_ref_requires_review")
    for approval in transactions.values():
        metadata = [approval.reviewer_id, approval.claim_context, approval.source_quote, approval.payer, approval.recipient]
        if approval.company_definition:
            metadata.append(approval.company_definition.source_quote)
        if approval.issuer_identity:
            metadata.extend((approval.issuer_identity.legal_name, approval.issuer_identity.source_quote))
        for value in metadata:
            if policy.review_text(value).text != value:
                raise PolicyError("pdf_transaction_requires_review")
    for approval in note_issuances.values():
        metadata = [approval.reviewer_id, *(passage.source_quote for passage in approval.report_passages),
                    *(passage.source_quote for passage in approval.source_passages)]
        if any(policy.review_text(value).text != value for value in metadata):
            raise PolicyError("note_issuance_requires_review")
    model = None if model_for is None else model_for(policy)
    started = time.perf_counter()
    report = policy.read_file(manifest.report)
    sources = {name: policy.read_file(name) for name in manifest.sources}
    report_digest = sha256(report).hexdigest()
    source_digests = {name: sha256(content).hexdigest() for name, content in sources.items()}
    if restricted_native and source_digests != restricted_pdf_access.source_digests:
        raise PolicyError("restricted_pdf_source_digest_mismatch")
    if guarantee_evidence_scope is not None and (
        not entity or not manifest.claims or not any(
            Path(name).suffix.lower() == ".pdf" and digest == scoped_digest for name, digest in source_digests.items()
        )
    ):
        raise CaseReplayError("Guarantee evidence scope requires reviewed claims and an approved PDF source SHA-256")
    if native_pdf_report and report_digest in source_digests.values():
        raise CaseReplayError("The rating report requires an independent supporting source")
    primary_statement = (
        PrimaryStatementScope.load(policy, statement_scope_bytes, approved_sha256=approved_statement_scope_sha256,
                                   approved_sources=sources)
        if statement_scope_bytes is not None else None
    )
    document_sha256 = {manifest.report: report_digest, **source_digests}
    if any(
        source_digests.get(passage.source_file) != passage.document_sha256
        for approval in note_issuances.values() for passage in approval.source_passages
    ):
        raise CaseReplayError("Note issuance review requires matching independent source bytes")
    try:
        segments = report_segments(report, manifest.report)
    except (ImportError, RuntimeError, ValueError) as exc:
        if not native_pdf_report:
            raise
        raise CaseReplayError("The original PDF does not have reviewable native text") from exc
    reviewed_segments = [segment.model_copy(update={"text": policy.review_text(segment.text).text})
                         for segment in segments]
    input_count = len(manifest.claims) if manifest.claims else len(reviewed_segments)
    extraction_errors = []
    if manifest.claims:
        approved_text = {segment.anchor: segment.text for segment in reviewed_segments}
        claims = manifest.claims[:limit]
        if len({claim.atomic_claim_id for claim in claims}) != len(claims):
            raise ValueError("Duplicate atomic claims")
        for claim in claims:
            if claim.quote not in approved_text.get(claim.anchor, ""):
                raise CaseReplayError("Case claim does not match the reviewed source anchor")
            if approval := transactions.get(claim.atomic_claim_id):
                if (approval.claim_context != approved_text[claim.anchor]
                        or claim.quote not in approval.claim_context
                        or approval.source_file not in sources
                        or document_sha256[approval.source_file] != approval.document_sha256):
                    raise ValueError("Transaction review does not match the approved source bytes")
            for value in (claim.question, claim.period, claim.entity, claim.reporting_basis):
                if value is not None and policy.review_text(value).text != value:
                    raise ValueError("Case claim metadata requires reviewed text")
    elif model:
        claims = []
        for index, segment in enumerate(reviewed_segments[:limit], 1):
            context = reviewed_segments[max(index - 2, 0):index + 1]
            try:
                claims.extend(decompose_segment(segment, model, ordinal=index, context=context))
            except BudgetError:
                extraction_errors.append({
                    "anchor": segment.anchor.model_dump(mode="json"), "reason_code": "paid_evaluation_limit_reached",
                })
                break
            except PolicyError:
                raise
            except ModelRequestError:
                extraction_errors.append({
                    "anchor": segment.anchor.model_dump(mode="json"), "reason_code": "deepseek_extraction_failed",
                })
            except ValueError:
                extraction_errors.append({
                    "anchor": segment.anchor.model_dump(mode="json"), "reason_code": "extraction_response_invalid",
                })
    else:
        raise ValueError("Offline execution requires approved, anchored claims")
    if not claims and not extraction_errors:
        raise ValueError("No atomic claims were found")

    evidence = list(_case_evidence(sources, policy))
    pdf_sources = {name: content for name, content in sources.items() if Path(name).suffix.lower() == ".pdf"}
    searcher = LayoutEvidenceSearcher(embedder=dense, visual_encoder=visual,
                                      utility_reranker=UtilityReranker() if rerank else None,
                                      scope_key=manifest.case_id, pdf_page_bm25=pdf_page_bm25,
                                      primary_statement=primary_statement, preserve_workbook_ranks=preserve_workbook_ranks)
    searcher.add(evidence, approved_pdfs=pdf_sources if visual else None)
    indexed = time.perf_counter()
    workbooks = [
        WorkbookSource(manifest.case_id, name, content, document_sha256[name])
        for name, content in sources.items() if Path(name).suffix.lower() == ".xlsx"
    ]
    pdf_ids = {ref.evidence_id for ref in pdf_refs}
    approved_pdf_rows = {
        entry.evidence_id: _index_record(entry.to_dict()) for entry in evidence
        if entry.evidence_id in pdf_ids and entry.source_type == "pdf" and entry.location.get("layout_type") == "table_row"
    }
    passage_ids = {
        passage.evidence_id for approval in transactions.values()
        for passage in (approval, approval.company_definition, approval.issuer_identity) if passage is not None
    }
    passage_ids.update(passage.evidence_id for approval in note_issuances.values() for passage in approval.source_passages)
    approved_pdf_rows.update({
        entry.evidence_id: _index_record(entry.to_dict()) for entry in evidence
        if entry.evidence_id in passage_ids and entry.source_type == "pdf" and entry.location.get("layout_type") == "text_block"
    })
    tools = FinancialTools(manifest.case_id, workbooks, manifest.value_refs, pdf_sources=pdf_sources)
    verifier = AtomicVerifier(searcher, judge=model, critic=model, financial_tools=tools,
                              bindings=manifest.bindings, reflection=reflection, approved_pdf_rows=approved_pdf_rows,
                              approved_transactions=transactions, approved_note_issuances=note_issuances,
                              report_segments=reviewed_segments, report_bytes=report, pdf_sources=pdf_sources,
                              note_evidence_probes=note_evidence_probes, guarantee_evidence_scope=guarantee_evidence_scope)
    results, by_id, times = [], {}, []
    for claim in claims:
        before = time.perf_counter()
        candidate_ids = []
        counter_candidate_ids = []
        ranked_evidence = {}
        capture_candidates = retrieval_results is not None or review_handoffs is not None
        on_retrieved = candidate_ids.extend if capture_candidates else None
        on_counter_retrieved = counter_candidate_ids.extend if capture_candidates else None
        capture_group = review_handoffs is not None and guarantee_evidence_scope is not None
        result, located = verifier.verify(
            claim, on_retrieved=on_retrieved, on_counter_retrieved=on_counter_retrieved,
            on_ranked_evidence=ranked_evidence.__setitem__ if capture_group else None,
        )
        if router is not None:
            result = router.apply(result)
        if retrieval_results is not None:
            retrieval_results.append({"query_id": claim.atomic_claim_id, "candidates": candidate_ids,
                                      "counter_candidates": counter_candidate_ids})
        if review_handoffs is not None and result.decision == "Abstain":
            review_handoffs.append(_review_handoff(result, located, candidate_ids, counter_candidate_ids, ranked_evidence))
        results.append(asdict(result))
        for item in located:
            evidence_id = item["evidence_id"]
            if evidence_id not in result.evidence_ids:
                continue
            record = _index_record(item)
            if by_id.setdefault(evidence_id, record) != record:
                raise ValueError("Conflicting canonical evidence")
        times.append(round((time.perf_counter() - before) * 1000, 3))
    usage = model.usage() if model else {"calls": 0}
    return {
        "schema_version": "2.0", "case_id": manifest.case_id, "report": manifest.report,
        "complete": not extraction_errors and (limit is None or limit >= input_count) and not usage.get("budget_denials"),
        "terminology_version": TERM_VERSION, "document_sha256": document_sha256,
        "pipeline_fingerprint": pipeline_fingerprint,
        "calibration": {"supported": calibration_supported,
                        "artifact_sha256": router.artifact_sha256 if router is not None else None},
        "manifest_sha256": manifest_sha256,
        "results": results, "evidence": by_id, "extraction_errors": extraction_errors,
        "metrics": {"evidence_index_units": len(evidence), "prepare_ms": round((indexed - started) * 1000, 3),
                    "dense": dense.identity if dense is not None else None,
                    "visual": searcher.visual.metadata() if searcher.visual is not None else None,
                    "index_channel_failures": searcher.index_failures,
                    "claim_ms": times, "usage": usage},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--retrieval-output", type=Path, nargs="?", const=ROOT / ".local/atomic-retrieval.json",
                        help="write ranked supporting and counter-evidence IDs to a separate local JSON artifact")
    parser.add_argument("--review-handoff-output", type=Path,
                        help="write a local queue with located passages for claims requiring human review")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--paid-budget-cny", type=Decimal)
    parser.add_argument("--max-paid-calls", type=int, default=12)
    parser.add_argument("--paid-budget-ledger", type=Path, help="share reservations across paid runs")
    parser.add_argument("--paid-ledger-cap-cny", type=Decimal, help="cap of the initialized shared ledger")
    parser.add_argument("--visual-model", type=Path)
    parser.add_argument("--dense-model", type=Path, help="directory containing verified local E5 ONNX assets")
    parser.add_argument("--pdf-page-bm25", action="store_true",
                        help="rank native PDF pages with BM25 before selecting located evidence")
    parser.add_argument("--note-evidence-probes", action="store_true",
                        help="recover matching note principal and unit blocks from a retrieved issuance page")
    parser.add_argument("--guarantee-evidence-scope", nargs=2, metavar=("ENTITY", "PDF_SHA256"),
                        help="recover complete guarantee evidence groups from one operator-reviewed entity and PDF")
    parser.add_argument("--preserve-workbook-ranks", action="store_true",
                        help="preserve text-only Excel row positions during visual PDF fusion")
    parser.add_argument("--primary-statement-scope", type=Path,
                        help="experimental, reviewed primary statement page scopes")
    parser.add_argument("--primary-statement-scope-sha256", help="operator-approved SHA-256 for the scope file")
    parser.add_argument("--visual-base-model", type=Path)
    parser.add_argument("--visual-tokens", type=int, default=384)
    parser.add_argument("--visual-revision")
    parser.add_argument("--visual-query-prefix")
    rerank_group = parser.add_mutually_exclusive_group()
    rerank_group.add_argument("--rerank", action="store_true", help="enable experimental analytical-utility reranking")
    rerank_group.add_argument("--no-rerank", dest="rerank", action="store_false")
    parser.set_defaults(rerank=False)
    parser.add_argument("--no-reflection", action="store_true")
    parser.add_argument("--calibration-artifact", type=Path, help="activate a reviewed fit artifact for local evaluation")
    parser.add_argument("--calibration-sha256", help="operator-approved SHA-256 of the calibration artifact")
    parser.add_argument("--approved-pdf-manifest-sha256", help="operator-approved canonical SHA-256 for PDF bindings")
    parser.add_argument("--restricted-pdf-output-root", type=Path,
                        help="operator-approved private result directory in an isolated offline Linux worker")
    parser.add_argument("--restricted-pdf-source-sha256", nargs=2, action="append", metavar=("FILE", "SHA256"),
                        help="operator-approved digest for each supporting file in a restricted native PDF case")
    args = parser.parse_args()
    restricted_access = None
    if args.restricted_pdf_output_root is not None or args.restricted_pdf_source_sha256 is not None:
        if (args.restricted_pdf_output_root is None or args.restricted_pdf_source_sha256 is None
                or not args.approved_pdf_manifest_sha256):
            parser.error("Restricted PDF replay requires the private output root and approved manifest and source digests")
        if args.rerank or any(option is not None for option in (
            args.paid_budget_cny, args.paid_budget_ledger, args.paid_ledger_cap_cny, args.visual_model,
            args.visual_base_model, args.visual_revision, args.visual_query_prefix, args.dense_model,
            args.calibration_artifact, args.calibration_sha256,
            args.primary_statement_scope, args.primary_statement_scope_sha256,
        )):
            parser.exit(2, "Case requires manual review (restricted_pdf_requires_lexical_retrieval)\n")
        try:
            restricted_access = RestrictedPdfAccess(
                manifest_path=args.manifest, source_root=args.source_root, output_root=args.restricted_pdf_output_root,
                code_root=ROOT, source_digests=args.restricted_pdf_source_sha256,
            )
            restricted_access.validate_outputs(
                [path for path in (args.output, args.retrieval_output, args.review_handoff_output) if path is not None]
            )
        except PolicyError as exc:
            parser.exit(2, f"Case requires manual review ({exc.reason})\n")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if (args.paid_budget_ledger is None) != (args.paid_ledger_cap_cny is None):
        parser.error("--paid-budget-ledger and --paid-ledger-cap-cny must be supplied together")
    if args.paid_budget_ledger is not None:
        if args.paid_budget_cny is None:
            parser.error("--paid-budget-ledger requires --paid-budget-cny")
        distinct_paths = (args.manifest, args.output, args.retrieval_output, args.calibration_artifact,
                          args.primary_statement_scope)
        if any(path is not None and path.resolve() == args.paid_budget_ledger.resolve() for path in distinct_paths):
            parser.error("--paid-budget-ledger must be separate from inputs and outputs")
    if args.visual_model is None and args.visual_base_model is not None:
        parser.error("--visual-base-model requires --visual-model")
    if (args.primary_statement_scope is None) != (args.primary_statement_scope_sha256 is None):
        parser.error("--primary-statement-scope and --primary-statement-scope-sha256 must be supplied together")
    if args.primary_statement_scope is not None:
        if args.primary_statement_scope.resolve() == args.output.resolve():
            parser.error("--primary-statement-scope and --output must differ")
        if args.retrieval_output is not None and args.primary_statement_scope.resolve() == args.retrieval_output.resolve():
            parser.error("--primary-statement-scope and --retrieval-output must differ")
    if bool(args.calibration_artifact) != bool(args.calibration_sha256):
        parser.error("--calibration-artifact and --calibration-sha256 must be supplied together")
    if args.calibration_artifact is not None and (args.paid_budget_cny is not None or args.visual_model is not None):
        parser.error("Calibration release requires the local text-only case path")
    if args.calibration_artifact is not None and args.calibration_artifact.resolve() == args.output.resolve():
        parser.error("--output and --calibration-artifact must differ")
    if args.retrieval_output is not None:
        retrieval_path = args.retrieval_output.resolve()
        if retrieval_path == args.output.resolve():
            parser.error("--retrieval-output must differ from --output")
        if any(retrieval_path.is_relative_to(path.resolve()) for path in (
            ROOT / "report-generator/public", ROOT / "data/results",
        )):
            parser.error("--retrieval-output requires a local path outside the static report data")
    try:
        manifest_path = restricted_access.manifest_path if restricted_access else args.manifest
        manifest = CaseManifest.model_validate_json(manifest_path.read_bytes())
    except (OSError, ValueError):
        if restricted_access is not None:
            parser.exit(2, "Case requires manual review (restricted_pdf_manifest_invalid)\n")
        raise
    if Path(manifest.report).suffix.lower() == ".pdf" or manifest.transaction_approvals:
        protected_paths = (args.manifest, *(args.source_root / name for name in [manifest.report, *manifest.sources]))
        local_only_roots = (ROOT / ".git", ROOT / "report-generator", ROOT / "data")
        for path in (args.output, args.retrieval_output):
            if path is None:
                continue
            resolved = path.resolve()
            if any(resolved == protected.resolve() for protected in protected_paths):
                parser.error("Local replay outputs must be separate from case inputs")
            if any(resolved.is_relative_to(directory.resolve()) for directory in local_only_roots):
                parser.error("Local PDF replay outputs must stay outside tracked report data")
    review_handoffs = None
    if args.review_handoff_output is not None:
        handoff_path = args.review_handoff_output.resolve()
        other_paths = (args.manifest, args.output, args.retrieval_output, args.paid_budget_ledger,
                       args.calibration_artifact, args.primary_statement_scope,
                       *(args.source_root / name for name in [manifest.report, *manifest.sources]))
        if any(path is not None and path.resolve() == handoff_path for path in other_paths):
            parser.error("--review-handoff-output must be separate from other case files")
        if any(handoff_path.is_relative_to(path.resolve()) for path in (
            ROOT / ".git", ROOT / "report-generator", ROOT / "data",
        )):
            parser.error("--review-handoff-output requires a local path outside the static report data")
        if handoff_path.exists():
            parser.error("--review-handoff-output requires a new file")
        review_handoffs = []
    model_for = None
    if args.paid_budget_cny is not None:
        if manifest.data_classification != "public_or_synthetic":
            parser.error("Paid evaluation requires a case classified public_or_synthetic")
        load_dotenv(ROOT / ".env")
        key = os.environ.get("DEEPSEEK_API_KEY")
        if not key:
            parser.error("Missing DeepSeek evaluation credential")

        def model_for(policy):
            ledger = (ModelBudgetLedger(args.paid_budget_ledger, cap_cny=args.paid_ledger_cap_cny)
                      if args.paid_budget_ledger is not None else None)
            return BudgetedModel(policy, api_key=key, budget_cny=args.paid_budget_cny,
                                 max_calls=args.max_paid_calls, ledger=ledger)

    visual = None if args.visual_model is None else ColQwenEncoder(
        args.visual_model, max_visual_tokens=args.visual_tokens, revision=args.visual_revision,
        base_model_path=args.visual_base_model, query_prefix=args.visual_query_prefix,
    )
    dense = None if args.dense_model is None else LocalE5Embedder(args.dense_model)
    retrieval_results = [] if args.retrieval_output is not None else None
    statement_scope_bytes = None
    if args.primary_statement_scope is not None:
        try:
            with args.primary_statement_scope.open("rb") as handle:
                statement_scope_bytes = handle.read(MAX_STATEMENT_SCOPE_BYTES + 1)
        except OSError:
            parser.error("Approved primary statement scope file could not be read.")
    try:
        payload = run(manifest, args.source_root, model_for=model_for, visual=visual, dense=dense,
                      rerank=args.rerank, reflection=not args.no_reflection, limit=args.limit,
                      retrieval_results=retrieval_results, review_handoffs=review_handoffs,
                      calibration_artifact=args.calibration_artifact,
                      calibration_sha256=args.calibration_sha256,
                      approved_pdf_manifest_sha256=args.approved_pdf_manifest_sha256,
                      pdf_page_bm25=args.pdf_page_bm25, statement_scope_bytes=statement_scope_bytes,
                      approved_statement_scope_sha256=args.primary_statement_scope_sha256,
                      note_evidence_probes=args.note_evidence_probes,
                      guarantee_evidence_scope=args.guarantee_evidence_scope,
                      preserve_workbook_ranks=args.preserve_workbook_ranks, restricted_pdf_access=restricted_access)
    except PolicyError as exc:
        parser.exit(2, f"Case requires manual review ({exc.reason})\n")
    except FinancialToolError as exc:
        parser.exit(2, f"Case requires manual review ({exc.code})\n")
    except CalibrationError as exc:
        parser.exit(2, f"Calibration could not be enabled ({exc})\n")
    except StatementScopeError as exc:
        parser.exit(2, f"Primary statement scope requires manual review ({exc})\n")
    except BudgetLedgerError as exc:
        parser.exit(2, f"Paid evaluation stopped ({exc})\n")
    except CaseReplayError as exc:
        if restricted_access is not None:
            parser.exit(2, "Case requires manual review (restricted_pdf_replay_failed)\n")
        parser.exit(2, f"Case requires manual review ({exc})\n")
    except Exception:
        if restricted_access is not None:
            parser.exit(2, "Case requires manual review (restricted_pdf_replay_failed)\n")
        raise
    output = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    artifacts = [(args.output, output)]
    if args.retrieval_output is not None:
        counter_audit = {}
        for row in payload["results"]:
            reflection = row["reflection"]
            status = "not_run"
            if reflection is not None:
                status = "degraded" if reflection["retrieval_failures"]["counter"] else "complete"
            counter_audit[row["atomic_claim_id"]] = {
                "counter_search_status": status,
                "assessed_counter_ids": reflection["assessed_counter_ids"] if reflection else [],
            }
        diagnostics = {
            "schema_version": payload["schema_version"], "case_id": manifest.case_id,
            "complete": payload["complete"], "pipeline_fingerprint": payload["pipeline_fingerprint"],
            "results": retrieval_results, "counter_audit": counter_audit,
        }
        artifacts.append((args.retrieval_output, (json.dumps(diagnostics, ensure_ascii=False, indent=2) + "\n").encode("utf-8")))
    if review_handoffs is not None:
        handoff = {
            "case_id": manifest.case_id,
            "complete": payload["complete"],
            "prediction_sha256": sha256(output).hexdigest(),
            "document_sha256": payload["document_sha256"],
            "claims_for_review": review_handoffs,
        }
        artifacts.append((args.review_handoff_output, (json.dumps(handoff, ensure_ascii=False, indent=2) + "\n").encode("utf-8")))
    if restricted_access is not None:
        try:
            restricted_access.write_outputs(artifacts)
        except PolicyError as exc:
            parser.exit(2, f"Case requires manual review ({exc.reason})\n")
    else:
        for path, content in artifacts:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb" if path == args.review_handoff_output else "wb") as stream:
                stream.write(content)
    print(f"Processed {len(payload['results'])} atomic claims. Usage: {payload['metrics']['usage']}")
    print(f"Prediction SHA-256: {sha256(output).hexdigest()}")
    if payload["extraction_errors"]:
        parser.exit(2, f"Claim extraction requires manual review ({len(payload['extraction_errors'])} failed segments)\n")
    if budget_denials := payload["metrics"]["usage"].get("budget_denials"):
        parser.exit(3, f"Paid evaluation incomplete ({budget_denials} requests blocked by budget or call limit)\n")


if __name__ == "__main__":
    main()
