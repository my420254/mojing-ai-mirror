"""Reflection LM wrappers for observability during GEPA runs."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any


class _ReflectionLogger:
    """Shared logging helpers for reflection LM wrappers."""

    _CHARS_PER_TOKEN = 4

    def __init__(self, model: str, run_dir: Path) -> None:
        self.model = model
        self.run_dir = Path(run_dir)
        self.log_path = self.run_dir / "reflection_calls.jsonl"
        self._counter = 0
        self._counter_lock = threading.Lock()
        self._usage_lock = threading.Lock()
        self._total_cost = 0.0
        self._total_tokens_in = 0
        self._total_tokens_out = 0

    @property
    def total_cost(self) -> float:
        return self._total_cost

    @property
    def total_tokens_in(self) -> int:
        return self._total_tokens_in

    @property
    def total_tokens_out(self) -> int:
        return self._total_tokens_out

    def _next_call_id(self) -> int:
        with self._counter_lock:
            self._counter += 1
            return self._counter

    def _append_log(self, payload: dict[str, Any]) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def _record_usage(self, tokens_in: int, tokens_out: int, cost: float = 0.0) -> None:
        with self._usage_lock:
            self._total_tokens_in += max(0, int(tokens_in))
            self._total_tokens_out += max(0, int(tokens_out))
            self._total_cost += float(cost)

    def _estimate_tokens(self, text: str) -> int:
        return max(1, len(text) // self._CHARS_PER_TOKEN)

    @staticmethod
    def _prompt_text(prompt: str | list[dict[str, Any]]) -> str:
        if isinstance(prompt, str):
            return prompt
        return json.dumps(prompt, ensure_ascii=False, default=str)


class LoggedReflectionLM(_ReflectionLogger):
    """Wrap a GEPA LiteLLM LM and persist per-call diagnostics."""

    def __init__(self, model: str, run_dir: Path, **kwargs: Any) -> None:
        from gepa.lm import LM

        super().__init__(model=model, run_dir=run_dir)
        self._lm = LM(model, **kwargs)

    @property
    def total_cost(self) -> float:
        return self._lm.total_cost

    @property
    def total_tokens_in(self) -> int:
        return self._lm.total_tokens_in

    @property
    def total_tokens_out(self) -> int:
        return self._lm.total_tokens_out

    def __call__(self, prompt: str | list[dict[str, Any]]) -> str:
        call_id = self._next_call_id()
        started_at = time.time()
        prompt_text = self._prompt_text(prompt)
        prompt_preview = prompt_text[:500]
        self._append_log(
            {
                "event": "start",
                "call_id": call_id,
                "model": self.model,
                "started_at": started_at,
                "prompt_chars": len(prompt_text),
                "prompt_preview": prompt_preview,
            }
        )
        try:
            result = self._lm(prompt)
        except Exception as exc:
            finished_at = time.time()
            self._append_log(
                {
                    "event": "error",
                    "call_id": call_id,
                    "model": self.model,
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "duration_ms": int((finished_at - started_at) * 1000),
                    "error": repr(exc),
                }
            )
            raise

        finished_at = time.time()
        self._append_log(
            {
                "event": "end",
                "call_id": call_id,
                "model": self.model,
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_ms": int((finished_at - started_at) * 1000),
                "output_chars": len(result),
                "output_preview": result[:500],
                "total_cost": self.total_cost,
                "total_tokens_in": self.total_tokens_in,
                "total_tokens_out": self.total_tokens_out,
            }
        )
        return result


class KimiStreamingReflectionLM(_ReflectionLogger):
    """Use Kimi's OpenAI-compatible streaming API for GEPA reflection."""

    def __init__(
        self,
        model: str,
        run_dir: Path,
        *,
        api_key: str,
        api_base: str = "https://api.moonshot.ai/v1",
        max_tokens: int = 4096,
        timeout: float | None = None,
        thinking_type: str | None = "disabled",
        include_usage: bool = True,
        extra_body: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        from openai import OpenAI

        super().__init__(model=model, run_dir=run_dir)
        self.api_base = api_base
        self.max_tokens = int(max_tokens)
        self.timeout = timeout
        self.thinking_type = thinking_type
        self.include_usage = include_usage
        self.extra_body = dict(extra_body or {})
        self.request_kwargs = {key: value for key, value in kwargs.items() if value is not None}
        self._client = OpenAI(api_key=api_key, base_url=api_base)

    def __call__(self, prompt: str | list[dict[str, Any]]) -> str:
        call_id = self._next_call_id()
        started_at = time.time()
        prompt_text = self._prompt_text(prompt)
        messages = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt

        self._append_log(
            {
                "event": "start",
                "call_id": call_id,
                "model": self.model,
                "transport": "openai_stream",
                "started_at": started_at,
                "prompt_chars": len(prompt_text),
                "prompt_preview": prompt_text[:500],
                "settings": {
                    "api_base": self.api_base,
                    "max_tokens": self.max_tokens,
                    "timeout": self.timeout,
                    "thinking_type": self.thinking_type,
                    "include_usage": self.include_usage,
                },
            }
        )

        request: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "max_tokens": self.max_tokens,
        }
        if self.timeout is not None:
            request["timeout"] = self.timeout
        if self.include_usage:
            request["stream_options"] = {"include_usage": True}

        extra_body = dict(self.extra_body)
        if self.thinking_type:
            extra_body.setdefault("thinking", {"type": self.thinking_type})
        if extra_body:
            request["extra_body"] = extra_body

        request.update(self.request_kwargs)

        stream = None
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        finish_reasons: list[str] = []
        prompt_tokens = 0
        completion_tokens = 0

        try:
            stream = self._client.chat.completions.create(**request)
            for chunk in stream:
                usage = getattr(chunk, "usage", None)
                if usage is not None:
                    prompt_tokens = max(prompt_tokens, int(getattr(usage, "prompt_tokens", 0) or 0))
                    completion_tokens = max(completion_tokens, int(getattr(usage, "completion_tokens", 0) or 0))

                for choice in list(getattr(chunk, "choices", None) or []):
                    finish_reason = getattr(choice, "finish_reason", None)
                    if finish_reason:
                        finish_reasons.append(str(finish_reason))

                    delta = getattr(choice, "delta", None)
                    if delta is None:
                        continue

                    content = getattr(delta, "content", None)
                    if content:
                        if isinstance(content, str):
                            content_parts.append(content)
                        else:
                            for item in content:
                                text = getattr(item, "text", None) or item.get("text")
                                if text:
                                    content_parts.append(str(text))

                    reasoning = getattr(delta, "reasoning_content", None)
                    if reasoning:
                        if isinstance(reasoning, str):
                            reasoning_parts.append(reasoning)
                        else:
                            for item in reasoning:
                                text = getattr(item, "text", None) or item.get("text")
                                if text:
                                    reasoning_parts.append(str(text))

            result = "".join(content_parts).strip()
            if prompt_tokens <= 0:
                prompt_tokens = self._estimate_tokens(prompt_text)
            if completion_tokens <= 0:
                completion_tokens = self._estimate_tokens(result or "".join(reasoning_parts))
            self._record_usage(prompt_tokens, completion_tokens)

            if not result:
                raise RuntimeError(
                    "Kimi reflection stream completed without assistant content. "
                    "Try checking thinking settings or increasing max_tokens."
                )

            finished_at = time.time()
            self._append_log(
                {
                    "event": "end",
                    "call_id": call_id,
                    "model": self.model,
                    "transport": "openai_stream",
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "duration_ms": int((finished_at - started_at) * 1000),
                    "output_chars": len(result),
                    "output_preview": result[:500],
                    "reasoning_chars": len("".join(reasoning_parts)),
                    "finish_reasons": finish_reasons,
                    "total_cost": self.total_cost,
                    "total_tokens_in": self.total_tokens_in,
                    "total_tokens_out": self.total_tokens_out,
                }
            )
            return result
        except Exception as exc:
            finished_at = time.time()
            partial_output = "".join(content_parts)
            self._append_log(
                {
                    "event": "error",
                    "call_id": call_id,
                    "model": self.model,
                    "transport": "openai_stream",
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "duration_ms": int((finished_at - started_at) * 1000),
                    "error": repr(exc),
                    "partial_output_chars": len(partial_output),
                    "reasoning_chars": len("".join(reasoning_parts)),
                    "finish_reasons": finish_reasons,
                }
            )
            raise
        finally:
            if stream is not None and hasattr(stream, "close"):
                stream.close()
