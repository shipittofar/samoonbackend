from ai.engines.base import Engine, EngineError, EngineResult, ImageInput, Transcript


def _anthropic():
    from ai.engines.anthropic_engine import AnthropicEngine

    return AnthropicEngine


def _openai_compatible():
    from ai.engines.openai_compatible import OpenAICompatibleEngine

    return OpenAICompatibleEngine


def _gapgpt():
    from ai.engines.openai_compatible import GapGPTEngine

    return GapGPTEngine


# kind → factory returning the engine class (imported lazily). Tests swap entries.
ENGINES = {
    "anthropic": _anthropic,
    "openai_compatible": _openai_compatible,
    "gapgpt": _gapgpt,
}


def get_engine(provider) -> Engine:
    factory = ENGINES.get(provider.kind)
    if factory is None:
        raise EngineError("provider_misconfigured", f"Unknown provider kind {provider.kind!r}.")
    return factory()(provider)


__all__ = ["Engine", "EngineError", "EngineResult", "ImageInput", "Transcript", "ENGINES", "get_engine"]
