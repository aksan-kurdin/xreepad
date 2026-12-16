from __future__ import annotations

import json
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


_DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
_DEFAULT_REQUEST_TIMEOUT_SECONDS = 300
_OLLAMA_KEEP_ALIVE = "10m"
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class TextGenerationProvider(Protocol):
    def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Generate text from prompts without exposing provider details."""
        ...


class LocalModelProviderError(RuntimeError):
    """Raised when a local model provider cannot serve a request."""


class OllamaProvider:
    def __init__(
        self,
        model: str | None = None,
        *,
        base_url: str = _DEFAULT_OLLAMA_URL,
        timeout_seconds: float = _DEFAULT_REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self.model = model.strip() if model is not None else ""
        if model is not None and not self.model:
            raise ValueError("An installed Ollama model name is required")
        if timeout_seconds <= 0:
            raise ValueError("Provider timeout must be greater than zero")
        self.base_url = self._validate_local_url(base_url)
        self.timeout_seconds = timeout_seconds

    def list_models(self) -> list[str]:
        response = self._request_json("GET", "/api/tags")
        models = response.get("models")
        if not isinstance(models, list):
            raise LocalModelProviderError(
                "Ollama returned an invalid model list."
            )

        model_names = []
        for item in models:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise LocalModelProviderError(
                    "Ollama returned a model entry without a valid name."
                )
            model_name = item["name"].strip()
            if not model_name:
                raise LocalModelProviderError(
                    "Ollama returned a model entry with an empty name."
                )
            model_names.append(model_name)
        return model_names

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        if not self.model:
            raise ValueError("Select an installed Ollama model before generating")
        if not user_prompt.strip():
            raise ValueError("A user prompt is required")

        messages = []
        if system_prompt.strip():
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_prompt})
        response = self._request_json(
            "POST",
            "/api/chat",
            {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "keep_alive": _OLLAMA_KEEP_ALIVE,
            },
        )
        message = response.get("message")
        if not isinstance(message, dict):
            raise LocalModelProviderError(
                "Ollama returned a response without a message."
            )
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise LocalModelProviderError(
                "Ollama returned an empty or invalid response."
            )
        return content.strip()

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
    ) -> dict[str, object]:
        data = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else None
        )
        headers = {"Content-Type": "application/json"} if data is not None else {}
        request = Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                response_data = response.read(_MAX_RESPONSE_BYTES + 1)
        except HTTPError as error:
            try:
                detail = error.read(4096).decode("utf-8", errors="replace").strip()
            finally:
                error.close()
            message = f"Ollama returned HTTP {error.code}."
            if detail:
                message = f"{message} {detail}"
            raise LocalModelProviderError(message) from error
        except (URLError, TimeoutError, OSError) as error:
            raise LocalModelProviderError(
                f"Could not reach local Ollama at {self.base_url}: {error}"
            ) from error

        if len(response_data) > _MAX_RESPONSE_BYTES:
            raise LocalModelProviderError(
                "Ollama response exceeded the 4 MiB limit."
            )
        try:
            decoded = json.loads(response_data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise LocalModelProviderError(
                "Ollama returned invalid JSON."
            ) from error
        if not isinstance(decoded, dict):
            raise LocalModelProviderError(
                "Ollama returned an unexpected response format."
            )
        provider_error = decoded.get("error")
        if isinstance(provider_error, str) and provider_error.strip():
            raise LocalModelProviderError(f"Ollama error: {provider_error}")
        return decoded

    @staticmethod
    def _validate_local_url(base_url: str) -> str:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "Ollama URL must use localhost or a loopback IP address."
            )
        try:
            parsed.port
        except ValueError as error:
            raise ValueError("Ollama URL contains an invalid port") from error
        return f"{parsed.scheme}://{parsed.netloc}"
