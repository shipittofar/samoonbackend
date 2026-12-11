"""Any API that speaks the OpenAI chat-completions protocol, over plain HTTP.

Plain HTTP on purpose: many regional providers implement only the wire
protocol, not every feature of one vendor's SDK.

options:
  json_mode  "schema" (default; response_format json_schema, strict)
             "object" (response_format json_object; the schema goes in the prompt)
             "none"   (no response_format; the schema goes in the prompt)
  max_tokens_field  "max_tokens" (default) or "max_completion_tokens"
  transcribe_model  speech-to-text model on the same API (POST /audio/transcriptions),
                    e.g. "whisper-1"; unset = this provider is not used for voice
"""
from __future__ import annotations

import base64
import json

import urllib3

from ai.engines.base import Engine, EngineError, EngineResult, ImageInput, Transcript
from ai.models import GAPGPT_BASE_URL, GAPGPT_TRANSCRIBE_MODEL

_http = urllib3.PoolManager()


def _error_text(data: bytes) -> str:
    """The provider's own error message (what a superuser needs to fix it)."""
    try:
        payload = json.loads(data)
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])[:300]
        if isinstance(error, str):
            return error[:300]
        if isinstance(payload, dict) and payload.get("message"):
            return str(payload["message"])[:300]
    except (ValueError, TypeError):
        pass
    return data[:300].decode("utf-8", "replace")


def _adjust(body: dict, data: bytes, schema: dict) -> dict | None:
    """A changed request after a 400 that names one of the known differences, else None."""
    text = _error_text(data).lower()
    body = dict(body)
    if "max_tokens" in body and "max_tokens" in text and ("max_completion_tokens" in text or "unsupported" in text
                                                         or "not supported" in text):
        body["max_completion_tokens"] = body.pop("max_tokens")
        return body
    if "max_completion_tokens" in body and "max_completion_tokens" in text and (
            "unsupported" in text or "not supported" in text or "unrecognized" in text or "unknown" in text):
        body["max_tokens"] = body.pop("max_completion_tokens")
        return body
    field = "max_tokens" if "max_tokens" in body else "max_completion_tokens"
    if "token" in text and any(w in text for w in ("too large", "maximum", "at most", "exceeds", "max_tokens is too")):
        if body.get(field, 0) > 8192:
            body[field] = 8192
            return body
    if "response_format" in body and any(w in text for w in ("response_format", "json_schema", "json_object", "json mode")):
        body.pop("response_format")
        messages = [dict(m) for m in body["messages"]]
        if "JSON schema" not in messages[0]["content"]:
            messages[0]["content"] += "\n\nAnswer with one JSON object that matches this JSON schema:\n" + json.dumps(schema)
        body["messages"] = messages
        return body
    return None


class OpenAICompatibleEngine(Engine):
    # Defaults a subclass (a known service such as GapGPT) may preset.
    default_base_url = ""
    default_options: dict = {}

    def __init__(self, provider):
        super().__init__(provider)
        self.options = {**self.default_options, **self.options}

    def base_url(self) -> str:
        return (self.provider.base_url or self.default_base_url).rstrip("/")

    def can_transcribe(self) -> bool:
        return bool(str(self.options.get("transcribe_model") or "").strip() and self.base_url())

    def _post(self, url: str, body: dict):
        try:
            return _http.request(
                "POST", url, body=json.dumps(body).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.provider.api_key()}"},
                timeout=urllib3.Timeout(connect=10, read=float(self.provider.timeout_seconds)),
                retries=urllib3.Retry(total=1, status_forcelist=(502, 503, 504), allowed_methods=None),
            )
        except urllib3.exceptions.HTTPError as exc:
            raise EngineError("provider_unreachable", str(exc)) from exc

    def transcribe(self, *, audio: bytes, media_type: str, filename: str, language: str = "") -> Transcript:
        model = str(self.options.get("transcribe_model") or "").strip()
        base_url = self.base_url()
        if not model or not base_url:
            raise EngineError("unsupported", "This provider has no speech-to-text model.")
        fields: dict = {"model": model, "file": (filename or "voice", audio, media_type)}
        # verbose_json carries the audio's length; models that do not offer it answer json.
        if self.options.get("transcribe_format", "verbose_json") == "verbose_json":
            fields["response_format"] = "verbose_json"
        if language:
            fields["language"] = language
        try:
            response = _http.request(
                "POST", f"{base_url}/audio/transcriptions", fields=fields,
                headers={"Authorization": f"Bearer {self.provider.api_key()}"},
                timeout=urllib3.Timeout(connect=10, read=float(self.provider.timeout_seconds)),
                retries=urllib3.Retry(total=1, status_forcelist=(502, 503, 504), allowed_methods=None),
            )
        except urllib3.exceptions.HTTPError as exc:
            raise EngineError("provider_unreachable", str(exc)) from exc
        if response.status in (401, 403):
            raise EngineError("provider_auth", f"HTTP {response.status}: {_error_text(response.data)}")
        if response.status == 429:
            raise EngineError("provider_rate_limited", f"HTTP 429: {_error_text(response.data)}")
        if response.status >= 400:
            raise EngineError("provider_error", f"HTTP {response.status}: {_error_text(response.data)}")
        try:
            payload = json.loads(response.data)
            text = str(payload.get("text") or "").strip()
        except (ValueError, AttributeError) as exc:
            raise EngineError("provider_error", "Unexpected response shape.") from exc
        try:
            seconds = float(payload.get("duration")) if payload.get("duration") is not None else None
        except (TypeError, ValueError):
            seconds = None
        return Transcript(text=text, seconds=seconds, model=model)

    def extract(self, *, images: list[ImageInput], instructions: str, schema: dict,
                max_output_tokens: int = 32000, text: str = "") -> EngineResult:
        base_url = self.base_url()
        if not base_url:
            raise EngineError("provider_misconfigured", "This provider has no base URL.")
        mode = self.options.get("json_mode", "schema")
        system = instructions
        if mode != "schema":
            system += "\n\nAnswer with one JSON object that matches this JSON schema:\n" + json.dumps(schema)

        content: list[dict] = []
        for number, image in enumerate(images, start=1):
            content.append({"type": "text", "text": f"Page {number}:"})
            data_url = f"data:{image.media_type};base64,{base64.b64encode(image.data).decode('ascii')}"
            content.append({"type": "image_url", "image_url": {"url": data_url}})
        if text:
            content.append({"type": "text", "text": text})
        content.append({"type": "text", "text": "Read the pages above and answer with the JSON." if images else "Answer with the JSON."})

        body: dict = {
            "model": self.provider.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            self.options.get("max_tokens_field", "max_tokens"): max_output_tokens,
        }
        if mode == "schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": schema, "strict": True},
            }
        elif mode == "object":
            body["response_format"] = {"type": "json_object"}

        # Models behind one API differ in what they accept (newer OpenAI models
        # want max_completion_tokens, some refuse response_format or a large
        # token limit). On a 400 that names the problem, adjust and ask again.
        for _ in range(4):
            response = self._post(f"{base_url}/chat/completions", body)
            if response.status != 400:
                break
            adjusted = _adjust(body, response.data, schema)
            if adjusted is None:
                break
            body = adjusted
        if response.status in (401, 403):
            raise EngineError("provider_auth", f"HTTP {response.status}: {_error_text(response.data)}")
        if response.status == 429:
            raise EngineError("provider_rate_limited", f"HTTP 429: {_error_text(response.data)}")
        if response.status >= 400:
            raise EngineError("provider_error", f"HTTP {response.status}: {_error_text(response.data)}")
        try:
            payload = json.loads(response.data)
            choice = payload["choices"][0]
            message = choice["message"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise EngineError("provider_error", "Unexpected response shape.") from exc

        if message.get("refusal"):
            raise EngineError("refused", "The provider declined this request.", provider_side=False)
        if choice.get("finish_reason") == "length":
            raise EngineError("too_long", "The answer was cut off (too many items).", provider_side=False)
        text = message.get("content") or ""
        if isinstance(text, list):  # some providers return content parts
            text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
        text = text.strip()
        if text.startswith("```"):  # json_mode none: tolerate a fenced answer
            text = text.strip("`")
            text = text[4:] if text.lower().startswith("json") else text
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise EngineError("bad_json", "The answer was not JSON.", provider_side=False) from exc
        if not isinstance(data, dict):
            raise EngineError("bad_json", "The answer was not a JSON object.", provider_side=False)
        usage = payload.get("usage") or {}
        return EngineResult(
            data=data,
            model=payload.get("model") or self.provider.model,
            usage={"input_tokens": usage.get("prompt_tokens", 0), "output_tokens": usage.get("completion_tokens", 0)},
        )


class GapGPTEngine(OpenAICompatibleEngine):
    """GapGPT (gapgpt.ir): one OpenAI-protocol gateway to GPT, Claude, Gemini,
    DeepSeek and more; the model id picks the model (e.g. "gpt-4o").

    Its docs do not promise json_schema for every model behind it, so the
    schema goes in the prompt with response_format json_object; speech to
    text uses its own Whisper. Both can be overridden in options (set
    transcribe_model to "" to keep this provider out of voice scans)."""

    default_base_url = GAPGPT_BASE_URL
    default_options = {"json_mode": "object", "transcribe_model": GAPGPT_TRANSCRIBE_MODEL}
