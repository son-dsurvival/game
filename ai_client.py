"""Provider-agnostic AI model caller with JSON request/response logging.

The caller uses the OpenAI-compatible chat completions API. That includes
OpenAI, DeepSeek, Ollama, LM Studio, llama.cpp servers, and other compatible
local or hosted runtimes.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI


_PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(_PROJECT_ROOT / ".env")

_LOG_LOCK = threading.Lock()


class AIConfigurationError(ValueError):
    """Raised when the AI provider configuration is incomplete or invalid."""


class AIClient:
    """Call a configured cloud or local model through one interface."""

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.env = dict(os.environ if env is None else env)
        self.provider = self._provider()
        self.model = self._model()
        self.base_url = self._base_url()
        self.api_key = self._api_key()
        self.log_file = self._log_file()
        self.last_call_id: str | None = None

        # Local OpenAI-compatible servers generally ignore the API key, but the
        # SDK still requires a non-empty value.
        sdk_key = self.api_key or "local-model"
        self.client = OpenAI(
            api_key=sdk_key,
            base_url=self.base_url,
            timeout=self._timeout(),
        )

    def call(
        self,
        instruction_prompt: str | None,
        user_prompt: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """Send an instruction and user prompt, logging success or failure.

        Args:
            instruction_prompt: Optional system/instruction message.
            user_prompt: The user's message. It must not be empty.
            model: Optional per-call model override.
            temperature: Optional per-call temperature override.
            max_tokens: Optional per-call output token limit.
        """
        if not isinstance(user_prompt, str) or not user_prompt.strip():
            raise ValueError("user_prompt must be a non-empty string")
        if instruction_prompt is not None and not isinstance(instruction_prompt, str):
            raise ValueError("instruction_prompt must be a string or None")

        effective_instruction = instruction_prompt
        if effective_instruction is None:
            effective_instruction = self.env.get("AI_DEFAULT_INSTRUCTION")

        selected_model = model or self.model
        messages: list[dict[str, str]] = []
        if effective_instruction and effective_instruction.strip():
            messages.append({"role": "system", "content": effective_instruction})
        messages.append({"role": "user", "content": user_prompt})

        request = {
            "instruction_prompt": effective_instruction,
            "user_prompt": user_prompt,
        }
        record: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "provider": self.provider,
            "base_url": self.base_url,
            "model": selected_model,
            "input": request,
            "response": None,
            "error": None,
            "duration_ms": None,
        }
        self.last_call_id = record["id"]

        started = time.perf_counter()
        try:
            parameters: dict[str, Any] = {
                "model": selected_model,
                "messages": messages,
            }
            if temperature is not None:
                parameters["temperature"] = temperature
            if max_tokens is not None:
                parameters["max_tokens"] = max_tokens

            completion = self.client.chat.completions.create(**parameters)
            response = completion.choices[0].message.content or ""
            record["response"] = response
            return response
        except Exception as exc:
            record["error"] = {
                "type": type(exc).__name__,
                "message": str(exc),
            }
            raise
        finally:
            record["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
            self._write_log(record)

    def _provider(self) -> str:
        configured = self.env.get("AI_PROVIDER", "").strip().lower()
        if configured:
            return configured

        # Backwards-compatible inference for the current project's .env.
        base_url = self.env.get("BASE_URL", "").lower()
        if "deepseek" in base_url or self.env.get("API_KEY", "").startswith("sk-"):
            return "deepseek"
        if "11434" in base_url:
            return "ollama"
        if "1234" in base_url:
            return "lmstudio"
        return "openai"

    def _provider_suffix(self) -> str:
        return self.provider.upper().replace("-", "_").replace(".", "_")

    def _model(self) -> str:
        suffix = self._provider_suffix()
        candidates = [
            self.env.get(f"AI_MODEL_{suffix}"),
            self.env.get(f"{suffix}_MODEL"),
            self.env.get("AI_MODEL"),
            self.env.get("MODEL"),
        ]
        for candidate in candidates:
            if candidate and candidate.strip():
                return candidate.strip()

        defaults = {
            "openai": "gpt-4o-mini",
            "deepseek": "deepseek-chat",
            "ollama": "llama3.1",
            "lmstudio": "local-model",
            "llama.cpp": "local-model",
            "llamacpp": "local-model",
        }
        return defaults.get(self.provider, "local-model")

    def _base_url(self) -> str:
        suffix = self._provider_suffix()
        configured = (
            self.env.get(f"AI_BASE_URL_{suffix}")
            or self.env.get(f"{suffix}_BASE_URL")
            or self.env.get("AI_BASE_URL")
            or self.env.get("BASE_URL")
        )
        if configured and configured.strip():
            return configured.strip().rstrip("/")

        defaults = {
            "openai": "https://api.openai.com/v1",
            "deepseek": "https://api.deepseek.com",
            "ollama": "http://localhost:11434/v1",
            "lmstudio": "http://localhost:1234/v1",
            "llama.cpp": "http://localhost:8080/v1",
            "llamacpp": "http://localhost:8080/v1",
        }
        try:
            return defaults[self.provider]
        except KeyError as exc:
            raise AIConfigurationError(
                f"Unknown provider '{self.provider}'. Set AI_BASE_URL for a custom OpenAI-compatible server."
            ) from exc

    def _api_key(self) -> str:
        suffix = self._provider_suffix()
        return (
            self.env.get(f"AI_API_KEY_{suffix}")
            or self.env.get(f"{suffix}_API_KEY")
            or self.env.get("AI_API_KEY")
            or self.env.get("API_KEY")
            or ""
        ).strip()

    def _timeout(self) -> float:
        configured = self.env.get("AI_TIMEOUT_SECONDS", "120")
        try:
            timeout = float(configured)
        except ValueError as exc:
            raise AIConfigurationError("AI_TIMEOUT_SECONDS must be a number") from exc
        if timeout <= 0:
            raise AIConfigurationError("AI_TIMEOUT_SECONDS must be greater than zero")
        return timeout

    def _log_file(self) -> Path:
        configured = self.env.get("AI_LOG_FILE", "logs/ai_calls.json")
        path = Path(configured)
        return path if path.is_absolute() else _PROJECT_ROOT / path

    def _write_log(self, record: dict[str, Any]) -> None:
        """Append a record while keeping the log as one valid JSON array."""
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_LOCK:
            entries: list[dict[str, Any]]
            if self.log_file.exists():
                try:
                    content = self.log_file.read_text(encoding="utf-8").strip()
                    entries = json.loads(content) if content else []
                    if not isinstance(entries, list):
                        raise ValueError("log root is not an array")
                except (OSError, json.JSONDecodeError, ValueError) as exc:
                    raise RuntimeError(
                        f"Cannot append to AI log '{self.log_file}'; repair or remove the invalid file."
                    ) from exc
            else:
                entries = []

            entries.append(record)
            serialized = json.dumps(entries, indent=2, ensure_ascii=False) + "\n"
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=self.log_file.parent, delete=False
            ) as temporary:
                temporary.write(serialized)
                temporary_path = Path(temporary.name)
            try:
                os.replace(temporary_path, self.log_file)
            finally:
                if temporary_path.exists():
                    temporary_path.unlink()


def call_model(
    instruction_prompt: str | None,
    user_prompt: str,
    **kwargs: Any,
) -> str:
    """Convenience function for callers that do not need a persistent client."""
    return AIClient().call(instruction_prompt, user_prompt, **kwargs)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Call the AI model configured in .env")
    parser.add_argument("--instruction", default=None, help="System/instruction prompt")
    parser.add_argument("--prompt", required=True, help="User prompt")
    parser.add_argument("--model", default=None, help="Optional model override")
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--max-tokens", type=int, default=None)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    client = AIClient()
    print(
        client.call(
            args.instruction,
            args.prompt,
            model=args.model,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
        )
    )


if __name__ == "__main__":
    main()
