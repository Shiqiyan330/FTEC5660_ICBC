"""Check that tool parameters preserve the reported financial amount."""

from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from unittest import TestCase

from openpyxl import Workbook

from claim_verification.atomic import Anchor, AtomicClaim, numeric_literal_matches
from claim_verification.atomic_pipeline import AtomicVerifier, NumericBinding
from claim_verification.financial_tools import FinancialTools, ValueRef, WorkbookSource
from provenance_search import LayoutEvidenceSearcher, load_layout_file


REPORT_SHA256 = "a" * 64


def _claim(quote, threshold, operator="=", *, cell=False):
    fields = {"table": 1, "row": 2, "column": 3} if cell else {"paragraph": 1}
    return AtomicClaim(
        atomic_claim_id="amount", parent_claim_id="section", quote=quote, question="What was reported?",
        anchor=Anchor(filename="report.docx", document_sha256=REPORT_SHA256, **fields),
        claim_type="financial_history", numeric_claim=True, threshold=threshold, operator=operator,
    )


class NumericGroundingTests(TestCase):
    def test_parameters_must_match_the_quoted_operand(self):
        quote = "FY2025 consolidated revenue was HKD 150."
        for claim in (
            _claim(quote, "100"),
            _claim(quote, "150", ">="),
            _claim("FY2025 consolidated revenue was at least HKD 150.", "150"),
        ):
            with self.subTest(claim=claim):
                self.assertFalse(numeric_literal_matches(claim, unit="currency", currency="HKD", scale=Decimal(1)))

        claim = _claim(quote, "150")
        self.assertTrue(numeric_literal_matches(claim, unit="currency", currency="HKD", scale=Decimal(1)))
        self.assertFalse(numeric_literal_matches(claim, unit="currency", currency="USD", scale=Decimal(1)))
        self.assertFalse(numeric_literal_matches(claim, unit="percent", currency="HKD", scale=Decimal(1)))
        self.assertFalse(numeric_literal_matches(claim, unit="currency", currency="HKD", scale=Decimal(1000)))

    def test_bilingual_unit_scale_and_comparator(self):
        cases = [
            (_claim("2025年綜合收益不少於港幣１，２５０萬元。", "1250", ">="), "currency", "HKD", "10000"),
            (_claim("綜合收益為150萬港元以上。", "150", ">="), "amount", "HKD", "10000"),
            (_claim("Revenue stood at HK$ 3.5 million.", "3.5"), "currency", "HKD", "1000000"),
            (_claim("Borrower FY2026 consolidated current ratio exceeded 1.5 times.", "1.5", ">"), "ratio", None, "1"),
            (_claim("Borrower FY2026 consolidated current ratio was 9.99 times.", "9.99"), "ratio", None, "1"),
            (_claim("Current ratio≥1.25×.", "1.25", ">="), "ratio", None, "1"),
            (_claim("流動比率為1.25。", "1.25"), "ratio", None, "1"),
            (_claim("Client concentration is 20%.", "20"), "ratio", None, "0.01"),
            (_claim("Client concentration is 20%.", "20"), "percent", None, "1"),
            (_claim("The borrower had 20 customers.", "20"), "count", None, "1"),
            (_claim("(HKD 1,000)", "-1000", cell=True), "currency", "HKD", "1"),
        ]
        for claim, unit, currency, scale in cases:
            with self.subTest(quote=claim.quote, unit=unit):
                self.assertTrue(numeric_literal_matches(claim, unit=unit, currency=currency, scale=Decimal(scale)))

    def test_ambiguous_or_unsupported_phrasing_fails_closed(self):
        for quote in (
            "FY2025 consolidated revenue was USD 100 or HKD 150.",
            "The revenue was approximately HKD 150.",
            "The revenue never was HKD 150.",
            "The revenue was not HKD 150.",
            "The revenue was $150.",
            "The revenue was HKD 150–200.",
            "HKD 150",
        ):
            with self.subTest(quote=quote):
                self.assertFalse(numeric_literal_matches(_claim(quote, "150"), unit="currency",
                                                        currency="HKD", scale=Decimal(1)))

    def test_real_workbook_cannot_verify_a_different_amount_than_the_quote(self):
        workbook = Workbook()
        workbook.active.title = "Income"
        workbook.active.append(["Revenue"])
        workbook.active.append([100])
        content = BytesIO()
        workbook.save(content)
        payload = content.getvalue()
        document = "financials.xlsx"
        digest = sha256(payload).hexdigest()
        reference = ValueRef(
            case_id="synthetic", document_id=document, document_sha256=digest, sheet="Income", cell="A2",
            entity="Demo", period="FY2025", reporting_basis="consolidated", statement_version="original",
            unit="currency", currency="HKD",
        )
        tools = FinancialTools("synthetic", [WorkbookSource("synthetic", document, payload, digest)],
                               {"revenue": reference})
        source, = load_layout_file(document, approved_bytes=payload)
        search = LayoutEvidenceSearcher(scope_key="synthetic")
        search.add([source])
        binding = NumericBinding(evidence_ids=[source.evidence_id], value_id="revenue", unit="currency", currency="HKD")
        verifier = AtomicVerifier(search, financial_tools=tools, bindings={"amount": binding}, reflection=False)

        claim = _claim("FY2025 consolidated revenue was HKD 150.", "100").model_copy(update={
            "entity": "Demo", "period": "FY2025", "reporting_basis": "consolidated",
            "question": "Revenue", "high_materiality": False,
        })
        decision, _ = verifier.verify(claim)
        self.assertEqual((decision.decision, decision.reason_code), ("Abstain", "numeric_claim_literal_mismatch"))
        self.assertIsNone(decision.calculation)

        corrected, _ = verifier.verify(claim.model_copy(update={"threshold": Decimal(150)}))
        self.assertEqual(corrected.decision, "Contradicted")
        self.assertEqual(corrected.calculation["comparison"]["claim_value"], "150")
