"""Mocked transport tests for the grounded OpenAI-compatible provider."""
from __future__ import annotations

import json
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from app.assistant.provider import (
    ProviderError,
    explain_result,
    provider_status,
    resolve_settings,
)
from app.assistant.services import analyze_with_provider


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit):
        return json.dumps(self.payload).encode()


def provider_payload(explanation="This result sums the selected revenue values."):
    return {"choices": [{"message": {"content": json.dumps({"explanation": explanation})}}]}


ENV = {
    "LLM_PROVIDER": "openai_compatible",
    "LLM_MODEL": "test-model",
    "LLM_API_KEY": "test-only-secret-key",
    "LLM_TIMEOUT_SECONDS": "4",
}


class ProviderConfigurationTests(unittest.TestCase):
    def test_no_provider_and_missing_key_report_local_mode(self):
        self.assertFalse(provider_status(env={})["available"])
        status = provider_status(env={"LLM_PROVIDER": "openai"})
        self.assertFalse(status["available"])
        self.assertIn("needs an API key", status["message"])
        self.assertNotIn("api_key", status)

    def test_provider_model_timeout_and_key_are_environment_configured(self):
        settings = resolve_settings(ENV)
        self.assertEqual(settings.name, "openai_compatible")
        self.assertEqual(settings.model, "test-model")
        self.assertEqual(settings.timeout, 4)
        self.assertEqual(settings.api_key, "test-only-secret-key")
        self.assertNotIn("test-only-secret-key", json.dumps(provider_status(ENV)))

    def test_unsafe_endpoint_and_invalid_timeout_are_rejected(self):
        endpoint = resolve_settings({**ENV, "LLM_BASE_URL": "http://external.example/v1"})
        self.assertEqual(endpoint.issue, "invalid_endpoint")
        timeout = resolve_settings({**ENV, "LLM_TIMEOUT_SECONDS": "900"})
        self.assertEqual(timeout.issue, "invalid_timeout")


class ProviderRequestTests(unittest.TestCase):
    def test_mocked_provider_success_is_bounded_and_contains_no_dataset_rows(self):
        opener = Mock(return_value=FakeResponse(provider_payload()))
        explanation = explain_result(
            "What is total revenue?",
            [{"name": "Revenue", "dtype": "float64"}],
            {"intent": "total", "answer": "Calculated total revenue: 42.00.",
             "facts": [{"label": "Total revenue", "value": 42.0}]},
            env=ENV,
            opener=opener,
        )
        self.assertIn("sums", explanation)
        request = opener.call_args.args[0]
        kwargs = opener.call_args.kwargs
        self.assertEqual(kwargs["timeout"], 4)
        self.assertEqual(request.get_header("Authorization"), "Bearer test-only-secret-key")
        body = json.loads(request.data)
        self.assertEqual(body["model"], "test-model")
        self.assertNotIn("customer@example.com", request.data.decode())
        self.assertNotIn("test-only-secret-key", request.data.decode())

    def test_timeout_and_invalid_provider_response_raise_safe_errors(self):
        timeout = Mock(side_effect=TimeoutError("sensitive transport detail"))
        with self.assertRaisesRegex(ProviderError, "temporarily unavailable") as caught:
            explain_result("question", [], {"answer": "fact"}, env=ENV, opener=timeout)
        self.assertNotIn("sensitive transport detail", str(caught.exception))

        invalid = Mock(return_value=FakeResponse({"choices": []}))
        with self.assertRaisesRegex(ProviderError, "unusable explanation"):
            explain_result("question", [], {"answer": "fact"}, env=ENV, opener=invalid)

        fabricated_number = Mock(return_value=FakeResponse(
            provider_payload("Revenue was certainly 999 and increasing.")))
        with self.assertRaises(ProviderError):
            explain_result("question", [], {"answer": "fact"}, env=ENV,
                           opener=fabricated_number)


class AssistantProviderFallbackTests(unittest.TestCase):
    def setUp(self):
        self.frame = pd.DataFrame({
            "Revenue": [10.0, 20.0],
            "Customer": ["private-customer-a", "private-customer-b"],
            "Email": ["a@example.invalid", "b@example.invalid"],
        })

    def test_local_answer_survives_missing_provider_and_provider_failure(self):
        local = analyze_with_provider(self.frame, "Orders", "What is total revenue?", env={})
        self.assertEqual(local["mode"], "local")
        self.assertIn("30.00", local["answer"])
        self.assertIn("Local Analytical Fallback", local["provider_message"])

        failed = analyze_with_provider(
            self.frame, "Orders", "What is total revenue?", env=ENV,
            provider_call=Mock(side_effect=ProviderError("hidden details")),
        )
        self.assertEqual(failed["mode"], "local")
        self.assertIn("retry", failed["provider_message"])
        self.assertNotIn("hidden details", failed["provider_message"])

    def test_successful_provider_only_adds_explanation_to_calculated_answer(self):
        provider = Mock(return_value="The total adds the selected revenue values.")
        result = analyze_with_provider(
            self.frame, "Orders", "What is total revenue?", env=ENV,
            provider_call=provider,
        )
        self.assertEqual(result["mode"], "llm")
        self.assertIn("30.00", result["answer"])
        self.assertEqual(result["explanation"], "The total adds the selected revenue values.")
        self.assertEqual(
            [column["name"] for column in provider.call_args.args[1]],
            ["Revenue", "Customer", "Email"],
        )
        self.assertEqual(provider.call_args.args[1][0]["dtype"], "float64")

    def test_customer_queries_stay_local_and_do_not_call_provider(self):
        provider = Mock()
        result = analyze_with_provider(
            self.frame, "Orders", "Which customer has the highest sales?",
            env=ENV, provider_call=provider,
        )
        self.assertEqual(result["mode"], "local")
        self.assertIn("customer-level", result["provider_message"])
        provider.assert_not_called()

    def test_personal_values_are_redacted_from_provider_question_and_answer(self):
        captured = {}

        def capture(question, _schema, evidence, _context, **_kwargs):
            captured["question"] = question
            captured["answer"] = evidence["answer"]
            return "This result is a locally computed total."

        result = analyze_with_provider(
            self.frame, "Orders", "What is total revenue for a@example.invalid?",
            env=ENV, provider_call=capture,
        )
        self.assertEqual(result["mode"], "llm")
        self.assertNotIn("a@example.invalid", captured["question"])
        self.assertNotIn("a@example.invalid", captured["answer"])

        result = analyze_with_provider(
            self.frame, "Orders", "What is total revenue? my API key is highly-secret-value",
            env=ENV, provider_call=capture,
        )
        self.assertEqual(result["mode"], "llm")
        self.assertNotIn("highly-secret-value", captured["question"])


if __name__ == "__main__":
    unittest.main()
