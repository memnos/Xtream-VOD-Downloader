"""Continue auto-downloading new episodes after the last watched or local episode.

After strm sync (or on a periodic watcher scan), find .strm episodes that are
newer than the last episode watched on Silo. Series with no watched episode
still continue from the latest local download under /download/tv. Requests are
queued for the auto-download watcher via a JSON file (cross-process).
"""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime, timezone

from palantreel.core import (
    DATA_DIR,
    EPISODE_TAG_RE,
    SERIES_DOWNLOAD_PATHS,
    STRM_OUTPUT_SERIES_PATH,
    VIDEO_EXTENSIONS,
    extract_title_year,
    find_folder_by_tmdb_id,
    find_strm_folder_match,
    load_auto_download_config,
    load_json_file,
    load_strm_sync_config,
    local_download_exists_for_strm,
    local_download_should_resume,
    normalize_title,
    parse_episode_numbers_from_path,
)

PENDING_AUTO_DOWNLOADS_FILE = os.environ.get(
    "PENDING_AUTO_DOWNLOADS_FILE",
    os.path.join(DATA_DIR, "pending_auto_downloads.json"),
)
WATCHED_EPISODES_FILE = os.environ.get(
    "WATCHED_EPISODES_FILE",
    os.path.join(DATA_DIR, "watched_episodes.json"),
)

_TMDB_SUFFIX_RE = re.compile(r"\s*\[tmdbid-\d+\]\s*$", re.IGNORECASE)
_TMDB_ID_RE = re.compile(r"\[tmdbid-(\d+)\]", re.IGNORECASE)
_CONTENT_TMDB_RE = re.compile(r"tmdb-(\d+)", re.IGNORECASE)
_pending_lock = threading.Lock()
_watched_lock = threading.Lock()


def _default_pending() -> dict:
    return {"items": []}


def load_pending_auto_downloads() -> dict:
    data = load_json_file(PENDING_AUTO_DOWNLOADS_FILE, _default_pending())
    if not isinstance(data, dict):
        return _default_pending()
    items = data.get("items", [])
    return {"items": items if isinstance(items, list) else []}


def save_pending_auto_downloads(data: dict) -> None:
    import json

    path = PENDING_AUTO_DOWNLOADS_FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _item_key(item: dict) -> str:
    return (
        f"{item.get('series_name')}:{int(item.get('season') or 0)}:"
        f"{int(item.get('episode') or 0)}:{item.get('strm_path') or ''}"
    )


def enqueue_pending_auto_downloads(items: list[dict]) -> int:
    """Merge new episode download requests into the pending file. Returns added count."""
    if not items:
        return 0
    with _pending_lock:
        data = load_pending_auto_downloads()
        existing = {_item_key(it): it for it in data.get("items", []) if isinstance(it, dict)}
        added = 0
        for raw in items:
            if not isinstance(raw, dict):
                continue
            try:
                season = int(raw.get("season"))
                episode = int(raw.get("episode"))
            except (TypeError, ValueError):
                continue
            series_name = str(raw.get("series_name") or "").strip()
            strm_path = str(raw.get("strm_path") or "").strip()
            if not series_name or season < 1 or episode < 1:
                continue
            entry = {
                "series_name": series_name,
                "season": season,
                "episode": episode,
                "strm_path": strm_path,
                "label": str(raw.get("label") or f"{series_name} S{season:02d}E{episode:02d}"),
                "queued_at": datetime.now().isoformat(timespec="seconds"),
            }
            key = _item_key(entry)
            if key in existing:
                continue
            existing[key] = entry
            added += 1
        data["items"] = list(existing.values())
        save_pending_auto_downloads(data)
        return added


def take_pending_auto_downloads() -> list[dict]:
    """Atomically read and clear the pending download file."""
    with _pending_lock:
        data = load_pending_auto_downloads()
        items = list(data.get("items") or [])
        save_pending_auto_downloads(_default_pending())
        return items


def _default_watched() -> dict:
    return {"updated_at": "", "series": []}


def load_watched_episodes() -> list[dict]:
    data = load_json_file(WATCHED_EPISODES_FILE, _default_watched())
    if not isinstance(data, dict):
        return []
    rows = data.get("series", [])
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def save_watched_episodes(series: list[dict]) -> None:
    import json

    path = WATCHED_EPISODES_FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    payload = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "series": list(series),
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _tmdb_id_from_text(value: object) -> int | None:
    match = _TMDB_ID_RE.search(str(value or "")) or _CONTENT_TMDB_RE.search(str(value or ""))
    if not match:
        return None
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return None


def recent_watch_cutoff(now: datetime | None = None) -> datetime:
    """Start of the two-year window, counted from the scan day."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    try:
        return current.replace(year=current.year - 2)
    except ValueError:
        return current.replace(year=current.year - 2, day=28)


def _parse_watched_at(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def watched_within_two_years(value: object, now: datetime | None = None) -> bool:
    parsed = _parse_watched_at(value)
    if parsed is None:
        return False
    return parsed >= recent_watch_cutoff(now)


def eligible_watched_rows(
    records: list[dict] | None = None, now: datetime | None = None
) -> list[dict]:
    """Watched series from the last two years that are not marked Non mi interessa."""
    rows = records if records is not None else load_watched_episodes()
    kept: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("not_interested"):
            continue
        if not watched_within_two_years(row.get("last_watched_at"), now):
            continue
        kept.append(row)
    return kept


def refresh_watched_episodes(client) -> dict:
    """Persist last played episode for series watched in the last two years."""
    if client is None or not hasattr(client, "list_catalog_series"):
        return {"series": 0, "skipped": True}
    previous = {
        str(row.get("content_id") or ""): row
        for row in load_watched_episodes()
        if str(row.get("content_id") or "")
    }
    cutoff = recent_watch_cutoff().strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        rows = client.list_catalog_series()
        recent = (
            client.list_series_last_watched(cutoff)
            if hasattr(client, "list_series_last_watched")
            else {}
        )
    except Exception:
        return {"series": len(previous), "skipped": True}
    if not rows:
        return {"series": len(previous), "skipped": True}
    records: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        content_id = str(row.get("content_id") or "").strip()
        title = str(row.get("title") or "").strip()
        if not content_id or not title or content_id not in recent:
            continue
        try:
            watched_count = int(row.get("watched_count") or 0)
        except (TypeError, ValueError):
            watched_count = 0
        if watched_count <= 0:
            continue
        try:
            last = client.last_played_episode(content_id)
        except Exception:
            old = previous.get(content_id)
            if old and watched_within_two_years(old.get("last_watched_at")):
                kept = dict(old)
                kept["last_watched_at"] = recent[content_id]
                kept["not_interested"] = bool(row.get("not_interested"))
                records.append(kept)
            continue
        if not last:
            continue
        try:
            season = int(last[0])
            episode = int(last[1])
        except (TypeError, ValueError, IndexError):
            continue
        if season < 0 or episode < 1:
            continue
        records.append(
            {
                "title": title,
                "year": row.get("year") or "",
                "content_id": content_id,
                "tmdb_id": _tmdb_id_from_text(content_id),
                "season": season,
                "episode": episode,
                "last_watched_at": recent[content_id],
                "not_interested": bool(row.get("not_interested")),
            }
        )
    with _watched_lock:
        save_watched_episodes(records)
    return {"series": len(records), "skipped": False}


def watched_watermark_for_folder(
    folder_name: str, records: list[dict] | None = None
) -> tuple[int, int] | None:
    """Last watched (season, episode) for a library folder, if Silo recorded one."""
    rows = records if records is not None else load_watched_episodes()
    folder_tmdb = _tmdb_id_from_text(folder_name)
    folder_title = normalize_title(_series_display_name(folder_name))
    folder_year = extract_title_year(_series_display_name(folder_name))
    title_hit: tuple[int, int] | None = None
    for row in rows:
        try:
            watermark = (int(row.get("season")), int(row.get("episode")))
        except (TypeError, ValueError):
            continue
        if watermark[1] < 1:
            continue
        row_tmdb = row.get("tmdb_id")
        try:
            row_tmdb_i = int(row_tmdb) if row_tmdb is not None else None
        except (TypeError, ValueError):
            row_tmdb_i = None
        if folder_tmdb and row_tmdb_i and folder_tmdb == row_tmdb_i:
            return watermark
        if not folder_title or normalize_title(str(row.get("title") or "")) != folder_title:
            continue
        row_year = row.get("year")
        try:
            row_year_i = int(row_year) if row_year not in (None, "") else None
        except (TypeError, ValueError):
            row_year_i = None
        if folder_year and row_year_i and folder_year != row_year_i:
            continue
        title_hit = watermark
    return title_hit


def continue_download_enabled(config: dict | None = None) -> bool:
    cfg = config if isinstance(config, dict) else load_auto_download_config()
    return bool(cfg.get("enabled")) and bool(cfg.get("continue_download_incomplete", True))


def iter_downloaded_series_folders(
    download_roots: tuple[str, ...] | list[str] | None = None,
) -> list[str]:
    """Series folders under download roots that still contain local video files."""
    roots = list(download_roots or SERIES_DOWNLOAD_PATHS)
    found: list[str] = []
    seen: set[str] = set()
    for root in roots:
        if not os.path.isdir(root):
            continue
        try:
            entries = list(os.scandir(root))
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir(follow_symlinks=True):
                continue
            real = os.path.realpath(entry.path)
            if real in seen:
                continue
            if _folder_has_videos(entry.path):
                seen.add(real)
                found.append(entry.path)
    return found


def _folder_has_videos(folder: str) -> bool:
    if not os.path.isdir(folder):
        return False
    for dirpath, _dirs, files in os.walk(folder):
        for name in files:
            if os.path.splitext(name)[1].lower() in VIDEO_EXTENSIONS:
                return True
    return False


def local_episode_watermark(series_folder: str) -> tuple[int, int] | None:
    """Highest (season, episode) among local video files in the series folder."""
    best: tuple[int, int] | None = None
    if not os.path.isdir(series_folder):
        return None
    for dirpath, _dirs, files in os.walk(series_folder):
        for name in files:
            if os.path.splitext(name)[1].lower() not in VIDEO_EXTENSIONS:
                continue
            nums = parse_episode_numbers_from_path(os.path.join(dirpath, name))
            if not nums:
                continue
            if best is None or nums > best:
                best = nums
    return best


def _download_final_name(name: str) -> str | None:
    """Video filename, stripping a trailing ``.part`` from an in-progress download."""
    candidate = name[:-5] if name.lower().endswith(".part") else name
    if os.path.splitext(candidate)[1].lower() not in VIDEO_EXTENSIONS:
        return None
    return candidate


def find_incomplete_local_episodes(series_folder: str) -> list[dict]:
    """Episodes that still have a ``.part`` file because the download stopped."""
    if not os.path.isdir(series_folder):
        return []
    folder_name = os.path.basename(os.path.realpath(series_folder))
    series_name = _series_display_name(folder_name)
    results: list[dict] = []
    seen: set[tuple[int, int]] = set()
    for dirpath, _dirs, files in os.walk(series_folder):
        for name in files:
            final_name = _download_final_name(name)
            if not final_name:
                continue
            path = os.path.join(dirpath, final_name)
            nums = parse_episode_numbers_from_path(path)
            if not nums or nums in seen:
                continue
            if not local_download_should_resume(path):
                continue
            seen.add(nums)
            season, episode = nums
            results.append(
                {
                    "series_name": series_name,
                    "season": season,
                    "episode": episode,
                    "strm_path": "",
                    "label": f"{series_name} S{season:02d}E{episode:02d}",
                    "series_folder": series_folder,
                }
            )
    results.sort(key=lambda item: (item["season"], item["episode"]))
    return results


def _series_display_name(folder_name: str) -> str:
    name = _TMDB_SUFFIX_RE.sub("", folder_name or "").strip()
    return name or folder_name


def _strm_library_root(strm_root: str | None = None) -> str:
    root = strm_root
    if not root:
        cfg = load_strm_sync_config()
        root = str(cfg.get("series_output") or STRM_OUTPUT_SERIES_PATH).strip() or STRM_OUTPUT_SERIES_PATH
    return root


def resolve_strm_series_folder(
    root: str,
    *,
    folder_name: str = "",
    series_name: str = "",
    tmdb_id: int | None = None,
    year: object = "",
) -> str:
    """Library folder name for a series, preferring the TMDB id."""
    if not root or not os.path.isdir(root):
        return ""
    if tmdb_id:
        match = find_folder_by_tmdb_id(root, tmdb_id)
        if match:
            return match
    titled = series_name or folder_name
    if year not in (None, "") and titled and extract_title_year(titled) is None:
        titled = f"{titled} ({year})"
    match = (
        find_strm_folder_match(root, folder_name)
        or find_strm_folder_match(root, series_name)
        or find_strm_folder_match(root, titled)
    )
    if match:
        return match
    for candidate_name in (folder_name, series_name):
        if not candidate_name:
            continue
        candidate = os.path.join(root, candidate_name)
        if os.path.isdir(candidate):
            return candidate_name
    return ""


def find_strm_episodes_after(
    strm_series: str,
    watermark: tuple[int, int],
    *,
    series_name: str,
    series_folder: str = "",
) -> list[dict]:
    """Return .strm episodes newer than watermark that still have no local file."""
    if not strm_series or not os.path.isdir(strm_series) or watermark is None:
        return []
    results: list[dict] = []
    seen: set[tuple[int, int]] = set()
    for dirpath, _dirs, files in os.walk(strm_series):
        for name in files:
            if not name.lower().endswith(".strm"):
                continue
            path = os.path.join(dirpath, name)
            tag = EPISODE_TAG_RE.search(name)
            if not tag:
                continue
            try:
                season = int(tag.group(1))
                episode = int(tag.group(2))
            except ValueError:
                continue
            key = (season, episode)
            if key in seen:
                continue
            if key <= watermark:
                continue
            if local_download_exists_for_strm(path):
                continue
            seen.add(key)
            results.append(
                {
                    "series_name": series_name,
                    "season": season,
                    "episode": episode,
                    "strm_path": path,
                    "label": f"{series_name} S{season:02d}E{episode:02d}",
                    "series_folder": series_folder or strm_series,
                }
            )
    results.sort(key=lambda item: (item["season"], item["episode"]))
    return results


def find_newer_strm_episodes_for_series(
    series_folder: str,
    *,
    strm_root: str | None = None,
    watermark: tuple[int, int] | None = None,
) -> list[dict]:
    """Return strm episodes newer than the watermark, without a local file yet.

    The watermark is the last watched episode when one is supplied, otherwise
    the latest local download in ``series_folder``.
    """
    if watermark is None:
        watermark = local_episode_watermark(series_folder)
    if watermark is None:
        return []

    folder_name = os.path.basename(os.path.realpath(series_folder))
    series_name = _series_display_name(folder_name)
    root = _strm_library_root(strm_root)
    match = resolve_strm_series_folder(
        root,
        folder_name=folder_name,
        series_name=series_name,
        tmdb_id=_tmdb_id_from_text(folder_name),
    )
    if not match:
        return []
    return find_strm_episodes_after(
        os.path.join(root, match),
        watermark,
        series_name=series_name,
        series_folder=series_folder,
    )


def scan_and_enqueue_continue_downloads(
    *,
    download_roots: tuple[str, ...] | list[str] | None = None,
    strm_root: str | None = None,
    config: dict | None = None,
) -> dict:
    """Scan downloaded series for newer .strm episodes and enqueue them.

    Returns ``{"series": N, "episodes": M, "queued": K}``.
    """
    if not continue_download_enabled(config):
        return {"series": 0, "episodes": 0, "queued": 0, "skipped": True}

    root = _strm_library_root(strm_root)
    watched_rows = eligible_watched_rows()
    folders = iter_downloaded_series_folders(download_roots)
    all_items: list[dict] = []
    seen_strm: set[str] = set()
    for folder in folders:
        all_items.extend(find_incomplete_local_episodes(folder))
        folder_name = os.path.basename(os.path.realpath(folder))
        watermark = watched_watermark_for_folder(folder_name, watched_rows)
        if watermark is not None:
            all_items.extend(
                find_newer_strm_episodes_for_series(
                    folder, strm_root=root, watermark=watermark
                )
            )
        match = resolve_strm_series_folder(
            root,
            folder_name=folder_name,
            series_name=_series_display_name(folder_name),
            tmdb_id=_tmdb_id_from_text(folder_name),
        )
        if match:
            seen_strm.add(os.path.realpath(os.path.join(root, match)))

    watched_series = 0
    for row in watched_rows:
        try:
            watermark = (int(row.get("season")), int(row.get("episode")))
        except (TypeError, ValueError):
            continue
        if watermark[1] < 1:
            continue
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        tmdb_id = row.get("tmdb_id")
        try:
            tmdb_i = int(tmdb_id) if tmdb_id is not None else None
        except (TypeError, ValueError):
            tmdb_i = None
        match = resolve_strm_series_folder(
            root,
            series_name=title,
            tmdb_id=tmdb_i,
            year=row.get("year") or "",
        )
        if not match:
            continue
        strm_series = os.path.join(root, match)
        real = os.path.realpath(strm_series)
        if real in seen_strm:
            continue
        seen_strm.add(real)
        watched_series += 1
        series_name = _series_display_name(match) or title
        all_items.extend(
            find_strm_episodes_after(
                strm_series,
                watermark,
                series_name=series_name,
                series_folder=strm_series,
            )
        )
    queued = enqueue_pending_auto_downloads(all_items)
    return {
        "series": len(folders) + watched_series,
        "episodes": len(all_items),
        "queued": queued,
        "skipped": False,
    }
