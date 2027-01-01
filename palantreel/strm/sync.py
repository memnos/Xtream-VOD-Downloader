"""Generate Jellyfin-ready .strm libraries from the Xtream API.

Supports optional TMDB matching (for clean Jellyfin naming), title/term
exclusions and automatic adult-content filtering. TMDB lookups are cached in
.data/tmdb_cache.json so a library generated into a test directory can later be
promoted to the working directory without redoing the matching.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from urllib.parse import quote, urlparse

import requests

from palantreel.audio_language import media_has_audio_language
from palantreel.strm.cam_filter import (
    check_movie,
    clear_pending,
    is_held,
    is_labelled_cam,
    recheck_held,
)
from palantreel.strm.season_audio import OK, POSTPONED, REFUSED, SeasonAudioGate
from palantreel.core import (
    DATA_DIR,
    build_episode_strm_path,
    build_episode_strm_path_tmdb,
    build_movie_strm_path,
    build_movie_strm_path_tmdb,
    build_episode_stream_url,
    build_movie_stream_url,
    default_strm_sync_status,
    exclude_hidden_items,
    format_elapsed_seconds,
    get_series_info,
    group_catalog_versions,
    is_adult_category,
    item_file_size_bytes,
    load_auto_download_config,
    load_strm_sync_config,
    load_strm_sync_status,
    local_download_exists_for_strm,
    movie_folder_from_strm_path,
    normalize_episodes_map,
    SEASON_DIR_RE,
    probe_stream_media_info,
    read_strm_url,
    request_xtream_api,
    save_strm_sync_status,
    series_folder_from_strm_path,
    title_matches_terms,
    write_strm,
)
from palantreel.provider_gate import ProviderBusy, stream_turn
from palantreel.stream_proxy import (
    get_episode_proxy_entry_by_ids,
    get_movie_proxy_entry,
    is_stream_proxy_url,
    movie_proxy_key,
    resolve_episode_play_url,
    resolve_movie_play_url,
    stream_proxy_enabled,
    stream_proxy_host,
)
from palantreel.tmdb import TmdbClient, clean_title

_sync_lock = threading.RLock()
_sync_thread: threading.Thread | None = None
_heartbeat_stop = threading.Event()
_status_io_lock = threading.Lock()
SYNC_PID_FILE = os.environ.get(
    "STRM_SYNC_PID_FILE", os.path.join(DATA_DIR, "strm_sync.pid")
)
HEARTBEAT_INTERVAL_SEC = float(os.environ.get("STRM_SYNC_HEARTBEAT_SEC", "10"))
STALE_HEARTBEAT_SEC = int(os.environ.get("STRM_SYNC_STALE_HEARTBEAT_SEC", "180"))
M3U_ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
M3U_SERIES_URL_RE = re.compile(
    r"/series/[^/]+/[^/]+/(\d+)\.([A-Za-z0-9]+)(?:[?#].*)?$",
    re.IGNORECASE,
)
# Same identity the Xtream API client sends. Browser headers make some panels
# answer 403 to a plain media GET.
_STREAM_CHECK_USER_AGENT = "Xtream-VOD-Downloader/1.0"
_DEAD_STREAM_STATUSES = frozenset({401, 403, 404, 410})
_STREAM_ID_IN_URL_RE = re.compile(
    r"/(?:movie|series)/[^/]+/[^/]+/(\d+)\.[A-Za-z0-9]+",
    re.IGNORECASE,
)

EPISODE_PATTERNS = (
    re.compile(r"(.+?)\b[Ss](\d{1,2})\s*[Ee]\s*(\d{1,3})\b"),
    re.compile(r"(.+?)\b(\d{1,2})\s*x\s*(\d{1,3})\b", re.IGNORECASE),
    re.compile(
        r"(.+?)\b(?:season|stagione)\s*(\d{1,2}).*?\b(?:episode|episodio|ep)\s*(\d{1,3})\b",
        re.IGNORECASE,
    ),
)


def _append_log(status: dict, message: str, *, limit: int = 80) -> None:
    log = status.setdefault("log", [])
    timestamp = datetime.now().strftime("%H:%M:%S")
    log.append(f"[{timestamp}] {message}")
    status["log"] = log[-limit:]


def _append_sync_summary(status: dict, config: dict) -> None:
    """Write a final count + timing summary split by content type."""
    lines: list[str] = ["--- Sync summary ---"]
    if config.get("sync_movies"):
        duration = format_elapsed_seconds(status.get("movies_elapsed_sec", 0))
        lines.append(
            f"Movies ({duration}): "
            f"{status['movies_created']} created, "
            f"{status['movies_updated']} updated, "
            f"{status['movies_skipped']} skipped, "
            f"{status['movies_excluded']} excluded, "
            f"{status.get('movies_held', 0)} held for review, "
            f"{status['movies_unmatched']} unmatched, "
            f"{status['movies_errors']} errors"
        )
        if status.get("movies_removed"):
            lines.append(f"  removed: {status['movies_removed']}")
        if status.get("dirs_removed") and not config.get("sync_series"):
            lines.append(f"  empty dirs removed: {status['dirs_removed']}")
    if config.get("sync_series"):
        duration = format_elapsed_seconds(status.get("series_elapsed_sec", 0))
        lines.append(
            f"Series ({duration}): "
            f"{status.get('series_created', 0)} series created, "
            f"{status.get('series_updated', 0)} series updated, "
            f"{status['episodes_created']} episodes created, "
            f"{status['episodes_updated']} updated, "
            f"{status['episodes_skipped']} skipped, "
            f"{status['series_excluded']} series excluded, "
            f"{status['series_unmatched']} unmatched, "
            f"{status['series_errors']} errors"
        )
        if status.get("episodes_tmdb_filtered"):
            lines.append(
                f"  TMDB filter: {status['episodes_tmdb_filtered']} phantom episodes skipped/removed"
            )
        if status.get("episodes_removed"):
            lines.append(f"  removed: {status['episodes_removed']} episodes")
        if status.get("dirs_removed"):
            lines.append(f"  empty dirs removed: {status['dirs_removed']}")
    total = format_elapsed_seconds(status.get("total_elapsed_sec", 0))
    lines.append(f"Total time: {total}")
    for line in lines:
        _append_log(status, line)


def _touch_heartbeat(status: dict) -> None:
    now = time.time()
    status["heartbeat_unix"] = now
    status["heartbeat_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _save_status(status: dict) -> None:
    _touch_heartbeat(status)
    with _status_io_lock:
        save_strm_sync_status(status)


def _fetch_categories(host: str, user: str, password: str, action: str) -> dict[str, str]:
    data = request_xtream_api(
        host,
        {"username": user, "password": password, "action": action},
        timeout=30,
    )
    if not isinstance(data, list):
        return {}
    return {
        str(c.get("category_id")): str(c.get("category_name") or "")
        for c in data
        if c.get("category_id") is not None
    }


def _fetch_vod_streams(
    host: str,
    user: str,
    password: str,
    category_id: str | None,
) -> list[dict]:
    params: dict = {
        "username": user,
        "password": password,
        "action": "get_vod_streams",
    }
    if category_id is not None:
        params["category_id"] = category_id
    timeout = 180 if category_id is None else 90
    data = request_xtream_api(host, params, timeout=timeout)
    if not isinstance(data, list):
        raise RuntimeError("invalid_vod_catalog")
    return data


def _fetch_series_catalog(
    host: str,
    user: str,
    password: str,
    category_id: str | None,
) -> list[dict]:
    params: dict = {
        "username": user,
        "password": password,
        "action": "get_series",
    }
    if category_id is not None:
        params["category_id"] = category_id
    timeout = 180 if category_id is None else 90
    data = request_xtream_api(host, params, timeout=timeout)
    if not isinstance(data, list):
        raise RuntimeError("invalid_series_catalog")
    return data


_M3U_CACHE_FILE = os.path.join(DATA_DIR, "series_m3u_cache.m3u")
_SERIES_SYNC_STATE_FILE = os.path.join(DATA_DIR, "series_sync_state.json")
_SERIES_API_ERROR_BURST = 15


def _m3u_url(host: str, user: str, password: str) -> str:
    return _m3u_urls(host, user, password)[0]


def _m3u_urls(host: str, user: str, password: str) -> list[str]:
    base = host.rstrip("/")
    q_user = quote(user, safe="")
    q_password = quote(password, safe="")
    return [
        (
            f"{base}/get.php?username={q_user}"
            f"&password={q_password}&type=m3u_plus&output=ts"
        ),
        (
            f"{base}/get.php?username={q_user}"
            f"&password={q_password}&type=m3u_plus&output=m3u8"
        ),
        (
            f"{base}/get.php?username={q_user}"
            f"&password={q_password}&type=m3u&output=ts"
        ),
        f"{base}/playlist/{q_user}/{q_password}/m3u_plus",
    ]


def _redact_provider_url(text: str) -> str:
    cleaned = re.sub(r"(password=)[^&\s]+", r"\1***", text or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"(username=)[^&\s]+", r"\1***", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"/playlist/[^/\s]+/[^/\s]+/", "/playlist/***/***/", cleaned)
    return cleaned


def _m3u_cache_path() -> str:
    return _M3U_CACHE_FILE


def _save_m3u_cache(text: str) -> None:
    path = _m3u_cache_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, path)


def _load_m3u_cache() -> str:
    path = _m3u_cache_path()
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def _parse_m3u_attrs(line: str) -> tuple[dict[str, str], str]:
    attrs = {key.lower(): value for key, value in M3U_ATTR_RE.findall(line)}
    display = line.rsplit(",", 1)[-1].strip() if "," in line else ""
    return attrs, display


def _series_key(name: str) -> str:
    # Keep every alphabet: a Japanese or Thai title must not become empty.
    cleaned = clean_title(name) or name
    return re.sub(r"[\W_]+", "", cleaned.lower())


def _parse_episode_title(title: str) -> tuple[str, int, int] | None:
    text = (title or "").strip()
    for pattern in EPISODE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        series_name = re.sub(r"[-_.\s]+$", "", match.group(1)).strip()
        if not series_name:
            continue
        try:
            return series_name, int(match.group(2)), int(match.group(3))
        except (TypeError, ValueError):
            return None
    return None


def _episode_ext_from_url(url: str, fallback: str = "mp4") -> str:
    try:
        path = urlparse(url).path
        ext = os.path.splitext(path)[1].lstrip(".")
        return ext or fallback
    except Exception:
        return fallback


def _parse_m3u_series_index(text: str) -> tuple[dict[str, list[dict]], int]:
    index: dict[str, list[dict]] = {}
    total = 0
    pending_attrs: dict[str, str] = {}
    pending_display = ""
    block = -1
    previous: tuple | None = None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            pending_attrs, pending_display = _parse_m3u_attrs(line)
            continue
        if line.startswith("#"):
            continue

        match = M3U_SERIES_URL_RE.search(line)
        if not match:
            pending_attrs, pending_display = {}, ""
            continue
        title = (
            pending_attrs.get("tvg-name")
            or pending_attrs.get("name")
            or pending_display
        )
        parsed = _parse_episode_title(title)
        if parsed is None:
            pending_attrs, pending_display = {}, ""
            continue
        series_name, season, episode = parsed
        # The playlist lists one series after the other. A new block starts when
        # name or category change, or when the episode numbers start over.
        identity = (series_name, pending_attrs.get("group-title", ""))
        if (
            previous is None
            or previous[0] != identity
            or (season, episode) <= previous[1]
        ):
            block += 1
        previous = (identity, (season, episode))
        entry = {
            "block": block,
            "series_name": series_name,
            "season": season,
            "episode": episode,
            "url": line,
            "ext": match.group(2) or _episode_ext_from_url(line),
            "group_title": pending_attrs.get("group-title", ""),
            "raw_title": title,
        }
        index.setdefault(_series_key(series_name), []).append(entry)
        total += 1
        pending_attrs, pending_display = {}, ""
    return index, total


def _download_m3u_text(host: str, user: str, password: str) -> str:
    headers = {
        "Accept-Encoding": "identity",
        "User-Agent": "Xtream-VOD-Downloader/1.0",
        "Connection": "close",
    }
    errors: list[str] = []
    for url in _m3u_urls(host, user, password):
        try:
            response = requests.get(
                url,
                headers=headers,
                timeout=(10, 300),
            )
            response.raise_for_status()
            text = response.text or ""
            if "#EXTM3U" not in text and "#EXTINF" not in text:
                errors.append("response is not an M3U playlist")
                continue
            return text
        except Exception as exc:
            errors.append(_redact_provider_url(str(exc)))
    raise RuntimeError("; ".join(errors) or "M3U download failed")


def _download_m3u_series_index(
    host: str,
    user: str,
    password: str,
) -> tuple[dict[str, list[dict]], int, str]:
    """Return (index, episode_count, source) where source is live or cache."""
    live_error = ""
    try:
        text = _download_m3u_text(host, user, password)
        index, total = _parse_m3u_series_index(text)
        if total <= 0:
            raise RuntimeError("M3U playlist contained no series episodes")
        try:
            _save_m3u_cache(text)
        except OSError:
            pass
        return index, total, "live"
    except Exception as exc:
        live_error = _redact_provider_url(str(exc))

    cached = _load_m3u_cache()
    if cached:
        index, total = _parse_m3u_series_index(cached)
        if total > 0:
            return index, total, "cache"
    raise RuntimeError(live_error or "M3U download failed")


def _load_series_sync_state() -> dict[str, dict]:
    try:
        with open(_SERIES_SYNC_STATE_FILE, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            out[str(key)] = value
    return out


def _save_series_sync_state(state: dict[str, dict]) -> None:
    path = _SERIES_SYNC_STATE_FILE
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(state, handle)
    os.replace(temporary, path)


def _series_last_modified(series: dict) -> str:
    value = series.get("last_modified")
    if value is None:
        return ""
    text = str(value).strip()
    return text


def _folder_has_strm(folder: str) -> bool:
    if not folder or not os.path.isdir(folder):
        return False
    for _root, _dirs, files in os.walk(folder):
        for name in files:
            if name.lower().endswith(".strm"):
                return True
    return False


def _remember_folder_strm_paths(folder: str, expected_paths: set[str] | None) -> int:
    if expected_paths is None or not folder or not os.path.isdir(folder):
        return 0
    found = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            if not name.lower().endswith(".strm"):
                continue
            expected_paths.add(os.path.realpath(os.path.join(root, name)))
            found += 1
    return found


def _series_unchanged_folder(
    series: dict,
    series_id: str,
    state: dict[str, dict],
) -> str:
    last_modified = _series_last_modified(series)
    if not series_id or not last_modified:
        return ""
    previous = state.get(series_id) or {}
    if str(previous.get("last_modified") or "") != last_modified:
        return ""
    folder = str(previous.get("folder") or "").strip()
    if folder and _folder_has_strm(folder):
        return folder
    return ""


def _record_series_sync_state(
    state: dict[str, dict],
    series: dict,
    series_id: str,
    folder: str,
) -> None:
    last_modified = _series_last_modified(series)
    folder = (folder or "").strip()
    if not series_id or not last_modified or not folder:
        return
    state[series_id] = {"last_modified": last_modified, "folder": folder}


def _label_key(text: str) -> str:
    return re.sub(r"[^a-z0-9+]+", "", (text or "").lower())


def _order_is_reliable(pairs: list[tuple[int, int]]) -> int:
    """1 / -1 when the second value follows / reverses the first one, else 0."""
    ordered = [value for _block, value in sorted(pairs)]
    steps = len(ordered) - 1
    if steps < 5:
        return 0
    rising = sum(1 for a, b in zip(ordered, ordered[1:]) if b > a)
    if rising >= steps * 0.98:
        return 1
    if steps - rising >= steps * 0.98:
        return -1
    return 0


def _assign_m3u_blocks(
    index: dict[str, list[dict]],
    catalog: list[dict],
    category_map: dict[str, str],
) -> tuple[dict[str, list[dict]], set[str]]:
    """Pair playlist blocks with catalog series without calling the series API.

    Returns (series_id -> episodes, ids that cannot be paired safely). Ids in
    neither result are simply not in the playlist.
    """
    names: dict[str, str] = {}
    categories: dict[str, set[str]] = {}
    position: dict[str, int] = {}
    for pos, series in enumerate(catalog):
        sid = str(series.get("series_id") or "").strip()
        name = str(series.get("name") or "").strip()
        if not sid or not name:
            continue
        names.setdefault(sid, name)
        position.setdefault(sid, pos)
        raw_ids = series.get("category_ids")
        cat_ids = list(raw_ids) if isinstance(raw_ids, (list, tuple)) else []
        cat_ids.append(series.get("category_id"))
        categories.setdefault(sid, set()).update(
            _label_key(category_map.get(str(cid), "")) for cid in cat_ids if cid
        )
        categories[sid].discard("")
    known_groups = {_label_key(label) for label in category_map.values()} - {""}

    ids_by_key: dict[str, list[str]] = {}
    for sid, name in names.items():
        key = _series_key(name)
        if key:
            ids_by_key.setdefault(key, []).append(sid)

    def blocks_for(key: str) -> dict[int, list[dict]]:
        blocks: dict[int, list[dict]] = {}
        for entry in index.get(key, []):
            blocks.setdefault(entry["block"], []).append(entry)
        return blocks

    # Language/country tags may differ between sources: accept a longer or
    # shorter title only when exactly one unclaimed playlist title fits.
    free_keys = [key for key in index if key not in ids_by_key and len(key) >= 6]
    borrowed: dict[str, list[str]] = {}
    for key in ids_by_key:
        if key in index or len(key) < 6:
            continue
        near = [other for other in free_keys if key in other or other in key]
        if len(near) == 1:
            borrowed.setdefault(near[0], []).append(key)
    lookup = {keys[0]: other for other, keys in borrowed.items() if len(keys) == 1}

    assigned: dict[str, list[dict]] = {}
    doubtful: set[str] = set()
    anchors: dict[str, list[tuple[int, str]]] = {}
    pending: list[tuple[str, list[str], list[int], dict[int, list[dict]]]] = []

    def assign(sid: str, block: int, blocks: dict[int, list[dict]]) -> None:
        assigned[sid] = blocks[block]
        group = _label_key(blocks[block][0].get("group_title", ""))
        anchors.setdefault(group, []).append((block, sid))

    for key, sids in ids_by_key.items():
        blocks = blocks_for(lookup.get(key, key))
        if not blocks:
            continue
        group_of = {
            block: _label_key(entries[0].get("group_title", ""))
            for block, entries in blocks.items()
        }
        open_ids = list(sids)
        open_blocks = set(blocks)

        def fits(sid: str, block: int) -> bool:
            # A label the catalog does not know cannot rule a series out.
            return (
                group_of[block] in categories[sid]
                or group_of[block] not in known_groups
                or not categories[sid]
            )

        progress = True
        while progress:
            progress = False
            for sid in list(open_ids):
                options = [b for b in open_blocks if fits(sid, b)]
                if len(options) != 1:
                    continue
                if any(fits(other, options[0]) for other in open_ids if other != sid):
                    continue
                assign(sid, options[0], blocks)
                open_ids.remove(sid)
                open_blocks.discard(options[0])
                progress = True

        by_group: dict[frozenset, list[str]] = {}
        for sid in open_ids:
            options = frozenset(b for b in open_blocks if fits(sid, b))
            if options:
                by_group.setdefault(options, []).append(sid)
        for options, group_ids in by_group.items():
            shared = any(
                other_options & options
                for other_options in by_group
                if other_options != options
            )
            ordered = sorted(options)
            if len(group_ids) == 1 and not shared:
                numbers = [
                    (entry["season"], entry["episode"])
                    for block in ordered
                    for entry in blocks[block]
                ]
                same_group = len({group_of[block] for block in ordered}) == 1
                if same_group and len(numbers) == len(set(numbers)):
                    # One series whose episodes are not listed in order.
                    assigned[group_ids[0]] = [
                        entry for block in ordered for entry in blocks[block]
                    ]
                    continue
            if (
                not shared
                and len(group_ids) == len(ordered)
                and len({group_of[block] for block in ordered}) == 1
            ):
                pending.append((group_of[ordered[0]], group_ids, ordered, blocks))
            else:
                doubtful.update(group_ids)

    # Same title and same category: only the listing order tells them apart.
    # Trust it when the series already paired in that category confirm it.
    def series_number(sid: str) -> int:
        return int(sid) if sid.isdigit() else 0

    rules: dict[str, tuple] = {}
    for group, group_ids, ordered, blocks in pending:
        if group not in rules:
            rules[group] = (None, 0)
            for value in (position.__getitem__, series_number):
                direction = _order_is_reliable(
                    [(block, value(sid)) for block, sid in anchors.get(group, [])]
                )
                if direction:
                    rules[group] = (value, direction)
                    break
        value, direction = rules[group]
        if not direction:
            doubtful.update(group_ids)
            continue
        ranked = sorted(group_ids, key=value, reverse=direction < 0)
        for sid, block in zip(ranked, ordered):
            assigned[sid] = blocks[block]
    return assigned, doubtful


def _library_folder_key(folder_name: str) -> str:
    name = re.sub(r"\s*\[[^\]]*\]\s*$", "", folder_name)
    name = re.sub(r"\s*\(\d{4}\)\s*$", "", name)
    return _series_key(name)


def _library_folders_by_key(series_output: str) -> dict[str, list[str]]:
    folders: dict[str, list[str]] = {}
    try:
        with os.scandir(series_output) as entries:
            for entry in entries:
                if entry.is_dir():
                    key = _library_folder_key(entry.name)
                    if key:
                        folders.setdefault(key, []).append(entry.path)
    except OSError:
        pass
    return folders


def _protect_series_files(
    series_name: str,
    year: int | None,
    series_output: str,
    *,
    tmdb_client: TmdbClient | None,
    config: dict,
    state_folder: str,
    folders_by_key: dict[str, list[str]],
    expected_paths: set[str],
) -> int:
    """Keep the existing .strm of a series this sync could not process."""
    folders = set(folders_by_key.get(_series_key(series_name), []))
    if state_folder:
        folders.add(state_folder)
    for wanted_year in {None, year}:
        match, _hint = _resolve_series_naming(
            series_name, tmdb_client, config, year=wanted_year
        )
        if match:
            path = _series_episode_path(series_name, match, True, 1, 1, series_output)
            folders.add(os.path.dirname(os.path.dirname(path)))
            folders.update(
                folders_by_key.get(_series_key(str(match.get("title") or "")), [])
            )
    root = os.path.realpath(series_output)
    return sum(
        _remember_folder_strm_paths(folder, expected_paths)
        for folder in folders
        if os.path.realpath(folder).startswith(root + os.sep)
    )


def _exclusion_reason(
    name: str,
    category_name: str,
    *,
    exclude_terms: list[str],
    exclude_adult: bool,
    adult_terms: list[str],
) -> str | None:
    """Pre-TMDB exclusion (cheap). Returns 'term', 'adult', or None."""
    if exclude_terms and title_matches_terms(name, exclude_terms):
        return "term"
    if exclude_adult:
        if is_adult_category(category_name):
            return "adult"
        if title_matches_terms(name, adult_terms):
            return "adult"
    return None


def _resolve_movie_paths(
    item: dict,
    movies_output: str,
    tmdb_client: TmdbClient | None,
    config: dict,
) -> tuple[str | None, str]:
    """Returns (strm_path, status_hint). status_hint in '', 'unmatched', 'adult'."""
    name = str(item.get("name") or "").strip()
    if tmdb_client is not None:
        match = tmdb_client.search_movie(name)
        if match:
            if config.get("exclude_adult") and match.get("adult"):
                return None, "adult"
            _folder, strm_path = build_movie_strm_path_tmdb(
                match.get("title") or name,
                match.get("year"),
                match.get("tmdb_id"),
                movies_output,
            )
            return strm_path, ""
        return None, "unmatched"
    _folder, strm_path = build_movie_strm_path(name, movies_output)
    return strm_path, ""


def _skip_strm_when_local_exists(strm_path: str) -> str | None:
    """If a local download exists, remove the .strm and skip sync. Returns action label."""
    if not local_download_exists_for_strm(strm_path):
        return None
    if os.path.isfile(strm_path):
        try:
            os.remove(strm_path)
            return "removed"
        except OSError:
            return "skipped"
    return "skipped"


def stream_id_from_media_url(url: str) -> str:
    """Xtream movie/series id embedded in a direct play URL, or ''."""
    match = _STREAM_ID_IN_URL_RE.search(url or "")
    return match.group(1) if match else ""


def stream_url_explicitly_rejected(url: str, *, timeout: tuple[float, float] = (4.0, 8.0)) -> bool:
    """True only when the panel answers 401, 403, 404 or 410.

    Timeouts, connection errors and 5xx are not rejections: a slow or briefly
    down panel must not drop a library entry that may still play.
    """
    target = (url or "").strip()
    if not target:
        return False
    with stream_turn(target):
        try:
            response = requests.get(
                target,
                headers={
                    "User-Agent": _STREAM_CHECK_USER_AGENT,
                    "Accept": "*/*",
                    "Accept-Encoding": "identity",
                },
                timeout=timeout,
                stream=True,
                allow_redirects=True,
            )
        except requests.RequestException:
            return False
        try:
            return int(response.status_code) in _DEAD_STREAM_STATUSES
        finally:
            response.close()


def _strm_targets_stream(strm_path: str, stream_id: str, remote_url: str) -> bool:
    """True when this .strm (or its proxy registry entry) already points at stream_id."""
    sid = str(stream_id or "").strip()
    if not sid or not strm_path or not os.path.isfile(strm_path):
        return False
    existing = (read_strm_url(strm_path) or "").strip()
    remote = (remote_url or "").strip()
    if existing and remote and existing == remote:
        return True
    if stream_id_from_media_url(existing) == sid:
        return True
    if not is_stream_proxy_url(existing):
        return False
    folder = movie_folder_from_strm_path(strm_path) or os.path.basename(
        os.path.dirname(strm_path)
    )
    if not folder:
        return False
    entry = get_movie_proxy_entry(movie_proxy_key(folder)) or {}
    registered = str(entry.get("remote_url") or "").strip()
    if remote and registered == remote:
        return True
    return stream_id_from_media_url(registered) == sid


def _proxy_play_url_stable(existing_url: str, config: dict) -> bool:
    """True when a rewrite would keep the same /p/movie/ text and only retarget the registry."""
    if not is_stream_proxy_url(existing_url):
        return False
    return bool(stream_proxy_enabled(config) and stream_proxy_host(config))


def settle_unavailable_movie(strm_path: str | None, *, remove_missing: bool) -> str:
    """Delete a movie .strm whose catalog URL is dead and no alternate played.

    Returns 'removed', 'kept', or 'absent'. Removal follows the same switch as
    catalog cleanup ('Rimuovi .strm non più nel catalogo').
    """
    if not strm_path or not os.path.isfile(strm_path):
        return "absent"
    if remove_missing and _remove_strm_and_sidecars(strm_path):
        return "removed"
    return "kept"


def _sync_movie_item(
    item: dict,
    host: str,
    user: str,
    password: str,
    movies_output: str,
    *,
    update_existing: bool,
    tmdb_client: TmdbClient | None,
    config: dict,
    probe_on_write: bool = False,
    verify_existing_urls: bool = False,
) -> tuple[str, str | None]:
    """Returns (status, strm_path).

    status: created/updated/skipped/excluded/unmatched/probe_failed/rejected/no_italian/held.
    'held' means the movie looks like a cinema recording and waits for the user.
    'rejected' means the existing .strm already points at this stream and the
    panel answered 401/403/404/410. The proxy registry is left unchanged.
    'no_italian' means the audio tags of a new stream exclude the required
    language (option require_audio_language), so the .strm is not written.
    """
    name = str(item.get("name") or "").strip()
    stream_id = item.get("stream_id")
    if not name or stream_id is None:
        return "skipped", None

    strm_path, hint = _resolve_movie_paths(item, movies_output, tmdb_client, config)
    if hint == "adult":
        return "excluded", None
    if strm_path is None:
        return "unmatched", None

    ext = str(item.get("container_extension") or "mp4")
    remote_url = build_movie_stream_url(host, user, password, stream_id, ext)
    auto_cfg = load_auto_download_config()
    folder_name = (
        movie_folder_from_strm_path(strm_path)
        or os.path.basename(os.path.dirname(strm_path))
        or name
    )
    file_exists = os.path.isfile(strm_path)
    existing_url = (read_strm_url(strm_path) or "") if file_exists else ""
    targeted = file_exists and _strm_targets_stream(strm_path, str(stream_id), remote_url)
    proxy_stable = _proxy_play_url_stable(existing_url, auto_cfg)

    # Check liveness before resolve_movie_play_url: that call registers the
    # remote, and a stable proxy URL would then look unchanged.
    # The GET runs only on the weekly URL check (or when that check is forced):
    # opening every movie URL on the daily scan takes hours.
    if (
        verify_existing_urls
        and file_exists
        and update_existing
        and probe_on_write
        and targeted
    ):
        if stream_url_explicitly_rejected(remote_url):
            return "rejected", strm_path
    if (
        verify_existing_urls
        and file_exists
        and update_existing
        and probe_on_write
        and proxy_stable
        and not targeted
    ):
        if stream_url_explicitly_rejected(remote_url):
            # No registry remote means this proxy .strm has nothing else to play.
            # A 403 on the catalog stream is the URL playback would be pointed at.
            entry = get_movie_proxy_entry(movie_proxy_key(folder_name)) or {}
            if not str(entry.get("remote_url") or "").strip():
                return "rejected", strm_path
            return "probe_failed", strm_path
        media = probe_stream_media_info(remote_url, timeout=45)
        if media is None or float(media.get("duration") or 0) <= 0:
            return "probe_failed", strm_path

    url = resolve_movie_play_url(
        folder_name=folder_name,
        remote_url=remote_url,
        strm_path=strm_path,
        ext=ext,
        config=auto_cfg,
    )

    local_action = _skip_strm_when_local_exists(strm_path)
    if local_action:
        return local_action, strm_path

    if file_exists:
        if existing_url == url:
            # Same proxy text after a verified retarget: the file is unchanged
            # but playback now follows the new Xtream stream.
            if (
                verify_existing_urls
                and update_existing
                and probe_on_write
                and proxy_stable
                and not targeted
            ):
                return "updated", strm_path
            return "skipped", strm_path
        if not update_existing:
            return "skipped", strm_path
        if probe_on_write:
            media = probe_stream_media_info(remote_url, timeout=45)
            if media is None or float(media.get("duration") or 0) <= 0:
                return "probe_failed", strm_path
            if (
                not targeted
                and config.get("hold_cam", True)
                and check_movie(item, media, strm_path, tmdb_client)
            ):
                return "held", strm_path
        if write_strm(strm_path, url):
            return "updated", strm_path
        return "skipped", strm_path

    # Create: always verify new / replacement streams before writing.
    if probe_on_write:
        media = probe_stream_media_info(remote_url, timeout=45)
        if media is None or float(media.get("duration") or 0) <= 0:
            return "probe_failed", strm_path
        if media_has_audio_language(media, config.get("require_audio_language") or "") is False:
            return "no_italian", strm_path
        if config.get("hold_cam", True) and check_movie(
            item, media, strm_path, tmdb_client
        ):
            return "held", strm_path

    if write_strm(strm_path, url):
        return "created", strm_path
    return "skipped", strm_path


def forced_subtitle_paths(
    created: list[str],
    updated: list[str],
    *,
    language: str,
) -> list[str]:
    """Created movies, plus updated movies that still have no forced sidecar."""
    from palantreel.subtitles.auto_subtitles import has_language_sidecar

    paths: list[str] = []
    seen: set[str] = set()
    candidates = list(created)
    for path in updated:
        if (
            path
            and os.path.isfile(path)
            and not has_language_sidecar(path, language=language, forced=True)
        ):
            candidates.append(path)
    for path in candidates:
        if path and path not in seen and os.path.isfile(path):
            seen.add(path)
            paths.append(path)
    return paths


def _sync_movie_version_group(
    versions: list[dict],
    host: str,
    user: str,
    password: str,
    movies_output: str,
    *,
    update_existing: bool,
    tmdb_client: TmdbClient | None,
    config: dict,
    allow_4k: bool,
    discarded_store: dict | None = None,
    verify_existing_urls: bool = False,
) -> tuple[str, str | None]:
    """Try catalog versions in quality order; probe before create/update.

    New versions (not discarded) are probed; failures are discarded and the next
    alternate is tried. Existing working STRMs are left alone when update_existing
    is False. When update_existing is on and the URL already in the file is
    explicitly rejected, later versions are tried; if none play, the result is
    'unavailable' so the caller can remove the file. A new stream whose audio
    tags exclude the required language is not written; if that is all that remains, the
    result is 'no_italian'.
    """
    from palantreel.strm.discarded_movie_streams import (
        iter_alternate_catalog_versions,
        mark_movie_stream_discarded,
    )

    candidates = iter_alternate_catalog_versions(
        versions,
        allow_4k=allow_4k,
        store=discarded_store,
    )
    if not candidates:
        return "skipped", None

    if not allow_4k:
        from palantreel.convert_4k_movies import revert_converted_if_local

        sample_path, sample_hint = _resolve_movie_paths(
            candidates[0], movies_output, tmdb_client, config
        )
        if sample_hint != "adult" and sample_path:
            try:
                revert_converted_if_local(sample_path)
            except Exception:
                pass

    saw_unmatched = False
    existing_rejected = False
    saw_no_italian = False
    saw_held = False
    last_path: str | None = None

    for item in candidates:
        # The same stream is listed once per category.
        if saw_held and is_held(item.get("stream_id")):
            continue
        # If a STRM already exists for this title, keep it (unless updating).
        # Resolve path first so we can short-circuit without probing.
        strm_path, hint = _resolve_movie_paths(item, movies_output, tmdb_client, config)
        if hint == "adult":
            return "excluded", None
        if strm_path is None:
            saw_unmatched = True
            continue
        last_path = strm_path

        local_action = _skip_strm_when_local_exists(strm_path)
        if local_action:
            return local_action, strm_path

        if os.path.isfile(strm_path) and not update_existing:
            existing_url = read_strm_url(strm_path)
            ext = str(item.get("container_extension") or "mp4")
            url = build_movie_stream_url(
                host, user, password, item.get("stream_id"), ext
            )
            if existing_url == url:
                return "skipped", strm_path
            # Different catalog winner but file exists — do not replace.
            return "skipped", strm_path

        try:
            result, path = _sync_movie_item(
                item,
                host,
                user,
                password,
                movies_output,
                update_existing=update_existing,
                tmdb_client=tmdb_client,
                config=config,
                probe_on_write=True,
                verify_existing_urls=verify_existing_urls,
            )
        except ProviderBusy:
            # Someone is watching. Leave the title as it is until the next sync.
            return "skipped", strm_path
        if result in {"probe_failed", "rejected"}:
            reason = "http_rejected" if result == "rejected" else "probe_failed_sync"
            mark_movie_stream_discarded(
                stream_id=item.get("stream_id") or "",
                ext=str(item.get("container_extension") or "mp4"),
                size=item_file_size_bytes(item),
                name=str(item.get("name") or ""),
                title=str(item.get("name") or ""),
                reason=reason,
                url=build_movie_stream_url(
                    host,
                    user,
                    password,
                    item.get("stream_id") or "",
                    str(item.get("container_extension") or "mp4"),
                ),
            )
            if discarded_store is not None:
                # Keep in-memory store in sync for subsequent candidates.
                sid = str(item.get("stream_id") or "")
                if sid:
                    discarded_store.setdefault("streams", {})[sid] = {
                        "stream_id": sid,
                        "fingerprint": (
                            f"{sid}|{str(item.get('container_extension') or 'mp4').lstrip('.').lower()}|"
                            f"{item_file_size_bytes(item)}"
                        ),
                        "reason": reason,
                    }
            if result == "rejected":
                existing_rejected = True
            continue
        if result == "no_italian":
            saw_no_italian = True
            continue
        if result == "held":
            saw_held = True
            continue
        if result in {"created", "updated", "removed", "excluded"}:
            return result, path
        if result == "skipped":
            # A rejected URL is still in the file. Keep looking for a version
            # that can replace it instead of stopping on a no-op candidate.
            if existing_rejected:
                continue
            return result, path
        if result == "unmatched":
            saw_unmatched = True
            continue

    if existing_rejected and last_path and os.path.isfile(last_path):
        return "unavailable", last_path
    if saw_held:
        return "held", last_path
    if saw_no_italian:
        return "no_italian", last_path
    if saw_unmatched:
        return "unmatched", last_path
    return "skipped", last_path


def _resolve_series_naming(
    series_name: str,
    tmdb_client: TmdbClient | None,
    config: dict,
    year: int | None = None,
) -> tuple[dict | None, str]:
    """Returns (tmdb_match_or_none, hint). hint in '', 'unmatched', 'adult'."""
    if tmdb_client is None:
        return None, ""
    match = tmdb_client.search_series(series_name, year=year)
    if match:
        if config.get("exclude_adult") and match.get("adult"):
            return None, "adult"
        if year and match.get("year") and int(match["year"]) != int(year):
            return None, "unmatched"
        return match, ""
    return None, "unmatched"


def _resolve_catalog_series_naming(
    series_name: str,
    tmdb_client: TmdbClient | None,
    config: dict,
    year: int | None,
    episodes: list[dict],
) -> tuple[dict | None, str]:
    """Name lookup corrected by the release year the provider declares.

    A short title alone often matches a different show ("Solo" -> "Solo
    Leveling"). When the years disagree, a result for the declared year wins,
    unless the plain match covers more of the listed episodes: provider dates
    can be wrong too.
    """
    match, hint = _resolve_series_naming(series_name, tmdb_client, config)
    if match and year and match.get("year") and int(match["year"]) != int(year):
        exact, _hint = _resolve_series_naming(
            series_name, tmdb_client, config, year=year
        )
        if exact:
            numbers = {(ep.get("season"), ep.get("episode")) for ep in episodes}

            def covered(candidate: dict) -> int:
                return sum(
                    tmdb_client.is_valid_tv_episode(
                        candidate.get("tmdb_id"), season, episode
                    )
                    is True
                    for season, episode in numbers
                )

            if covered(exact) >= covered(match):
                return exact, ""
    return match, hint


def _series_episode_path(
    series_name: str,
    match: dict | None,
    use_tmdb: bool,
    season: int,
    episode: int,
    series_output: str,
    *,
    strict_year: bool = False,
) -> str:
    if use_tmdb and match:
        _folder, strm_path = build_episode_strm_path_tmdb(
            match.get("title") or series_name,
            match.get("year"),
            match.get("tmdb_id"),
            season,
            episode,
            series_output,
        )
        return strm_path
    name = series_name
    if use_tmdb and not strict_year:
        name = clean_title(series_name) or series_name
    _folder, strm_path = build_episode_strm_path(
        name, season, episode, series_output, strict_year=strict_year
    )
    return strm_path


def _same_title_edition_ids(series_list: list[dict]) -> dict[str, set[str]]:
    """Normalized title -> series ids, only when more than one Xtream series shares it."""
    grouped: dict[str, set[str]] = {}
    for series in series_list:
        name = str(series.get("name") or "").strip()
        series_id = str(series.get("series_id") or "").strip()
        if not name or not series_id:
            continue
        grouped.setdefault(_series_key(name), set()).add(series_id)
    return {key: ids for key, ids in grouped.items() if len(ids) > 1}


def _release_year_from_series_info(info: dict | None) -> int | None:
    if not isinstance(info, dict):
        return None
    details = info.get("info") if isinstance(info.get("info"), dict) else {}
    raw = str(details.get("releaseDate") or details.get("release_date") or "")
    match = re.match(r"(\d{4})", raw)
    if not match:
        return None
    year = int(match.group(1))
    if 1900 <= year <= 2100:
        return year
    return None


def disambiguated_series_title(
    series_name: str,
    series_id: str | int,
    year: int | None,
    peers: list[tuple[str, int | None]],
) -> str:
    """Folder title for one Xtream series when several share a name.

    The oldest known release keeps the plain title so an existing library
    folder stays where it is. Every other edition gets 'Name (year)'.
    """
    name = series_name.strip()
    editions: dict[str, int | None] = {}
    for peer_id, peer_year in list(peers) + [(str(series_id), year)]:
        editions[str(peer_id)] = peer_year
    if len(editions) <= 1:
        return name

    def sort_key(item: tuple[str, int | None]) -> tuple[int, int]:
        peer_id, peer_year = item
        year_key = peer_year if isinstance(peer_year, int) else 9999
        try:
            id_key = int(peer_id)
        except (TypeError, ValueError):
            id_key = 0
        return (year_key, id_key)

    primary_id = sorted(editions.items(), key=sort_key)[0][0]
    if str(series_id) == primary_id:
        return name
    if isinstance(year, int):
        return f"{name} ({year})"
    return f"{name} [{series_id}]"


def _episode_stream_ids(episodes_map: dict) -> set[str]:
    ids: set[str] = set()
    for season_eps in episodes_map.values():
        if not isinstance(season_eps, list):
            continue
        for episode in season_eps:
            if isinstance(episode, dict) and episode.get("id") is not None:
                ids.add(str(episode.get("id")))
    return ids


def _first_episode_numbers(episodes_map: dict) -> tuple[int, int] | None:
    for season_key, season_eps in episodes_map.items():
        try:
            season = int(season_key)
        except (TypeError, ValueError):
            continue
        if not isinstance(season_eps, list):
            continue
        for episode in season_eps:
            if not isinstance(episode, dict):
                continue
            try:
                episode_num = int(episode.get("episode_num", -1))
            except (TypeError, ValueError):
                continue
            if episode_num >= 0 and episode.get("id") is not None:
                return season, episode_num
    return None


def _existing_episode_stream_id(
    strm_path: str, series_folder: str, season: int, episode: int
) -> str:
    """Stream id already stored for this season/episode, including proxy registry."""
    url = read_strm_url(strm_path) or ""
    stream_id = stream_id_from_media_url(url)
    if stream_id:
        return stream_id
    if not is_stream_proxy_url(url):
        return ""
    entry = get_episode_proxy_entry_by_ids(series_folder, season, episode) or {}
    return stream_id_from_media_url(str(entry.get("remote_url") or ""))


def _strm_points_at_other_episode(
    strm_path: str,
    series_folder: str,
    season: int,
    episode: int,
    our_ids: set[str],
) -> bool:
    existing = _existing_episode_stream_id(strm_path, series_folder, season, episode)
    return bool(existing) and existing not in our_ids


def _remove_strm_and_sidecars(strm_path: str) -> bool:
    """Delete a .strm and common Jellyfin sidecars (.nfo / images). Returns True if .strm removed."""
    removed = False
    if os.path.isfile(strm_path):
        try:
            os.remove(strm_path)
            removed = True
        except OSError:
            pass
    base, _ext = os.path.splitext(strm_path)
    for sidecar_ext in (".nfo", ".jpg", ".jpeg", ".png", ".webp"):
        sidecar = base + sidecar_ext
        if os.path.isfile(sidecar):
            try:
                os.remove(sidecar)
            except OSError:
                pass
    return removed


def _tmdb_episode_filter_enabled(config: dict, match: dict | None, tmdb_client: TmdbClient | None) -> bool:
    return bool(
        config.get("filter_tmdb_episodes", True)
        and config.get("use_tmdb")
        and tmdb_client is not None
        and match
        and match.get("tmdb_id") is not None
    )


def _apply_tmdb_episode_filter(
    *,
    tmdb_client: TmdbClient,
    match: dict,
    season: int,
    episode_num: int,
    strm_path: str,
    counts: dict[str, int],
) -> bool:
    """Return True if the episode must be skipped (not on TMDB). Removes existing phantom files."""
    valid = tmdb_client.is_valid_tv_episode(match.get("tmdb_id"), season, episode_num)
    if valid is not False:
        return False
    _remove_strm_and_sidecars(strm_path)
    counts["tmdb_filtered"] += 1
    return True


def _sync_series_item(
    series: dict,
    host: str,
    user: str,
    password: str,
    series_output: str,
    *,
    update_existing: bool,
    tmdb_client: TmdbClient | None,
    config: dict,
    expected_paths: set[str] | None = None,
    library_name: str | None = None,
    tmdb_year: int | None = None,
    preloaded_info: dict | None = None,
    keep_shared_folder: bool = False,
    audio_gate: SeasonAudioGate | None = None,
) -> dict:
    counts = {
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "removed": 0,
        "excluded": 0,
        "unmatched": 0,
        "errors": 0,
        "tmdb_filtered": 0,
        "created_paths": [],
        "postponed": 0,
        "split_folder": "",
        "folder": "",
    }
    series_id = series.get("series_id")
    series_name = str(series.get("name") or "").strip()
    if not series_id or not series_name:
        return counts

    if preloaded_info is not None:
        info = preloaded_info
    else:
        try:
            info = get_series_info(host, user, password, series_id)
        except RuntimeError as exc:
            counts["error_detail"] = _redact_provider_url(str(exc))
            # Provider error on this series (e.g. 404 for a removed series_id).
            # Skip it without aborting the whole scan.
            counts["errors"] = 1
            return counts
    if not info or "episodes" not in info:
        return counts

    release_year = _release_year_from_series_info(info)
    folder_title = (library_name or series_name).strip() or series_name
    strict_year = folder_title != series_name
    search_year = tmdb_year if strict_year else None
    match, hint = _resolve_series_naming(
        series_name, tmdb_client, config, year=search_year
    )
    if hint == "adult":
        counts["excluded"] = 1
        return counts
    use_tmdb = tmdb_client is not None and bool(match)

    episodes_map = normalize_episodes_map(info.get("episodes"))
    our_ids = _episode_stream_ids(episodes_map)
    probe = _first_episode_numbers(episodes_map)
    # The oldest edition keeps the shared folder and may rewrite it.
    # Any other series, including one discovered only from the files already
    # there, gets its own year folder instead of replacing that edition.
    if probe and not strict_year and not keep_shared_folder:
        probe_season, probe_episode = probe
        probe_path = _series_episode_path(
            series_name,
            match,
            use_tmdb,
            probe_season,
            probe_episode,
            series_output,
        )
        probe_folder = (
            series_folder_from_strm_path(probe_path)
            or os.path.basename(os.path.dirname(os.path.dirname(probe_path)))
            or series_name
        )
        if _strm_points_at_other_episode(
            probe_path, probe_folder, probe_season, probe_episode, our_ids
        ):
            # This slot already belongs to another Xtream series with the same name.
            strict_year = True
            folder_title = (
                f"{series_name} ({release_year})"
                if release_year
                else f"{series_name} [{series_id}]"
            )
            match, hint = _resolve_series_naming(
                series_name, tmdb_client, config, year=release_year
            )
            if hint == "adult":
                counts["excluded"] = 1
                return counts
            if hint != "":
                match = None
            use_tmdb = tmdb_client is not None and bool(match)

    if hint == "unmatched" and not strict_year:
        counts["unmatched"] = 1
        return counts
    if strict_year:
        if use_tmdb and match:
            year_label = match.get("year") or release_year
            title = match.get("title") or series_name
            tmdb_id = match.get("tmdb_id")
            counts["split_folder"] = (
                f"{title} ({year_label}) [tmdbid-{tmdb_id}]"
                if year_label and tmdb_id
                else folder_title
            )
        else:
            counts["split_folder"] = folder_title

    filter_tmdb = _tmdb_episode_filter_enabled(config, match, tmdb_client)

    for season_key, season_eps in episodes_map.items():
        try:
            season = int(season_key)
        except (TypeError, ValueError):
            continue
        if not isinstance(season_eps, list):
            continue
        for ep in season_eps:
            episode_num = int(ep.get("episode_num", -1))
            ep_id = ep.get("id")
            if episode_num < 0 or ep_id is None:
                continue
            ext = str(ep.get("container_extension") or "mp4")
            remote_url = build_episode_stream_url(host, user, password, ep_id, ext)
            strm_path = _series_episode_path(
                folder_title,
                match,
                use_tmdb,
                season,
                episode_num,
                series_output,
                strict_year=strict_year,
            )
            if filter_tmdb and _apply_tmdb_episode_filter(
                tmdb_client=tmdb_client,
                match=match,
                season=season,
                episode_num=episode_num,
                strm_path=strm_path,
                counts=counts,
            ):
                continue
            local_action = _skip_strm_when_local_exists(strm_path)
            if local_action:
                counts[local_action] += 1
                if audio_gate is not None:
                    audio_gate.note_local(str(series_id), season)
                continue
            if audio_gate is not None:
                decision = audio_gate.check(
                    str(series_id),
                    _series_last_modified(series),
                    season,
                    os.path.dirname(strm_path),
                    remote_url,
                    series_name,
                )
                if decision != OK:
                    counts["postponed"] += decision == POSTPONED
                    if expected_paths is not None and os.path.isfile(strm_path):
                        expected_paths.add(os.path.realpath(strm_path))
                    continue
            series_folder = (
                series_folder_from_strm_path(strm_path)
                or os.path.basename(os.path.dirname(os.path.dirname(strm_path)))
                or series_name
            )
            if not counts.get("folder"):
                counts["folder"] = os.path.dirname(os.path.dirname(strm_path))
            auto_cfg = load_auto_download_config()
            url = resolve_episode_play_url(
                series_folder=series_folder,
                season=season,
                episode=episode_num,
                remote_url=remote_url,
                strm_path=strm_path,
                ext=ext,
                config=auto_cfg,
            )
            action = "skipped"
            if os.path.isfile(strm_path):
                existing_url = read_strm_url(strm_path)
                if existing_url == url:
                    action = "skipped"
                elif update_existing and write_strm(strm_path, url):
                    action = "updated"
            elif write_strm(strm_path, url):
                action = "created"
            counts[action] += 1
            if action == "created":
                counts["created_paths"].append(os.path.realpath(strm_path))
                try:
                    from palantreel.strm.seasons import record_touched_season_from_strm

                    record_touched_season_from_strm(strm_path)
                except Exception:
                    pass
            if expected_paths is not None and os.path.isfile(strm_path):
                expected_paths.add(os.path.realpath(strm_path))

    return counts


def _sync_series_m3u_item(
    series: dict,
    episodes: list[dict],
    series_output: str,
    *,
    update_existing: bool,
    tmdb_client: TmdbClient | None,
    config: dict,
    expected_paths: set[str] | None = None,
    library_name: str | None = None,
    tmdb_year: int | None = None,
    claimed_paths: set[str] | None = None,
    audio_gate: SeasonAudioGate | None = None,
) -> dict[str, int]:
    counts = {
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "removed": 0,
        "excluded": 0,
        "unmatched": 0,
        "errors": 0,
        "tmdb_filtered": 0,
        "created_paths": [],
        "postponed": 0,
        "split_folder": "",
        "folder": "",
    }
    series_name = str(series.get("name") or "").strip()
    if not series_name:
        return counts

    folder_title = (library_name or series_name).strip() or series_name
    strict_year = folder_title != series_name
    if strict_year:
        match, hint = _resolve_series_naming(
            series_name, tmdb_client, config, year=tmdb_year
        )
    else:
        match, hint = _resolve_catalog_series_naming(
            series_name, tmdb_client, config, tmdb_year, episodes
        )
    if hint == "adult":
        counts["excluded"] = 1
        return counts
    if hint == "unmatched" and not strict_year:
        counts["unmatched"] = 1
        return counts
    use_tmdb = tmdb_client is not None and bool(match)
    filter_tmdb = _tmdb_episode_filter_enabled(config, match, tmdb_client)

    seen_paths: set[str] = set()
    for ep in episodes:
        try:
            season = int(ep.get("season", -1))
            episode_num = int(ep.get("episode", -1))
        except (TypeError, ValueError):
            continue
        if season < 0 or episode_num < 0:
            continue
        url = str(ep.get("url") or "").strip()
        if not url:
            continue
        strm_path = _series_episode_path(
            folder_title,
            match,
            use_tmdb,
            season,
            episode_num,
            series_output,
            strict_year=strict_year,
        )
        real_path = os.path.realpath(strm_path)
        if real_path in seen_paths:
            continue
        seen_paths.add(real_path)
        if strict_year and not counts["split_folder"]:
            counts["split_folder"] = os.path.basename(
                os.path.dirname(os.path.dirname(strm_path))
            )
        if claimed_paths is not None:
            if real_path in claimed_paths:
                # Another edition of the same show already owns this episode.
                counts["skipped"] += 1
                continue
            claimed_paths.add(real_path)
        if filter_tmdb and _apply_tmdb_episode_filter(
            tmdb_client=tmdb_client,
            match=match,
            season=season,
            episode_num=episode_num,
            strm_path=strm_path,
            counts=counts,
        ):
            continue
        local_action = _skip_strm_when_local_exists(strm_path)
        if local_action:
            counts[local_action] += 1
            if audio_gate is not None:
                audio_gate.note_local(str(series.get("series_id") or ""), season)
            continue
        if audio_gate is not None:
            decision = audio_gate.check(
                str(series.get("series_id") or ""),
                _series_last_modified(series),
                season,
                os.path.dirname(strm_path),
                url,
                series_name,
            )
            if decision != OK:
                counts["postponed"] += decision == POSTPONED
                if decision == REFUSED and claimed_paths is not None:
                    # Another edition of the show may have the required audio.
                    claimed_paths.discard(real_path)
                if expected_paths is not None and os.path.isfile(strm_path):
                    expected_paths.add(real_path)
                continue
        series_folder = (
            series_folder_from_strm_path(strm_path)
            or os.path.basename(os.path.dirname(os.path.dirname(strm_path)))
            or series_name
        )
        if not counts.get("folder"):
            counts["folder"] = os.path.dirname(os.path.dirname(strm_path))
        ext = str(ep.get("ext") or _episode_ext_from_url(url) or "mp4")
        auto_cfg = load_auto_download_config()
        play_url = resolve_episode_play_url(
            series_folder=series_folder,
            season=season,
            episode=episode_num,
            remote_url=url,
            strm_path=strm_path,
            ext=ext,
            config=auto_cfg,
        )
        action = "skipped"
        if os.path.isfile(strm_path):
            existing_url = read_strm_url(strm_path)
            if existing_url == play_url:
                action = "skipped"
            elif update_existing and write_strm(strm_path, play_url):
                action = "updated"
        elif write_strm(strm_path, play_url):
            action = "created"
        counts[action] += 1
        if action == "created":
            counts["created_paths"].append(real_path)
            try:
                from palantreel.strm.seasons import record_touched_season_from_strm

                record_touched_season_from_strm(strm_path)
            except Exception:
                pass
        if expected_paths is not None and os.path.isfile(strm_path):
            expected_paths.add(real_path)

    return counts


def _remove_orphan_strm_files(root: str, expected_paths: set[str]) -> int:
    removed = 0
    if not root or not os.path.isdir(root):
        return removed
    for dirpath, _dirs, files in os.walk(root):
        for filename in files:
            if not filename.lower().endswith(".strm"):
                continue
            full = os.path.realpath(os.path.join(dirpath, filename))
            if full not in expected_paths:
                try:
                    os.remove(full)
                    removed += 1
                except OSError:
                    pass
    return removed


def _prune_dirs_without_strm(root: str) -> int:
    """Remove directories under root that contain no .strm (and leftover sidecars).

    Walks bottom-up so season folders go first, then empty series folders.
    Does not remove root itself.
    """
    removed = 0
    if not root or not os.path.isdir(root):
        return removed
    root = os.path.realpath(root)
    for dirpath, _dirs, files in os.walk(root, topdown=False):
        if os.path.realpath(dirpath) == root:
            continue
        has_strm = any(filename.lower().endswith(".strm") for filename in files)
        if has_strm:
            continue
        for filename in files:
            try:
                os.remove(os.path.join(dirpath, filename))
            except OSError:
                pass
        try:
            if not os.listdir(dirpath):
                os.rmdir(dirpath)
                removed += 1
        except OSError:
            pass
    return removed


def _count_strm_files(root: str) -> int:
    if not root or not os.path.isdir(root):
        return 0
    total = 0
    for _dirpath, _dirs, files in os.walk(root):
        total += sum(1 for filename in files if filename.lower().endswith(".strm"))
    return total


def _cleanup_guard_allows(root: str, expected_paths: set[str], min_ratio: float) -> tuple[bool, str]:
    existing_count = _count_strm_files(root)
    expected_count = len(expected_paths)
    if existing_count == 0:
        return True, "no existing .strm"
    if expected_count == 0:
        return False, f"0 expected paths for {existing_count} existing .strm"
    ratio = expected_count / max(existing_count, 1)
    if ratio < min_ratio:
        return False, (
            f"expected {expected_count} paths for {existing_count} existing .strm "
            f"({ratio:.1%} < {min_ratio:.0%})"
        )
    return True, f"expected {expected_count} paths for {existing_count} existing .strm"


def _silo_scan_folders_for_strm_paths(paths: list[str]) -> list[str]:
    folders: list[str] = []
    seen: set[str] = set()
    for path in paths:
        if not path:
            continue
        folder = os.path.dirname(path)
        if SEASON_DIR_RE.match(os.path.basename(folder) or ""):
            folder = os.path.dirname(folder)
        real = os.path.realpath(folder)
        if real in seen or not os.path.isdir(real):
            continue
        seen.add(real)
        folders.append(real)
    return folders


def _request_silo_scans_after_sync(paths: list[str], status: dict) -> None:
    auto = load_auto_download_config()
    if not auto.get("silo_enabled"):
        return
    folders = _silo_scan_folders_for_strm_paths(paths)
    if not folders:
        return
    try:
        from palantreel.servers.library_strm_watch import request_silo_rescan

        result = request_silo_rescan(folders)
        parts = []
        if result["folders"]:
            parts.append(f"{result['folders']} folder scan(s)")
        if result["libraries"]:
            parts.append(f"{result['libraries']} full library scan(s)")
        note = f"Silo: {' and '.join(parts) or 'no scan'} requested for {len(folders)} changed folder(s)"
        if result["failed"]:
            note += f", {result['failed']} not covered"
        _append_log(status, note)
    except Exception as exc:
        _append_log(status, f"Silo scan not started: {exc}")


def _refresh_media_libraries(config: dict) -> None:
    from palantreel.servers.emby_watcher import MediaServerClient

    auto = load_auto_download_config()
    if config.get("refresh_emby") and auto.get("emby_enabled"):
        client = MediaServerClient(
            str(auto.get("emby_url", "")),
            str(auto.get("emby_api_key", "")),
            "emby",
        )
        client.refresh_libraries()
    if config.get("refresh_jellyfin") and auto.get("jellyfin_enabled"):
        client = MediaServerClient(
            str(auto.get("jellyfin_url", "")),
            str(auto.get("jellyfin_api_key", "")),
            "jellyfin",
        )
        client.refresh_libraries()


def _run_post_sync_movie_audit_and_push(
    created_paths: list[str],
    *,
    config: dict,
    status: dict,
    movies_output: str,
) -> None:
    """Audit newly created/updated movie STRMs, then push media info to Jellyfin."""
    paths = [p for p in created_paths if p and os.path.isfile(p)]
    if not paths:
        return

    status["phase"] = "movie_audit"
    status["progress_text"] = f"Auditing {len(paths)} new/updated movies..."
    _append_log(status, status["progress_text"])
    _save_status(status)

    try:
        from palantreel.strm.duration_audit import (
            is_duration_audit_running,
            run_duration_audit,
        )

        if is_duration_audit_running():
            _append_log(
                status,
                "Duration audit already running — new movies will be picked up later",
            )
            return

        audit_status = run_duration_audit(
            movies_root=movies_output or config.get("movies_output"),
            config=config,
            only_paths=paths,
        )
        _append_log(
            status,
            "Post-sync movie audit: "
            f"ok={audit_status.get('ok', 0)}, "
            f"mismatch={audit_status.get('mismatch', 0)}, "
            f"probe_failed={audit_status.get('probe_failed', 0)}, "
            f"deleted={int(audit_status.get('deleted_probe_failed') or 0) + int(audit_status.get('deleted_no_italian') or 0)}",
        )
        if audit_status.get("last_error"):
            _append_log(status, f"Post-sync audit note: {audit_status['last_error']}")
    except Exception as exc:  # noqa: BLE001
        _append_log(status, f"Post-sync movie audit failed: {exc}")
        return

    if not config.get("push_new_movies_to_jellyfin", True):
        _append_log(status, "Skipped Jellyfin push (push_new_movies_to_jellyfin=false)")
        return

    auto = load_auto_download_config()
    if not auto.get("jellyfin_enabled"):
        _append_log(status, "Skipped Jellyfin push (Jellyfin disabled in auto-download)")
        return

    # Ensure JF has scanned new STRMs before applying media info.
    if not config.get("refresh_jellyfin"):
        try:
            from palantreel.servers.emby_watcher import MediaServerClient

            client = MediaServerClient(
                str(auto.get("jellyfin_url", "")),
                str(auto.get("jellyfin_api_key", "")),
                "jellyfin",
            )
            client.refresh_libraries()
            _append_log(status, "Jellyfin library refresh requested before media push")
            time.sleep(3)
        except Exception as exc:  # noqa: BLE001
            _append_log(status, f"Jellyfin refresh before push failed: {exc}")

    status["phase"] = "jellyfin_push"
    status["progress_text"] = f"Pushing {len(paths)} movies media info to Jellyfin..."
    _append_log(status, status["progress_text"])
    _save_status(status)

    try:
        from palantreel.strm.jellyfin_push import is_jellyfin_push_running, run_jellyfin_push

        if is_jellyfin_push_running():
            _append_log(status, "Jellyfin push already running — skipped")
            return

        jf_root = str(config.get("jellyfin_movies_root") or "/media/movies").strip()
        push_status = run_jellyfin_push(
            strm_root=movies_output or config.get("movies_output"),
            jellyfin_movies_root=jf_root or "/media/movies",
            only_paths=paths,
        )
        _append_log(
            status,
            "Post-sync Jellyfin push: "
            f"applied={push_status.get('applied', 0)}, "
            f"missing={push_status.get('missing', 0)}, "
            f"failed={push_status.get('failed', 0)}, "
            f"skipped_no_media={push_status.get('skipped_no_media', 0)}",
        )
        if push_status.get("last_error"):
            _append_log(status, f"Post-sync JF push note: {push_status['last_error']}")
    except Exception as exc:  # noqa: BLE001
        _append_log(status, f"Post-sync Jellyfin push failed: {exc}")


def _build_tmdb_client(config: dict) -> TmdbClient | None:
    if not config.get("use_tmdb"):
        return None
    api_key = str(config.get("tmdb_api_key") or "").strip()
    if not api_key:
        return None
    return TmdbClient(
        api_key,
        language=str(config.get("tmdb_language") or "en-US"),
        rate_limit=int(config.get("tmdb_rate_limit") or 40),
    )


def run_strm_sync(host: str, user: str, password: str, config: dict | None = None) -> None:
    config = config or load_strm_sync_config()
    previous = load_strm_sync_status()
    status = default_strm_sync_status()
    status["running"] = True
    status["schedule_last_run"] = str(previous.get("schedule_last_run") or "")
    status["schedule_next_run"] = str(previous.get("schedule_next_run") or "")
    status["url_check_last_run"] = str(previous.get("url_check_last_run") or "")
    status["url_check_next_run"] = str(previous.get("url_check_next_run") or "")
    if not status["schedule_next_run"] and config.get("schedule_enabled"):
        from palantreel.strm.scheduler import compute_next_scheduled_run, format_schedule_time

        nxt = compute_next_scheduled_run(config)
        if nxt is not None:
            status["schedule_next_run"] = format_schedule_time(nxt)
    _stop_sync_heartbeat()
    _write_sync_pid()
    _save_status(status)
    _start_sync_heartbeat(status)

    tmdb_client = _build_tmdb_client(config)
    sync_started = time.perf_counter()

    try:
        if tmdb_client is not None:
            purged = tmdb_client.purge_expired_negative_cache()
            if purged:
                _append_log(status, f"TMDB: purged {purged} expired no-match cache entries")
                try:
                    tmdb_client.save_cache()
                except Exception:
                    pass
                _save_status(status)
        allow_4k = bool(config.get("allow_4k", False))
        update_existing = bool(config.get("update_existing", True))
        remove_missing = bool(config.get("remove_missing", False))
        verify_existing_urls = bool(config.get("verify_existing_urls"))
        cleanup_min_ratio = max(0.05, min(1.0, float(config.get("cleanup_min_ratio", 0.5))))
        exclude_terms = list(config.get("exclude_terms", []))
        exclude_adult = bool(config.get("exclude_adult", True))
        adult_terms = list(config.get("adult_terms", []))
        series_source = str(config.get("series_source") or "api")
        movies_output = str(config.get("movies_output") or "").strip()
        series_output = str(config.get("series_output") or "").strip()
        expected_movie_paths: set[str] = set()
        expected_episode_paths: set[str] = set()
        created_movie_paths: list[str] = []
        new_movie_strm_paths: list[str] = []
        updated_movie_strm_paths: list[str] = []
        new_episode_strm_paths: list[str] = []
        movies_no_italian = 0
        movie_version_groups: dict[str, list[dict]] = {}

        if config.get("use_tmdb") and tmdb_client is None:
            _append_log(status, "TMDB enabled but API key missing — using raw names")

        if config.get("sync_movies") and movies_output:
            movies_started = time.perf_counter()
            status["phase"] = "movies"
            status["progress_text"] = "Loading movie catalog..."
            if verify_existing_urls:
                _append_log(
                    status,
                    "Movie URL check on: each existing movie URL is opened once",
                )
            _append_log(status, status["progress_text"])
            _save_status(status)
            try:
                vod_category_map = _fetch_categories(host, user, password, "get_vod_categories")
                vod_ids = [str(cid) for cid in config.get("vod_category_ids", []) if cid]
                if vod_ids:
                    movies: list[dict] = []
                    for idx, cat_id in enumerate(vod_ids):
                        status["progress_text"] = f"Movies — category {idx + 1}/{len(vod_ids)}"
                        _save_status(status)
                        movies.extend(_fetch_vod_streams(host, user, password, cat_id))
                else:
                    movies = _fetch_vod_streams(host, user, password, None)
                    movies = exclude_hidden_items(movies, "vod")
            except Exception as exc:
                raise RuntimeError(f"Movie catalog fetch failed: {exc}") from exc
            _append_log(status, f"Movie catalog loaded: {len(movies)} streams")
            _save_status(status)

            from palantreel.strm.discarded_movie_streams import load_discarded_streams

            discarded_store = load_discarded_streams()
            discarded_count = len(discarded_store.get("streams") or {})
            if discarded_count:
                _append_log(
                    status,
                    f"Discarded movie streams loaded: {discarded_count} "
                    f"(skipped unless fingerprint changed; new versions are probed)",
                )

            # Pre-filter all versions, then group — so a new alternate can replace
            # a discarded winner after probe.
            filtered_versions: list[dict] = []
            for item in movies:
                name = str(item.get("name") or "")
                cat_name = vod_category_map.get(str(item.get("category_id") or ""), "")
                reason = _exclusion_reason(
                    name,
                    cat_name,
                    exclude_terms=exclude_terms,
                    exclude_adult=exclude_adult,
                    adult_terms=adult_terms,
                )
                if reason or is_labelled_cam(name):
                    status["movies_excluded"] += 1
                else:
                    filtered_versions.append(item)

            if config.get("hold_cam", True):
                freed = recheck_held(filtered_versions, host, user, password, tmdb_client)
                if freed:
                    _append_log(status, f"No longer held for review: {freed} movie(s)")
            else:
                clear_pending()

            groups = group_catalog_versions(filtered_versions)
            movie_version_groups = groups
            group_items = list(groups.items())
            _append_log(
                status,
                f"Movies: {len(group_items)} titles "
                f"({len(filtered_versions)} versions), "
                f"{status['movies_excluded']} excluded",
            )

            for idx, (_title_key, versions) in enumerate(group_items):
                status["progress"] = (idx + 1) / max(len(group_items), 1)
                sample_name = str((versions[0] or {}).get("name") or "")[:60]
                status["progress_text"] = (
                    f"Movies — {idx + 1}/{len(group_items)}: {sample_name}"
                )
                if idx % 25 == 0:
                    status["tmdb_lookups"] = getattr(tmdb_client, "lookups", 0)
                    status["tmdb_cache_hits"] = getattr(tmdb_client, "cache_hits", 0)
                    _save_status(status)
                    if tmdb_client is not None:
                        tmdb_client.save_cache()
                try:
                    result, strm_path = _sync_movie_version_group(
                        versions,
                        host,
                        user,
                        password,
                        movies_output,
                        update_existing=update_existing,
                        tmdb_client=tmdb_client,
                        config=config,
                        allow_4k=allow_4k,
                        discarded_store=discarded_store,
                        verify_existing_urls=verify_existing_urls,
                    )
                except Exception:
                    # An unexpected error on a single movie must not abort the scan.
                    status["movies_errors"] += 1
                    continue
                if result == "unavailable":
                    action = settle_unavailable_movie(
                        strm_path, remove_missing=remove_missing
                    )
                    if action == "removed":
                        status["movies_removed"] += 1
                        _append_log(
                            status,
                            f"Removed dead movie STRM: {os.path.basename(strm_path or '')}",
                        )
                    else:
                        if strm_path and os.path.isfile(strm_path):
                            expected_movie_paths.add(os.path.realpath(strm_path))
                        status["movies_skipped"] += 1
                    continue
                if strm_path and os.path.isfile(strm_path):
                    expected_movie_paths.add(os.path.realpath(strm_path))
                if result == "created":
                    status["movies_created"] += 1
                    if strm_path and os.path.isfile(strm_path):
                        real_strm = os.path.realpath(strm_path)
                        created_movie_paths.append(real_strm)
                        new_movie_strm_paths.append(real_strm)
                elif result == "updated":
                    status["movies_updated"] += 1
                    if strm_path and os.path.isfile(strm_path):
                        real_strm = os.path.realpath(strm_path)
                        # Treat URL updates as new streams that need media audit/push.
                        created_movie_paths.append(real_strm)
                        updated_movie_strm_paths.append(real_strm)
                elif result == "no_italian":
                    movies_no_italian += 1
                    status["movies_skipped"] += 1
                elif result == "removed":
                    status["movies_removed"] += 1
                elif result == "excluded":
                    status["movies_excluded"] += 1
                elif result == "held":
                    status["movies_held"] += 1
                    _append_log(status, f"Held for review (possible cinema recording): {sample_name}")
                elif result == "unmatched":
                    status["movies_unmatched"] += 1
                else:
                    status["movies_skipped"] += 1

            if tmdb_client is not None:
                tmdb_client.save_cache()
            status["movies_elapsed_sec"] = time.perf_counter() - movies_started
            _append_log(
                status,
                (
                    f"Movies done: {status['movies_created']} created, "
                    f"{status['movies_updated']} updated, "
                    f"{status['movies_skipped']} skipped, "
                    f"{status['movies_excluded']} excluded "
                    f"({format_elapsed_seconds(status['movies_elapsed_sec'])})"
                ),
            )
            if movies_no_italian:
                _append_log(
                    status,
                    (
                        f"Movies left for the next sync, required audio language missing: "
                        f"{movies_no_italian}"
                    ),
                )
            subtitle_language = str(
                load_auto_download_config().get("auto_subs_language") or "en"
            )
            subtitle_movie_paths = forced_subtitle_paths(
                new_movie_strm_paths,
                updated_movie_strm_paths,
                language=subtitle_language,
            )
            if subtitle_movie_paths:
                try:
                    from palantreel.subtitles.auto_subtitles import queue_forced_subs_for_new_movies

                    note = queue_forced_subs_for_new_movies(
                        subtitle_movie_paths,
                        language=subtitle_language,
                    )
                    if note:
                        _append_log(status, note)
                except Exception as exc:
                    _append_log(status, f"Forced subtitle search not started: {exc}")
            if created_movie_paths:
                # Dedupe while preserving order.
                created_movie_paths = list(dict.fromkeys(created_movie_paths))
                _append_log(
                    status,
                    f"New/updated movie STRMs for audit+JF: {len(created_movie_paths)}",
                )

        if config.get("sync_series") and series_output:
            series_started = time.perf_counter()
            status["phase"] = "series"
            status["progress"] = 0.0
            status["progress_text"] = "Loading series catalog..."
            _append_log(status, status["progress_text"])
            _save_status(status)
            try:
                series_category_map = _fetch_categories(
                    host, user, password, "get_series_categories"
                )
                series_ids = [str(cid) for cid in config.get("series_category_ids", []) if cid]
                if series_ids:
                    series_list: list[dict] = []
                    for idx, cat_id in enumerate(series_ids):
                        status["progress_text"] = f"Series — category {idx + 1}/{len(series_ids)}"
                        _save_status(status)
                        series_list.extend(_fetch_series_catalog(host, user, password, cat_id))
                else:
                    series_list = _fetch_series_catalog(host, user, password, None)
                    series_list = exclude_hidden_items(series_list, "series")
            except Exception as exc:
                raise RuntimeError(f"Series catalog fetch failed: {exc}") from exc
            _append_log(status, f"Series catalog loaded: {len(series_list)} series")
            _save_status(status)

            filtered_series: list[dict] = []
            for series in series_list:
                name = str(series.get("name") or "")
                cat_name = series_category_map.get(str(series.get("category_id") or ""), "")
                reason = _exclusion_reason(
                    name,
                    cat_name,
                    exclude_terms=exclude_terms,
                    exclude_adult=exclude_adult,
                    adult_terms=adult_terms,
                )
                if reason:
                    status["series_excluded"] += 1
                else:
                    filtered_series.append(series)

            _append_log(
                status,
                f"Series: {len(filtered_series)} to sync, {status['series_excluded']} excluded",
            )

            m3u_index: dict[str, list[dict]] | None = None
            if series_source in {"m3u", "m3u_api_fallback"}:
                status["progress_text"] = "Downloading M3U playlist..."
                _append_log(status, status["progress_text"])
                _save_status(status)
                try:
                    m3u_index, m3u_episode_count, m3u_origin = _download_m3u_series_index(
                        host, user, password
                    )
                    origin_label = (
                        "cached playlist" if m3u_origin == "cache" else "provider"
                    )
                    _append_log(
                        status,
                        (
                            f"M3U parsed: {m3u_episode_count} series episodes "
                            f"across {len(m3u_index)} titles ({origin_label})"
                        ),
                    )
                    if m3u_origin == "cache":
                        status["last_error"] = "M3U download failed; using cached playlist"
                        _append_log(status, status["last_error"])
                except Exception as exc:
                    status["last_error"] = (
                        f"M3U download failed: {_redact_provider_url(str(exc))}"
                    )
                    _append_log(status, status["last_error"])
                    if series_source == "m3u":
                        m3u_index = {}
                    else:
                        m3u_index = None

            editions = _same_title_edition_ids(filtered_series)
            edition_info: dict[str, dict | None] = {}
            # The catalog already carries the release date of every series.
            edition_year: dict[str, int | None] = {}
            for series in filtered_series:
                sid = str(series.get("series_id") or "")
                year = _release_year_from_series_info({"info": series})
                if year is not None or sid not in edition_year:
                    edition_year[sid] = year
            series_aborted = False
            m3u_assigned: dict[str, list[dict]] = {}
            m3u_doubtful: set[str] = set()
            if m3u_index:
                m3u_assigned, m3u_doubtful = _assign_m3u_blocks(
                    m3u_index, series_list, series_category_map
                )
                _append_log(
                    status,
                    (
                        f"Playlist paired with catalog: {len(m3u_assigned)} series, "
                        f"{len(m3u_doubtful)} uncertain"
                    ),
                )
            elif series_source == "m3u":
                series_aborted = True
                _append_log(status, "Series sync stopped: no playlist available")
            if editions:
                needed = {sid for ids in editions.values() for sid in ids}
                _append_log(
                    status,
                    (
                        f"Same-title series: {len(needed)} editions "
                        f"across {len(editions)} titles"
                    ),
                )
                edition_errors = 0
                # Only without a playlist: one API call per series gets blocked.
                for sid in [] if m3u_index or series_aborted else sorted(needed):
                    if edition_year.get(sid) is not None:
                        continue
                    try:
                        info = get_series_info(host, user, password, sid)
                        edition_errors = 0
                    except RuntimeError as exc:
                        info = None
                        edition_errors += 1
                        if edition_errors >= _SERIES_API_ERROR_BURST:
                            series_aborted = True
                            status["last_error"] = (
                                "Series API failed repeatedly; stopping series sync: "
                                f"{_redact_provider_url(str(exc))}"
                            )
                            _append_log(status, status["last_error"])
                            break
                    edition_info[sid] = info if isinstance(info, dict) else None
                    edition_year[sid] = _release_year_from_series_info(edition_info[sid])
            logged_splits: set[str] = set()
            series_sync_state = _load_series_sync_state()
            # The first sync fills an empty library: checking every season would
            # take days, so the audio rule starts from the following one.
            audio_gate = SeasonAudioGate(
                str(config.get("require_audio_language") or ""),
                active=_folder_has_strm(series_output),
            )
            consecutive_api_errors = 0
            claimed_paths: set[str] = set()
            seen_series_ids: set[str] = set()
            missing_names: list[str] = []
            doubtful_names: list[str] = []
            protected_files = 0
            folders_by_key = (
                _library_folders_by_key(series_output) if remove_missing else {}
            )

            for idx, series in enumerate([] if series_aborted else filtered_series):
                status["progress"] = (idx + 1) / max(len(filtered_series), 1)
                series_name = str(series.get("name") or "")
                series_id = str(series.get("series_id") or "")
                if series_id in seen_series_ids:
                    continue  # same series listed under several categories
                seen_series_ids.add(series_id)
                title_key = _series_key(series_name)
                peers = [
                    (peer_id, edition_year.get(peer_id))
                    for peer_id in sorted(editions.get(title_key, ()))
                ]
                library_name = disambiguated_series_title(
                    series_name,
                    series_id,
                    edition_year.get(series_id),
                    peers,
                )
                split_by_catalog = library_name != series_name
                status["progress_text"] = (
                    f"Series — {idx + 1}/{len(filtered_series)}: {series_name[:60]}"
                )
                if idx % 5 == 0:
                    status["tmdb_lookups"] = getattr(tmdb_client, "lookups", 0)
                    status["tmdb_cache_hits"] = getattr(tmdb_client, "cache_hits", 0)
                    _save_status(status)
                    if tmdb_client is not None:
                        tmdb_client.save_cache()
                keep_existing = False
                try:
                    counts: dict[str, int]
                    unchanged_folder = (
                        ""
                        if audio_gate.needs_revisit(series_id)
                        else _series_unchanged_folder(series, series_id, series_sync_state)
                    )
                    if unchanged_folder:
                        folder_paths: set[str] = set()
                        skipped = _remember_folder_strm_paths(
                            unchanged_folder, folder_paths
                        )
                        claimed_paths.update(folder_paths)
                        if remove_missing:
                            expected_episode_paths.update(folder_paths)
                        counts = {
                            "created": 0,
                            "updated": 0,
                            "skipped": skipped,
                            "removed": 0,
                            "excluded": 0,
                            "unmatched": 0,
                            "errors": 0,
                            "tmdb_filtered": 0,
                            "created_paths": [],
                            "folder": unchanged_folder,
                        }
                        consecutive_api_errors = 0
                    else:
                        episodes = m3u_assigned.get(series_id) or []
                        if episodes:
                            counts = _sync_series_m3u_item(
                                series,
                                episodes,
                                series_output,
                                update_existing=update_existing,
                                tmdb_client=tmdb_client,
                                config=config,
                                expected_paths=expected_episode_paths if remove_missing else None,
                                library_name=library_name,
                                tmdb_year=edition_year.get(series_id),
                                claimed_paths=claimed_paths,
                                audio_gate=audio_gate,
                            )
                            status["series_from_m3u"] += 1
                            consecutive_api_errors = 0
                        elif m3u_index:
                            # Never call the API once per series here: the provider
                            # blocks the account after a few dozen requests.
                            counts = {
                                "created": 0,
                                "updated": 0,
                                "skipped": 0,
                                "removed": 0,
                                "excluded": 0,
                                "unmatched": 0,
                                "errors": 0,
                                "tmdb_filtered": 0,
                            }
                            if series_id in m3u_doubtful:
                                doubtful_names.append(series_name)
                            else:
                                missing_names.append(series_name)
                                status["series_m3u_missing"] += 1
                            keep_existing = True
                        else:
                            item_kwargs: dict = {}
                            if isinstance(edition_info.get(series_id), dict):
                                item_kwargs["preloaded_info"] = edition_info[series_id]
                            if split_by_catalog:
                                item_kwargs["library_name"] = library_name
                                item_kwargs["tmdb_year"] = edition_year.get(series_id)
                            elif peers:
                                item_kwargs["keep_shared_folder"] = True
                            counts = _sync_series_item(
                                series,
                                host,
                                user,
                                password,
                                series_output,
                                update_existing=update_existing,
                                tmdb_client=tmdb_client,
                                config=config,
                                expected_paths=expected_episode_paths if remove_missing else None,
                                audio_gate=audio_gate,
                                **item_kwargs,
                            )
                            status["series_from_api"] += 1
                            if counts.get("errors"):
                                consecutive_api_errors += 1
                            else:
                                consecutive_api_errors = 0
                            if consecutive_api_errors >= _SERIES_API_ERROR_BURST:
                                series_aborted = True
                                status["last_error"] = (
                                    "Series API failed repeatedly; stopping series sync: "
                                    f"{counts.get('error_detail') or 'unknown error'}"
                                )
                                _append_log(status, status["last_error"])
                    if remove_missing and (keep_existing or counts.get("unmatched")):
                        previous = series_sync_state.get(series_id) or {}
                        protected_files += _protect_series_files(
                            series_name,
                            edition_year.get(series_id),
                            series_output,
                            tmdb_client=tmdb_client,
                            config=config,
                            state_folder=str(previous.get("folder") or ""),
                            folders_by_key=folders_by_key,
                            expected_paths=expected_episode_paths,
                        )
                except Exception:
                    # Any unexpected per-series error must not abort the whole scan.
                    status["series_errors"] += 1
                    continue
                if series_aborted:
                    break
                status["episodes_created"] += counts["created"]
                status["episodes_updated"] += counts["updated"]
                status["episodes_skipped"] += counts["skipped"]
                new_episode_strm_paths.extend(counts.get("created_paths") or [])
                status["episodes_removed"] += counts.get("removed", 0)
                status["episodes_tmdb_filtered"] += counts.get("tmdb_filtered", 0)
                status["series_excluded"] += counts["excluded"]
                status["series_unmatched"] += counts["unmatched"]
                status["series_errors"] += counts.get("errors", 0)
                split_folder = str(counts.get("split_folder") or "")
                if split_folder and series_id not in logged_splits:
                    logged_splits.add(series_id)
                    _append_log(
                        status,
                        f'Same title kept apart: "{series_name}" id {series_id} → {split_folder}',
                    )
                # Series-level: brand-new folder vs existing series with writes.
                if (
                    counts["created"] > 0
                    and counts["updated"] == 0
                    and counts["skipped"] == 0
                ):
                    status["series_created"] += 1
                elif counts["created"] > 0 or counts["updated"] > 0:
                    status["series_updated"] += 1
                if counts.get("postponed"):
                    # Without this the next sync could skip the series as unchanged.
                    if series_id in series_sync_state:
                        series_sync_state[series_id]["last_modified"] = ""
                    continue
                _record_series_sync_state(
                    series_sync_state,
                    series,
                    series_id,
                    str(counts.get("folder") or ""),
                )
                if counts.get("folder"):
                    audio_gate.forget_old_language(series_id)

            for label, skipped_names in (
                ("Series skipped, not in playlist", missing_names),
                ("Series skipped, uncertain playlist match", doubtful_names),
                ("New seasons not added, required audio language missing", audio_gate.refused),
                ("New seasons postponed, audio language not read yet", audio_gate.postponed),
            ):
                if skipped_names:
                    more = len(skipped_names) - 15
                    _append_log(
                        status,
                        f"{label}: {len(skipped_names)} — "
                        + ", ".join(skipped_names[:15])
                        + (f" and {more} more" if more > 0 else ""),
                    )
            if protected_files:
                _append_log(
                    status,
                    f"Existing files kept for skipped series: {protected_files}",
                )
            try:
                _save_series_sync_state(series_sync_state)
            except OSError as exc:
                _append_log(status, f"Series sync state not saved: {exc}")
            try:
                audio_gate.save()
            except OSError as exc:
                _append_log(status, f"Season audio results not saved: {exc}")
            if series_aborted:
                _append_log(
                    status,
                    "Series cleanup skipped because the series sync stopped early",
                )

            if tmdb_client is not None:
                tmdb_client.save_cache()
            status["series_elapsed_sec"] = time.perf_counter() - series_started
            _append_log(
                status,
                (
                    f"Series done: {status['series_created']} series created, "
                    f"{status['series_updated']} series updated, "
                    f"{status['episodes_created']} episodes created, "
                    f"{status['episodes_updated']} updated, "
                    f"{status['episodes_skipped']} skipped, "
                    f"{status['series_excluded']} series excluded, "
                    f"{status['series_errors']} series errors "
                    f"({format_elapsed_seconds(status['series_elapsed_sec'])})"
                ),
            )
            if status.get("episodes_tmdb_filtered"):
                _append_log(
                    status,
                    (
                        "TMDB episode filter: "
                        f"{status['episodes_tmdb_filtered']} phantom episodes skipped/removed"
                    ),
                )
            if new_episode_strm_paths:
                try:
                    from palantreel.subtitles.auto_subtitles import queue_forced_subs_for_new_movies

                    note = queue_forced_subs_for_new_movies(
                        list(dict.fromkeys(new_episode_strm_paths)),
                        language=str(
                            load_auto_download_config().get("auto_subs_language") or "en"
                        ),
                        kind="episodes",
                    )
                    if note:
                        _append_log(status, note)
                except Exception as exc:
                    _append_log(status, f"Forced subtitle search not started: {exc}")
            if series_source in {"m3u", "m3u_api_fallback"}:
                _append_log(
                    status,
                    (
                        f"Series source: {status['series_from_m3u']} from M3U, "
                        f"{status['series_from_api']} via API fallback, "
                        f"{status['series_m3u_missing']} not found in M3U"
                    ),
                )

        if remove_missing:
            status["phase"] = "cleanup"
            status["progress_text"] = "Removing missing entries..."
            _save_status(status)
            if config.get("sync_movies") and movies_output:
                allowed, reason = _cleanup_guard_allows(
                    movies_output,
                    expected_movie_paths,
                    cleanup_min_ratio,
                )
                if allowed:
                    status["movies_removed"] = int(status.get("movies_removed") or 0) + (
                        _remove_orphan_strm_files(
                            movies_output,
                            expected_movie_paths,
                        )
                    )
                    status["dirs_removed"] = int(status.get("dirs_removed") or 0) + _prune_dirs_without_strm(
                        movies_output
                    )
                else:
                    status["cleanup_skipped"] = True
                    _append_log(status, f"Movie cleanup skipped: {reason}")
            if config.get("sync_series") and series_output and locals().get("series_aborted"):
                status["cleanup_skipped"] = True
                _append_log(status, "Series cleanup skipped: series sync stopped early")
            elif config.get("sync_series") and series_output:
                allowed, reason = _cleanup_guard_allows(
                    series_output,
                    expected_episode_paths,
                    cleanup_min_ratio,
                )
                if allowed:
                    status["episodes_removed"] = _remove_orphan_strm_files(
                        series_output,
                        expected_episode_paths,
                    )
                    status["dirs_removed"] = int(status.get("dirs_removed") or 0) + _prune_dirs_without_strm(
                        series_output
                    )
                else:
                    status["cleanup_skipped"] = True
                    _append_log(status, f"Series cleanup skipped: {reason}")
            _append_log(
                status,
                (
                    f"Cleanup: {status['movies_removed']} movies, "
                    f"{status['episodes_removed']} episodes removed, "
                    f"{status.get('dirs_removed', 0)} empty dirs removed"
                ),
            )

        from palantreel.convert_4k_movies import run_post_sync_4k_convert

        run_post_sync_4k_convert(
            host,
            user,
            password,
            config,
            status,
            groups=movie_version_groups,
            movies_output=movies_output,
            tmdb_client=tmdb_client,
        )

        if config.get("refresh_emby") or config.get("refresh_jellyfin"):
            status["phase"] = "refresh"
            status["progress_text"] = "Refreshing media libraries..."
            _save_status(status)
            _refresh_media_libraries(config)
            _append_log(status, "Media library refresh requested")

        scan_paths = list(created_movie_paths) + list(new_episode_strm_paths)
        if scan_paths:
            status["phase"] = "refresh"
            status["progress_text"] = "Requesting Silo folder scans..."
            _save_status(status)
            _request_silo_scans_after_sync(scan_paths, status)

        # After movie sync (+ optional library refresh): audit new movies and push to JF.
        if created_movie_paths and config.get("audit_new_movies_on_sync", True):
            _run_post_sync_movie_audit_and_push(
                created_movie_paths,
                config=config,
                status=status,
                movies_output=movies_output,
            )
        elif created_movie_paths:
            _append_log(
                status,
                f"Skipped post-sync audit for {len(created_movie_paths)} movies "
                f"(audit_new_movies_on_sync=false)",
            )

        try:
            from palantreel.strm.seasons import start_season_analysis

            if start_season_analysis(
                config.get("series_output"),
                strm_config=config,
            ):
                _append_log(status, "Season completeness analysis started")
            else:
                _append_log(status, "Season analysis already running — skipped")
        except Exception as exc:
            _append_log(status, f"Season analysis not started: {exc}")

        try:
            from palantreel.continue_download import scan_and_enqueue_continue_downloads
            from palantreel.core import load_auto_download_config as _load_auto

            auto_cfg = _load_auto()
            cont = scan_and_enqueue_continue_downloads(
                strm_root=str(config.get("series_output") or "").strip() or None,
                config=auto_cfg,
            )
            if cont.get("skipped"):
                _append_log(status, "Continue-download skipped (auto-download off)")
            elif cont.get("episodes"):
                _append_log(
                    status,
                    f"Continue-download: {cont['episodes']} new strm episode(s) "
                    f"for incomplete series ({cont['queued']} queued for watcher)",
                )
            else:
                _append_log(status, "Continue-download: no newer strm episodes for local series")
        except Exception as exc:
            _append_log(status, f"Continue-download not started: {exc}")

        if tmdb_client is not None:
            status["tmdb_lookups"] = tmdb_client.lookups
            status["tmdb_cache_hits"] = tmdb_client.cache_hits
        status["total_elapsed_sec"] = time.perf_counter() - sync_started
        status["phase"] = "done"
        status["progress"] = 1.0
        status["progress_text"] = "Sync completed"
        status["last_sync"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _append_sync_summary(status, config)
    except Exception as exc:
        status["last_error"] = str(exc)
        status["phase"] = "error"
        status["progress_text"] = str(exc)
        status["total_elapsed_sec"] = time.perf_counter() - sync_started
        _append_log(status, f"Error: {exc}")
        if status.get("movies_elapsed_sec") or status.get("series_elapsed_sec"):
            _append_sync_summary(status, config)
    finally:
        _stop_sync_heartbeat()
        if tmdb_client is not None:
            try:
                tmdb_client.save_cache()
            except Exception:
                pass
        try:
            from palantreel.stream_proxy import flush_proxy_registry

            flush_proxy_registry()
        except Exception:
            pass
        status["running"] = False
        _clear_sync_pid()
        _save_status(status)


def _start_sync_heartbeat(status: dict) -> None:
    """Keep heartbeat fresh even while Xtream catalog requests are blocking."""
    _heartbeat_stop.clear()

    def _loop() -> None:
        while not _heartbeat_stop.wait(HEARTBEAT_INTERVAL_SEC):
            try:
                _save_status(status)
            except Exception:
                pass

    threading.Thread(target=_loop, name="strm-sync-heartbeat", daemon=True).start()


def _stop_sync_heartbeat() -> None:
    _heartbeat_stop.set()


def _heartbeat_age_sec(status: dict | None = None) -> float | None:
    status = status if status is not None else load_strm_sync_status()
    try:
        hb = float(status.get("heartbeat_unix") or 0)
    except (TypeError, ValueError):
        return None
    if hb <= 0:
        return None
    return max(0.0, time.time() - hb)


def _heartbeat_is_stale(status: dict | None = None) -> bool:
    age = _heartbeat_age_sec(status)
    if age is None:
        return True
    return age >= STALE_HEARTBEAT_SEC


def _process_starttime(pid: int) -> str:
    """Linux starttime ticks from /proc, uniquely identifying a PID instance."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
            raw = handle.read()
        close = raw.rfind(")")
        if close < 0:
            return ""
        fields = raw[close + 2 :].split()
        return fields[19] if len(fields) > 19 else ""
    except (OSError, IndexError):
        return ""


def _boot_id() -> str:
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _write_sync_pid() -> None:
    pid = os.getpid()
    payload = {
        "pid": pid,
        "starttime": _process_starttime(pid),
        "boot_id": _boot_id(),
    }
    try:
        os.makedirs(os.path.dirname(SYNC_PID_FILE) or ".", exist_ok=True)
        with open(SYNC_PID_FILE, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
    except OSError:
        pass


def _clear_sync_pid() -> None:
    try:
        os.remove(SYNC_PID_FILE)
    except OSError:
        pass


def _read_sync_pid_record() -> dict | None:
    try:
        with open(SYNC_PID_FILE, encoding="utf-8") as handle:
            raw = (handle.read() or "").strip()
    except OSError:
        return None
    if not raw:
        return None
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        try:
            pid = int(data.get("pid"))
        except (TypeError, ValueError):
            return None
        if pid <= 0:
            return None
        return {
            "pid": pid,
            "starttime": str(data.get("starttime") or ""),
            "boot_id": str(data.get("boot_id") or ""),
        }
    try:
        pid = int(raw)
    except ValueError:
        return None
    if pid <= 0:
        return None
    return {"pid": pid, "starttime": "", "boot_id": ""}


def _pid_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _pid_record_is_live() -> bool:
    """True if the PID file names a still-running foreign owner.

    The PID file used to store only a number. After a container restart the
    watcher often reuses the same low PID (e.g. 12), so a mere kill(pid, 0)
    kept the lock forever. Identity is pid + /proc starttime (+ boot id).
    """
    record = _read_sync_pid_record()
    if not record:
        return False
    pid = int(record["pid"])
    if pid == os.getpid():
        # This process reused the PID; we only count as owner if our thread lives.
        return False
    if not _pid_is_running(pid):
        return False
    expected_start = str(record.get("starttime") or "")
    if expected_start:
        if _process_starttime(pid) != expected_start:
            return False
        expected_boot = str(record.get("boot_id") or "")
        current_boot = _boot_id()
        if expected_boot and current_boot and expected_boot != current_boot:
            return False
        return True
    # Legacy pid-only file: do not trust a reused PID without a fresh heartbeat.
    return not _heartbeat_is_stale()


def _sync_pid_alive() -> bool:
    """True if a live thread or process still owns the in-progress sync."""
    with _sync_lock:
        if _sync_thread is not None and _sync_thread.is_alive():
            return True
    return _pid_record_is_live()


def clear_stale_sync_running(*, reason: str = "process restarted") -> bool:
    """If status says running but no live owner, clear the flag. Returns True if cleared."""
    if _sync_pid_alive():
        return False
    status = load_strm_sync_status()
    pid_leftover = os.path.isfile(SYNC_PID_FILE)
    if not status.get("running") and not pid_leftover:
        return False
    if status.get("running"):
        status["running"] = False
        if not status.get("last_error"):
            status["last_error"] = f"Sync interrupted ({reason})."
        log = status.setdefault("log", [])
        if isinstance(log, list):
            timestamp = datetime.now().strftime("%H:%M:%S")
            log.append(f"[{timestamp}] Cleared stale running=True ({reason})")
            status["log"] = log[-80:]
        _save_status(status)
    _clear_sync_pid()
    return True


def is_strm_sync_running() -> bool:
    with _sync_lock:
        if _sync_thread is not None and _sync_thread.is_alive():
            return True
    if _sync_pid_alive():
        return True
    # Orphaned flag after container/process restart — clear so schedule can resume.
    clear_stale_sync_running()
    return False


def start_strm_sync(host: str, user: str, password: str, config: dict | None = None) -> bool:
    global _sync_thread
    clear_stale_sync_running()
    with _sync_lock:
        if _sync_thread is not None and _sync_thread.is_alive():
            return False
        if _pid_record_is_live() or load_strm_sync_status().get("running"):
            return False

        def _worker() -> None:
            try:
                run_strm_sync(host, user, password, config)
            finally:
                global _sync_thread
                with _sync_lock:
                    _sync_thread = None

        _sync_thread = threading.Thread(target=_worker, name="strm-sync", daemon=True)
        _sync_thread.start()
        return True


# Clear orphaned running flag left by container/process restarts.
clear_stale_sync_running()
