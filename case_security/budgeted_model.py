"""Explicit, bounded provider access for approved public evaluation cases."""

from decimal import Decimal
from types import SimpleNamespace

import httpx
from openai import OpenAI, OpenAIError


ENDPOINT = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-v4-flash"
INPUT_RATE = Decimal("2") / 1_000_000
OUTPUT_RATE = Decimal("8") / 1_000_000


class BudgetError(ValueError):
    pass


class ModelRequestError(RuntimeError):
    pass


class BudgetedModel:
    def __init__(self, policy, *, api_key: str, budget_cny: Decimal, max_calls: int = 12,
                 max_output_tokens: int = 600, client=None):
        if not budget_cny.is_finite() or not 0 < budget_cny <= 15 or max_calls < 1 or max_output_tokens < 1:
            raise ValueError("Expected bounded paid evaluation settings")
        self.policy = policy
        self.client = client or OpenAI(
            api_key=api_key, base_url="https://api.deepseek.com", max_retries=0, timeout=40.0,
            http_client=httpx.Client(follow_redirects=False, trust_env=False),
        )
        self.budget_cny = budget_cny
        self.max_calls = max_calls
        self.max_output_tokens = max_output_tokens
        self.calls = 0
        self.prompt_tokens = self.completion_tokens = 0
        self.reserved_cny = Decimal(0)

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
            raise BudgetError("paid_evaluation_limit_reached")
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
        if not response.choices or not isinstance(response.choices[0].message.content, str):
            raise ModelRequestError("provider_response_invalid")
        return SimpleNamespace(content=response.choices[0].message.content)

    def usage(self):
        return {
            "model": MODEL, "calls": self.calls, "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "list_price_cny": str(self.prompt_tokens * INPUT_RATE + self.completion_tokens * OUTPUT_RATE),
            "reserved_cny": str(self.reserved_cny), "budget_cny": str(self.budget_cny),
        }
