"""Share the provider's single connection between processes, and back off when blocked.

The provider allows one stream at a time and blocks the address when that is
exceeded or when requests come in bursts. The web UI, the watcher and the
proxy are separate processes, so the turn is a lock file in DATA_DIR.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import threading
import time
import urllib.request
from contextlib import contextmanager

from palantreel import core

# Answers the panel gives to everything while the address is blocked.
BLOCK_STATUSES = frozenset({401, 403, 404, 429})
PAUSE_SECONDS = (300, 600)
STATUS_MAX_AGE = 180
PLAY_WANTED_SECONDS = 45
GAVE_UP_SECONDS = 300

_local_lock = threading.Lock()
_gave_up_at = 0.0


class ProviderBusy(RuntimeError):
    """The single provider connection is in use."""


class ProviderPaused(RuntimeError):
    """The provider refused us a moment ago: no request is sent until later."""


def _path(name: str) -> str:
    return os.path.join(core.DATA_DIR, name)


def _read(name: str) -> dict:
    try:
        with open(_path(name), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(name: str, data: dict) -> None:
    os.makedirs(core.DATA_DIR, exist_ok=True)
    temporary = f"{_path(name)}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    os.replace(temporary, _path(name))


# --- API pause -------------------------------------------------------------


def _account(host: str, user: str) -> str:
    return hashlib.sha1(f"{host.rstrip('/')}|{user}".encode()).hexdigest()[:16]


def api_pause(host: str, user: str) -> dict:
    """{'since', 'until', 'failures'} while requests are held back, else {}."""
    entry = _read("provider_pause.json").get(_account(host, user))
    if isinstance(entry, dict) and float(entry.get("until") or 0) > time.time():
        return entry
    return {}


def check_api(host: str, user: str) -> None:
    entry = api_pause(host, user)
    if entry:
        since = time.strftime("%H:%M", time.localtime(entry["since"]))
        until = time.strftime("%H:%M", time.localtime(entry["until"]))
        raise ProviderPaused(
            f"Il fornitore non risponde dalle {since}. Prossimo tentativo alle {until}."
        )


def note_api_blocked(host: str, user: str) -> None:
    data = _read("provider_pause.json")
    key = _account(host, user)
    entry = data.get(key) if isinstance(data.get(key), dict) else {}
    failures = int(entry.get("failures") or 0) + 1
    now = time.time()
    data[key] = {
        "since": float(entry.get("since") or now),
        "until": now + PAUSE_SECONDS[min(failures, len(PAUSE_SECONDS)) - 1],
        "failures": failures,
    }
    _write("provider_pause.json", data)


def note_stream_refused(host: str, user: str) -> None:
    """A stream answered like a block. Have the account checked before the next one."""
    data = _read("provider_pause.json")
    now = time.time()
    data.setdefault(_account(host, user), {"since": now, "until": now, "failures": 0})
    _write("provider_pause.json", data)


def needs_check(host: str, user: str) -> float:
    """Start of an outage whose pause is over but not yet confirmed as ended, else 0."""
    entry = _read("provider_pause.json").get(_account(host, user))
    if isinstance(entry, dict) and float(entry.get("until") or 0) <= time.time():
        return float(entry.get("since") or 0)
    return 0.0


def note_api_ok(host: str, user: str) -> None:
    data = _read("provider_pause.json")
    entry = data.pop(_account(host, user), None)
    if isinstance(entry, dict):
        minutes = (time.time() - float(entry.get("since") or time.time())) / 60
        print(f"[provider] di nuovo raggiungibile dopo {minutes:.0f} minuti", flush=True)
        _write("provider_pause.json", data)


# --- Single stream ---------------------------------------------------------


def note_play() -> None:
    """The proxy is opening a stream for a viewer: downloads must step aside."""
    try:
        with open(_path("provider_play"), "w", encoding="utf-8"):
            pass
    except OSError:
        pass


def play_wanted() -> bool:
    try:
        return time.time() - os.path.getmtime(_path("provider_play")) < PLAY_WANTED_SECONDS
    except OSError:
        return False


def _proxy_streaming() -> bool:
    from palantreel.stream_proxy import stream_proxy_enabled, stream_proxy_port

    config = core.load_auto_download_config()
    if not stream_proxy_enabled(config):
        return False
    try:
        address = f"http://127.0.0.1:{stream_proxy_port(config)}/busy"
        with urllib.request.urlopen(address, timeout=2) as reply:
            return reply.read(8).strip() == b"1"
    except (OSError, ValueError):
        return False


def stream_in_use() -> bool:
    """A viewer or a download is reading from the provider."""
    if play_wanted():
        return True
    try:
        fresh = time.time() - os.path.getmtime(core.WATCHER_STATUS_FILE) < STATUS_MAX_AGE
    except OSError:
        fresh = False
    if fresh:
        status = core.load_watcher_status()
        if status.get("xtream_stream_active") or status.get("downloading"):
            return True
    return _proxy_streaming()


def is_provider_url(url: str) -> bool:
    text = (url or "").lower()
    return text.startswith("http") and "/p/movie/" not in text and "/p/episode/" not in text


@contextmanager
def stream_turn(url: str, *, wait: float = 90):
    """Hold the only provider connection for a short read, or raise ProviderBusy."""
    global _gave_up_at
    if not is_provider_url(url):
        yield
        return
    # After one timeout, do not make every following title wait as long.
    if time.time() - _gave_up_at < GAVE_UP_SECONDS and wait <= 90:
        wait = 0
    deadline = time.time() + wait
    os.makedirs(core.DATA_DIR, exist_ok=True)
    with open(_path("provider_stream.lock"), "a", encoding="utf-8") as handle:
        while True:
            if _local_lock.acquire(blocking=False):
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if not stream_in_use():
                        break
                    fcntl.flock(handle, fcntl.LOCK_UN)
                except OSError:
                    pass
                _local_lock.release()
            if time.time() >= deadline:
                _gave_up_at = time.time()
                raise ProviderBusy("connessione al fornitore già in uso")
            time.sleep(min(2.0, max(0.05, deadline - time.time())))
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
            _local_lock.release()


def wait_for_turn(seconds: float) -> None:
    """Let a short read finish before opening a long one. Never blocks for longer."""
    deadline = time.time() + seconds
    try:
        with open(_path("provider_stream.lock"), "a", encoding="utf-8") as handle:
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(handle, fcntl.LOCK_UN)
                    return
                except OSError:
                    if time.time() >= deadline:
                        return
                    time.sleep(0.2)
    except OSError:
        return
