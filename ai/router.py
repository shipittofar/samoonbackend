"""Pick the provider for a country and fall back to the next one on failure."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from ai.engines import EngineError, EngineResult, ImageInput, Transcript, get_engine
from ai.models import AIProvider
from ai.secrets import SecretUnreadable

logger = logging.getLogger(__name__)


@dataclass
class RouteResult:
    provider: AIProvider
    result: EngineResult
    attempts: list[dict] = field(default_factory=list)


class NoProviderAnswered(Exception):
    """Every eligible provider failed, or none serves this country.

    ``provider_side`` is True when no provider produced an answer at all
    (none configured, outages, bad keys): that is the platform's problem, not
    a failed scan the user pays for or that counts against them."""

    def __init__(self, code: str, message: str, *, provider_side: bool, attempts: list[dict]):
        super().__init__(message)
        self.code = code
        self.message = message
        self.provider_side = provider_side
        self.attempts = attempts


def providers_for(country_code: str) -> list[AIProvider]:
    return [p for p in AIProvider.objects.filter(is_active=True) if p.serves(country_code)]


def run(*, country_code: str, images: list[ImageInput], instructions: str, schema: dict,
        max_output_tokens: int = 32000, text: str = "") -> RouteResult:
    providers = providers_for(country_code)
    if not providers:
        raise NoProviderAnswered(
            "no_provider", f"No AI provider is set up for country {country_code or '(not set)'}.",
            provider_side=True, attempts=[],
        )
    attempts: list[dict] = []
    last: EngineError | None = None
    for provider in providers:
        started = time.monotonic()
        try:
            extra = {"text": text} if text else {}
            result = get_engine(provider).extract(
                images=images, instructions=instructions, schema=schema, max_output_tokens=max_output_tokens,
                **extra,
            )
        except SecretUnreadable as exc:
            last = EngineError("provider_auth", str(exc))
        except EngineError as exc:
            last = exc
        else:
            attempts.append({"provider": str(provider.id), "name": provider.name, "ok": True,
                             "seconds": round(time.monotonic() - started, 1)})
            return RouteResult(provider=provider, result=result, attempts=attempts)
        attempts.append({"provider": str(provider.id), "name": provider.name, "ok": False, "code": last.code,
                         "message": last.message[:300], "provider_side": last.provider_side, "seconds": round(time.monotonic() - started, 1)})
        logger.warning("AI provider %s failed: %s %s", provider.name, last.code, last.message)

    answered = [a for a in attempts if not a["provider_side"]]
    if answered:
        raise NoProviderAnswered(answered[-1]["code"], answered[-1]["message"],
                                 provider_side=False, attempts=attempts)
    raise NoProviderAnswered("provider_unavailable", "No AI provider could be reached.",
                             provider_side=True, attempts=attempts)


def transcribers_for(country_code: str) -> list[AIProvider]:
    """Providers serving the country that also turn speech into text."""
    out = []
    for provider in providers_for(country_code):
        try:
            if get_engine(provider).can_transcribe():
                out.append(provider)
        except EngineError:
            continue
    return out


def transcribe(*, country_code: str, audio: bytes, media_type: str, filename: str,
               language: str = "") -> tuple[AIProvider, Transcript, list[dict]]:
    """Speech → text with the first provider that answers (same fallback as run)."""
    providers = transcribers_for(country_code)
    if not providers:
        raise NoProviderAnswered(
            "no_provider", f"No speech-to-text provider is set up for country {country_code or '(not set)'}.",
            provider_side=True, attempts=[],
        )
    attempts: list[dict] = []
    for provider in providers:
        started = time.monotonic()
        try:
            result = get_engine(provider).transcribe(audio=audio, media_type=media_type, filename=filename,
                                                     language=language)
        except SecretUnreadable as exc:
            last = EngineError("provider_auth", str(exc))
        except EngineError as exc:
            last = exc
        else:
            attempts.append({"provider": str(provider.id), "name": provider.name, "ok": True, "step": "transcribe",
                             "seconds": round(time.monotonic() - started, 1)})
            return provider, result, attempts
        attempts.append({"provider": str(provider.id), "name": provider.name, "ok": False, "step": "transcribe",
                         "code": last.code, "message": last.message[:300], "provider_side": last.provider_side,
                         "seconds": round(time.monotonic() - started, 1)})
        logger.warning("AI transcription with %s failed: %s %s", provider.name, last.code, last.message)
    answered = [a for a in attempts if not a["provider_side"]]
    if answered:
        raise NoProviderAnswered(answered[-1]["code"], answered[-1]["message"], provider_side=False, attempts=attempts)
    raise NoProviderAnswered("provider_unavailable", "No speech-to-text provider could be reached.",
                             provider_side=True, attempts=attempts)
