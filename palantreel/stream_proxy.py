"""Progressive HTTP proxy for movie and episode .strm playback.

GuamaFlix cannot switch mid-play via remote control. Instead, .strm files point
here; on Play the proxy relays Xtream (passthrough) or optionally downloads to
[LOCAL] and serves Range requests for bytes already on disk.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

import requests

from palantreel import provider_gate
from palantreel.core import (
    DATA_DIR,
    DEFAULT_SERIES_DEST,
    DOWNLOAD_MOVIES_PATH,
    DOWNLOAD_TV_PATH,
    LOCAL_DOWNLOAD_MARKER,
    MOVIE_STRM_URL_SIDECAR,
    build_episode_output,
    build_movie_output,
    growing_download_bytes,
    load_auto_download_config,
    load_json_file,
    prepare_output_dir,
    write_movie_strm_url_sidecar,
)

PROXY_REGISTRY_FILE = os.environ.get(
    "PROXY_REGISTRY_FILE", os.path.join(DATA_DIR, "proxy_registry.json")
)
# One small file per key. The sync writes it beside the registry. Playback
# reads it only when that key is missing from the registry, so existing .strm
# URLs keep resolving the way they do today.
PROXY_KEYS_DIR = os.environ.get(
    "PROXY_KEYS_DIR", os.path.join(DATA_DIR, "proxy_keys")
)
_PROXY_KEY_RE = re.compile(r"^[a-f0-9]{8,64}$")
DEFAULT_PROXY_PORT = 8510
DEFAULT_BITRATE_BPS = 2_000_000
_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
_JOBS_LOCK = threading.RLock()
_JOBS: dict[str, "ProxyJob"] = {}
_REGISTRY_LOCK = threading.RLock()
_REGISTRY_CACHE: dict | None = None
_REGISTRY_DIRTY = 0
_REGISTRY_FLUSH_EVERY = 250
# mtime of the file currently reflected by _REGISTRY_CACHE. The HTTP process
# and the sync process do not share memory; a newer file means the other
# process registered titles this cache has not seen yet.
_REGISTRY_LOADED_NS: int | None = None
# Provider allows one Xtream connection. Same episode may use 2 slots
# (play + MP4 moov/index). Skip intro/recap preempts those GETs.
# A play aborts a library scan, never another play. The viewer who holds the
# slot keeps it; a second title waits until that play ends. A seek on the
# title already playing still preempts that read. Probes (share) never steal.
# Library scans (User-Agent Silo/mediasource) never abort a play.
_XTREAM_SLOT_LOCK = threading.Lock()
_XTREAM_HOLDER: str | None = None
_XTREAM_HOLDER_ORIGIN: str | None = None
_XTREAM_NEXT_GEN = 0
_XTREAM_LIVE_GENS: set[int] = set()
_XTREAM_ABORT = threading.Event()
_XTREAM_IDLE = threading.Event()
_XTREAM_IDLE.set()
_XTREAM_SLOT_COUNTS: dict[str, int] = {}
# Silo/playback and Lavf reads currently open, by proxy key. A mediasource
# read of that same key is remux/index for the title being watched.
_XTREAM_CLIENT_PLAYS: dict[str, int] = {}
# Passthrough handlers that acquired a slot and have not finished yet.
_XTREAM_INFLIGHT: dict[str, int] = {}
XTREAM_SAME_KEY_SLOTS = 2
# One retry is enough for a single Xtream 404; a longer outage still fails.
_REMOTE_404_RETRY_SECONDS = 0.4
# Last N bytes of an MP4 are treated as index/moov, not Skip.
_INDEX_TAIL_BYTES = 8 * 1024 * 1024


def xtream_passthrough_begin(key: str, *, preempt_same: bool = True) -> str | None:
    """Take an Xtream slot, or return the key that already holds it."""
    mode = "preempt" if preempt_same else "share"
    _blocker, _gen = xtream_passthrough_acquire(key, mode=mode)
    return _blocker


def _passthrough_should_preempt(
    start: int | None,
    *,
    total_size: int = 0,
) -> bool:
    """True only for a mid-file Skip seek — not start, EOF, or moov tail."""
    if start is None or int(start) <= 0:
        return False
    total = int(total_size or 0)
    if total > 0 and int(start) >= total:
        return False
    if _passthrough_is_index_range(start, total):
        return False
    return True


def _passthrough_is_index_range(start: int | None, total_size: int) -> bool:
    if start is None:
        return False
    total = int(total_size or 0)
    pos = int(start)
    if total <= 0 or pos <= 0 or pos >= total:
        return False
    return pos >= max(0, total - _INDEX_TAIL_BYTES)


def _range_is_past_eof(start: int | None, total_size: int) -> bool:
    total = int(total_size or 0)
    return start is not None and total > 0 and int(start) >= total


def _passthrough_slot_mode(
    start: int | None,
    *,
    total_size: int = 0,
    is_probe: bool = False,
    head_only: bool = False,
) -> str:
    if head_only or is_probe:
        return "share"
    if _passthrough_should_preempt(start, total_size=total_size):
        return "preempt"
    if _passthrough_is_index_range(start, int(total_size or 0)):
        return "share"
    return "primary"


def _ua_is_client_play(user_agent: str) -> bool:
    """True for the reader that is the viewer's play, not the library scan."""
    ua = (user_agent or "").lower()
    if "silo/mediasource" in ua:
        return False
    return "silo/playback" in ua or "lavf" in ua


def _key_has_client_play(key: str) -> bool:
    token = str(key or "").strip()
    if not token:
        return False
    with _XTREAM_SLOT_LOCK:
        return int(_XTREAM_CLIENT_PLAYS.get(token, 0)) > 0


def _note_client_play(key: str, delta: int) -> None:
    token = str(key or "").strip()
    if not token or not delta:
        return
    with _XTREAM_SLOT_LOCK:
        left = int(_XTREAM_CLIENT_PLAYS.get(token, 0)) + int(delta)
        if left <= 0:
            _XTREAM_CLIENT_PLAYS.pop(token, None)
        else:
            _XTREAM_CLIENT_PLAYS[token] = left


def _note_inflight(key: str, delta: int) -> None:
    token = str(key or "").strip()
    if not token or not delta:
        return
    with _XTREAM_SLOT_LOCK:
        left = int(_XTREAM_INFLIGHT.get(token, 0)) + int(delta)
        if left <= 0:
            _XTREAM_INFLIGHT.pop(token, None)
        else:
            _XTREAM_INFLIGHT[token] = left


def _release_slot_if_idle(key: str) -> None:
    """Drop a holder that has no passthrough request left.

    Seek storms can leave the slot count above zero after the last GET ends.
    The next library scan then sees xtream busy until the proxy restarts.
    """
    token = str(key or "").strip()
    if not token:
        return
    global _XTREAM_HOLDER, _XTREAM_HOLDER_ORIGIN
    with _XTREAM_SLOT_LOCK:
        if _XTREAM_HOLDER != token:
            return
        if int(_XTREAM_INFLIGHT.get(token, 0)) > 0:
            return
        _XTREAM_HOLDER = None
        _XTREAM_HOLDER_ORIGIN = None
        _XTREAM_SLOT_COUNTS.clear()
        _XTREAM_LIVE_GENS.clear()
        _XTREAM_ABORT.clear()
        _XTREAM_IDLE.set()


def _passthrough_request_origin(
    user_agent: str, *, is_probe: bool = False, key: str = ""
) -> str:
    """Classify the reader.

    Silo library scan and ffprobe use ``Silo/mediasource``. Direct play uses
    ``Silo/playback``. Remux uses mediasource too, but only while that same
    title already has a Silo/playback or Lavf read open.
    """
    if "silo/mediasource" in (user_agent or "").lower():
        if key and _key_has_client_play(key):
            return "play"
        return "scan"
    return "play"


def _xtream_take_slot(token: str, origin: str = "play") -> int:
    global _XTREAM_HOLDER, _XTREAM_HOLDER_ORIGIN, _XTREAM_NEXT_GEN
    _XTREAM_NEXT_GEN += 1
    gen = _XTREAM_NEXT_GEN
    _XTREAM_LIVE_GENS.add(gen)
    _XTREAM_HOLDER = token
    _XTREAM_HOLDER_ORIGIN = "scan" if origin == "scan" else "play"
    _XTREAM_SLOT_COUNTS[token] = _XTREAM_SLOT_COUNTS.get(token, 0) + 1
    _XTREAM_INFLIGHT[token] = _XTREAM_INFLIGHT.get(token, 0) + 1
    _XTREAM_ABORT.clear()
    _XTREAM_IDLE.clear()
    return gen


def xtream_passthrough_acquire(
    key: str,
    *,
    preempt_same: bool = True,
    mode: str | None = None,
    origin: str | None = None,
) -> tuple[str | None, int]:
    """Return (blocker_or_None, generation). generation is 0 if blocked.

    mode: primary (play start), share (index/probe, up to 2), preempt (Skip).
    A play aborts a scan, including a scan of the same episode. A play never
    aborts a different title that is already playing; that second play is
    denied until the holder ends. A seek (preempt) on the title already
    playing still replaces that read. share never steals another title.
    origin "scan" (library ffprobe) never aborts a play.
    """
    token = str(key or "").strip()
    if not token:
        return None, 0
    slot_mode = (mode or ("preempt" if preempt_same else "share")).strip() or "share"
    request_origin = "scan" if origin == "scan" else "play"
    while True:
        wait_idle = False
        with _XTREAM_SLOT_LOCK:
            holder = _XTREAM_HOLDER
            holder_origin = _XTREAM_HOLDER_ORIGIN or "play"
            count = int(_XTREAM_SLOT_COUNTS.get(token, 0) if holder == token else 0)
            if holder is None:
                return None, _xtream_take_slot(token, request_origin)
            # A library scan must not kick the episode that is playing,
            # including a scan of that same episode.
            if request_origin == "scan" and holder_origin == "play":
                return holder, 0
            # Playback replaces whatever the scanner is reading.
            if request_origin == "play" and holder_origin == "scan":
                _XTREAM_ABORT.set()
                wait_idle = True
            elif holder != token:
                # Probe/index must not kick the title that is playing.
                if slot_mode == "share":
                    return holder, 0
                # A library scan waits for the scan already reading.
                if request_origin == "scan":
                    return holder, 0
                # Another viewer's play is denied until that play ends.
                if request_origin == "play" and holder_origin == "play":
                    return holder, 0
                _XTREAM_ABORT.set()
                wait_idle = True
            elif slot_mode == "share" and count < XTREAM_SAME_KEY_SLOTS:
                return None, _xtream_take_slot(token, request_origin)
            elif slot_mode == "primary" and count < XTREAM_SAME_KEY_SLOTS:
                # Silo remux (video) + embedded subtitle extract both open a
                # full body on the same episode. Allow the same-key budget.
                return None, _xtream_take_slot(token, request_origin)
            elif slot_mode == "primary":
                # Beyond the same-key budget, duplicate bytes=0- must not open
                # another full Xtream body.
                return holder, 0
            elif slot_mode != "preempt":
                return holder, 0
            else:
                _XTREAM_ABORT.set()
                wait_idle = True
        if wait_idle:
            _XTREAM_IDLE.wait(timeout=4.0)
            with _XTREAM_SLOT_LOCK:
                holder = _XTREAM_HOLDER
                holder_origin = _XTREAM_HOLDER_ORIGIN or "play"
                if request_origin == "scan" and holder is not None and holder_origin == "play":
                    return holder, 0
                if (
                    request_origin == "play"
                    and holder is not None
                    and holder != token
                    and holder_origin == "play"
                ):
                    return holder, 0
                if holder is None or holder == token:
                    if holder == token:
                        _XTREAM_LIVE_GENS.clear()
                        _XTREAM_SLOT_COUNTS.clear()
                    return None, _xtream_take_slot(token, request_origin)
                # Previous title did not release in time: force-take.
                _XTREAM_LIVE_GENS.clear()
                _XTREAM_SLOT_COUNTS.clear()
                return None, _xtream_take_slot(token, request_origin)
        return holder, 0


def xtream_passthrough_aborted(gen: int) -> bool:
    with _XTREAM_SLOT_LOCK:
        return _XTREAM_ABORT.is_set() or int(gen or 0) not in _XTREAM_LIVE_GENS


def xtream_passthrough_end(key: str, gen: int | None = None) -> None:
    token = str(key or "").strip()
    if not token:
        return
    global _XTREAM_HOLDER, _XTREAM_HOLDER_ORIGIN
    with _XTREAM_SLOT_LOCK:
        if _XTREAM_HOLDER != token:
            return
        stale = False
        if gen is not None:
            gid = int(gen)
            if gid in _XTREAM_LIVE_GENS:
                _XTREAM_LIVE_GENS.discard(gid)
            else:
                # A seek already replaced this generation. Still drop the
                # in-flight count so the last finished GET releases the slot.
                stale = True
        inflight = int(_XTREAM_INFLIGHT.get(token, 0)) - 1
        if inflight <= 0:
            _XTREAM_INFLIGHT.pop(token, None)
        else:
            _XTREAM_INFLIGHT[token] = inflight
        if not stale:
            left = int(_XTREAM_SLOT_COUNTS.get(token, 1)) - 1
            if left > 0:
                _XTREAM_SLOT_COUNTS[token] = left
            else:
                inflight = 0
        if inflight <= 0:
            _XTREAM_HOLDER = None
            _XTREAM_HOLDER_ORIGIN = None
            _XTREAM_SLOT_COUNTS.clear()
            _XTREAM_LIVE_GENS.clear()
            _XTREAM_INFLIGHT.pop(token, None)
            _XTREAM_ABORT.clear()
            _XTREAM_IDLE.set()


def xtream_passthrough_reset() -> None:
    """Tests only."""
    global _XTREAM_HOLDER, _XTREAM_HOLDER_ORIGIN, _XTREAM_NEXT_GEN
    with _XTREAM_SLOT_LOCK:
        _XTREAM_HOLDER = None
        _XTREAM_HOLDER_ORIGIN = None
        _XTREAM_NEXT_GEN = 0
        _XTREAM_LIVE_GENS.clear()
        _XTREAM_SLOT_COUNTS.clear()
        _XTREAM_CLIENT_PLAYS.clear()
        _XTREAM_INFLIGHT.clear()
        _XTREAM_ABORT.clear()
        _XTREAM_IDLE.set()


def movie_proxy_key(folder_name: str) -> str:
    return hashlib.sha256(str(folder_name or "").encode("utf-8")).hexdigest()[:20]


def episode_proxy_key(series_folder: str, season: int, episode: int) -> str:
    token = f"{series_folder}|S{int(season):02d}E{int(episode):02d}"
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:20]


def _series_dest(config: dict | None = None) -> str:
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    dest = str(cfg.get("series_dest") or "").strip()
    return dest or DEFAULT_SERIES_DEST or DOWNLOAD_TV_PATH


def stream_proxy_enabled(config: dict | None = None) -> bool:
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    return bool(cfg.get("stream_proxy_enabled"))


def stream_proxy_host(config: dict | None = None) -> str:
    """Host/IP reachable by the TV client (LAN or Tailscale). Empty = proxy URLs disabled."""
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    return str(cfg.get("stream_proxy_host") or os.environ.get("STREAM_PROXY_HOST") or "").strip()


def stream_proxy_port(config: dict | None = None) -> int:
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    try:
        return max(1, int(cfg.get("stream_proxy_port") or DEFAULT_PROXY_PORT))
    except (TypeError, ValueError):
        return DEFAULT_PROXY_PORT


def stream_proxy_download_enabled(config: dict | None = None) -> bool:
    """When False, proxy only passthroughs Xtream (no [LOCAL] download)."""
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    return bool(cfg.get("stream_proxy_download", False))


def is_stream_proxy_url(url: str) -> bool:
    text = (url or "").strip().lower()
    if not text:
        return False
    return "/p/movie/" in text or "/p/episode/" in text


def build_movie_proxy_url(
    folder_name: str,
    *,
    config: dict | None = None,
) -> str:
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    host = stream_proxy_host(cfg)
    if not host:
        raise ValueError("stream_proxy_host is not configured")
    port = stream_proxy_port(cfg)
    key = movie_proxy_key(folder_name)
    return f"http://{host}:{port}/p/movie/{key}"


def build_episode_proxy_url(
    series_folder: str,
    season: int,
    episode: int,
    *,
    config: dict | None = None,
) -> str:
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    host = stream_proxy_host(cfg)
    if not host:
        raise ValueError("stream_proxy_host is not configured")
    port = stream_proxy_port(cfg)
    key = episode_proxy_key(series_folder, season, episode)
    return f"http://{host}:{port}/p/episode/{key}"


def build_episode_sub_proxy_url(
    series_folder: str,
    season: int,
    episode: int,
    *,
    config: dict | None = None,
) -> str:
    """HTTP URL for the subtitle file next to the episode .strm (for JF clients)."""
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    host = stream_proxy_host(cfg)
    if not host:
        raise ValueError("stream_proxy_host is not configured")
    port = stream_proxy_port(cfg)
    key = episode_proxy_key(series_folder, season, episode)
    return f"http://{host}:{port}/p/sub/episode/{key}.srt"


def resolve_episode_subtitle_path(entry: dict) -> str | None:
    """Find the subtitle in the chosen language beside strm (or download branch)."""
    from palantreel.subtitles.auto_subtitles import language_tags

    tags = language_tags(str(load_auto_download_config().get("auto_subs_language") or ""))

    def in_language(filename: str) -> bool:
        return any(f".{tag}." in filename for tag in tags)

    candidates: list[str] = []
    strm = str(entry.get("strm_path") or "").strip()
    if strm:
        base, _ext = os.path.splitext(strm)
        for ending in (".srt", ".forced.srt"):
            candidates.extend(f"{base}.{tag}{ending}" for tag in tags)
        folder = os.path.dirname(strm)
        name = os.path.basename(base)
        if os.path.isdir(folder):
            try:
                for fn in os.listdir(folder):
                    lower = fn.lower()
                    if name.lower() in lower and lower.endswith(".srt") and in_language(lower):
                        candidates.append(os.path.join(folder, fn))
            except OSError:
                pass
    series_folder = str(entry.get("series_folder") or "").strip()
    season = entry.get("season")
    episode = entry.get("episode")
    if series_folder and season is not None and episode is not None:
        season_dir = os.path.join(
            DOWNLOAD_TV_PATH, series_folder, f"Season {int(season):02d}"
        )
        needle = f"S{int(season):02d}E{int(episode):02d}".lower()
        if os.path.isdir(season_dir):
            try:
                for fn in os.listdir(season_dir):
                    lower = fn.lower()
                    if needle in lower and lower.endswith(".srt") and in_language(lower):
                        candidates.append(os.path.join(season_dir, fn))
            except OSError:
                pass
    seen: set[str] = set()
    for path in candidates:
        real = os.path.realpath(path) if path else ""
        if not real or real in seen:
            continue
        seen.add(real)
        if os.path.isfile(real) and os.path.getsize(real) > 20:
            return real
    return None


def _registry_mtime_ns() -> int | None:
    try:
        return os.stat(PROXY_REGISTRY_FILE).st_mtime_ns
    except OSError:
        return None


def _store_registry(data: object, mtime_ns: int | None) -> dict:
    """Replace the in-memory registry. Caller must hold _REGISTRY_LOCK."""
    global _REGISTRY_CACHE, _REGISTRY_LOADED_NS
    movies = data.get("movies") if isinstance(data, dict) else None
    episodes = data.get("episodes") if isinstance(data, dict) else None
    _REGISTRY_CACHE = {
        "movies": movies if isinstance(movies, dict) else {},
        "episodes": episodes if isinstance(episodes, dict) else {},
    }
    _REGISTRY_LOADED_NS = mtime_ns
    return _REGISTRY_CACHE


def _load_registry() -> dict:
    """Return registry dict (cached in-process). Caller must hold _REGISTRY_LOCK.

    Reloads when another process replaces the file, unless this process still
    has unsaved registrations. Those must not be dropped by a disk read.
    """
    if _REGISTRY_CACHE is not None and _REGISTRY_DIRTY > 0:
        return _REGISTRY_CACHE
    mtime_ns = _registry_mtime_ns()
    if _REGISTRY_CACHE is not None and mtime_ns == _REGISTRY_LOADED_NS:
        return _REGISTRY_CACHE
    # Stat before the read. If the file is replaced mid-read, remember the
    # older mtime so the next lookup reloads instead of keeping a mix.
    data = load_json_file(PROXY_REGISTRY_FILE, {"movies": {}, "episodes": {}})
    after_ns = _registry_mtime_ns()
    remembered = mtime_ns if mtime_ns != after_ns else after_ns
    return _store_registry(data, remembered)


def _save_registry(data: dict) -> None:
    """Persist registry to disk. Caller must hold _REGISTRY_LOCK."""
    global _REGISTRY_CACHE, _REGISTRY_DIRTY, _REGISTRY_LOADED_NS
    _REGISTRY_CACHE = data
    os.makedirs(os.path.dirname(PROXY_REGISTRY_FILE) or ".", exist_ok=True)
    tmp = PROXY_REGISTRY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        # Compact JSON: registry is large; indent made sync rewrite every episode unbearable.
        json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, PROXY_REGISTRY_FILE)
    try:
        os.chmod(PROXY_REGISTRY_FILE, 0o600)
    except OSError:
        pass
    _REGISTRY_DIRTY = 0
    # This process just wrote the file. Remember that mtime so the next lookup
    # does not parse the registry again.
    _REGISTRY_LOADED_NS = _registry_mtime_ns()


def flush_proxy_registry() -> None:
    """Force-write any dirty in-memory registry entries to disk."""
    global _REGISTRY_DIRTY
    with _REGISTRY_LOCK:
        if _REGISTRY_CACHE is None or _REGISTRY_DIRTY <= 0:
            return
        _save_registry(_REGISTRY_CACHE)


def retarget_proxy_registry_remote_urls(
    host: str,
    user: str,
    password: str,
    *,
    only_from_host: str = "",
) -> dict:
    """Rewrite remote_url fields in the proxy registry to new Xtream credentials.

    .strm files that already point at /p/movie/ or /p/episode/ stay unchanged, so
    Silo does not see path or content churn.
    """
    from palantreel.xtream_retarget import retarget_xtream_media_url

    result = {"movies_updated": 0, "episodes_updated": 0, "errors": []}
    host = (host or "").strip()
    user = (user or "").strip()
    password = (password or "").strip()
    if not host or not user or not password:
        result["errors"].append("missing_credentials")
        return result
    with _REGISTRY_LOCK:
        data = _load_registry()
        dirty = False
        for bucket, counter in (
            ("movies", "movies_updated"),
            ("episodes", "episodes_updated"),
        ):
            entries = data.get(bucket)
            if not isinstance(entries, dict):
                continue
            for key, entry in list(entries.items()):
                if not isinstance(entry, dict):
                    continue
                current = str(entry.get("remote_url") or "").strip()
                if not current:
                    continue
                try:
                    new_url = retarget_xtream_media_url(
                        current,
                        host,
                        user,
                        password,
                        only_from_host=only_from_host,
                    )
                except Exception as exc:  # noqa: BLE001
                    result["errors"].append(f"{bucket}/{key}:{exc}")
                    continue
                if not new_url or new_url == current:
                    continue
                entry["remote_url"] = new_url
                entry["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                entries[key] = entry
                result[counter] += 1
                dirty = True
        if dirty:
            _save_registry(data)
    # Per-title key files win over the registry at playback: they must follow too.
    for kind in ("movie", "episode"):
        try:
            names = os.listdir(os.path.join(PROXY_KEYS_DIR, kind))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".json"):
                continue
            entry = _read_proxy_key_file(kind, name[: -len(".json")])
            current = str((entry or {}).get("remote_url") or "").strip()
            if not current:
                continue
            try:
                new_url = retarget_xtream_media_url(
                    current, host, user, password, only_from_host=only_from_host
                )
            except Exception as exc:  # noqa: BLE001
                result["errors"].append(f"{kind}/{name}:{exc}")
                continue
            if new_url and new_url != current:
                entry["remote_url"] = new_url
                entry["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                _write_proxy_key_file(entry)
    return result


def _registry_entry_unchanged(prev: dict | None, entry: dict, keys: tuple[str, ...]) -> bool:
    if not isinstance(prev, dict):
        return False
    return all(prev.get(k) == entry.get(k) for k in keys)


def _proxy_key_path(kind: str, key: str) -> str | None:
    if kind not in ("movie", "episode"):
        return None
    if not _PROXY_KEY_RE.fullmatch(str(key or "")):
        return None
    return os.path.join(PROXY_KEYS_DIR, kind, f"{key}.json")


def _write_proxy_key_file(entry: dict, *, only_if_missing: bool = False) -> None:
    """Store one registry entry as its own file. Atomic replace, no partial JSON."""
    if not isinstance(entry, dict):
        return
    path = _proxy_key_path(str(entry.get("kind") or ""), str(entry.get("key") or ""))
    if not path:
        return
    if only_if_missing and os.path.isfile(path):
        return
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(entry, handle, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _read_proxy_key_file(kind: str, key: str) -> dict | None:
    path = _proxy_key_path(kind, key)
    if not path or not os.path.isfile(path):
        return None
    data = load_json_file(path, {})
    if not isinstance(data, dict) or str(data.get("key") or "") != key:
        return None
    if str(data.get("kind") or kind) != kind:
        return None
    return dict(data)


def _registry_or_key_file(kind: str, key: str) -> dict | None:
    """Per-key file first. The registry remains the miss path for older titles."""
    entry = _read_proxy_key_file(kind, key)
    if entry is not None:
        return entry
    bucket = "movies" if kind == "movie" else "episodes"
    with _REGISTRY_LOCK:
        data = _load_registry()
        found = data[bucket].get(key)
        return dict(found) if isinstance(found, dict) else None


def backfill_proxy_key_files(*, kinds: tuple[str, ...] = ("movie", "episode")) -> dict:
    """Write one key file for each registry entry that does not already have one."""
    written = {"movie": 0, "episode": 0, "skipped": 0}
    with _REGISTRY_LOCK:
        data = _load_registry()
        snapshots = {
            "movie": [dict(e) for e in data["movies"].values() if isinstance(e, dict)],
            "episode": [dict(e) for e in data["episodes"].values() if isinstance(e, dict)],
        }
    for kind in kinds:
        if kind not in snapshots:
            continue
        for entry in snapshots[kind]:
            key = str(entry.get("key") or "")
            path = _proxy_key_path(kind, key)
            if not path:
                written["skipped"] += 1
                continue
            if os.path.isfile(path):
                written["skipped"] += 1
                continue
            entry = dict(entry)
            entry["key"] = key
            entry["kind"] = kind
            _write_proxy_key_file(entry)
            written[kind] += 1
    return written

def register_movie_proxy(
    *,
    folder_name: str,
    remote_url: str,
    local_path: str,
    strm_path: str = "",
    bitrate_bps: int = 0,
    ext: str = "mkv",
    write_sidecar: bool = True,
    save: bool = True,
) -> str:
    """Register a movie for proxy playback; returns the proxy key."""
    folder_name = str(folder_name or "").strip()
    remote_url = str(remote_url or "").strip()
    if not folder_name or not remote_url:
        raise ValueError("folder_name and remote_url are required")
    key = movie_proxy_key(folder_name)
    if not local_path:
        _folder, local_path = build_movie_output(
            folder_name, ext or "mkv", DOWNLOAD_MOVIES_PATH
        )
    entry = {
        "key": key,
        "kind": "movie",
        "folder": folder_name,
        "remote_url": remote_url,
        "local_path": os.path.realpath(local_path),
        "strm_path": os.path.realpath(strm_path) if strm_path else "",
        "bitrate_bps": int(bitrate_bps or 0),
        "ext": str(ext or "mkv").lstrip("."),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    key_file_entry: dict | None = None
    key_file_only_if_missing = False
    with _REGISTRY_LOCK:
        global _REGISTRY_DIRTY
        data = _load_registry()
        prev = data["movies"].get(key)
        if _registry_entry_unchanged(
            prev,
            entry,
            ("remote_url", "local_path", "strm_path", "ext"),
        ):
            key_file_entry = prev if isinstance(prev, dict) else entry
            key_file_only_if_missing = True
        else:
            entry["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            data["movies"][key] = entry
            _REGISTRY_DIRTY += 1
            if save and _REGISTRY_DIRTY >= _REGISTRY_FLUSH_EVERY:
                _save_registry(data)
            key_file_entry = entry
    if key_file_entry:
        _write_proxy_key_file(key_file_entry, only_if_missing=key_file_only_if_missing)
    if write_sidecar and not key_file_only_if_missing:
        write_movie_strm_url_sidecar(local_path, remote_url, strm_path=strm_path or None)
    return key


def register_movies_batch(entries: list[dict]) -> int:
    """Bulk-register movies in one registry write. Each entry needs folder/remote_url/local_path."""
    if not entries:
        return 0
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    stored: list[dict] = []
    with _REGISTRY_LOCK:
        data = _load_registry()
        for raw in entries:
            folder_name = str(raw.get("folder") or "").strip()
            remote_url = str(raw.get("remote_url") or "").strip()
            local_path = str(raw.get("local_path") or "").strip()
            if not folder_name or not remote_url or not local_path:
                continue
            key = movie_proxy_key(folder_name)
            strm_path = str(raw.get("strm_path") or "")
            entry = {
                "key": key,
                "kind": "movie",
                "folder": folder_name,
                "remote_url": remote_url,
                "local_path": os.path.realpath(local_path),
                "strm_path": os.path.realpath(strm_path) if strm_path else "",
                "bitrate_bps": int(raw.get("bitrate_bps") or 0),
                "ext": str(raw.get("ext") or "mkv").lstrip("."),
                "updated_at": now,
            }
            data["movies"][key] = entry
            stored.append(entry)
        _save_registry(data)
    for entry in stored:
        _write_proxy_key_file(entry)
    return len(entries)


def get_movie_proxy_entry(key: str) -> dict | None:
    return _registry_or_key_file("movie", key)


def update_episode_proxy_local_path(
    *,
    series_folder: str,
    season: int,
    episode: int,
    local_path: str,
) -> bool:
    """Update only local_path for an existing episode registry entry."""
    key = episode_proxy_key(series_folder, int(season), int(episode))
    with _REGISTRY_LOCK:
        global _REGISTRY_DIRTY
        data = _load_registry()
        entry = data["episodes"].get(key)
        if not isinstance(entry, dict):
            return False
        entry = dict(entry)
        entry["local_path"] = os.path.realpath(local_path) if local_path else ""
        entry["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        data["episodes"][key] = entry
        _REGISTRY_DIRTY += 1
        _save_registry(data)
    _write_proxy_key_file(entry)
    return True


def clear_episode_proxy_local_path(
    *,
    series_folder: str,
    season: int,
    episode: int,
) -> bool:
    return update_episode_proxy_local_path(
        series_folder=series_folder,
        season=season,
        episode=episode,
        local_path="",
    )


def get_episode_proxy_entry_by_ids(
    series_folder: str, season: int, episode: int
) -> dict | None:
    return get_episode_proxy_entry(episode_proxy_key(series_folder, season, episode))


def register_episode_proxy(
    *,
    series_folder: str,
    season: int,
    episode: int,
    remote_url: str,
    local_path: str,
    strm_path: str = "",
    bitrate_bps: int = 0,
    ext: str = "mkv",
    save: bool = True,
) -> str:
    """Register an episode for proxy playback; returns the proxy key."""
    series_folder = str(series_folder or "").strip()
    remote_url = str(remote_url or "").strip()
    season_i = int(season)
    episode_i = int(episode)
    if not series_folder or not remote_url or season_i < 0 or episode_i < 0:
        raise ValueError("series_folder, remote_url, season, and episode are required")
    key = episode_proxy_key(series_folder, season_i, episode_i)
    if not local_path:
        _folder, local_path = build_episode_output(
            series_folder, season_i, episode_i, ext or "mkv", DOWNLOAD_TV_PATH
        )
    entry = {
        "key": key,
        "kind": "episode",
        "series_folder": series_folder,
        "season": season_i,
        "episode": episode_i,
        "remote_url": remote_url,
        "local_path": os.path.realpath(local_path),
        "strm_path": os.path.realpath(strm_path) if strm_path else "",
        "bitrate_bps": int(bitrate_bps or 0),
        "ext": str(ext or "mkv").lstrip("."),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    key_file_entry: dict | None = None
    key_file_only_if_missing = False
    with _REGISTRY_LOCK:
        global _REGISTRY_DIRTY
        data = _load_registry()
        prev = data["episodes"].get(key)
        if _registry_entry_unchanged(
            prev,
            entry,
            ("remote_url", "local_path", "strm_path", "ext", "season", "episode", "series_folder"),
        ):
            key_file_entry = prev if isinstance(prev, dict) else entry
            key_file_only_if_missing = True
        else:
            data["episodes"][key] = entry
            _REGISTRY_DIRTY += 1
            if save and _REGISTRY_DIRTY >= _REGISTRY_FLUSH_EVERY:
                _save_registry(data)
            key_file_entry = entry
    if key_file_entry:
        _write_proxy_key_file(key_file_entry, only_if_missing=key_file_only_if_missing)
    return key


def register_episodes_batch(entries: list[dict]) -> int:
    """Bulk-register episodes in one registry write."""
    if not entries:
        return 0
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    stored: list[dict] = []
    with _REGISTRY_LOCK:
        data = _load_registry()
        for raw in entries:
            series_folder = str(raw.get("series_folder") or "").strip()
            remote_url = str(raw.get("remote_url") or "").strip()
            local_path = str(raw.get("local_path") or "").strip()
            try:
                season_i = int(raw.get("season"))
                episode_i = int(raw.get("episode"))
            except (TypeError, ValueError):
                continue
            if not series_folder or not remote_url or not local_path:
                continue
            if season_i < 0 or episode_i < 0:
                continue
            key = episode_proxy_key(series_folder, season_i, episode_i)
            strm_path = str(raw.get("strm_path") or "")
            entry = {
                "key": key,
                "kind": "episode",
                "series_folder": series_folder,
                "season": season_i,
                "episode": episode_i,
                "remote_url": remote_url,
                "local_path": os.path.realpath(local_path),
                "strm_path": os.path.realpath(strm_path) if strm_path else "",
                "bitrate_bps": int(raw.get("bitrate_bps") or 0),
                "ext": str(raw.get("ext") or "mkv").lstrip("."),
                "updated_at": now,
            }
            data["episodes"][key] = entry
            stored.append(entry)
        _save_registry(data)
    for entry in stored:
        _write_proxy_key_file(entry)
    return len(entries)


def get_episode_proxy_entry(key: str) -> dict | None:
    return _registry_or_key_file("episode", key)


def get_proxy_entry(key: str) -> dict | None:
    return get_movie_proxy_entry(key) or get_episode_proxy_entry(key)


def resolve_movie_play_url(
    *,
    folder_name: str,
    remote_url: str,
    strm_path: str,
    ext: str = "mkv",
    config: dict | None = None,
    write_sidecar: bool = True,
) -> str:
    """Return proxy URL when enabled, else the remote Xtream URL."""
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    folder_name = str(folder_name or "").strip()
    remote_url = str(remote_url or "").strip()
    _folder, local_path = build_movie_output(
        folder_name, ext or "mkv", DOWNLOAD_MOVIES_PATH, strm_path=strm_path
    )
    # Sidecar/download dir only when we actually download locals.
    do_sidecar = write_sidecar and stream_proxy_download_enabled(cfg)
    if do_sidecar:
        write_movie_strm_url_sidecar(local_path, remote_url, strm_path=strm_path)
    if not stream_proxy_enabled(cfg) or not stream_proxy_host(cfg):
        return remote_url
    register_movie_proxy(
        folder_name=folder_name,
        remote_url=remote_url,
        local_path=local_path,
        strm_path=strm_path,
        ext=ext,
        write_sidecar=False,
    )
    return build_movie_proxy_url(folder_name, config=cfg)


def resolve_episode_play_url(
    *,
    series_folder: str,
    season: int,
    episode: int,
    remote_url: str,
    strm_path: str,
    ext: str = "mkv",
    config: dict | None = None,
) -> str:
    """Return proxy URL when enabled, else the remote Xtream URL."""
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    series_folder = str(series_folder or "").strip()
    remote_url = str(remote_url or "").strip()
    season_i = int(season)
    episode_i = int(episode)
    dest = _series_dest(cfg)
    _folder, local_path = build_episode_output(
        series_folder,
        season_i,
        episode_i,
        ext or "mkv",
        dest,
        strm_path=strm_path,
    )
    if not stream_proxy_enabled(cfg) or not stream_proxy_host(cfg):
        return remote_url
    register_episode_proxy(
        series_folder=series_folder,
        season=season_i,
        episode=episode_i,
        remote_url=remote_url,
        local_path=local_path,
        strm_path=strm_path,
        ext=ext,
    )
    return build_episode_proxy_url(
        series_folder, season_i, episode_i, config=cfg
    )


class ProxyJob:
    def __init__(self, entry: dict):
        self.key = str(entry.get("key") or "")
        self.remote_url = str(entry.get("remote_url") or "")
        self.local_path = str(entry.get("local_path") or "")
        self.bitrate_bps = int(entry.get("bitrate_bps") or 0) or DEFAULT_BITRATE_BPS
        self.total_size = 0  # known remote Content-Length when available
        self.error = ""
        self.done = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._cv = threading.Condition()

    def ensure_started(self) -> None:
        with self._cv:
            if self._thread and self._thread.is_alive():
                return
            if self.done and growing_download_bytes(self.local_path) > 0:
                # Completed file — nothing to download.
                if self.total_size <= 0:
                    self.total_size = growing_download_bytes(self.local_path)
                return
            self.error = ""
            self.done = False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run_download, name=f"proxy-dl-{self.key[:8]}", daemon=True
            )
            self._thread.start()

    def _run_download(self) -> None:
        path = self.local_path
        try:
            prepare_output_dir(os.path.dirname(path))
            existing = growing_download_bytes(path)
            # Prefer final path (no .part).
            part = path + ".part"
            if os.path.isfile(part) and not os.path.isfile(path):
                try:
                    os.replace(part, path)
                    existing = os.path.getsize(path)
                except OSError:
                    pass

            headers = {
                "User-Agent": "Xtream-VOD-Downloader/proxy",
                "Accept-Encoding": "identity",
            }
            if existing > 0:
                headers["Range"] = f"bytes={existing}-"

            with requests.get(
                self.remote_url,
                headers=headers,
                stream=True,
                timeout=(15, 120),
                allow_redirects=True,
            ) as resp:
                if resp.status_code not in (200, 206):
                    resp.raise_for_status()
                # Capture total size.
                if resp.status_code == 206:
                    cr = resp.headers.get("Content-Range") or ""
                    if "/" in cr:
                        try:
                            self.total_size = int(cr.rsplit("/", 1)[-1])
                        except ValueError:
                            pass
                elif resp.headers.get("Content-Length"):
                    try:
                        cl = int(resp.headers["Content-Length"])
                        self.total_size = existing + cl if resp.status_code == 206 else cl
                    except ValueError:
                        pass

                mode = "ab" if existing > 0 and resp.status_code == 206 else "wb"
                if mode == "wb" and existing > 0:
                    # Server ignored Range — restart from 0.
                    existing = 0
                with open(path, mode) as handle:
                    for chunk in resp.iter_content(chunk_size=1024 * 256):
                        if self._stop.is_set():
                            break
                        if not chunk:
                            continue
                        handle.write(chunk)
                        handle.flush()
                        with self._cv:
                            self._cv.notify_all()

            size = growing_download_bytes(path)
            if self.total_size > 0 and size >= self.total_size:
                self.done = True
            elif size > 0 and self.total_size <= 0:
                # No length from server — treat as done when connection ended cleanly.
                self.done = True
                self.total_size = size
            with self._cv:
                self._cv.notify_all()
            # Finalize: notify libraries / delete remote strm if configured.
            if self.done and size > 0:
                try:
                    from palantreel.core import finalize_after_local_download, finalize_download_path

                    finalize_download_path(path)
                    entry = get_proxy_entry(self.key) or {}
                    finalize_after_local_download(
                        path,
                        strm_path=str(entry.get("strm_path") or "") or None,
                        strm_url=self.remote_url,
                        notify=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    self.error = f"finalize:{exc}"
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            with self._cv:
                self._cv.notify_all()

    def size(self) -> int:
        return growing_download_bytes(self.local_path)

    def wait_for_bytes(self, need: int, timeout: float) -> bool:
        deadline = time.time() + max(0.1, float(timeout))
        while time.time() < deadline:
            if self.size() >= need:
                return True
            if self.error and self.size() < need:
                return False
            if self.done and self.size() < need:
                return False
            remaining = deadline - time.time()
            with self._cv:
                self._cv.wait(timeout=min(0.5, max(0.05, remaining)))
        return self.size() >= need


def get_or_create_job(entry: dict, *, start_download: bool = True) -> ProxyJob:
    key = str(entry.get("key") or "")
    with _JOBS_LOCK:
        job = _JOBS.get(key)
        if job is None:
            job = ProxyJob(entry)
            _JOBS[key] = job
        else:
            # Refresh remote URL / path if registry changed.
            job.remote_url = str(entry.get("remote_url") or job.remote_url)
            job.local_path = str(entry.get("local_path") or job.local_path)
            if int(entry.get("bitrate_bps") or 0) > 0:
                job.bitrate_bps = int(entry["bitrate_bps"])
        if start_download:
            job.ensure_started()
            # Ensure sidecar exists once download dir is used (movies only).
            if str(entry.get("kind") or "") != "episode":
                try:
                    write_movie_strm_url_sidecar(
                        job.local_path,
                        job.remote_url,
                        strm_path=str(entry.get("strm_path") or "") or None,
                    )
                except Exception:
                    pass
        return job


def _buffer_targets(config: dict) -> tuple[int, int]:
    """Return (min_bytes, bitrate_bps default)."""
    try:
        min_mb = max(10, int(config.get("prefetch_buffer_mb") or 20))
    except (TypeError, ValueError):
        min_mb = 20
    try:
        buffer_s = max(30, int(config.get("prefetch_buffer_seconds") or 120))
    except (TypeError, ValueError):
        buffer_s = 120
    bitrate = DEFAULT_BITRATE_BPS
    min_from_time = int(bitrate * buffer_s / 8)
    return max(min_mb * 1024 * 1024, min_from_time), bitrate


def _parse_range(header: str | None) -> tuple[int | None, int | None]:
    if not header:
        return None, None
    match = _RANGE_RE.search(header.strip())
    if not match:
        return None, None
    start_s, end_s = match.group(1), match.group(2)
    start = int(start_s) if start_s else 0
    end = int(end_s) if end_s else None
    return start, end


def _content_type_for_ext(ext: str) -> str:
    ext = (ext or "mkv").lower().lstrip(".")
    if ext in ("mp4", "m4v", "mov"):
        return "video/mp4"
    return "video/x-matroska"


# Closed Range larger than this is remux/play (≈2MB ≈ a few seconds of video).
_PROBE_CLOSED_MAX = 256 * 1024


def _passthrough_is_probe(
    user_agent: str,
    start: int | None,
    end: int | None,
    *,
    head_only: bool = False,
) -> bool:
    """True for a sniff — not remux/play/Skip.

    Jellyfin remux reads the .strm with ffmpeg/Lavf. Open-ended Range (bytes=N-)
    and ~2MB closed chunks are playback; capping those froze GuamaFlix at 2–3s.
    Only HEAD, ffprobe, or a tiny closed Range (header sniff) are probes.
    """
    if head_only:
        return True
    ua = (user_agent or "").lower()
    if "ffprobe" in ua:
        return True
    if start is not None and end is not None:
        span = end - start + 1
        if 0 < span <= _PROBE_CLOSED_MAX:
            return True
    return False


def _fetch_remote_stream(url: str, headers: dict) -> tuple[object | None, str]:
    """Open the Xtream URL. Retry once when the panel answers 404.

    A single 404 has recovered on the next open. The first response is closed
    before the retry so the provider connection is free.
    """
    last_error = ""
    for attempt in range(2):
        try:
            resp = requests.get(
                url,
                headers=headers,
                stream=True,
                timeout=(15, 120),
                allow_redirects=True,
            )
        except Exception as exc:  # noqa: BLE001
            return None, f"remote fetch failed: {exc}"
        if int(resp.status_code) != 404 or attempt == 1:
            return resp, ""
        last_error = "remote status 404"
        resp.close()
        print("[stream_proxy] remote status 404, retrying once", flush=True)
        time.sleep(_REMOTE_404_RETRY_SECONDS)
    return None, last_error or "remote status 404"


def _needs_remote_passthrough(ext: str, job: "ProxyJob") -> bool:
    """Incomplete MP4/MOV often lacks moov until the end — unplayable from a growing file."""
    if (ext or "").lower().lstrip(".") not in ("mp4", "m4v", "mov"):
        return False
    if job.done and job.total_size > 0 and job.size() >= job.total_size:
        return False
    # Treat as incomplete unless we already have a finished-sized file.
    size = job.size()
    if job.total_size > 0 and size >= job.total_size:
        return False
    return True


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        print(f"[stream_proxy] {self.address_string()} - {fmt % args}", flush=True)

    def _send_range_not_satisfiable(self, total: int) -> None:
        self.send_response(416)
        if int(total or 0) > 0:
            self.send_header("Content-Range", f"bytes */{int(total)}")
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle(head_only=True)

    def do_GET(self) -> None:  # noqa: N802
        self._handle(head_only=False)

    def _passthrough_remote(
        self,
        job: ProxyJob,
        entry: dict,
        *,
        start: int | None,
        end: int | None,
        head_only: bool,
    ) -> None:
        """Serve Range from Xtream while the local download catches up (MP4-safe)."""
        ua = self.headers.get("User-Agent") or ""
        is_probe = _passthrough_is_probe(
            ua, start, end, head_only=head_only
        )
        rng = self.headers.get("Range") or "-"
        slot_mode_preview = _passthrough_slot_mode(
            start,
            total_size=int(job.total_size or 0),
            is_probe=is_probe,
            head_only=head_only,
        )
        client_play = _ua_is_client_play(ua)
        if client_play:
            _note_client_play(job.key, 1)
        request_origin = _passthrough_request_origin(
            ua, is_probe=is_probe or head_only, key=job.key
        )
        print(
            f"[stream_proxy] begin {'HEAD' if head_only else 'GET'} "
            f"key={job.key[:12]} probe={int(is_probe)} mode={slot_mode_preview} "
            f"origin={request_origin} range={rng} ua={(ua[:48] or '-')}",
            flush=True,
        )
        if _range_is_past_eof(start, int(job.total_size or 0)):
            print(
                f"[stream_proxy] 416 past eof key={job.key[:12]} "
                f"start={start} total={job.total_size}",
                flush=True,
            )
            self._send_range_not_satisfiable(int(job.total_size or 0))
            if client_play:
                _note_client_play(job.key, -1)
            return
        slot_mode = _passthrough_slot_mode(
            start,
            total_size=int(job.total_size or 0),
            is_probe=is_probe,
            head_only=head_only,
        )
        blocker, gen = xtream_passthrough_acquire(
            job.key, mode=slot_mode, origin=request_origin
        )
        if blocker:
            print(
                f"[stream_proxy] xtream busy holder={blocker[:12]} denied={job.key[:12]}"
                f" mode={slot_mode} origin={request_origin}{' probe' if is_probe else ''}",
                flush=True,
            )
            self.send_error(503, "xtream busy")
            if client_play:
                _note_client_play(job.key, -1)
            return
        try:
            if request_origin == "play":
                provider_gate.note_play()
            # A sync probe takes a few seconds. Two streams at once get us blocked.
            provider_gate.wait_for_turn(6)
            self._passthrough_remote_unlocked(
                job,
                entry,
                start=start,
                end=end,
                head_only=head_only,
                is_probe=is_probe,
                slot_gen=gen,
            )
        finally:
            xtream_passthrough_end(job.key, gen)
            _release_slot_if_idle(job.key)
            if client_play:
                _note_client_play(job.key, -1)

    def _passthrough_remote_unlocked(
        self,
        job: ProxyJob,
        entry: dict,
        *,
        start: int | None,
        end: int | None,
        head_only: bool,
        is_probe: bool = False,
        slot_gen: int = 0,
    ) -> None:
        headers = {
            "User-Agent": "Xtream-VOD-Downloader/proxy-passthrough",
            "Accept-Encoding": "identity",
        }
        # HEAD must not open a full Xtream body — that burns the 1 connection
        # and the following play GET dies after a couple of seconds.
        if head_only:
            start, end = 0, 0
        if start is not None:
            if end is not None:
                headers["Range"] = f"bytes={start}-{end}"
            else:
                headers["Range"] = f"bytes={start}-"
        resp, fetch_error = _fetch_remote_stream(job.remote_url, headers)
        if fetch_error:
            self.send_error(502, fetch_error[:200])
            return
        try:
            if resp.status_code == 416:
                total = int(job.total_size or 0)
                cr = resp.headers.get("Content-Range") or ""
                if "/" in cr:
                    try:
                        total = int(cr.rsplit("/", 1)[-1])
                        job.total_size = total
                    except ValueError:
                        pass
                self._send_range_not_satisfiable(total)
                return
            if resp.status_code not in (200, 206):
                self.send_error(502, f"remote status {resp.status_code}")
                return
            content_type = _content_type_for_ext(str(entry.get("ext") or "mp4"))
            # Capture total size for future local serving.
            if resp.status_code == 206:
                cr = resp.headers.get("Content-Range") or ""
                if "/" in cr:
                    try:
                        job.total_size = int(cr.rsplit("/", 1)[-1])
                    except ValueError:
                        pass
            elif resp.headers.get("Content-Length"):
                try:
                    job.total_size = int(resp.headers["Content-Length"])
                except ValueError:
                    pass

            self.send_response(resp.status_code)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            for hop in ("Content-Length", "Content-Range"):
                if resp.headers.get(hop):
                    self.send_header(hop, resp.headers[hop])
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Proxy-Mode", "passthrough")
            self.end_headers()
            if head_only:
                return
            sent = 0
            probe_cap = 2 * 1024 * 1024 if is_probe else 0
            try:
                for chunk in resp.iter_content(chunk_size=256 * 1024):
                    if slot_gen and xtream_passthrough_aborted(slot_gen):
                        break
                    if not chunk:
                        continue
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        break
                    if probe_cap:
                        sent += len(chunk)
                        if sent >= probe_cap:
                            break
            except (
                requests.exceptions.ChunkedEncodingError,
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
            ) as exc:
                # Provider closed the socket (often a second Xtream connection).
                print(
                    f"[stream_proxy] upstream closed during passthrough "
                    f"key={job.key[:12]}: {exc}",
                    flush=True,
                )
        finally:
            resp.close()

    def _serve_complete_local(
        self,
        job: ProxyJob,
        entry: dict,
        *,
        start: int | None,
        end: int | None,
        head_only: bool,
    ) -> None:
        """Serve a finished on-disk file with HTTP Range (no Xtream / no download)."""
        size = job.size()
        if size <= 0 or not os.path.isfile(job.local_path):
            self.send_error(404, "local file missing")
            return
        job.done = True
        job.total_size = size
        total = size
        if start is None:
            start = 0
            end = size - 1
            status = 200
        else:
            if start >= size:
                self.send_error(416, "invalid range")
                return
            if end is None or end >= size:
                end = size - 1
            if end < start:
                self.send_error(416, "invalid range")
                return
            status = 206
        length = end - start + 1
        content_type = _content_type_for_ext(str(entry.get("ext") or "mkv"))
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Proxy-Mode", "local-complete")
        self.end_headers()
        if head_only:
            return
        try:
            with open(job.local_path, "rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _handle(self, *, head_only: bool) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path or "")
        if path == "/busy":
            with _XTREAM_SLOT_LOCK:
                body = b"1" if _XTREAM_HOLDER is not None else b"0"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head_only:
                self.wfile.write(body)
            return
        if path in ("/health", "/"):
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head_only:
                self.wfile.write(body)
            return

        # Clients often append ".mp4", "/stream", "/stream.mp4", or a trailing slash.
        match_sub = re.match(
            r"^/p/sub/(movie|episode)/([a-f0-9]{8,64})(?:\.srt)?/?$",
            path,
            flags=re.IGNORECASE,
        )
        if match_sub:
            kind = match_sub.group(1)
            key = match_sub.group(2)
            entry = (
                get_movie_proxy_entry(key)
                if kind == "movie"
                else get_episode_proxy_entry(key)
            )
            if not entry:
                self.send_error(404, "unknown subtitle key")
                return
            sub_path = resolve_episode_subtitle_path(entry) if kind == "episode" else None
            if not sub_path:
                self.send_error(404, "subtitle file missing")
                return
            try:
                data = open(sub_path, "rb").read()
            except OSError as exc:
                self.send_error(500, f"subtitle read failed: {exc}"[:180])
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Proxy-Mode", "subtitle")
            self.end_headers()
            if not head_only:
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return

        match = re.match(
            r"^/p/(movie|episode)/([a-f0-9]{8,64})"
            r"(?:/stream)?(?:\.(?:mp4|m4v|mkv|mov|ts|m3u8))?/?$",
            path,
            flags=re.IGNORECASE,
        )
        if not match:
            self.send_error(404, "not found")
            return

        kind = match.group(1)
        key = match.group(2)
        if kind == "movie":
            entry = get_movie_proxy_entry(key)
            unknown_msg = "unknown movie key"
        else:
            entry = get_episode_proxy_entry(key)
            unknown_msg = "unknown episode key"
        if not entry:
            self.send_error(404, unknown_msg)
            return

        cfg = load_auto_download_config()
        do_download = stream_proxy_download_enabled(cfg)
        job = get_or_create_job(entry, start_download=do_download)
        ext = str(entry.get("ext") or "mkv").lower()
        start, end = _parse_range(self.headers.get("Range"))

        # Finished local file: serve it even when download mode is off (strm → proxy → disk).
        local_bytes = job.size()
        local_complete = (
            local_bytes > 0
            and os.path.isfile(job.local_path)
            and not os.path.isfile(job.local_path + ".part")
        )
        if local_complete:
            self._serve_complete_local(
                job, entry, start=start, end=end, head_only=head_only
            )
            return

        # Passthrough-only mode (default): never grow local files.
        if not do_download:
            self._passthrough_remote(job, entry, start=start, end=end, head_only=head_only)
            return

        # Prefer remote passthrough when local bytes can't satisfy the client yet:
        # - incomplete MP4 (moov often at EOF)
        # - deep seek past downloaded range
        # - little/no local data (avoid JF 100s timeout / spinner on 503)
        size_now = job.size()
        deep_seek = start is not None and start > max(0, size_now - 1)
        local_cold = size_now < 2 * 1024 * 1024
        if _needs_remote_passthrough(ext, job) or deep_seek or local_cold:
            self._passthrough_remote(job, entry, start=start, end=end, head_only=head_only)
            return

        min_bytes, default_br = _buffer_targets(cfg)
        bitrate = job.bitrate_bps or default_br

        ua = (self.headers.get("User-Agent") or "").lower()
        is_probe = ("ffprobe" in ua) or ("ffmpeg" in ua)
        range_span = (end - start + 1) if (start is not None and end is not None) else None
        # ffprobe / small Range: serve ASAP (only requested bytes). Full play: wait buffer.
        wait_s = max(60, int(cfg.get("prefetch_max_wait_seconds") or 180))
        if is_probe or (range_span is not None and range_span <= 4 * 1024 * 1024):
            if start is None:
                need = min(2 * 1024 * 1024, min_bytes)
            elif end is not None:
                need = int(end) + 1
            else:
                need = int(start) + 2 * 1024 * 1024
            wait_s = min(120, max(30, wait_s))
        elif start is None or start == 0:
            need = min_bytes
        else:
            need = int(start) + min_bytes
            if end is not None:
                need = max(need, int(end) + 1)
            if start and start > min_bytes:
                wait_s = max(wait_s, int(start * 8 / max(bitrate, 500_000)) + 120)

        if not job.wait_for_bytes(need, timeout=float(wait_s)):
            if job.error:
                self.send_error(502, f"download failed: {job.error[:200]}")
            else:
                self.send_error(503, "buffer not ready yet; retry shortly")
            return

        size_now = job.size()
        total = max(job.total_size or 0, size_now)

        if start is None:
            start = 0
            end = size_now - 1
            status = 206 if (job.total_size > size_now) else 200
        else:
            if start >= size_now:
                if not job.wait_for_bytes(start + 1, timeout=min(60.0, float(wait_s))):
                    self.send_error(503, "requested range not downloaded yet")
                    return
                size_now = job.size()
                total = max(total, size_now, job.total_size or 0)
            if end is None:
                end = min(size_now - 1, start + 1024 * 1024 - 1)
            end = min(end, size_now - 1)
            if end < start:
                self.send_error(416, "invalid range")
                return
            status = 206

        length = end - start + 1
        content_type = _content_type_for_ext(ext)

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Proxy-Mode", "local")
        self.end_headers()
        if head_only:
            return

        try:
            with open(job.local_path, "rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(256 * 1024, remaining))
                    if not chunk:
                        next_need = start + (length - remaining) + 1
                        if not job.wait_for_bytes(next_need, timeout=30.0):
                            break
                        continue
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return


def rewrite_existing_movie_strms_to_proxy(
    *,
    movies_root: str | None = None,
    config: dict | None = None,
    limit: int = 0,
) -> dict:
    """Point existing movie .strm files at the progressive proxy (keeps remote in registry).

    Batched: one registry write at the end (plus periodic saves) so large libraries finish quickly.
    Does not create download folders / sidecars until first Play.
    """
    from palantreel.core import (
        STRM_OUTPUT_MOVIES_PATH,
        movie_folder_from_strm_path,
        read_strm_url,
        write_strm,
    )

    cfg = config if isinstance(config, dict) else load_auto_download_config()
    root = (movies_root or STRM_OUTPUT_MOVIES_PATH).rstrip("/")
    result = {"scanned": 0, "updated": 0, "skipped": 0, "errors": []}
    if not stream_proxy_enabled(cfg) or not stream_proxy_host(cfg):
        result["errors"].append("proxy_disabled_or_host_missing")
        return result
    if not os.path.isdir(root):
        result["errors"].append("movies_root_missing")
        return result

    pending: list[dict] = []
    host = stream_proxy_host(cfg)
    port = stream_proxy_port(cfg)

    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if not name.lower().endswith(".strm"):
                continue
            result["scanned"] += 1
            if limit and result["updated"] >= limit:
                if pending:
                    register_movies_batch(pending)
                    pending = []
                return result
            strm_path = os.path.join(dirpath, name)
            try:
                current = read_strm_url(strm_path) or ""
                if is_stream_proxy_url(current):
                    result["skipped"] += 1
                    continue
                if not current.startswith("http"):
                    result["skipped"] += 1
                    continue
                folder = movie_folder_from_strm_path(strm_path) or os.path.basename(dirpath)
                ext = current.rsplit(".", 1)[-1].split("?")[0].strip().lower() or "mkv"
                if not re.fullmatch(r"[a-z0-9]{2,5}", ext):
                    ext = "mkv"
                _folder, local_path = build_movie_output(
                    folder, ext, DOWNLOAD_MOVIES_PATH, strm_path=strm_path
                )
                key = movie_proxy_key(folder)
                play_url = f"http://{host}:{port}/p/movie/{key}"
                if not write_strm(strm_path, play_url):
                    result["skipped"] += 1
                    continue
                pending.append(
                    {
                        "folder": folder,
                        "remote_url": current,
                        "local_path": local_path,
                        "strm_path": strm_path,
                        "ext": ext,
                    }
                )
                result["updated"] += 1
                if len(pending) >= 500:
                    register_movies_batch(pending)
                    pending = []
            except Exception as exc:  # noqa: BLE001
                result["errors"].append(f"{strm_path}:{exc}")
    if pending:
        register_movies_batch(pending)
    return result


def rewrite_existing_episode_strms_to_proxy(
    *,
    series_root: str | None = None,
    config: dict | None = None,
    limit: int = 0,
) -> dict:
    """Point existing episode .strm files at the progressive proxy."""
    from palantreel.core import (
        STRM_OUTPUT_SERIES_PATH,
        parse_episode_numbers_from_path,
        read_strm_url,
        series_folder_from_strm_path,
        write_strm,
    )

    cfg = config if isinstance(config, dict) else load_auto_download_config()
    root = (series_root or STRM_OUTPUT_SERIES_PATH).rstrip("/")
    result = {"scanned": 0, "updated": 0, "skipped": 0, "errors": []}
    if not stream_proxy_enabled(cfg) or not stream_proxy_host(cfg):
        result["errors"].append("proxy_disabled_or_host_missing")
        return result
    if not os.path.isdir(root):
        result["errors"].append("series_root_missing")
        return result

    pending: list[dict] = []
    host = stream_proxy_host(cfg)
    port = stream_proxy_port(cfg)
    dest = _series_dest(cfg)

    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if not name.lower().endswith(".strm"):
                continue
            result["scanned"] += 1
            if limit and result["updated"] >= limit:
                if pending:
                    register_episodes_batch(pending)
                    pending = []
                return result
            strm_path = os.path.join(dirpath, name)
            try:
                current = read_strm_url(strm_path) or ""
                if is_stream_proxy_url(current):
                    result["skipped"] += 1
                    continue
                if not current.startswith("http"):
                    result["skipped"] += 1
                    continue
                nums = parse_episode_numbers_from_path(strm_path)
                if not nums:
                    result["skipped"] += 1
                    continue
                season_i, episode_i = nums
                series_folder = (
                    series_folder_from_strm_path(strm_path)
                    or os.path.basename(os.path.dirname(os.path.dirname(strm_path)))
                )
                if not series_folder:
                    result["skipped"] += 1
                    continue
                ext = current.rsplit(".", 1)[-1].split("?")[0].strip().lower() or "mkv"
                if not re.fullmatch(r"[a-z0-9]{2,5}", ext):
                    ext = "mkv"
                _folder, local_path = build_episode_output(
                    series_folder,
                    season_i,
                    episode_i,
                    ext,
                    dest,
                    strm_path=strm_path,
                )
                key = episode_proxy_key(series_folder, season_i, episode_i)
                play_url = f"http://{host}:{port}/p/episode/{key}"
                if not write_strm(strm_path, play_url):
                    result["skipped"] += 1
                    continue
                pending.append(
                    {
                        "series_folder": series_folder,
                        "season": season_i,
                        "episode": episode_i,
                        "remote_url": current,
                        "local_path": local_path,
                        "strm_path": strm_path,
                        "ext": ext,
                    }
                )
                result["updated"] += 1
                if len(pending) >= 500:
                    register_episodes_batch(pending)
                    pending = []
            except Exception as exc:  # noqa: BLE001
                result["errors"].append(f"{strm_path}:{exc}")
    if pending:
        register_episodes_batch(pending)
    return result


def run_proxy_server(host: str = "0.0.0.0", port: int | None = None) -> None:
    cfg = load_auto_download_config()
    listen_port = int(port or stream_proxy_port(cfg))
    server = ThreadingHTTPServer((host, listen_port), ProxyHandler)
    print(f"[stream_proxy] listening on {host}:{listen_port}", flush=True)
    server.serve_forever()


def main() -> None:
    run_proxy_server()

