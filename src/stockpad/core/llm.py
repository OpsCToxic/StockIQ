"""The one place that talks to the Claude API.

Callers depend on the `Explainer` protocol, so tests use a fake and no module imports the SDK. The
model comes from settings. Structured output (a JSON schema) is used instead of free text, because
code parses the answer. The system prompt carries `cache_control` so repeated calls can reuse it
(it only caches once it passes the model's minimum prefix length; a short one silently does not).

Claude Opus 5.5 specifics: thinking is always on and cannot be disabled, so effort is the control
(`low` here: this is summarising a handful of listed documents); forced `tool_choice` returns a
400, which is why the schema goes through `output_config.format`. The server-side refusal fallback
is on by default for this model family.
"""

from dataclasses import dataclass
from typing import Any, Protocol

import anthropic

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOKENS = 4000


class LlmRefused(RuntimeError):
    """The model declined, and so did its fallback."""


class LlmTruncated(RuntimeError):
    """The answer hit max_tokens, so it cannot be trusted to be complete JSON."""


class LlmUnavailable(RuntimeError):
    """The call did not get an answer: a bad or revoked key, no permission, no connection, a rate
    limit or a server error. Nothing was answered, so nothing is cached."""


@dataclass(frozen=True)
class LlmResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0


class Explainer(Protocol):
    model: str

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> LlmResult: ...


class AnthropicExplainer:
    def __init__(self, api_key: str, model: str, client: anthropic.Anthropic | None = None) -> None:
        if client is None and not api_key.strip():
            raise ValueError("Set ANTHROPIC_API_KEY in .env to use the LLM step")
        self.model = model
        self._client = client or anthropic.Anthropic(api_key=api_key)

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> LlmResult:
        try:
            response = self._client.beta.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": schema},
                },
                messages=[{"role": "user", "content": user}],
            )
        except anthropic.AuthenticationError:
            raise LlmUnavailable(
                "the Claude API key was rejected: check ANTHROPIC_API_KEY"
            ) from None
        except (anthropic.APIConnectionError, anthropic.APIStatusError) as exc:
            raise LlmUnavailable(f"the Claude API did not answer: {exc}") from None
        if response.stop_reason == "refusal":
            raise LlmRefused(str(getattr(response, "stop_details", None)))
        if response.stop_reason == "max_tokens":
            raise LlmTruncated(f"hit {MAX_TOKENS} tokens")
        text = next((b.text for b in response.content if b.type == "text"), "")
        usage = response.usage
        return LlmResult(
            text=text,
            model=response.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
        )
