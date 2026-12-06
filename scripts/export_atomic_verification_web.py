"""Build a local static reader payload for a completed, approved public case."""

import argparse
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PureWindowsPath
import sys
from typing import Literal
from urllib.parse import quote

from docx import Document
from docx.table import Table
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from case_security import CasePolicy, PolicyError
from claim_verification.atomic import Anchor, report_segments
from claim_verification.atomic_pipeline import AtomicVerifier
from claim_verification.calibration import _digest
from claim_verification.financial_tools import FinancialTools, PdfValueRef
from scripts.run_atomic_verification import CaseManifest, _case_evidence, _index_record


class _ExportResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    atomic_claim_id: str = Field(min_length=1)
    parent_claim_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    anchor: Anchor
    decision: Literal["Verified", "Contradicted", "Abstain"]
    reason_code: str
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)
    calculation_trace_ids: list[str] = Field(default_factory=list)
    calculation: dict | None = None
    reflection: dict | None = None
    high_materiality: bool = False
    citation_quotes: dict[str, str] = Field(default_factory=dict)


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


def _source_url(name, page=None):
    url = "sources/" + quote(name, safe="")
    return url if page is None else f"{url}#page={page}"


def build_web_payload(manifest: CaseManifest, prediction: dict, source_root: Path) -> dict:
    if manifest.data_classification != "public_or_synthetic":
        raise PolicyError("public_export_not_authorized")
    if PureWindowsPath(manifest.report).suffix.lower() == ".pdf":
        raise ValueError("Native PDF report export requires support for PDF claim anchors")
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
    segments = [segment.model_copy(update={"text": policy.review_text(segment.text).text})
                for segment in report_segments(report, manifest.report)]
    segment_text = {segment.anchor: segment.text for segment in segments}
    paragraphs = {
        anchor.paragraph: {"paragraph": anchor.paragraph, "content": text, "claim_ids": []}
        for anchor, text in segment_text.items() if anchor.paragraph is not None
    }
    case_claims = {claim.atomic_claim_id: claim for claim in manifest.claims}
    results = [_ExportResult.model_validate(item) for item in prediction["results"]]
    if not results or len({item.atomic_claim_id for item in results}) != len(results):
        raise ValueError("Unique atomic results are required")
    if manifest.claims and set(case_claims) != {item.atomic_claim_id for item in results}:
        raise ValueError("The results must cover the approved manifest claims")

    original_evidence = {}
    for item in _case_evidence({name: inputs[name] for name in manifest.sources}, policy):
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
            "location": item.location, "url": _source_url(item.source_file, item.location.get("page")),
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
        if anchor.paragraph is not None:
            paragraphs[anchor.paragraph]["claim_ids"].append(result.atomic_claim_id)
        else:
            cell_key = f"{anchor.row}:{anchor.column}"
            claim_ids_by_cell[anchor.table].setdefault(cell_key, []).append(result.atomic_claim_id)
        _review_result_strings(result.model_dump(mode="json"), policy)
        reflection = result.reflection
        if reflection is not None:
            reflection = {key: value for key, value in reflection.items()
                          if key in {"round", "trigger", "tool_replay_matches", "counter_assessment",
                                     "initial_relation", "review_relation"}}
        claims.append({
            "claim_id": result.atomic_claim_id, "parent_claim_id": result.parent_claim_id,
            "content": result.quote, "status": result.decision, "reason_code": result.reason_code,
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
            "question_results": [], "review": {"reason": result.reason, "required": result.decision == "Abstain"},
            "missing_information": [], "conflicts": [],
            "calculation": result.calculation, "calculation_trace_ids": result.calculation_trace_ids,
            "reflection": reflection,
        })

    return {
        "schema_version": "2.0", "case_id": manifest.case_id,
        "report": {
            "file_name": manifest.report,
            "title": next(iter(paragraphs.values()))["content"] if paragraphs else manifest.report,
            "download_url": _source_url(manifest.report),
        },
        "paragraphs": list(paragraphs.values()),
        "blocks": _read_blocks(report, paragraphs, claim_ids_by_cell, policy),
        "claims": claims,
        "evidence": evidence,
        "sources": [
            {"file_name": name, "url": _source_url(name), "sha256": fingerprints[name]}
            for name in files if name == manifest.report or any(item["source_file"] == name for item in evidence.values())
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("prediction", type=Path)
    parser.add_argument("--prediction-sha256", required=True, help="SHA-256 approved by the reviewer")
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / ".local/atomic-verification-report.json")
    args = parser.parse_args()
    if args.output.resolve() == (ROOT / "data/results/verification_web.json").resolve():
        parser.error("The legacy report payload must remain intact")
    if args.output.resolve() in {args.manifest.resolve(), args.prediction.resolve()}:
        parser.error("--output cannot overwrite an input")
    manifest = CaseManifest.model_validate_json(args.manifest.read_text(encoding="utf-8"))
    try:
        reviewed_digest = _digest(args.prediction_sha256)
        data = args.prediction.read_bytes()
        if sha256(data).hexdigest() != reviewed_digest:
            raise ValueError("The prediction file does not match the approved SHA-256")
        prediction = json.loads(data)
        payload = build_web_payload(manifest, prediction, args.source_root)
    except PolicyError as exc:
        parser.exit(2, f"Case requires manual review ({exc.reason})\n")
    except ValueError as exc:
        parser.exit(2, f"Unable to export the case ({exc})\n")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Exported {len(payload['claims'])} atomic claims and {len(payload['evidence'])} sources.")


if __name__ == "__main__":
    main()
