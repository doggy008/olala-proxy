from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


USAGE_SOURCE_OPENAI_RESPONSE = "openai_response_usage"
USAGE_SOURCE_OPENAI_STREAM = "openai_stream_usage"
USAGE_SOURCE_OPENAI_CHAT_COMPLETION = "openai_chat_completion_usage"
USAGE_SOURCE_OPENAI_REQUEST_ESTIMATE = "openai_request_estimate"
USAGE_SOURCE_OLLAMA_CHAT = "ollama_chat_usage"


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    total_tokens: int | None = None
    token_usage_source: str | None = None
    output_text_delta: str | None = None

    def without_delta(self) -> dict[str, int | str | None]:
        return {
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "total_tokens": self.total_tokens,
            "token_usage_source": self.token_usage_source,
            "output_text_delta": self.output_text_delta,
        }


def empty_usage() -> dict[str, int | str | None]:
    return TokenUsage().without_delta()


def parse_non_stream_usage(response_body: bytes, request_body: bytes | None = None) -> TokenUsage:
    try:
        payload = json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _estimated_request_usage(request_body)
    usage = _extract_usage(payload)
    if usage is None:
        return _estimated_request_usage(request_body)
    return _with_request_estimate_if_empty(
        _usage_from_mapping(usage, USAGE_SOURCE_OPENAI_RESPONSE),
        request_body,
    )


def parse_ollama_chat_usage(response_body: bytes) -> TokenUsage:
    found_usage: TokenUsage | None = None

    try:
        payload = json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        for payload in _iter_stream_json_payloads(response_body.decode("utf-8", errors="replace")):
            usage = _ollama_usage_from_mapping(payload)
            if usage.token_usage_source is not None:
                found_usage = usage
        return found_usage or TokenUsage()

    if isinstance(payload, dict):
        return _ollama_usage_from_mapping(payload)
    return TokenUsage()


def parse_stream_usage(response_body: bytes, request_body: bytes | None = None) -> TokenUsage:
    text = response_body.decode("utf-8", errors="replace")
    found_usage: TokenUsage | None = None
    deltas: list[str] = []

    for payload in _iter_stream_json_payloads(text):
        if payload.get("type") == "response.output_text.delta":
            delta = payload.get("delta")
            if isinstance(delta, str):
                deltas.append(delta)

        usage = _extract_usage(payload)
        if usage is not None:
            found_usage = _usage_from_mapping(usage, USAGE_SOURCE_OPENAI_STREAM)

    delta_text = "".join(deltas) or None
    if found_usage is None:
        usage = _estimated_request_usage(request_body)
        return TokenUsage(
            input_tokens=usage.input_tokens,
            total_tokens=usage.total_tokens,
            token_usage_source=usage.token_usage_source,
            output_text_delta=delta_text,
        )
    found_usage = _with_request_estimate_if_empty(found_usage, request_body)
    return TokenUsage(
        input_tokens=found_usage.input_tokens,
        cached_input_tokens=found_usage.cached_input_tokens,
        output_tokens=found_usage.output_tokens,
        reasoning_tokens=found_usage.reasoning_tokens,
        total_tokens=found_usage.total_tokens,
        token_usage_source=found_usage.token_usage_source,
        output_text_delta=delta_text,
    )


def _iter_stream_json_payloads(text: str):
    for event in _iter_sse_events(text):
        data_lines: list[str] = []
        for line in event.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith(":"):
                continue
            if stripped.startswith("data:"):
                data_lines.append(stripped[5:].strip())
            elif stripped.startswith("{"):
                data_lines.append(stripped)
        if not data_lines:
            continue
        data = "\n".join(data_lines)
        if data == "[DONE]":
            continue
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            yield payload


def _iter_sse_events(text: str):
    if "\n\n" in text or "\r\n\r\n" in text:
        normalized = text.replace("\r\n", "\n")
        yield from normalized.split("\n\n")
        return
    yield from text.splitlines()


def _extract_usage(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage")
    if isinstance(usage, dict):
        return usage
    response = payload.get("response")
    if isinstance(response, dict) and isinstance(response.get("usage"), dict):
        return response["usage"]
    return None


def _usage_from_mapping(usage: dict[str, Any], source: str) -> TokenUsage:
    input_details = usage.get("input_tokens_details")
    output_details = usage.get("output_tokens_details")
    input_tokens = _as_int(usage.get("input_tokens"))
    output_tokens = _as_int(usage.get("output_tokens"))
    usage_source = source
    if input_tokens is None and output_tokens is None:
        input_tokens = _as_int(usage.get("prompt_tokens"))
        output_tokens = _as_int(usage.get("completion_tokens"))
        if input_tokens is not None or output_tokens is not None:
            usage_source = USAGE_SOURCE_OPENAI_CHAT_COMPLETION

    return TokenUsage(
        input_tokens=input_tokens,
        cached_input_tokens=_as_int(input_details.get("cached_tokens")) if isinstance(input_details, dict) else None,
        output_tokens=output_tokens,
        reasoning_tokens=_as_int(output_details.get("reasoning_tokens")) if isinstance(output_details, dict) else None,
        total_tokens=_as_int(usage.get("total_tokens")),
        token_usage_source=usage_source,
    )


def _ollama_usage_from_mapping(payload: dict[str, Any]) -> TokenUsage:
    input_tokens = _as_int(payload.get("prompt_eval_count"))
    output_tokens = _as_int(payload.get("eval_count"))
    if input_tokens is None and output_tokens is None:
        return TokenUsage()
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=(input_tokens or 0) + (output_tokens or 0),
        token_usage_source=USAGE_SOURCE_OLLAMA_CHAT,
    )


def _with_request_estimate_if_empty(usage: TokenUsage, request_body: bytes | None) -> TokenUsage:
    if usage.input_tokens is not None and usage.input_tokens > 0 and usage.input_tokens % 1024 != 0:
        return usage
    estimate = _estimated_request_usage(request_body)
    if estimate.input_tokens is None:
        return usage
    return TokenUsage(
        input_tokens=estimate.input_tokens,
        cached_input_tokens=usage.cached_input_tokens,
        output_tokens=usage.output_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        total_tokens=(estimate.input_tokens or 0) + (usage.output_tokens or 0),
        token_usage_source=estimate.token_usage_source,
        output_text_delta=usage.output_text_delta,
    )


def _estimated_request_usage(request_body: bytes | None) -> TokenUsage:
    if not request_body:
        return TokenUsage()
    text = request_body.decode("utf-8", errors="replace")
    token_count = _estimate_text_tokens(text)
    return TokenUsage(
        input_tokens=token_count,
        total_tokens=token_count,
        token_usage_source=USAGE_SOURCE_OPENAI_REQUEST_ESTIMATE,
    )


def _estimate_text_tokens(text: str) -> int:
    cjk_chars = 0
    ascii_non_space = 0
    other_non_space = 0
    for char in text:
        if char.isspace():
            continue
        codepoint = ord(char)
        if (
            0x4E00 <= codepoint <= 0x9FFF
            or 0x3400 <= codepoint <= 0x4DBF
            or 0x20000 <= codepoint <= 0x2A6DF
            or 0x2A700 <= codepoint <= 0x2B73F
            or 0x2B740 <= codepoint <= 0x2B81F
            or 0x2B820 <= codepoint <= 0x2CEAF
            or 0xF900 <= codepoint <= 0xFAFF
        ):
            cjk_chars += 1
        elif codepoint < 128:
            ascii_non_space += 1
        else:
            other_non_space += 1
    return round(cjk_chars * 0.8 + ascii_non_space / 4 + other_non_space / 2)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None
