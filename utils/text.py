"""
Text utilities for KaamOS: translation, transliteration and chat completions.

Powers multilingual customer handling (Kannada/Hindi/Tamil/English) and the
LLM-driven receptionist, lead manager and smart scheduler reasoning.

Built on Sarvam Text (translate/transliterate) and Sarvam chat
completions (sarvam-105b family).
"""

from __future__ import annotations

from typing import Optional, Sequence, Union

from . import DEFAULT_LANGUAGE, get_client, normalize_language_code


def translate_text(
    text: str,
    *,
    source_language_code: str,
    target_language_code: str = "en-IN",
) -> str:
    """Translate short text between supported Indian languages and English.

    Parameters
    ----------
    text:
        The text to translate (strings, chat messages, snippets).
    source_language_code:
        BCP-47 code of the source language, e.g. ``"kn-IN"``, ``"hi-IN"``,
        ``"ta-IN"`` or ``"unknown"`` for auto-detection.
    target_language_code:
        BCP-47 code of the target language, default ``"en-IN"``.

    Returns
    -------
    The translated text in the target language.
    """
    if not text or not text.strip():
        return ""

    client = get_client()
    response = client.text.translate(
        input=text,
        source_language_code=normalize_language_code(source_language_code),
        target_language_code=normalize_language_code(target_language_code),
    )
    return response.translated_text


def transliterate_text(
    text: str,
    *,
    source_language_code: str,
    target_language_code: str = "en-IN",
    mode: str = "transliterate",
) -> str:
    """Transliterate text between scripts (e.g. Kannada -> Roman).

    Parameters
    ----------
    text:
        The text to transliterate.
    source_language_code:
        BCP-47 code of the source language.
    target_language_code:
        BCP-47 code of the target language / script.
    mode:
        ``"transliterate`` (native script <-> Roman) or ``"translation``.

    Returns
    -------
    The transliterated text.
    """
    if not text or not text.strip():
        return ""

    client = get_client()
    response = client.text.transliterate(
        input=text,
        source_language_code=normalize_language_code(source_language_code),
        target_language_code=normalize_language_code(target_language_code),
        mode=mode,
    )
    return getattr(response, "transliterated_text", "") or str(response)


def chat_completion(
    messages: Sequence[dict],
    *,
    model: str = "sarvam-105b-conversations",
    temperature: float = 0.6,
    max_tokens: Optional[int] = 1024,
    response_format: Optional[dict] = None,
) -> str:
    """Get a non-streaming chat completion from Sarvam.

    Parameters
    ----------
    messages:
        OpenAI-style message list, e.g.
        ``[{"role": "system", "content": "..."}, {"role": "user", "content": "..."}]``.
    model:
        Chat model ID. ``sarvam-105b`` for complex reasoning/agentic tasks,
        ``sarvam-105b-conversations`` (default) for real-time conversational
        and voice-agent workloads — the best fit for the KaamOS receptionist.
    temperature:
        Sampling temperature (0-2). Lower = more focused.
    max_tokens:
        Maximum tokens to generate.
    response_format:
        ``{"type": "json_object"}`` for guaranteed valid JSON output, useful
        for structured extraction (leads, invoice fields, briefing summaries).

    Returns
    -------
    The assistant's reply text (or JSON string when ``response_format`` is set).
    """
    if not messages:
        raise ValueError("messages must be non-empty")

    client = get_client()
    response = client.chat.completions(
        messages=list(messages),
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        response_format=response_format,
    )

    choice = response.choices[0]
    message = choice.message
    content = getattr(message, "content", None)
    if content:
        return content
    # Fallback: stringify the whole choice so nothing is silently lost.
    return str(message)


def json_chat(
    messages: Sequence[dict],
    *,
    model: str = "sarvam-105b-conversations",
    temperature: float = 0.3,
) -> str:
    """Convenience: chat completion that returns guaranteed-valid JSON.

    A thin wrapper around :func:`chat_completion` with
    ``response_format={"type": "json_object"}`` and a low temperature, suited
    to structured extraction tasks (lead details, invoice fields).
    """
    return chat_completion(
        messages=list(messages),
        model=model,
        temperature=temperature,
        response_format={"type": "json_object"},
    )


__all__ = [
    "translate_text",
    "transliterate_text",
    "chat_completion",
    "json_chat",
]
