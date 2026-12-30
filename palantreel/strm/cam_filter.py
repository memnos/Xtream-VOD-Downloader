"""Hold back movies that look like a cinema recording until the user decides.

Neither the title nor the resolution gives away a re-encoded recording. Dates
do: a file made while the movie was still in cinemas and before any digital
release cannot come from a clean source. TMDB dates can be missing or late, so
a suspect is held for review, never discarded on its own.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from datetime import date, datetime, timedelta

from palantreel import core
from palantreel.core import _save_json_file, load_json_file
from palantreel.provider_gate import ProviderBusy, stream_turn

CINEMA_WINDOW_DAYS = 45
RECENT_DAYS = 365
# Few and spaced: a burst of requests can make the provider block the address.
MAX_RECHECKS = 10
RECHECK_PAUSE_SECONDS = 3
HELD_STATUSES = ("pending", "cam")

# The label must sit in square brackets, so "Body Cam (2020)" is not one.
_LABEL_RE = re.compile(
    r"\[[^\]]*\b(?:hd)?(?:cam(?:rip)?|ts|telesync|md)\b[^\]]*\]|\[\s*m(?:720|1080)p?\s*\]",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"\((\d{4})\)")

_lock = threading.RLock()
_cache: dict = {"stamp": None, "entries": {}}


def is_labelled_cam(name: str) -> bool:
    return bool(_LABEL_RE.search(name or ""))


def _store_path() -> str:
    return os.path.join(core.DATA_DIR, "cam_review.json")


def load_entries() -> dict[str, dict]:
    """Decisions and pending movies by stream id. Cached until the file changes."""
    path = _store_path()
    try:
        info = os.stat(path)
        stamp = (path, info.st_mtime_ns, info.st_size)
    except OSError:
        return {}
    with _lock:
        if _cache["stamp"] != stamp:
            data = load_json_file(path, {})
            entries = data.get("streams") if isinstance(data, dict) else None
            _cache["entries"] = entries if isinstance(entries, dict) else {}
            _cache["stamp"] = stamp
        return dict(_cache["entries"])


def _save_entry(stream_id: object, entry: dict | None) -> None:
    with _lock:
        entries = load_entries()
        if entry is None:
            entries.pop(str(stream_id), None)
        else:
            entries[str(stream_id)] = entry
        _save_json_file(_store_path(), {"streams": entries})


def is_held(stream_id: object) -> bool:
    return (load_entries().get(str(stream_id)) or {}).get("status") in HELD_STATUSES


def title_available(entry: dict) -> bool:
    """The movie is in the library from another file, as .strm or local video."""
    path = str(entry.get("strm_path") or "")
    return bool(path) and (
        os.path.isfile(path) or bool(core.local_download_exists_for_strm(path))
    )


def pending_movies() -> list[tuple[str, dict]]:
    """Movies that still need a decision, newest first.

    Once a good version is in the library there is nothing left to decide. The
    doubtful file stays held, so it cannot take the place of the good one.
    """
    rows = [
        (stream_id, entry)
        for stream_id, entry in load_entries().items()
        if entry.get("status") == "pending" and not title_available(entry)
    ]
    return sorted(rows, key=lambda row: str(row[1].get("held_at") or ""), reverse=True)


def _to_date(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _added_date(item: dict) -> date | None:
    try:
        return datetime.fromtimestamp(int(item.get("added") or 0)).date() if item.get("added") else None
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def suspicion(
    *,
    file_date: date | None,
    added: date | None,
    theatrical: date | None,
    digital: date | None,
    width: int,
    height: int,
    today: date | None = None,
) -> list[str]:
    """Reasons to hold a movie: 'dates', 'low_res'. Empty when it can be written."""
    today = today or date.today()
    known = [d for d in (theatrical, digital) if d]
    if not known or today - min(known) > timedelta(days=RECENT_DAYS):
        return []
    reasons = []
    # A creation date older than the premiere, or newer than the upload, is not the encode.
    made = file_date
    if made is None or (theatrical and made < theatrical) or (added and made > added):
        made = added
    if (
        made
        and theatrical
        and theatrical <= made <= theatrical + timedelta(days=CINEMA_WINDOW_DAYS)
        and (digital is None or made < digital)
    ):
        reasons.append("dates")
    if width > 0 and width < 1800 and height < 1000:
        reasons.append("low_res")
    return reasons


def _file_signature(media: dict) -> str:
    return f"{int(media.get('size') or 0)}|{media.get('created_at') or ''}"


def check_movie(item: dict, media: dict, strm_path: str, tmdb_client) -> bool:
    """True when this new movie must wait. Records why."""
    stream_id = str(item.get("stream_id") or "")
    folder = os.path.basename(os.path.dirname(strm_path))
    entry = load_entries().get(stream_id) or {}
    if not stream_id or tmdb_client is None or entry.get("status") == "good":
        return False
    year = _YEAR_RE.search(folder)
    if not year or int(year.group(1)) < date.today().year - 1:
        return False
    dates = tmdb_client.get_movie_release_dates(core._extract_tmdb_id_from_path(folder))
    if not dates:
        return False
    reasons = suspicion(
        file_date=_to_date(media.get("created_at")),
        added=_added_date(item),
        theatrical=_to_date(dates.get("theatrical")),
        digital=_to_date(dates.get("digital")),
        width=int(media.get("width") or 0),
        height=int(media.get("height") or 0),
    )
    if not reasons:
        return False
    _save_entry(
        stream_id,
        {
            "status": "pending",
            "name": str(item.get("name") or ""),
            "ext": str(item.get("container_extension") or "mp4"),
            "strm_path": strm_path,
            "reasons": reasons,
            "file_date": str(media.get("created_at") or "")[:10]
            or str(_added_date(item) or ""),
            "theatrical": dates.get("theatrical") or "",
            "digital": dates.get("digital") or "",
            "width": int(media.get("width") or 0),
            "height": int(media.get("height") or 0),
            "duration": float(media.get("duration") or 0),
            "signature": _file_signature(media),
            "held_at": datetime.now().isoformat(timespec="seconds"),
        },
    )
    return True


def recheck_held(
    items: list[dict], host: str, user: str, password: str, tmdb_client
) -> int:
    """Look again at held movies: a replaced file or a new TMDB date can free them.

    A movie the user called a recording is judged again only if its file changed.
    Returns how many are no longer held.
    """
    catalog = {str(item.get("stream_id") or ""): item for item in items}
    freed = probed = 0
    held = [
        (k, v)
        for k, v in load_entries().items()
        if v.get("status") in HELD_STATUSES and not title_available(v)
    ]
    if catalog:
        # The provider withdrew the file: there is nothing left to decide.
        for stream_id, entry in held:
            if entry["status"] == "pending" and stream_id not in catalog:
                _save_entry(stream_id, None)
    held.sort(key=lambda pair: str(pair[1].get("checked_at") or ""))
    for stream_id, entry in held[:MAX_RECHECKS]:
        item = catalog.get(stream_id)
        if item is None:
            continue
        if probed:
            time.sleep(RECHECK_PAUSE_SECONDS)
        probed += 1
        ext = str(item.get("container_extension") or "mp4")
        try:
            media = core.probe_stream_media_info(
                core.build_movie_stream_url(host, user, password, stream_id, ext), timeout=30
            )
        except ProviderBusy:
            break
        if not media:
            continue
        if entry["status"] == "cam" and _file_signature(media) == entry.get("signature"):
            _save_entry(
                stream_id, {**entry, "checked_at": datetime.now().isoformat(timespec="seconds")}
            )
            continue
        if check_movie(item, media, str(entry.get("strm_path") or ""), tmdb_client):
            fresh = load_entries().get(stream_id) or {}
            fresh["checked_at"] = datetime.now().isoformat(timespec="seconds")
            fresh["held_at"] = entry.get("held_at") or fresh.get("held_at")
            _save_entry(stream_id, fresh)
            continue
        if tmdb_client is not None:
            _save_entry(stream_id, None)
            freed += 1
    return freed


def clear_pending() -> None:
    """Forget undecided movies, for when the check is turned off."""
    for stream_id, entry in load_entries().items():
        if entry.get("status") == "pending":
            _save_entry(stream_id, None)


def _drop_frames(stream_id: str) -> None:
    folder = os.path.join(core.DATA_DIR, "cam_frames")
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if name.startswith(f"{stream_id}-"):
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass


def mark_cam(stream_id: str) -> None:
    entry = load_entries().get(str(stream_id))
    if entry:
        _save_entry(stream_id, {**entry, "status": "cam"})
        _drop_frames(str(stream_id))


def approve(stream_id: str, host: str, user: str, password: str) -> bool:
    """Accept a held movie: write its .strm now and tell the media servers."""
    from palantreel.stream_proxy import resolve_movie_play_url

    entry = load_entries().get(str(stream_id))
    strm_path = str((entry or {}).get("strm_path") or "")
    if not entry or not strm_path:
        return False
    if not os.path.exists(strm_path):
        remote = core.build_movie_stream_url(host, user, password, stream_id, entry["ext"])
        url = resolve_movie_play_url(
            folder_name=os.path.basename(os.path.dirname(strm_path)),
            remote_url=remote,
            strm_path=strm_path,
            ext=entry["ext"],
        )
        if not core.write_strm(strm_path, url):
            return False
        try:
            core.notify_media_servers_after_local_download(strm_path)
        except Exception as exc:  # noqa: BLE001
            print(f"[cam_filter] notify: {exc}", flush=True)
        core.request_silo_rescan_after_local_delete([strm_path], [])
    _save_entry(stream_id, {**entry, "status": "good"})
    _drop_frames(str(stream_id))
    return True


def preview_frames(stream_id: str, host: str, user: str, password: str) -> list[str]:
    """Three frames spread over the movie, kept on disk after the first request.

    Raises ProviderBusy when the provider connection is in use.
    """
    entry = load_entries().get(str(stream_id)) or {}
    folder = os.path.join(core.DATA_DIR, "cam_frames")
    os.makedirs(folder, exist_ok=True)
    url = core.build_movie_stream_url(
        host, user, password, stream_id, str(entry.get("ext") or "mp4")
    )
    agent = str(core._xtream_download_headers().get("User-Agent") or "")
    tag = re.sub(r"\W", "", str(entry.get("signature") or ""))
    duration = float(entry.get("duration") or 0) or 5400.0
    frames = []
    for number, share in enumerate((0.2, 0.45, 0.7), start=1):
        path = os.path.join(folder, f"{int(stream_id)}-{tag}-{number}.jpg")
        if not os.path.isfile(path):
            command = ["ffmpeg", "-v", "error", "-y"]
            if agent:
                command += ["-user_agent", agent]
            command += ["-ss", str(int(duration * share)), "-i", url]
            command += ["-frames:v", "1", "-vf", "scale=960:-2", path]
            try:
                with stream_turn(url, wait=5):
                    subprocess.run(command, capture_output=True, timeout=30, check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            frames.append(path)
    return frames
