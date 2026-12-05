import json
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx

from case_security import CaseLimits, CasePolicy, PolicyError
from case_security.budgeted_model import ENDPOINT, BudgetError, BudgetedModel, ModelRequestError


class BudgetedModelTests(unittest.TestCase):
    def setup_model(self, *, policy=None, max_calls=2, fail=False, finish="stop"):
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
        return BudgetedModel(policy, api_key="fixture", budget_cny=Decimal(1), max_calls=max_calls, client=client)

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

    def test_provider_metadata_is_counted_and_truncated_output_is_rejected(self):
        model = self.setup_model(finish="length")
        with self.assertRaisesRegex(ModelRequestError, "^provider_output_truncated$"):
            model.invoke_data("Trusted instructions", {"data": "sample"})
        usage = model.usage()
        self.assertEqual(usage["reported_models"], {"fixture-model-v1": 1})
        self.assertEqual(usage["finish_reasons"], {"length": 1})
        self.assertEqual(usage["completion_tokens"], 5)


if __name__ == "__main__":
    unittest.main()
