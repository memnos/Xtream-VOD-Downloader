"""Home: what is connected, what is running, what needs a decision."""
from __future__ import annotations

import os
import time
from datetime import timedelta

import streamlit as st

from palantreel.strm import cam_filter
from palantreel import provider_gate
from palantreel.core import (
    STRM_OUTPUT_MOVIES_PATH,
    STRM_OUTPUT_SERIES_PATH,
    list_recent_strm_titles,
    load_auto_download_config,
    load_strm_sync_config,
    load_strm_sync_status,
    load_watcher_status,
)
from palantreel.i18n import t
from palantreel.strm.duration_audit import is_audit_thread_alive, load_audit_status
from palantreel.strm.jellyfin_push import is_jellyfin_push_running, load_push_status
from palantreel.strm.mismatch_resolve import (
    is_mismatch_apply_running,
    is_mismatch_resolve_running,
    load_apply_status,
    load_resolve_status,
)
from palantreel.strm.seasons import is_season_analysis_running
from palantreel.ui.auto import render_deletion_prompts
from palantreel.ui.common import get_xtream_credentials, link_to_page, render_server_status
from palantreel.ui.manual import _plain_label as plain_label
from palantreel.ui.theme import render_page_header


@st.cache_data(ttl=300, show_spinner=False)
def _recent_titles(root: str) -> list[dict]:
    return list_recent_strm_titles(root, limit=8)


def _running_jobs() -> list[tuple[str, str, float, str]]:
    """(label, page key, progress 0-1, detail) for everything in progress."""
    jobs = []
    watcher = load_watcher_status()
    if watcher.get("downloading") or watcher.get("download_paused"):
        jobs.append(
            (
                t("metric_download"),
                "auto-download",
                float(watcher.get("download_progress") or 0),
                str(watcher.get("current_download") or ""),
            )
        )
    checks = (
        ("nav_sync", "sync", load_strm_sync_status(), None),
        ("strm_duration_audit_title", "durations", load_audit_status(), is_audit_thread_alive),
        (
            "strm_mismatch_resolve_title",
            "durations",
            load_resolve_status(),
            is_mismatch_resolve_running,
        ),
        ("strm_mismatch_apply_status_title", "durations", load_apply_status(), is_mismatch_apply_running),
        ("strm_jf_push_title", "durations", load_push_status(), is_jellyfin_push_running),
    )
    for label_key, page, status, is_alive in checks:
        running = bool(status.get("running")) if is_alive is None else is_alive()
        if running:
            jobs.append(
                (
                    t(label_key),
                    page,
                    float(status.get("progress") or 0),
                    str(status.get("progress_text") or ""),
                )
            )
    if is_season_analysis_running():
        jobs.append((t("nav_seasons"), "seasons", 0.0, t("strm_complete_running")))
    return jobs


@st.fragment(run_every=timedelta(seconds=2))
def _live_panel() -> None:
    status = load_watcher_status()
    render_server_status(load_auto_download_config(), bool(status.get("running")))
    host, user, _password = get_xtream_credentials()
    if pause := provider_gate.api_pause(host, user):
        st.warning(
            t(
                "provider_paused",
                since=time.strftime("%H:%M", time.localtime(pause["since"])),
                until=time.strftime("%H:%M", time.localtime(pause["until"])),
            )
        )
    if status.get("current_playing"):
        st.info(t("now_playing", title=status["current_playing"]), icon=":material/play_circle:")

    st.subheader(t("home_activity"))
    jobs = _running_jobs()
    if not jobs:
        st.caption(t("home_no_activity"))
    for label, page, progress, detail in jobs:
        with st.container(border=True):
            st.markdown(f"**{label}**")
            st.progress(min(max(progress, 0.0), 1.0), text=detail or None)
            link_to_page(page, t("open_page"))

    render_deletion_prompts()


def _held_reason(entry: dict) -> str:
    unknown = t("cam_unknown_date")
    parts = []
    if "dates" in (entry.get("reasons") or []):
        parts.append(
            t(
                "cam_reason_dates",
                file=entry.get("file_date") or unknown,
                cinema=entry.get("theatrical") or unknown,
                digital=entry.get("digital") or unknown,
            )
        )
    if "low_res" in (entry.get("reasons") or []):
        parts.append(
            t("cam_reason_low_res", width=entry.get("width"), height=entry.get("height"))
        )
    return " ".join(parts)


def _approve_held(stream_id: str) -> None:
    if not cam_filter.approve(stream_id, *get_xtream_credentials()):
        st.session_state["cam_flash"] = t("cam_approve_failed")


@st.fragment
def _render_held_movies() -> None:
    entries = cam_filter.load_entries()
    pending = cam_filter.pending_movies()
    rejected = [(k, v) for k, v in entries.items() if v.get("status") == "cam"]
    if not pending and not rejected:
        return
    st.subheader(t("cam_title"))
    st.caption(t("cam_help"))
    if message := st.session_state.pop("cam_flash", None):
        st.error(message)
    if not pending:
        st.caption(t("cam_none_pending"))
    for stream_id, entry in pending:
        with st.container(border=True):
            st.markdown(f"**{plain_label(str(entry.get('name') or stream_id))}**")
            st.caption(_held_reason(entry))
            shown = st.session_state.get(f"cam_frames_{stream_id}")
            if shown:
                for col, path in zip(st.columns(len(shown)), shown):
                    if os.path.isfile(path):
                        col.image(path)
            show, good, bad = st.columns(3)
            if show.button(t("cam_btn_frames"), key=f"cam_show_{stream_id}", disabled=bool(shown)):
                try:
                    with st.spinner(t("cam_frames_loading")):
                        frames = cam_filter.preview_frames(stream_id, *get_xtream_credentials())
                except provider_gate.ProviderBusy:
                    st.warning(t("cam_frames_busy"))
                else:
                    if frames:
                        st.session_state[f"cam_frames_{stream_id}"] = frames
                        st.rerun(scope="fragment")
                    st.warning(t("cam_frames_failed"))
            good.button(
                t("cam_btn_good"),
                key=f"cam_good_{stream_id}",
                on_click=_approve_held,
                args=(stream_id,),
            )
            bad.button(
                t("cam_btn_cam"),
                key=f"cam_bad_{stream_id}",
                on_click=cam_filter.mark_cam,
                args=(stream_id,),
            )
    if rejected:
        with st.expander(t("cam_rejected", count=len(rejected))):
            for stream_id, entry in rejected:
                name, undo = st.columns([3, 1])
                name.markdown(plain_label(str(entry.get("name") or stream_id)))
                undo.button(
                    t("cam_btn_good"),
                    key=f"cam_undo_{stream_id}",
                    on_click=_approve_held,
                    args=(stream_id,),
                )


def _render_recent() -> None:
    saved = load_strm_sync_config()
    st.subheader(t("home_recent"))
    roots = (
        ("content_movies", saved.get("movies_output") or STRM_OUTPUT_MOVIES_PATH),
        ("content_series", saved.get("series_output") or STRM_OUTPUT_SERIES_PATH),
    )
    for col, (label_key, root) in zip(st.columns(2), roots):
        with col:
            st.markdown(f"**{t(label_key)}**")
            rows = _recent_titles(str(root).strip())
            if rows:
                st.dataframe(
                    [
                        {
                            t("strm_recent_col_title"): row["title"],
                            t("strm_recent_col_date"): row["added"],
                        }
                        for row in rows
                    ],
                    hide_index=True,
                    width="stretch",
                )
            else:
                st.caption(t("home_recent_empty"))


def render_home() -> None:
    if st.session_state.pop("setup_just_done", False):
        st.success(t("setup_done"))
    render_page_header(t("nav_home"), t("home_help"))
    if not all(get_xtream_credentials()):
        st.info(t("enter_creds"))
        link_to_page("connections", t("open_connections"))
    _live_panel()
    _render_held_movies()
    _render_recent()
