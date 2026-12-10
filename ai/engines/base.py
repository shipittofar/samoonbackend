"""What every AI engine does: read images and/or text and return JSON that fits a schema.

Features (menu scans, later others) describe the task with instructions and a
JSON schema; the engine turns that into one call to its provider and returns
the parsed JSON. The caller still validates the result: an engine only
guarantees "parsed JSON", never "correct data".
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ImageInput:
    data: bytes
    media_type: str = "image/jpeg"


@dataclass
class Transcript:
    text: str
    seconds: float | None = None  # length of the audio, when the provider says
    model: str = ""


@dataclass
class EngineResult:
    data: dict
    model: str
    usage: dict = field(default_factory=dict)


class EngineError(Exception):
    """A call that produced no usable result.

    ``provider_side`` is True when the provider or the network is to blame
    (timeout, outage, bad key, rate limit): the router then tries the next
    provider and the user is not charged for the failure. False means the
    provider answered but the answer is unusable (refused, truncated, not
    JSON)."""

    def __init__(self, code: str, message: str = "", *, provider_side: bool = True):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.provider_side = provider_side


class Engine:
    def __init__(self, provider):
        self.provider = provider
        self.options = provider.options or {}

    def extract(self, *, images: list[ImageInput], instructions: str, schema: dict,
                max_output_tokens: int = 32000, text: str = "") -> EngineResult:
        raise NotImplementedError

    def can_transcribe(self) -> bool:
        return False

    def transcribe(self, *, audio: bytes, media_type: str, filename: str, language: str = "") -> Transcript:
        raise EngineError("unsupported", "This provider does not turn speech into text.")
