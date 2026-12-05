"""Explicit, bounded provider access for approved public evaluation cases."""

from collections import Counter
from decimal import Decimal
import re
from types import SimpleNamespace

import httpx
from openai import OpenAI, OpenAIError

from case_security.model_budget_ledger import MAX_BUDGET_CNY


ENDPOINT = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-v4-flash"
INPUT_RATE = Decimal("2") / 1_000_000
OUTPUT_RATE = Decimal("8") / 1_000_000
FINISH_REASONS = {"stop", "length", "content_filter", "tool_calls", "insufficient_system_resource"}


class BudgetError(ValueError):
    pass


class ModelRequestError(RuntimeError):
    pass


class BudgetedModel:
    def __init__(self, policy, *, api_key: str, budget_cny: Decimal, max_calls: int = 12,
                 max_output_tokens: int = 600, client=None, ledger=None):
        if not budget_cny.is_finite() or not 0 < budget_cny <= MAX_BUDGET_CNY or max_calls < 1 or max_output_tokens < 1:
            raise ValueError("Expected bounded paid evaluation settings")
        self.policy = policy
        self.client = client or OpenAI(
            api_key=api_key, base_url="https://api.deepseek.com", max_retries=0, timeout=40.0,
            http_client=httpx.Client(follow_redirects=False, trust_env=False),
        )
        self.budget_cny = budget_cny
        self.max_calls = max_calls
        self.max_output_tokens = max_output_tokens
        self.ledger = ledger
        self.calls = 0
        self.budget_denials = 0
        self.prompt_tokens = self.completion_tokens = 0
        self.reserved_cny = Decimal(0)
        self.reported_models = Counter()
        self.finish_reasons = Counter()

    def invoke(self, prompt):
        reviewed = self.policy.review_text(prompt)
        approved, = self.policy.approve_model_payload(ENDPOINT, "verification", [reviewed])["texts"]
        return self._send([{"role": "user", "content": approved}])

    def invoke_data(self, instructions, data, *, purpose="verification"):
        if not isinstance(instructions, str) or not instructions.strip() or len(instructions) > 20_000:
            raise ValueError("Invalid trusted model instructions")
        approved = self.policy.approve_model_data(ENDPOINT, purpose, data)
        return self._send([
            {"role": "system", "content": instructions},
            {"role": "user", "content": approved},
        ])

    def _send(self, messages):
        # Reserve one token per UTF-8 byte plus chat framing; failed calls also consume reservation.
        input_bytes = sum(len(message["content"].encode("utf-8")) for message in messages)
        reservation = (input_bytes + 256) * INPUT_RATE + self.max_output_tokens * OUTPUT_RATE
        if self.calls >= self.max_calls or self.reserved_cny + reservation > self.budget_cny:
            self.budget_denials += 1
            raise BudgetError("paid_evaluation_limit_reached")
        if self.ledger is not None and not self.ledger.reserve(reservation):
            self.budget_denials += 1
            raise BudgetError("shared_evaluation_budget_limit_reached")
        self.calls += 1
        self.reserved_cny += reservation
        try:
            response = self.client.chat.completions.create(
                model=MODEL, messages=messages, temperature=0,
                max_tokens=self.max_output_tokens, response_format={"type": "json_object"},
                extra_body={"thinking": {"type": "disabled"}},
            )
        except (OpenAIError, httpx.HTTPError):
            raise ModelRequestError("provider_request_failed") from None
        if response.usage:
            self.prompt_tokens += response.usage.prompt_tokens
            self.completion_tokens += response.usage.completion_tokens
        reported_model = getattr(response, "model", None)
        if isinstance(reported_model, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", reported_model):
            self.reported_models[reported_model] += 1
        if not response.choices:
            raise ModelRequestError("provider_response_invalid")
        choice = response.choices[0]
        finish = getattr(choice, "finish_reason", None)
        self.finish_reasons[finish if isinstance(finish, str) and finish in FINISH_REASONS else "other"] += 1
        if finish == "length":
            raise ModelRequestError("provider_output_truncated")
        if finish in {"content_filter", "tool_calls", "insufficient_system_resource"}:
            raise ModelRequestError("provider_response_incomplete")
        if not isinstance(choice.message.content, str):
            raise ModelRequestError("provider_response_invalid")
        return SimpleNamespace(content=choice.message.content)

    def usage(self):
        return {
            "model": MODEL, "calls": self.calls, "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "list_price_cny": str(self.prompt_tokens * INPUT_RATE + self.completion_tokens * OUTPUT_RATE),
            "reserved_cny": str(self.reserved_cny), "budget_cny": str(self.budget_cny),
            "budget_denials": self.budget_denials,
            "reported_models": dict(self.reported_models), "finish_reasons": dict(self.finish_reasons),
        }
