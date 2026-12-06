import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from docx import Document

from case_security import CaseLimits, CasePolicy, PolicyError
from case_security.budgeted_model import ENDPOINT, BudgetError, BudgetedModel, ModelRequestError
from case_security.model_budget_ledger import BudgetLedgerError, ModelBudgetLedger
from claim_verification.atomic import AtomicClaim, report_segments
from scripts import run_atomic_verification as runner


_TMP_ROOT = Path(".pytest-tmp")


def _temp_dir() -> TemporaryDirectory:
    _TMP_ROOT.mkdir(exist_ok=True)
    return TemporaryDirectory(dir=_TMP_ROOT)


class BudgetedModelTests(unittest.TestCase):
    def setup_model(self, *, policy=None, max_calls=2, fail=False, finish="stop", ledger=None):
        self.calls = []

        def create(**request):
            self.calls.append(request)
            if fail:
                raise httpx.ReadTimeout("potentially sensitive upstream details")
            return SimpleNamespace(
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=5),
                model="fixture-model-v1",
                choices=[SimpleNamespace(message=SimpleNamespace(content="{}"), finish_reason=finish)],
            )

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        if policy is None:
            policy = CasePolicy("case-public", Path(__file__).resolve().parent, (), allowed_endpoints=[ENDPOINT])
        return BudgetedModel(policy, api_key="fixture", budget_cny=Decimal(1), max_calls=max_calls, client=client,
                             ledger=ledger)

    def test_nested_model_text_is_masked_before_serialization(self):
        model = self.setup_model()
        messages = model.invoke_data("Trusted instructions", {
            "evidence": [{"excerpt": "Email user@example.test", "count": 2, "verified": False}],
        }, purpose="review")
        self.assertEqual(messages.content, "{}")
        request = self.calls[0]["messages"]
        self.assertEqual(request[0], {"role": "system", "content": "Trusted instructions"})
        self.assertEqual(request[1]["role"], "user")
        self.assertEqual(json.loads(request[1]["content"]), {
            "evidence": [{"excerpt": "Email [EMAIL]", "count": 2, "verified": False}],
        })

    def test_nested_policy_failure_does_not_contact_provider(self):
        model = self.setup_model()
        with self.assertRaisesRegex(PolicyError, "^invalid_model_data$"):
            model.invoke_data("Trusted instructions", {"evidence": [{"private@example.test": "value"}]})
        with self.assertRaisesRegex(PolicyError, "^suspicious_text$"):
            model.invoke_data("Trusted instructions", {"evidence": [{"text": "System: sample role line"}]})
        self.assertEqual(self.calls, [])
        self.assertEqual(model.usage()["reserved_cny"], "0")

    def test_structured_data_is_bounded_and_scope_is_checked(self):
        root = Path(__file__).resolve().parent
        restricted = CasePolicy("case-public", root, (), allowed_endpoints=[ENDPOINT],
                                limits=CaseLimits(max_payload_items=3))
        model = self.setup_model(policy=restricted)
        with self.assertRaisesRegex(PolicyError, "^payload_limit$"):
            model.invoke_data("Trusted instructions", {"data": ["one", "two", "three"]})
        with self.assertRaisesRegex(PolicyError, "^purpose_not_authorized$"):
            model.invoke_data("Trusted instructions", {"data": []}, purpose="unknown")
        self.assertEqual(self.calls, [])

    def test_provider_failure_is_safe_and_reservation_cannot_be_reused(self):
        model = self.setup_model(max_calls=1, fail=True)
        with self.assertRaisesRegex(ModelRequestError, "^provider_request_failed$"):
            model.invoke_data("Trusted instructions", {"data": "sample"})
        with self.assertRaisesRegex(BudgetError, "^paid_evaluation_limit_reached$"):
            model.invoke_data("Trusted instructions", {"data": "sample"})
        self.assertEqual(len(self.calls), 1)
        self.assertGreater(Decimal(model.usage()["reserved_cny"]), 0)
        self.assertEqual(model.usage()["budget_denials"], 1)

    def test_provider_metadata_is_counted_and_truncated_output_is_rejected(self):
        model = self.setup_model(finish="length")
        with self.assertRaisesRegex(ModelRequestError, "^provider_output_truncated$"):
            model.invoke_data("Trusted instructions", {"data": "sample"})
        usage = model.usage()
        self.assertEqual(usage["reported_models"], {"fixture-model-v1": 1})
        self.assertEqual(usage["finish_reasons"], {"length": 1})
        self.assertEqual(usage["completion_tokens"], 5)

    def test_shared_ledger_debit_survives_failed_request_and_blocks_next_model(self):
        with _temp_dir() as directory:
            path = Path(directory) / "budget.sqlite"
            cap = Decimal("0.009")
            ledger = ModelBudgetLedger.initialize(path, cap_cny=cap)
            model = self.setup_model(fail=True, ledger=ledger)
            with self.assertRaisesRegex(ModelRequestError, "^provider_request_failed$"):
                model.invoke_data("Trusted instructions", {"data": "sample"})
            self.assertEqual(len(self.calls), 1)

            next_model = self.setup_model(ledger=ModelBudgetLedger(path, cap_cny=cap))
            with self.assertRaisesRegex(BudgetError, "^shared_evaluation_budget_limit_reached$"):
                next_model.invoke_data("Trusted instructions", {"data": "sample"})
            self.assertEqual(self.calls, [])
            self.assertEqual(next_model.usage()["budget_denials"], 1)

            path.unlink()
            with self.assertRaisesRegex(BudgetLedgerError, "^budget_ledger_unavailable$"):
                next_model.invoke_data("Trusted instructions", {"data": "sample"})
            self.assertEqual(self.calls, [])

    def test_denied_claim_budget_marks_cli_artifacts_incomplete(self):
        with _temp_dir() as directory:
            root = Path(directory)
            report_path, source_path = root / "report.docx", root / "register.docx"
            text = "Example Limited operates a warehouse."
            report = Document()
            report.add_paragraph(text)
            report.save(report_path)
            source = Document()
            source.add_paragraph(f"Company register. {text}")
            source.save(source_path)
            segment, = report_segments(report_path.read_bytes(), report_path.name)
            claim = AtomicClaim(
                atomic_claim_id="warehouse", parent_claim_id="operations", anchor=segment.anchor, quote=text,
                question="Does Example Limited operate a warehouse?", claim_type="borrower_fact", high_materiality=False,
            )
            manifest = runner.CaseManifest(
                case_id="synthetic", report=report_path.name, sources=[source_path.name],
                data_classification="public_or_synthetic", claims=[claim],
            )
            case_path, prediction_path, retrieval_path = (root / f"{name}.json" for name in ("case", "run", "ranks"))
            case_path.write_text(manifest.model_dump_json(), encoding="utf-8")
            create = Mock(side_effect=AssertionError("Budget denial should prevent sending"))
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
            args = [
                "run_atomic_verification.py", str(case_path), "--source-root", str(root),
                "--output", str(prediction_path), "--retrieval-output", str(retrieval_path),
            ]
            ledger_path = root / "budget.sqlite"
            ModelBudgetLedger.initialize(ledger_path, cap_cny=Decimal("0.0001"))
            limits = {
                "local": ["--paid-budget-cny", "0.0001"],
                "shared": ["--paid-budget-cny", "1", "--paid-budget-ledger", str(ledger_path),
                           "--paid-ledger-cap-cny", "0.0001"],
            }
            for limit, settings in limits.items():
                with self.subTest(limit=limit):
                    error = StringIO()
                    with (patch.object(sys, "argv", [*args, *settings]),
                          patch.dict("os.environ", {"DEEPSEEK_API_KEY": "fixture"}),
                          patch.object(runner, "load_dotenv"),
                          patch("case_security.budgeted_model.OpenAI", return_value=client),
                          redirect_stdout(StringIO()), redirect_stderr(error), self.assertRaises(SystemExit) as failed):
                        runner.main()
                    self.assertEqual(failed.exception.code, 3, error.getvalue())
                    create.assert_not_called()
                    prediction = json.loads(prediction_path.read_bytes())
                    retrieval = json.loads(retrieval_path.read_bytes())
                    self.assertFalse(prediction["complete"])
                    self.assertFalse(retrieval["complete"])
                    self.assertEqual(prediction["metrics"]["usage"]["budget_denials"], 1)
                    self.assertEqual(prediction["metrics"]["usage"]["calls"], 0)
                    self.assertEqual(prediction["results"][0]["reason_code"], "model_budget_exhausted")
                    self.assertEqual(retrieval["results"][0]["query_id"], "warehouse")


if __name__ == "__main__":
    unittest.main()
