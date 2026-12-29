"""
Voice utilities for KaamOS: speech-to-text (STT) and text-to-speech (TTS).

Powers the AI Receptionist (answering calls in Kannada/Hindi/Tamil/English),
the Voice-to-Action Workforce (technician voice notes -> structured business
operations) and spoken output (payment follow-ups, daily business briefing).

Built on Sarvam Dictate (STT, <= ~30 s clips) and Sarvam Bulbul (TTS).
"""

from __future__ import annotations

import logging
import time
from typing import Optional, Union

from sarvamai.core import File
from sarvamai.core.api_error import ApiError
from sarvamai.errors.bad_request_error import BadRequestError

from . import DEFAULT_LANGUAGE, get_client, normalize_language_code

_TRANSCRIPTION_JOB_TIMEOUT_SECONDS = 300
_TRANSCRIPTION_JOB_POLL_SECONDS = 5
_logger = logging.getLogger(__name__)


class TranscriptionError(Exception):
    """A speech-to-text provider job failed."""


class TranscriptionTimeoutError(TranscriptionError):
    """A speech-to-text provider job did not finish in time."""


def _api_error_message(error: ApiError) -> str:
    body = error.body
    details = body.get("error") if isinstance(body, dict) else None
    if isinstance(details, dict) and isinstance(details.get("message"), str):
        return details["message"]
    return "Speech transcription failed."


def _is_clip_too_long(error: BadRequestError) -> bool:
    body = error.body
    details = body.get("error") if isinstance(body, dict) else None
    message = details.get("message", "") if isinstance(details, dict) else ""
    return isinstance(message, str) and "30 s limit" in message and "as a job" in message


def _transcribe_long_audio(client, audio, language_code, mode) -> dict:
    try:
        created = client.dictate.jobs.create(
            file=audio,
            language_code=language_code,
            mode=mode,
        )
    except ApiError as exc:
        raise TranscriptionError(_api_error_message(exc)) from exc

    job_id = created.job_id
    deadline = time.monotonic() + _TRANSCRIPTION_JOB_TIMEOUT_SECONDS
    terminal = False
    try:
        while True:
            try:
                job = client.dictate.jobs.get(job_id)
            except ApiError as exc:
                raise TranscriptionError(_api_error_message(exc)) from exc

            if job.job_state in {"Completed", "Failed"}:
                terminal = True
                break
            if time.monotonic() >= deadline:
                raise TranscriptionTimeoutError(
                    "Long-audio transcription is still processing. Please retry."
                )
            time.sleep(_TRANSCRIPTION_JOB_POLL_SECONDS)

        if job.job_state == "Failed":
            message = getattr(job.error, "message", None) if job.error else None
            raise TranscriptionError(message or "Long-audio transcription failed.")
        if job.result is None:
            raise TranscriptionError("Transcription completed without a result.")

        result = job.result
        return {
            "transcript": result.transcript,
            "text": result.text,
            "language_code": result.language_code or language_code,
            "mode": mode,
            "degraded": result.degraded,
            "output": result.output,
        }
    finally:
        if terminal:
            try:
                client.dictate.jobs.delete(job_id)
            except ApiError as exc:
                _logger.warning(
                    "Could not delete completed Dictate job %s: %s",
                    job_id,
                    _api_error_message(exc),
                )


def transcribe_audio(
    audio: Union[str, bytes, File],
    *,
    language_code: str = DEFAULT_LANGUAGE,
    mode: str = "codemix",
) -> dict:
    """Transcribe audio with Sarvam Dictate, using jobs for clips over 30 s.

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
    TranscriptionError
    If the provider's long-audio job fails.
    TranscriptionTimeoutError
    If the long-audio job does not finish within five minutes.
    sarvamai.errors.ApiError
    If the SARVAM_API_KEY is missing.
    ValueError
        If ``audio`` is empty.
    """
    if audio is None or (isinstance(audio, (str, bytes)) and len(audio) == 0):
        raise ValueError("audio must be a non-empty file path or bytes")

    client = get_client()
    resolved_language = normalize_language_code(language_code)

    try:
        response = client.dictate.transcribe(
            file=audio,
            language_code=resolved_language,
            mode=mode,
        )
    except BadRequestError as exc:
        if _is_clip_too_long(exc):
            return _transcribe_long_audio(
                client,
                audio,
                resolved_language,
                mode,
            )
        raise ValueError(_api_error_message(exc)) from exc
    except ApiError as exc:
        raise TranscriptionError(_api_error_message(exc)) from exc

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
    "TranscriptionError",
    "TranscriptionTimeoutError",
    "speak_text",
    "save_spoken_audio",
]
