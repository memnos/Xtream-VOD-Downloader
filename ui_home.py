"""Home: what is connected, what is running, what needs a decision."""
from __future__ import annotations

from datetime import timedelta

import streamlit as st

from core import (
    STRM_OUTPUT_MOVIES_PATH,
    STRM_OUTPUT_SERIES_PATH,
    list_recent_strm_titles,
    load_auto_download_config,
    load_strm_sync_config,
    load_strm_sync_status,
    load_watcher_status,
)
from i18n import t
from strm_duration_audit import is_audit_thread_alive, load_audit_status
from strm_jellyfin_push import is_jellyfin_push_running, load_push_status
from strm_mismatch_resolve import (
    is_mismatch_apply_running,
    is_mismatch_resolve_running,
    load_apply_status,
    load_resolve_status,
)
from strm_seasons import is_season_analysis_running
from ui_auto import render_deletion_prompts
from ui_common import get_xtream_credentials, link_to_page, render_server_status
from ui_theme import render_page_header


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
    render_page_header(t("nav_home"), t("home_help"))
    if not all(get_xtream_credentials()):
        st.info(t("enter_creds"))
        link_to_page("connections", t("open_connections"))
    _live_panel()
    _render_recent()
