"""Configurable local wake-phrase detection for transcripts.

This module is the trigger hook for a future always-listening microphone
loop.  It deliberately does not pretend that a large transcription model is
a low-power wake-word engine: today it detects the configured phrase in a
transcript (for example from the microphone test), strips it from the
command, and calls a callback exactly once per cooldown window.
"""
from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable, Iterable

DEFAULT_WAKE_PHRASE = "يا مساعد"
DEFAULT_WAKE_ALIASES = (
    "يا مساعد",
    "يامساعد",
    "يا المساعد",
    "ي مساعد",
    "ياه مساعد",
    "ياا مساعد",
    "يا مساعده",
    "يا المساعده",
    "ya mosa3ed",
    "ya musaed",
)

# Speech-to-text confusions for the default phrase, anchored to the start of
# the utterance only.  Real case (Ahmed, 2026-12-17 live test): Whisper heard
# «يا مساعد دور على سعر الدولار النهاردة» as «لا مساعد دور على سعر الدولار
# النهاردة», so WAKE was no and the wake words leaked into the search query.
# «لا مساعد» mid-sentence is ordinary speech, not a wake phrase, hence the
# start anchor (an optional short filler like «طيب» may precede it).
_STT_CONFUSION_ALIASES = (
    "لا مساعد",
    "لا المساعد",
    "لامساعد",
    "لا مساعده",
    "لاه مساعد",
)
_LEADING_FILLERS = ("طيب", "تمام", "اه", "ايوه", "حاضر")

_ARABIC_DIACRITICS = re.compile(r"[\u064b-\u065f\u0670\u0640]")
_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)


def normalize_text(text: str) -> str:
    """Normalize Arabic/Latin text enough for wake-phrase matching."""
    value = unicodedata.normalize("NFKC", text or "").lower()
    # Drop bidi/zero-width controls some transcripts carry.
    value = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", "", value)
    value = _ARABIC_DIACRITICS.sub("", value)
    replacements = {
        "إ": "ا",
        "أ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ى": "ي",
        "ؤ": "و",
        "ئ": "ي",
        "ة": "ه",
    }
    for source, target in replacements.items():
        value = value.replace(source, target)
    value = _NON_WORD.sub(" ", value)
    return " ".join(value.split())


@dataclass(frozen=True)
class WakeResult:
    detected: bool
    phrase: str
    matched_alias: str = ""
    command: str = ""
    original: str = ""


def _candidates(phrase: str, aliases: Iterable[str] | None) -> list[tuple[str, str]]:
    raw = [phrase, *(aliases or ())]
    seen = set()
    candidates = []
    for alias in raw:
        normalized = normalize_text(alias)
        if normalized and normalized not in seen:
            seen.add(normalized)
            candidates.append((alias, normalized))
    # Longest first, so «يا المساعد» wins over a shorter overlapping alias.
    return sorted(candidates, key=lambda item: len(item[1]), reverse=True)


def detect_wake_word(
    text: str,
    phrase: str = DEFAULT_WAKE_PHRASE,
    aliases: Iterable[str] | None = DEFAULT_WAKE_ALIASES,
) -> WakeResult:
    """Detect the wake phrase and return the remaining command text."""
    normalized = normalize_text(text)
    # STT confusions of the default phrase («يا» heard as «لا») count only at
    # the very start of the utterance, so ordinary mid-sentence speech such
    # as «قول لا مساعد ده» never triggers the assistant.
    if normalize_text(phrase) == normalize_text(DEFAULT_WAKE_PHRASE):
        fillers = "|".join(re.escape(normalize_text(f)) for f in _LEADING_FILLERS)
        for alias in sorted(_STT_CONFUSION_ALIASES, key=len, reverse=True):
            normalized_alias = normalize_text(alias)
            pattern = (
                rf"^(?:(?:{fillers})\s+)?{re.escape(normalized_alias)}(?!\S)\s*"
            )
            match = re.match(pattern, normalized)
            if match:
                return WakeResult(
                    detected=True,
                    phrase=phrase,
                    matched_alias=alias,
                    command=normalized[match.end() :].strip(),
                    original=text or "",
                )
    for alias, normalized_alias in _candidates(phrase, aliases):
        pattern = rf"(?<!\S){re.escape(normalized_alias)}(?!\S)"
        match = re.search(pattern, normalized)
        if not match:
            continue
        command = " ".join(
            (normalized[: match.start()] + " " + normalized[match.end() :]).split()
        )
        return WakeResult(
            detected=True,
            phrase=phrase,
            matched_alias=alias,
            command=command,
            original=text or "",
        )
    return WakeResult(
        detected=False,
        phrase=phrase,
        command=normalized,
        original=text or "",
    )


class WakeWordDetector:
    """Transcript trigger hook with a cooldown, ready for a mic loop."""

    def __init__(
        self,
        phrase: str = DEFAULT_WAKE_PHRASE,
        aliases: Iterable[str] | None = DEFAULT_WAKE_ALIASES,
        on_wake: Callable[[WakeResult], None] | None = None,
        cooldown_seconds: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.phrase = phrase or DEFAULT_WAKE_PHRASE
        self.aliases = tuple(aliases or ())
        self.on_wake = on_wake
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.clock = clock
        self._last_trigger = None

    @classmethod
    def from_config(cls, cfg: dict, on_wake=None):
        return cls(
            phrase=cfg.get("wake_word") or DEFAULT_WAKE_PHRASE,
            aliases=cfg.get("wake_word_aliases") or DEFAULT_WAKE_ALIASES,
            on_wake=on_wake,
            cooldown_seconds=cfg.get("wake_word_cooldown_seconds", 2.0),
        )

    def process_transcript(self, text: str) -> WakeResult:
        result = detect_wake_word(text, self.phrase, self.aliases)
        if not result.detected:
            return result
        now = self.clock()
        if (
            self._last_trigger is not None
            and now - self._last_trigger < self.cooldown_seconds
        ):
            return result
        self._last_trigger = now
        if self.on_wake is not None:
            self.on_wake(result)
        return result
