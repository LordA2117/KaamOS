"""
KaamOS utility functions powered by Sarvam AI.

Multilingual AI operations manager for small service businesses
(Receptionist, Lead Manager, Smart Scheduler, Voice-to-Invoice,
Payment Follow-ups, Business Briefing).

These helpers wrap the sarvamai Python SDK (speech-to-text, text-to-speech,
translation and chat completions) so the Flask app in app.py stays free of AI
logic. Nothing here touches app.py and nothing is committed.
"""

from __future__ import annotations

import os
from typing import Optional

from dotenv import load_dotenv
from sarvamai import SarvamAI
from sarvamai.core import File

# Load project .env (SARVAM_API_KEY) without overriding existing env vars.
_load_dotenv_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
if os.path.exists(_load_dotenv_path):
    load_dotenv(_load_dotenv_path, override=False)

_sarvam_client: Optional[SarvamAI] = None


def get_client() -> SarvamAI:
    """Return a shared SarvamAI client, creating it on first use.

    The API key is read from the ``SARVAM_API_KEY`` environment variable
    (loaded from ``.env`` above). Raises ``sarvamai.errors.ApiError`` if the
    key is missing.
    """
    global _sarvam_client
    if _sarvam_client is None:
        _sarvam_client = SarvamAI()  # reads SARVAM_API_KEY from the environment
    return _sarvam_client


# Indian languages KaamOS supports (BCP-47 codes), keyed by a friendly name.
SUPPORTED_LANGUAGES = {
    "english": "en-IN",
    "hindi": "hi-IN",
    "kannada": "kn-IN",
    "tamil": "ta-IN",
    "telugu": "te-IN",
    "malayalam": "ml-IN",
    "marathi": "mr-IN",
    "bengali": "bn-IN",
    "gujarati": "gu-IN",
    "punjabi": "pa-IN",
    "odia": "od-IN",
    "urdu": "ur-IN",
}

DEFAULT_LANGUAGE = "hi-IN"


def normalize_language_code(language: str) -> str:
    """Map a friendly language name or BCP-47 code to a supported Sarvam code.

    Falls back to Hindi (hi-IN), KaamOS's default language, when the input is
    unrecognised.
    """
    key = language.strip().lower()
    if key in SUPPORTED_LANGUAGES:
        return SUPPORTED_LANGUAGES[key]
    # if key in {"auto", "unknown"}:
    #    return "unknown"
    if "-" in key:
        return key
    return DEFAULT_LANGUAGE


__all__ = [
    "get_client",
    "File",
    "SUPPORTED_LANGUAGES",
    "DEFAULT_LANGUAGE",
    "normalize_language_code",
]
