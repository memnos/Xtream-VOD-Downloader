"""The audio language a movie or a new season must have to be in the library. Off by default."""
from __future__ import annotations

import re
from typing import Any

# code -> (name shown in the UI, spellings found in the audio tags)
AUDIO_LANGUAGES: dict[str, tuple[str, tuple[str, ...]]] = {
    "en": ("English", ("en", "eng", "english", "inglese")),
    "it": ("Italiano", ("it", "ita", "italian", "italiano")),
    "es": ("Español", ("es", "spa", "esp", "spanish", "español", "espanol", "castellano", "latino")),
    "fr": ("Français", ("fr", "fre", "fra", "french", "français", "francais")),
    "de": ("Deutsch", ("de", "ger", "deu", "german", "deutsch")),
    "pt": ("Português", ("pt", "por", "portuguese", "português", "portugues")),
    "nl": ("Nederlands", ("nl", "dut", "nld", "dutch", "nederlands")),
    "pl": ("Polski", ("pl", "pol", "polish", "polski")),
    "tr": ("Türkçe", ("tr", "tur", "turkish", "türkçe", "turkce")),
    "ar": ("العربية", ("ar", "ara", "arabic")),
}
_UNKNOWN = re.compile(r"^(und|unknown|null|none)?$", re.IGNORECASE)


def normalize_audio_language(value: Any) -> str:
    """A known code, or an empty string when the rule is off."""
    code = str(value or "").strip().lower()
    return code if code in AUDIO_LANGUAGES else ""


def media_has_audio_language(media: dict[str, Any] | None, language: str) -> bool | None:
    """True or False when the audio tags are conclusive, else None.

    None covers missing or unknown tags, and an empty language: nothing is
    refused or deleted on that basis.
    """
    code = normalize_audio_language(language)
    if not code or not isinstance(media, dict):
        return None
    names = AUDIO_LANGUAGES[code][1]
    # Two-letter codes are only trusted in the language tag, never inside a title.
    in_title = re.compile(rf"\b(?:{'|'.join(n for n in names if len(n) > 2)})\b", re.IGNORECASE)
    other_language = False
    for stream in media.get("streams") or []:
        if not isinstance(stream, dict) or str(stream.get("type") or "").lower() != "audio":
            continue
        tag = str(stream.get("language") or "").strip()
        if re.split(r"[-_]", tag.lower())[0] in names or in_title.search(tag):
            return True
        if in_title.search(str(stream.get("title") or "")):
            return True
        if not _UNKNOWN.match(tag):
            other_language = True
    return False if other_language else None
