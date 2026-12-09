"""Claude through the official Anthropic SDK (structured JSON output)."""
from __future__ import annotations

import base64
import json

import anthropic

from ai.engines.base import Engine, EngineError, EngineResult, ImageInput

EFFORTS = {"low", "medium", "high", "xhigh", "max"}


class AnthropicEngine(Engine):
    def _client(self) -> anthropic.Anthropic:
        return anthropic.Anthropic(
            api_key=self.provider.api_key(),
            timeout=float(self.provider.timeout_seconds),
            max_retries=1,
        )

    def extract(self, *, images: list[ImageInput], instructions: str, schema: dict,
                max_output_tokens: int = 32000, text: str = "") -> EngineResult:
        content: list[dict] = []
        for number, image in enumerate(images, start=1):
            content.append({"type": "text", "text": f"Page {number}:"})
            content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type,
                    "data": base64.standard_b64encode(image.data).decode("ascii"),
                },
            })
        if text:
            content.append({"type": "text", "text": text})
        content.append({"type": "text", "text": "Read the pages above and answer with the JSON." if images else "Answer with the JSON."})

        output_config: dict = {"format": {"type": "json_schema", "schema": schema}}
        effort = self.options.get("effort")
        if effort in EFFORTS:
            output_config["effort"] = effort

        try:
            # Streaming: a big menu can need a long answer.
            with self._client().messages.stream(
                model=self.provider.model,
                max_tokens=max_output_tokens,
                system=instructions,
                messages=[{"role": "user", "content": content}],
                output_config=output_config,
            ) as stream:
                message = stream.get_final_message()
        except anthropic.AuthenticationError as exc:
            raise EngineError("provider_auth", str(exc)) from exc
        except anthropic.RateLimitError as exc:
            raise EngineError("provider_rate_limited", str(exc)) from exc
        except anthropic.BadRequestError as exc:
            raise EngineError("provider_bad_request", str(exc)) from exc
        except anthropic.APIStatusError as exc:
            raise EngineError("provider_error", f"{exc.status_code}: {exc}") from exc
        except anthropic.APIConnectionError as exc:  # includes timeouts
            raise EngineError("provider_unreachable", str(exc)) from exc

        if message.stop_reason == "refusal":
            raise EngineError("refused", "The provider declined this request.", provider_side=False)
        if message.stop_reason == "max_tokens":
            raise EngineError("too_long", "The answer was cut off (too many items).", provider_side=False)
        text = next((b.text for b in message.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise EngineError("bad_json", "The answer was not JSON.", provider_side=False) from exc
        if not isinstance(data, dict):
            raise EngineError("bad_json", "The answer was not a JSON object.", provider_side=False)
        usage = {
            "input_tokens": getattr(message.usage, "input_tokens", 0) or 0,
            "output_tokens": getattr(message.usage, "output_tokens", 0) or 0,
        }
        return EngineResult(data=data, model=message.model or self.provider.model, usage=usage)
