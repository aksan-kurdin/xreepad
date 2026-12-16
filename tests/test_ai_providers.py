import io
import json
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import MagicMock, patch

from xreepad.ai_providers import (
    LocalModelProviderError,
    OllamaProvider,
)


def _json_response(payload: object) -> MagicMock:
    response = MagicMock()
    response.read.return_value = json.dumps(payload).encode("utf-8")
    response.__enter__.return_value = response
    return response


class OllamaProviderTests(unittest.TestCase):
    def test_lists_models_without_a_generation_model_selected(self) -> None:
        provider = OllamaProvider()
        response = _json_response({"models": [{"name": "qwen3:4b"}]})

        with patch("xreepad.ai_providers.urlopen", return_value=response):
            models = provider.list_models()

        self.assertEqual(models, ["qwen3:4b"])
        with self.assertRaisesRegex(ValueError, "Select an installed Ollama model"):
            provider.generate("", "question")

    def test_lists_installed_models_from_local_ollama(self) -> None:
        provider = OllamaProvider("model-a")
        response = _json_response(
            {"models": [{"name": "model-a"}, {"name": "model-b:latest"}]}
        )

        with patch("xreepad.ai_providers.urlopen", return_value=response) as urlopen:
            models = provider.list_models()

        self.assertEqual(models, ["model-a", "model-b:latest"])
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/tags")
        self.assertEqual(request.get_method(), "GET")

    def test_generate_sends_non_streaming_chat_prompts(self) -> None:
        provider = OllamaProvider("model-a")
        response = _json_response({"message": {"content": "  A grounded answer.  "}})

        with patch("xreepad.ai_providers.urlopen", return_value=response) as urlopen:
            answer = provider.generate("Use sources.", "What does the report say?")

        self.assertEqual(answer, "A grounded answer.")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 300)
        self.assertEqual(
            json.loads(request.data),
            {
                "model": "model-a",
                "messages": [
                    {"role": "system", "content": "Use sources."},
                    {"role": "user", "content": "What does the report say?"},
                ],
                "stream": False,
                "keep_alive": "10m",
            },
        )

    def test_provider_errors_are_explicit_for_unavailable_or_bad_responses(self) -> None:
        provider = OllamaProvider("model-a")
        with patch(
            "xreepad.ai_providers.urlopen",
            side_effect=URLError("connection refused"),
        ):
            with self.assertRaisesRegex(
                LocalModelProviderError, "Could not reach local Ollama"
            ):
                provider.list_models()

        response = _json_response({"error": "model not found"})
        with patch("xreepad.ai_providers.urlopen", return_value=response):
            with self.assertRaisesRegex(
                LocalModelProviderError, "model not found"
            ):
                provider.generate("", "question")

        response = _json_response({"message": {"content": "  "}})
        with patch("xreepad.ai_providers.urlopen", return_value=response):
            with self.assertRaisesRegex(
                LocalModelProviderError, "empty or invalid response"
            ):
                provider.generate("", "question")

    def test_http_and_protocol_errors_are_reported(self) -> None:
        provider = OllamaProvider("model-a")
        http_error = HTTPError(
            "http://127.0.0.1:11434/api/tags",
            503,
            "Unavailable",
            {},
            io.BytesIO(b'{"error":"service unavailable"}'),
        )
        with patch("xreepad.ai_providers.urlopen", side_effect=http_error):
            with self.assertRaisesRegex(
                LocalModelProviderError, "HTTP 503.*service unavailable"
            ):
                provider.list_models()

        with patch(
            "xreepad.ai_providers.urlopen",
            return_value=_json_response({"unexpected": []}),
        ):
            with self.assertRaisesRegex(
                LocalModelProviderError, "invalid model list"
            ):
                provider.list_models()

    def test_rejects_empty_model_and_non_local_provider_urls(self) -> None:
        with self.assertRaisesRegex(ValueError, "model name is required"):
            OllamaProvider(" ")
        with self.assertRaisesRegex(ValueError, "localhost"):
            OllamaProvider("model-a", base_url="https://example.com")
        with self.assertRaisesRegex(ValueError, "timeout"):
            OllamaProvider("model-a", timeout_seconds=0)

    def test_rejects_empty_user_prompt(self) -> None:
        provider = OllamaProvider("model-a")

        with self.assertRaisesRegex(ValueError, "user prompt is required"):
            provider.generate("", "  ")
