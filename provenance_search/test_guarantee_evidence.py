from dataclasses import replace

import pytest

from provenance_search.guarantee_evidence import guarantee_evidence_role
from provenance_search.hybrid import LayoutEvidenceSearcher
from provenance_search.models import Evidence


DIGEST = "a" * 64
OTHER_DIGEST = "b" * 64


def guarantee_section(*, document=DIGEST, page=7, filename="annual.pdf"):
    def block(name, text, box, *, cells=None):
        metadata = {"page": page, "document_id": document, "bbox": box,
                    "layout_type": "text_block" if cells is None else "table_row"}
        if cells is not None:
            metadata["cells"] = cells
        return Evidence(f"{document[0]}-{page}-{name}", text, filename, "pdf", metadata)

    def row(name, text, y, first, second):
        return block(name, text, [80, y, 520, y + 9], cells=[
            {"period": "2024", "unit": "HK$M", "value": first, "bbox": [386, y, 410, y + 9]},
            {"period": "2023", "unit": "HK$M", "value": second, "bbox": [496, y, 520, y + 9]},
        ])

    return [
        block("masthead", "2024 annual report", [390, 25, 535, 37]),
        block("note", "24. Contingencies (continued)", [50, 90, 180, 100]),
        block("current", "2024\nHK$M", [384, 103, 410, 123]),
        block("comparison", "2023\nHK$M", [494, 103, 520, 123]),
        block("heading", "(a)\nGuarantees provided in respect of:", [55, 130, 200, 141]),
        row("loans", "Joint venture obligations", 145, "5,100", "4,900"),
        row("banks", "Bank guarantees", 158, "3,250", "2,800"),
        block("sum", "8,350\n7,700", [386, 170, 520, 181]),
        block("pledge", "Assets were pledged as security for borrowings.", [50, 192, 380, 204]),
        block("treatment", "The Group assessed the fair value of the above guarantees. They have therefore "
              "not been recognised in the consolidated statement of financial position.",
              [50, 217, 535, 242]),
        block("next", "(b) Litigation", [51, 255, 134, 265]),
        block("litigation", "Litigation sought recovery of guarantees.", [50, 278, 400, 294]),
    ]


def roles(output):
    return [(entry["evidence_id"], entry["location"].get("retrieval", {}).get("guarantee_evidence_probe"))
            for entry in output if entry["location"].get("retrieval", {}).get("guarantee_evidence_probe")]


@pytest.mark.parametrize(("role", "expected"), [
    ("disclosure", [("banks", "disclosed_row"), ("heading", "subsection"), ("current", "period_unit")]),
    ("recognition", [("treatment", "recognition"), ("heading", "subsection"), ("current", "period_unit")]),
    ("amount", [("sum", "total"), ("heading", "subsection"), ("current", "period_unit"),
                ("comparison", "comparative_period_unit")]),
])
def test_complete_single_page_group_with_fixed_workbook_slots(role, expected):
    items = guarantee_section()
    searcher = LayoutEvidenceSearcher()
    searcher.add(items)
    baseline = [
        items[0].to_dict(), Evidence("workbook", "Reviewed control value", "control.xlsx", "table").to_dict(),
        items[-1].to_dict(), items[8].to_dict(),
    ]
    capped = searcher.recover_guarantee_evidence(
        baseline, role=role, year="2024", approved_document_ids=(DIGEST,), top_k=6,
    )
    assert len(capped) <= 6 and capped[1]["evidence_id"] == "workbook"
    assert {item["evidence_id"] for item in capped}.isdisjoint({"a-7-masthead", "a-7-litigation"})
    assert roles(capped) == [(f"a-7-{evidence_id}", name) for evidence_id, name in expected]
    indexed = {item.evidence_id: item for item in items}
    for candidate in capped:
        if candidate["evidence_id"] in indexed:
            original = indexed[candidate["evidence_id"]]
            assert candidate["content"] == original.content
            assert candidate["location"]["bbox"] == original.location["bbox"]
    unchanged = searcher.recover_guarantee_evidence(
        baseline, role=role, year="2024", approved_document_ids=(DIGEST,), top_k=len(expected),
    )
    assert unchanged is baseline


def test_requires_document_approval_and_a_unique_section_with_current_year_first():
    items = guarantee_section()
    another = guarantee_section(document=OTHER_DIGEST, filename="another.pdf")
    searcher = LayoutEvidenceSearcher()
    searcher.add([*items, *another])
    baseline = [items[0].to_dict()]
    for year, approved in (("2023", (DIGEST,)), ("2024", ()), ("2024", ("c" * 64,)),
                           ("2024", (DIGEST, OTHER_DIGEST))):
        assert searcher.recover_guarantee_evidence(
            baseline, role="amount", year=year, approved_document_ids=approved,
        ) is baseline
    approved = searcher.recover_guarantee_evidence(baseline, role="amount", year="2024",
                                                   approved_document_ids=(DIGEST,))
    assert len(roles(approved)) == 4
    assert all(candidate["source_file"] == "annual.pdf" for candidate in approved)


@pytest.mark.parametrize(("missing", "role"), [
    ("a-7-next", "recognition"), ("a-7-treatMENT", "recognition"), ("a-7-banks", "amount"),
])
def test_missing_required_context_never_promotes_a_partial_group(missing, role):
    items = [item for item in guarantee_section() if item.evidence_id.casefold() != missing.casefold()]
    searcher = LayoutEvidenceSearcher()
    searcher.add(items)
    baseline = [items[0].to_dict()]
    assert searcher.recover_guarantee_evidence(
        baseline, role=role, year="2024", approved_document_ids=(DIGEST,),
    ) is baseline


def test_cannot_use_a_different_page_or_document_to_supply_a_missing_total():
    items = [item for item in guarantee_section() if item.evidence_id != "a-7-sum"]
    misplaced = next(item for item in guarantee_section(page=8) if item.evidence_id == "a-8-sum")
    cross_issuer = replace(misplaced, location={**misplaced.location, "page": 7, "document_id": OTHER_DIGEST},
                           source_file="another.pdf")
    searcher = LayoutEvidenceSearcher()
    searcher.add([*items, cross_issuer])
    baseline = [items[0].to_dict()]
    assert searcher.recover_guarantee_evidence(
        baseline, role="amount", year="2024", approved_document_ids=(DIGEST, OTHER_DIGEST),
    ) is baseline


def test_does_not_route_registry_pledge_or_component_questions_to_guarantee_groups():
    arguments = {
        "term_id": "contingent_liability", "reporting_basis": "consolidated", "period": "FY2024",
        "quote": "Issuer disclosed no guarantees in FY2024.",
        "question": "Did Issuer disclose guarantees in its FY2024 consolidated financial statements?",
        "numeric_claim": False, "absence_claim": True,
    }
    assert guarantee_evidence_role(**arguments) == "disclosure"
    for overrides in (
        {"term_id": "charge_registration"},
        {"reporting_basis": "separate"},
        {"quote": "Issuer disclosed no guarantees in FY2024 and listed pledged assets."},
        {"quote": "Issuer did not disclose any guarantees for joint ventures in FY2024."},
        {"quote": "Issuer disclosed no guarantees that were secured with assets in FY2024."},
        {"quote": "Issuer's guarantees totalled HK$3,250 million in FY2024.",
         "question": "What were the guarantees in lieu of utility deposits?", "numeric_claim": True},
    ):
        assert guarantee_evidence_role(**(arguments | overrides)) is None
