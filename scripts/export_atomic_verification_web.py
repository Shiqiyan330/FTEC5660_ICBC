"""Build a local static reader payload for a completed, approved public case."""

import argparse
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PureWindowsPath
import sys
from typing import Annotated, Literal
from urllib.parse import quote

from docx import Document
from docx.table import Table
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from case_security import CasePolicy, PolicyError
from claim_verification.atomic import Anchor, PdfReportAnchor, report_segments
from claim_verification.atomic_pipeline import AtomicVerifier
from claim_verification.calibration import _digest
from claim_verification.financial_tools import FinancialTools, PdfValueRef
from scripts.run_atomic_verification import CaseManifest, _case_evidence, _index_record, human_review_next_check


class _ExportResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    atomic_claim_id: str = Field(min_length=1)
    parent_claim_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    anchor: Anchor | PdfReportAnchor
    decision: Literal["Verified", "Contradicted", "Abstain"]
    reason_code: str
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)
    calculation_trace_ids: list[str] = Field(default_factory=list)
    calculation: dict | None = None
    reflection: dict | None = None
    high_materiality: bool = False
    citation_quotes: dict[str, str] = Field(default_factory=dict)


def _official_url(value: HttpUrl) -> HttpUrl:
    if value.scheme != "https" or value.username or value.password or value.fragment:
        raise ValueError("An HTTPS publisher URL without credentials or a fragment is required")
    return value


class ReportOrigin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=240)
    issuer_url: HttpUrl
    publisher_page: HttpUrl | None = None
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")

    _validate_url = field_validator("issuer_url")(_official_url)

    @field_validator("publisher_page")
    @classmethod
    def validate_publisher_page(cls, url):
        return _official_url(url) if url is not None else None


class OverallConclusion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=1200)
    key_findings: list[str] = Field(default_factory=list, max_length=12)
    risk_flags: list[str] = Field(default_factory=list, max_length=12)
    approval_recommendation: str = Field(min_length=1, max_length=600)


class ReviewPresentation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_origin: ReportOrigin
    claim_selection: str = Field(min_length=1, max_length=400)
    claim_pages: dict[str, Annotated[int, Field(strict=True, ge=1)]]
    supplemental_claims: set[str] = Field(default_factory=set)
    publisher_sources: dict[str, HttpUrl]
    notice: str | None = Field(default=None, max_length=400)
    overall_conclusion: OverallConclusion | None = None
    display_language: Literal["en", "zh"] = "en"

    @field_validator("publisher_sources")
    @classmethod
    def validate_publisher_sources(cls, urls):
        return {name: _official_url(url) for name, url in urls.items()}


class _PublicExportPolicy(CasePolicy):
    def review_text(self, text):
        reviewed = super().review_text(text)
        if reviewed.text != text:
            raise PolicyError("public_source_requires_redaction")
        return reviewed


def _review_result_strings(value, policy):
    if isinstance(value, str) and value.strip():
        policy.review_text(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            _review_result_strings(key, policy)
            _review_result_strings(item, policy)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _review_result_strings(item, policy)


def _read_blocks(report, paragraphs, claim_ids_by_cell, policy):
    document = Document(BytesIO(report))
    blocks = []
    paragraph_number = 0
    table_number = 0
    for element in document.element.body:
        if element.tag.endswith("}p"):
            paragraph_number += 1
            if paragraph_number in paragraphs:
                blocks.append({"type": "paragraph", "paragraph": paragraph_number})
        elif element.tag.endswith("}tbl"):
            table_number += 1
            rows = [[cell.text for cell in row.cells] for row in Table(element, document).rows]
            _review_result_strings(rows, policy)
            blocks.append({
                "type": "table", "table": table_number, "rows": rows,
                "claim_ids_by_cell": claim_ids_by_cell.get(table_number, {}),
            })
    return blocks


def _source_url(name, page=None, publisher_sources=None):
    url = publisher_sources.get(name) if publisher_sources else None
    if url is None:
        url = "sources/" + quote(name, safe="")
    return url if page is None else f"{url}#page={page}"


def _workflow(presentation, prediction, claims):
    metrics = prediction["metrics"]
    indexed = metrics["evidence_index_units"]
    degraded = bool(metrics["index_channel_failures"])
    decided = sum(claim["status"] != "Abstain" for claim in claims)
    calculated = sum(claim["calculation"] is not None for claim in claims)
    reconsidered = sum(claim["reflection"] is not None for claim in claims)
    assessed = sum((claim["reflection"] or {}).get("review_status") == "assessed" for claim in claims)
    calls = metrics["usage"]["calls"]
    report_url = str(presentation.report_origin.issuer_url)
    comparison_label = "comparison" if calculated == 1 else "comparisons"
    check_label = "check" if reconsidered == 1 else "checks"
    request_label = "request" if calls == 1 else "requests"
    return {
        "report_origin": presentation.report_origin.model_dump(mode="json", exclude_none=True),
        "claim_selection": presentation.claim_selection,
        "reviewed_claims": len(claims),
        "supplemental_claims": sorted(presentation.supplemental_claims),
        "claim_anchors": {
            identifier: {"page": page, "url": f"{report_url}#page={page}"}
            for identifier, page in presentation.claim_pages.items()
        },
        "notice": presentation.notice,
        "stages": [
            {"label": "Register sources", "status": "Completed",
             "detail": f"{len(prediction['document_sha256']) - 1} supporting documents accepted and fingerprinted."},
            {"label": "Prepare claims", "status": "Completed",
             "detail": (f"Claims linked to original report pages: {len(presentation.claim_pages)}. "
                        f"Supplemental checks: {len(presentation.supplemental_claims)}.")},
            {"label": "Retrieve evidence", "status": "Degraded" if degraded else "Completed",
             "detail": f"{indexed:,} source passages or table rows indexed."},
            {"label": "Verify and reconsider", "status": "Completed",
             "detail": (f"{calculated} tool {comparison_label}, {reconsidered} follow-up {check_label} "
                        f"({assessed} with counter-evidence assessed), and {calls} remote model {request_label}.")},
            {"label": "Route decisions", "status": "Completed",
             "detail": f"Claims decided: {decided}. Claims for human follow-up: {len(claims) - decided}."},
        ],
    }


def _pdf_report_layout(report_bytes: bytes, segments, claims, policy):
    import pymupdf

    page_sizes = {}
    quote_rects = {}
    with pymupdf.open(stream=report_bytes, filetype="pdf") as document:
        for page in document:
            page_sizes[str(page.number + 1)] = {
                "width": round(page.cropbox.width, 3),
                "height": round(page.cropbox.height, 3),
            }
        for result in claims:
            anchor = result.anchor
            if not isinstance(anchor, PdfReportAnchor):
                continue
            page = document[anchor.page - 1]
            block_rect = pymupdf.Rect(anchor.bbox)
            hits = []
            for probe in (result.quote, " ".join(result.quote.split())):
                if not probe:
                    continue
                for rect in page.search_for(probe, clip=block_rect + (-2, -2, 2, 2)):
                    if rect.intersects(block_rect):
                        hits.append([round(v, 3) for v in (rect.x0, rect.y0, rect.x1, rect.y1)])
                if hits:
                    break
            quote_rects[result.atomic_claim_id] = hits or [list(anchor.bbox)]
    paragraphs = {}
    for idx, segment in enumerate(segments, 1):
        anchor = segment.anchor
        if isinstance(anchor, PdfReportAnchor):
            paragraphs[idx] = {
                "paragraph": idx,
                "page": anchor.page,
                "block": anchor.block,
                "bbox": list(anchor.bbox),
                "content": segment.text,
                "claim_ids": [],
            }
    return page_sizes, quote_rects, paragraphs


def build_web_payload(manifest: CaseManifest, prediction: dict, source_root: Path,
                      *, presentation: ReviewPresentation | None = None) -> dict:
    if manifest.data_classification != "public_or_synthetic":
        raise PolicyError("public_export_not_authorized")
    is_pdf_report = PureWindowsPath(manifest.report).suffix.lower() == ".pdf"
    if manifest.transaction_approvals:
        raise ValueError("Reviewed PDF transaction replay requires a local audit artifact")
    files = [manifest.report, *manifest.sources]
    if len(set(name.casefold() for name in files)) != len(files):
        raise ValueError("Duplicate source names")
    if any(PureWindowsPath(name).name != name for name in files):
        raise ValueError("Static export requires source basenames")
    if (prediction.get("schema_version"), prediction.get("case_id"), prediction.get("report")) != (
        "2.0", manifest.case_id, manifest.report
    ) or prediction.get("complete") is not True:
        raise ValueError("A completed result for this case is required")
    if prediction.get("manifest_sha256") != manifest.fingerprint():
        raise ValueError("The approved case manifest does not match the run")
    policy = _PublicExportPolicy(manifest.case_id, source_root, files)
    inputs = {name: policy.read_file(name) for name in files}
    fingerprints = {name: sha256(content).hexdigest() for name, content in inputs.items()}
    if prediction.get("document_sha256") != fingerprints:
        raise ValueError("Case document fingerprints do not match the run")

    report = inputs[manifest.report]
    claim_anchors = {claim.anchor for claim in manifest.claims}
    segments = [
        segment.model_copy(
            update={
                "text": (
                    policy.review_text(segment.text).text
                    if (not is_pdf_report or segment.anchor in claim_anchors)
                    else CasePolicy.review_text(policy, segment.text).text
                )
            }
        )
        for segment in report_segments(report, manifest.report)
    ]
    segment_text = {segment.anchor: segment.text for segment in segments}
    case_claims = {claim.atomic_claim_id: claim for claim in manifest.claims}
    results = [_ExportResult.model_validate(item) for item in prediction["results"]]
    if not results or len({item.atomic_claim_id for item in results}) != len(results):
        raise ValueError("Unique atomic results are required")
    if manifest.claims and set(case_claims) != {item.atomic_claim_id for item in results}:
        raise ValueError("The results must cover the approved manifest claims")
    report_page_sizes = {}
    quote_rects = {}
    anchor_to_paragraph = {}
    if is_pdf_report:
        report_page_sizes, quote_rects, paragraphs = _pdf_report_layout(report, segments, results, policy)
        for idx, segment in enumerate(segments, 1):
            anchor_to_paragraph[segment.anchor] = idx
    else:
        paragraphs = {
            anchor.paragraph: {"paragraph": anchor.paragraph, "content": text, "claim_ids": []}
            for anchor, text in segment_text.items() if anchor.paragraph is not None
        }
    publisher_sources = {}
    if presentation is not None:
        if set(presentation.publisher_sources) != set(manifest.sources) or any(
            Path(name).suffix.lower() != ".pdf" for name in manifest.sources
        ):
            raise ValueError("Provide a publisher URL for every supporting PDF")
        anchored = set(presentation.claim_pages)
        supplemental = presentation.supplemental_claims
        if (not anchored or anchored & supplemental
                or anchored | supplemental != {result.atomic_claim_id for result in results}):
            raise ValueError("Provide a publisher page for each selected claim or label it as supplemental")
        policy.review_text(presentation.report_origin.title)
        policy.review_text(presentation.report_origin.kind)
        policy.review_text(presentation.claim_selection)
        if presentation.notice:
            policy.review_text(presentation.notice)
        if presentation.overall_conclusion is not None:
            _review_result_strings(presentation.overall_conclusion.model_dump(mode="json"), policy)
        publisher_sources = {name: str(url) for name, url in presentation.publisher_sources.items()}

    original_evidence = {}
    ev_policy = CasePolicy(manifest.case_id, source_root, files) if is_pdf_report else policy
    for item in _case_evidence({name: inputs[name] for name in manifest.sources}, ev_policy):
        if item.evidence_id in original_evidence:
            raise ValueError("Duplicate source evidence ID")
        original_evidence[item.evidence_id] = item
    pdf_refs = {value_id: ref for value_id, ref in manifest.value_refs.items() if isinstance(ref, PdfValueRef)}
    approved_pdf_rows = {
        ref.evidence_id: _index_record(original_evidence[ref.evidence_id].to_dict())
        for ref in pdf_refs.values() if ref.evidence_id in original_evidence
    }
    pdf_verifier = AtomicVerifier(
        None, bindings=manifest.bindings, approved_pdf_rows=approved_pdf_rows, report_segments=segments,
        financial_tools=FinancialTools(manifest.case_id, [], pdf_refs, pdf_sources=inputs),
    ) if pdf_refs else None
    cited = {ref for item in results for ref in item.evidence_ids}
    recorded = prediction["evidence"]
    if set(recorded) != cited or not cited <= original_evidence.keys():
        raise ValueError("The result evidence does not match the approved sources")
    evidence = {}
    for identifier, archived in recorded.items():
        item = original_evidence[identifier]
        if (archived.get("evidence_id"), archived.get("source_file"), archived.get("source_type"),
            archived.get("content"), archived.get("location")) != (
            item.evidence_id, item.source_file, item.source_type, item.content, item.location,
        ):
            raise ValueError("An archived source citation changed")
        evidence[identifier] = {
            "evidence_id": identifier, "content": item.content, "source_file": item.source_file,
            "location": item.location, "url": _source_url(item.source_file, item.location.get("page"), publisher_sources),
        }

    claim_ids_by_cell = defaultdict(dict)
    claims = []
    for result in results:
        anchor = result.anchor
        if result.quote not in segment_text.get(anchor, ""):
            raise ValueError("A claim does not match its original report location")
        approved = case_claims.get(result.atomic_claim_id)
        if approved and (approved.anchor, approved.quote, approved.parent_claim_id) != (
            anchor, result.quote, result.parent_claim_id,
        ):
            raise ValueError("A result does not match its approved report claim")
        if result.decision != "Abstain" and not result.evidence_ids:
            raise ValueError("A decided claim requires original evidence")
        binding = manifest.bindings.get(result.atomic_claim_id)
        pdf_ref = pdf_refs.get(binding.value_id) if binding is not None else None
        pdf_comparison = False
        if pdf_ref is not None and (result.calculation is not None or result.decision != "Abstain"):
            expected, _ = (
                pdf_verifier.compare_numeric_claim(approved, approved_pdf_rows) if approved is not None else (None, None)
            )
            if expected is None or expected != result.calculation:
                raise ValueError("A PDF comparison must replay against the approved manifest and original document")
            if result.decision != "Abstain":
                expected_decision = "Verified" if expected["comparison"]["status"] == "pass" else "Contradicted"
                if (result.decision != expected_decision or result.evidence_ids != [pdf_ref.evidence_id]
                        or result.calculation_trace_ids != [expected["comparison"]["tool_run_id"]]):
                    raise ValueError("A decided PDF comparison must cite its approved source and comparison trace")
            pdf_comparison = True
        elif isinstance(result.calculation, dict) and (
            isinstance(result.calculation.get("observation"), dict)
            and isinstance(result.calculation["observation"].get("locator"), dict)
            and "page" in result.calculation["observation"]["locator"]
        ):
            raise ValueError("A PDF comparison requires a reviewed value binding")
        if any(identifier not in result.evidence_ids or not excerpt.strip()
               or excerpt not in evidence[identifier]["content"]
               for identifier, excerpt in result.citation_quotes.items()):
            raise ValueError("A claim quotation must exist in its recorded evidence")
        if isinstance(anchor, PdfReportAnchor):
            paragraphs[anchor_to_paragraph[anchor]]["claim_ids"].append(result.atomic_claim_id)
        elif anchor.paragraph is not None:
            paragraphs[anchor.paragraph]["claim_ids"].append(result.atomic_claim_id)
        else:
            cell_key = f"{anchor.row}:{anchor.column}"
            claim_ids_by_cell[anchor.table].setdefault(cell_key, []).append(result.atomic_claim_id)
        _review_result_strings(result.model_dump(mode="json"), policy)
        reflection = result.reflection
        if reflection is not None:
            reflection = {key: value for key, value in reflection.items()
                          if key in {"round", "trigger", "tool_replay_matches", "counter_assessment",
                                     "initial_relation", "review_relation", "review_status"}}
            first_pass = result.reflection.get("first_pass", {})
            if isinstance(first_pass, dict) and first_pass.get("decision") in {
                "Verified", "Contradicted", "Abstain"
            }:
                reflection["first_pass"] = {"decision": first_pass["decision"]}
        claims.append({
            "claim_id": result.atomic_claim_id, "parent_claim_id": result.parent_claim_id,
            "content": result.quote, "status": result.decision, "reason_code": result.reason_code,
            **({"report_anchor": {
                "page": anchor.page, "block": anchor.block,
                "bbox": list(anchor.bbox),
                "rects": quote_rects.get(result.atomic_claim_id, [list(anchor.bbox)]),
            }} if isinstance(anchor, PdfReportAnchor) else {}),
            "evidence": [
                {
                    "evidence_id": identifier, "support_relation":
                        "disclosed_value" if pdf_comparison and identifier == pdf_ref.evidence_id else (
                            "calculation_input" if result.reason_code == "tool_comparison" else "review_evidence"
                        ),
                    **({"quote": result.citation_quotes[identifier]} if identifier in result.citation_quotes else {}),
                }
                for identifier in result.evidence_ids
            ],
            "question_results": [], "review": {
                "reason": result.reason, "required": result.decision == "Abstain",
                **({"next_check": human_review_next_check(result.reason_code)}
                   if presentation is not None and result.decision == "Abstain" else {}),
            },
            "missing_information": [], "conflicts": [],
            "calculation": result.calculation, "calculation_trace_ids": result.calculation_trace_ids,
            "reflection": reflection,
        })

    payload = {
        "schema_version": "2.0", "case_id": manifest.case_id,
        "report": {
            "file_name": manifest.report,
            "title": next(iter(paragraphs.values()))["content"] if paragraphs else manifest.report,
            "download_url": (str(presentation.report_origin.issuer_url) if presentation
                             else _source_url(manifest.report)),
            **({"file_type": "pdf", "pdf_url": _source_url(manifest.report), "page_sizes": report_page_sizes}
               if is_pdf_report else {}),
        },
        "paragraphs": list(paragraphs.values()),
        "blocks": ([{"type": "paragraph", "paragraph": p["paragraph"]} for p in paragraphs.values()]
                   if is_pdf_report else _read_blocks(report, paragraphs, claim_ids_by_cell, policy)),
        "claims": claims,
        "evidence": evidence,
        "sources": [
            {"file_name": name, "url": _source_url(name, publisher_sources=publisher_sources),
             "sha256": fingerprints[name]}
            for name in files if (
                (presentation is None or is_pdf_report) and name == manifest.report
                or name in publisher_sources
                or any(item["source_file"] == name for item in evidence.values())
            )
        ],
    }
    if presentation is not None:
        payload["display_language"] = presentation.display_language
        payload["workflow"] = _workflow(presentation, prediction, claims)
        if presentation.overall_conclusion is not None:
            payload["overall_conclusion"] = presentation.overall_conclusion.model_dump(mode="json")
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("prediction", type=Path)
    parser.add_argument("--prediction-sha256", required=True, help="SHA-256 approved by the reviewer")
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--presentation", type=Path, help="reviewed publisher links and claim-page mapping")
    parser.add_argument("--output", type=Path, default=ROOT / ".local/atomic-verification-report.json")
    args = parser.parse_args()
    if args.output.resolve() == (ROOT / "data/results/verification_web.json").resolve():
        parser.error("The legacy report payload must remain intact")
    if any(path is not None and args.output.resolve() == path.resolve()
           for path in (args.manifest, args.prediction, args.presentation)):
        parser.error("--output cannot overwrite an input")
    manifest = CaseManifest.model_validate_json(args.manifest.read_text(encoding="utf-8"))
    try:
        reviewed_digest = _digest(args.prediction_sha256)
        data = args.prediction.read_bytes()
        if sha256(data).hexdigest() != reviewed_digest:
            raise ValueError("The prediction file does not match the approved SHA-256")
        prediction = json.loads(data)
        if args.presentation is None:
            payload = build_web_payload(manifest, prediction, args.source_root)
        else:
            presentation = ReviewPresentation.model_validate_json(args.presentation.read_bytes())
            payload = build_web_payload(manifest, prediction, args.source_root, presentation=presentation)
    except PolicyError as exc:
        parser.exit(2, f"Case requires manual review ({exc.reason})\n")
    except ValueError as exc:
        parser.exit(2, f"Unable to export the case ({exc})\n")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Exported {len(payload['claims'])} atomic claims and {len(payload['evidence'])} sources.")


if __name__ == "__main__":
    main()
