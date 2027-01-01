"""Keep a new season out of the library when it lacks the required audio language.

Only the audio tags in the header of one episode are read, and only for seasons
that have no .strm yet. A season whose language is unknown is kept.
"""
from __future__ import annotations

import json
import os

from palantreel.audio_language import media_has_audio_language, normalize_audio_language
from palantreel.core import DATA_DIR, probe_stream_media_info
from palantreel.provider_gate import ProviderBusy

STATE_FILE = os.path.join(DATA_DIR, "season_audio.json")
MAX_CHECKS_PER_SYNC = 30
PROBE_TIMEOUT_SEC = 20
PROVIDER_WAIT_SEC = 10
# This many failures in a row mean the provider is down: stop asking.
MAX_FAILURES_IN_A_ROW = 3
# A season that could not be read in this many syncs is added anyway.
MAX_FAILED_SYNCS = 3

OK = "ok"
REFUSED = "refused"
POSTPONED = "postponed"


def _has_strm(folder: str) -> bool:
    try:
        return any(name.lower().endswith(".strm") for name in os.listdir(folder))
    except OSError:
        return False


class SeasonAudioGate:
    """Decides, once per sync, whether each new season may be added."""

    def __init__(self, language: str, *, active: bool = True, state_file: str = "") -> None:
        state_file = state_file or STATE_FILE
        self.language = normalize_audio_language(language)
        self.active = active and bool(self.language)
        self.refused: list[str] = []
        self.postponed: list[str] = []
        self.checks = 0
        self._failures_in_a_row = 0
        self._stopped = False
        self._decisions: dict[tuple[str, int], str] = {}
        self._state_file = state_file
        # series id -> season -> {"language", "last_modified", "refused" | "failures"}
        self._state: dict[str, dict[str, dict]] = {}
        try:
            with open(state_file, encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                self._state = {str(k): v for k, v in data.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            pass

    def needs_revisit(self, series_id: str) -> bool:
        """True when a season was refused under a language that is no longer required."""
        return any(
            row.get("refused") and row.get("language") != self.language
            for row in self._state.get(str(series_id), {}).values()
        )

    def forget_old_language(self, series_id: str) -> None:
        for season, row in list(self._state.get(str(series_id), {}).items()):
            if row.get("language") != self.language:
                self._forget(str(series_id), season)

    def note_local(self, series_id: str, season: int) -> None:
        """The season has downloaded episodes, so it is not new."""
        self._decisions.setdefault((str(series_id), season), OK)

    def check(
        self, series_id: str, last_modified: str, season: int, season_dir: str, url: str, label: str
    ) -> str:
        if not self.active:
            return OK
        key = (str(series_id), season)
        if key not in self._decisions:
            decision = self._decide(key[0], str(last_modified), str(season), season_dir, url)
            self._decisions[key] = decision
            name = f"{label} S{season:02d}"
            if decision == REFUSED:
                self.refused.append(name)
            elif decision == POSTPONED:
                self.postponed.append(name)
        return self._decisions[key]

    def _decide(
        self, series_id: str, last_modified: str, season: str, season_dir: str, url: str
    ) -> str:
        row = self._state.get(series_id, {}).get(season) or {}
        if row.get("language") != self.language:
            row = {}
        if row.get("refused"):
            if last_modified and row.get("last_modified") == last_modified:
                return REFUSED
        elif _has_strm(season_dir):
            return OK

        if self._stopped or self.checks >= MAX_CHECKS_PER_SYNC:
            return POSTPONED
        self.checks += 1
        try:
            media = probe_stream_media_info(
                url, timeout=PROBE_TIMEOUT_SEC, wait=PROVIDER_WAIT_SEC
            )
        except ProviderBusy:
            self._stopped = True
            return POSTPONED

        base = {"language": self.language, "last_modified": last_modified}
        if media is None:
            self._failures_in_a_row += 1
            if self._failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                self._stopped = True
            failures = int(row.get("failures") or 0) + 1
            if failures >= MAX_FAILED_SYNCS:
                self._forget(series_id, season)
                return OK
            # A season refused before stays refused until it can be read again.
            self._state.setdefault(series_id, {})[season] = {**row, **base, "failures": failures}
            if row.get("refused"):
                self._state[series_id][season]["last_modified"] = row.get("last_modified")
            return POSTPONED

        self._failures_in_a_row = 0
        if media_has_audio_language(media, self.language) is False:
            self._state.setdefault(series_id, {})[season] = {**base, "refused": True}
            return REFUSED
        self._forget(series_id, season)
        return OK

    def _forget(self, series_id: str, season: str) -> None:
        seasons = self._state.get(series_id, {})
        seasons.pop(season, None)
        if not seasons:
            self._state.pop(series_id, None)

    def save(self) -> None:
        if not self._state and not os.path.exists(self._state_file):
            return
        os.makedirs(os.path.dirname(self._state_file), exist_ok=True)
        temporary = self._state_file + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(self._state, handle)
        os.replace(temporary, self._state_file)
