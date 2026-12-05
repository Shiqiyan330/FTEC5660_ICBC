from dataclasses import replace
from hashlib import sha256
import json

import numpy as np
import pytest

from case_security import CasePolicy
from provenance_search import Evidence, LayoutEvidenceSearcher, load_layout_file
from provenance_search.statement_scope import PrimaryStatementScope


QUERY = "What was Example Holdings’ consolidated revenue for the year ended 31 December 2024?"


@pytest.fixture
def approved_pdf(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    title = "Consolidated Statement of Profit or Loss"
    audit = "Independent Auditor's Report"
    notes = "Notes to the Financial Statements"
    path = tmp_path / "annual.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((50, 50), audit)
        page.insert_text((50, 80), "To the Shareholders of Example Holdings\n(incorporated in Hong Kong)")
        page = document.new_page()
        page.insert_text((50, 50), title, fontsize=16)
        page.insert_text((50, 80), "For the year ended 31 December 2024")
        page.insert_text((400, 110), "2024\nHK$M")
        page.insert_text((485, 110), "2023\nHK$M")
        page.insert_text((50, 160), "Revenue")
        page.insert_text((407, 160), "140")
        page.insert_text((492, 160), "110")
        page = document.new_page()
        page.insert_text((50, 50), notes)
        document.set_toc([[1, audit, 1], [1, title, 2], [1, notes, 3]])
        document.save(path)
    policy = CasePolicy("case-one", tmp_path, [path.name])
    raw = policy.read_file(path.name)
    original = load_layout_file(path.name, approved_bytes=raw)
    blocks = {item.content: item.location["bbox"] for item in original
              if item.location.get("layout_type") == "text_block" and item.location["page"] == 2}
    [row] = [item for item in original if item.location.get("layout_type") == "table_row"]
    scope = {"case_id": policy.case_id, "reports": [{
        "source_file": path.name, "document_sha256": sha256(raw).hexdigest(), "issuer_id": "hkex:00001",
        "audited_name": "Example Holdings", "issuer_aliases": ["Example Holdings", "示例控股"],
        "fiscal_year": "2024", "page": 2, "title_bbox": blocks[title],
        "periods": [{"year": year, "bbox": blocks[f"{year}\nHK$M"]} for year in ("2024", "2023")],
    }]}
    return policy, path, scope, row


def _load(policy, scope, *, approved_sha256=None):
    payload = json.dumps(scope).encode()
    return PrimaryStatementScope.load(
        policy, payload, approved_sha256=approved_sha256 or sha256(payload).hexdigest(),
    )


def _search(monkeypatch, row, approved=None, extras=()):
    primary = LayoutEvidenceSearcher(primary_statement=approved, scope_key="case-one")
    pdf1 = Evidence("pdf1", "Operating review", "report.pdf", "pdf", {"page": 1})
    pdf2 = Evidence("pdf2", "Management results", "report.pdf", "pdf", {"page": 2})
    excel = Evidence("excel", "Spreadsheet row", "source.xlsx", "table", {"sheet": "Q4", "row": 1})
    primary.add([pdf1, pdf2, excel, row, *extras])
    monkeypatch.setattr(primary, "_lexical", lambda planned: np.array([3, 2, 1, 0, *([0] * len(extras))]))
    return primary


def test_experimental_scope_adds_only_original_candidate_and_keeps_excel_and_counter_order(approved_pdf, monkeypatch):
    policy, _, scope, row = approved_pdf
    approved = _load(policy, scope)
    baseline = _search(monkeypatch, row)
    experiment = _search(monkeypatch, row, approved)
    original = baseline.search(QUERY, top_k=3)["supporting"]
    result = experiment.search(QUERY, top_k=3)["supporting"]
    added, = [item for item in result if item["evidence_id"] == row.evidence_id]
    assert len(result) == len(original) == 3
    assert result[0] == original[0]
    assert next(item for item in result if item["source_type"] == "table") == next(
        item for item in original if item["source_type"] == "table")
    assert {key: added[key] for key in ("content", "source_file", "source_type")} == {
        key: getattr(row, key) for key in ("content", "source_file", "source_type")
    }
    assert {key: value for key, value in added["location"].items() if key != "retrieval"} == row.location
    assert added["location"]["retrieval"]["channel_ranks"] == {"primary_statement": 1}
    assert added["location"]["retrieval"]["issuer_id"] == "hkex:00001"
    assert experiment.search(QUERY, top_k=1) == baseline.search(QUERY, top_k=1)
    assert experiment.search(QUERY, top_k=3, query_type="refuting") == baseline.search(
        QUERY, top_k=3, query_type="refuting")
    assert any(item["evidence_id"] == row.evidence_id for item in
               experiment.search("示例控股2024年度的綜合營業收入是多少？", top_k=3)["supporting"])


def test_scope_rejects_stale_original_hash_and_unapproved_scope(approved_pdf):
    policy, path, scope, _ = approved_pdf
    with pytest.raises(ValueError, match="statement_scope_approval_fingerprint_mismatch"):
        _load(policy, scope, approved_sha256="0" * 64)
    with path.open("ab") as stream:
        stream.write(b"\n% replacement revision\n")
    with pytest.raises(ValueError, match="statement_scope_document_fingerprint_mismatch"):
        _load(policy, scope)


def test_scope_requires_matching_case_and_disallows_answer_fields(approved_pdf):
    policy, _, scope, _ = approved_pdf
    approved = _load(policy, scope)
    with pytest.raises(ValueError, match="statement_scope_case_mismatch"):
        LayoutEvidenceSearcher(primary_statement=approved, scope_key="other-case")
    scope["reports"][0]["raw_value"] = "140"
    with pytest.raises(ValueError, match="invalid_statement_scope_schema"):
        _load(policy, scope)


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("audited_name", "Other Holdings", "issuer"),
    ("issuer_aliases", ["Example Holdings and Other Holdings"], "issuer_alias"),
    ("fiscal_year", "2025", "period"),
    ("page", 3, "outline"),
    ("title_bbox", [1, 1, 10, 10], "title"),
])
def test_approved_scope_still_checks_original_document_anchors(approved_pdf, field, value, reason):
    policy, _, scope, _ = approved_pdf
    scope["reports"][0][field] = value
    with pytest.raises(ValueError, match=f"statement_scope_{reason}_mismatch"):
        _load(policy, scope)


def test_query_scope_and_ambiguous_matches_keep_original_order(approved_pdf, monkeypatch):
    policy, _, scope, row = approved_pdf
    approved = _load(policy, scope)
    baseline = _search(monkeypatch, row)
    experiment = _search(monkeypatch, row, approved)
    for query in (
        "What was Other Holdings’ consolidated revenue for FY2024?",
        "What was Example Holdings’ consolidated revenue for FY2025?",
        "What was Example Holdings and Example Holdings’ consolidated revenue for FY2024?",
        "What was Example Holdings’ consolidated revenue for FY2024 and FY2023?",
        "What was Example Holdings’ consolidated revenue growth for FY2024?",
        "What was Example Holdings’ consolidated revenue and gross profit for FY2024?",
    ):
        assert experiment.search(query, top_k=3) == baseline.search(query, top_k=3)
    duplicate_row = replace(row, evidence_id="duplicate")
    overlap = _search(monkeypatch, row, approved, [duplicate_row])
    assert overlap.search(QUERY, top_k=3) == baseline.search(QUERY, top_k=3)
    scope["reports"].append(scope["reports"][0].copy())
    overlap = _search(monkeypatch, row, _load(policy, scope))
    assert overlap.search(QUERY, top_k=3) == baseline.search(QUERY, top_k=3)
