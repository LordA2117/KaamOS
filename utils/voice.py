"""
Voice utilities for KaamOS: speech-to-text (STT) and text-to-speech (TTS).

Powers the AI Receptionist (answering calls in Kannada/Hindi/Tamil/English),
the Voice-to-Action Workforce (technician voice notes -> structured business
operations) and spoken output (payment follow-ups, daily business briefing).

Built on Sarvam Dictate (STT, <= ~30 s clips) and Sarvam Bulbul (TTS).
"""

from __future__ import annotations

from typing import Optional, Union

from sarvamai.core import File

from . import DEFAULT_LANGUAGE, get_client, normalize_language_code


def transcribe_audio(
    audio: Union[str, bytes, File],
    *,
    language_code: str = DEFAULT_LANGUAGE,
    mode: str = "codemix",
) -> dict:
    """Transcribe a short voice recording with Sarvam Dictate.

    Parameters
    ----------
    audio:
        A WAV/MP3 file path (``str``), raw audio bytes (``bytes``), or a
        sarvamai ``File`` tuple. Recordings longer than ~30 s should use the
        Sarvam batch/streaming APIs instead.
    language_code:
        BCP-47 code such as ``"hi-IN"``, ``"kn-IN"``, ``"ta-IN"``,
        ``"en-IN"`` or ``"unknown"`` for auto-detection.
    mode:
        ``"transcribe"`` (same language), ``"translate"`` (to English),
        ``"verbatim"``, ``"translit"`` (roman script) or ``"codemix"``
        (English words in English, Indic words in native script).

    Returns
    -------
    dict with ``transcript`` (raw recognition), ``text`` (finished, formatted
    text), ``language_code`` and ``mode``.

    Raises
    ------
    sarvamai.errors.ApiError
        If the SARVAM_API_KEY is missing or the request fails.
    ValueError
        If ``audio`` is empty.
    """
    if audio is None or (isinstance(audio, (str, bytes)) and len(audio) == 0):
        raise ValueError("audio must be a non-empty file path or bytes")

    client = get_client()
    resolved_language = normalize_language_code(language_code)

    response = client.dictate.transcribe(
        file=audio,
        language_code=resolved_language,
        mode=mode,
    )

    return {
        "transcript": response.transcript,
        "text": response.text,
        "language_code": getattr(response, "language_code", resolved_language),
        "mode": mode,
        "degraded": getattr(response, "degraded", None),
        "output": getattr(response, "output", None),
    }


def speak_text(
    text: str,
    *,
    language_code: str = DEFAULT_LANGUAGE,
    speaker: Optional[str] = None,
    model: str = "bulbul:v4-flash",
    pace: float = 1.0,
    pitch: float = 0.0,
    loudness: float = 1.0,
):
    """Convert text to spoken audio with Sarvam Bulbul TTS.

    Returns a :class:`sarvamai.types.TextToSpeechResponse`. Each item in
    ``.audios`` is a base64-encoded WAV chunk. Use :func:`save_spoken_audio`
    to write it to a ``.wav`` file, or :func:`sarvamai.play.play` to play it.

    Parameters
    ----------
    text:
        Text to synthesize, up to 2,500 characters. Code-mixed text (English
        and Indic languages) is supported; write Indic words in their native
        script for best quality.
    language_code:
        BCP-47 code of the text, e.g. ``"hi-IN"``, ``"kn-IN"``, ``"ta-IN"``,
        ``"en-IN"``.
    speaker:
        Bulbul voice persona (case-sensitive), e.g. ``"shubh"`` (bulbul:v3)
        or ``"shubh_enhi_ads"`` / ``"simran_en_customer"`` (bulbul:v4-flash).
        Defaults to the model's default speaker when omitted.
    model:
        ``"bulbul:v4-flash"`` (recommended, 200+ personas) or ``"bulbul:v3"``.
    pace, pitch, loudness:
        Speech pacing (0.5-2.0), pitch (-0.5 to 0.5) and loudness (0.1-2.5).
    """
    if not text or not text.strip():
        raise ValueError("text must be non-empty")

    client = get_client()
    resolved_language = normalize_language_code(language_code)

    return client.text_to_speech.convert(
        text=text,
        language_code=resolved_language,
        speaker=speaker,
        pace=pace,
        pitch=pitch,
        loudness=loudness,
        model=model,
    )


def save_spoken_audio(audio_response, filename: str) -> str:
    """Save a TTS response to a WAV file and return the file path.

    Parameters
    ----------
    audio_response:
        A :class:`sarvamai.types.TextToSpeechResponse` from
        :func:`speak_text`.
    filename:
        Destination path, e.g. ``"briefing_2026-12-26.wav"``.
    """
    from sarvamai.play import save

    if not filename:
        raise ValueError("filename must be non-empty")

    save(audio_response, filename)
    return filename


__all__ = [
    "transcribe_audio",
    "speak_text",
    "save_spoken_audio",
]
