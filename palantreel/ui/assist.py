"""Playback assist UI section."""
from __future__ import annotations

import streamlit as st

from palantreel.subtitles.auto_subtitles import read_subtitle_jobs_log
from palantreel.core import load_auto_download_config, load_watcher_status
from palantreel.subtitles.deepl_translate import deepl_status_for_ui, load_deepl_usage_status
from palantreel.i18n import t
from palantreel.ui.common import update_auto_download_config
from palantreel.ui.theme import render_page_header


def render_playback_assist_section() -> None:
    render_page_header(t("assist_title"), t("assist_sub"), t("assist_help"))

    saved = load_auto_download_config()
    status = load_watcher_status()

    running = bool(status.get("running"))
    st.write(
        t("assist_status_line").format(
            running=t("yes") if running else t("no"),
            intro=t("yes") if saved.get("auto_intro_skip_enabled") else t("no"),
            subs=t("yes") if saved.get("auto_subs_enabled") else t("no"),
            playing=status.get("current_playing") or "—",
        )
    )
    render_deepl_quota(saved)

    with st.expander(
        t("options"),
        expanded=not (saved.get("auto_intro_skip_enabled") or saved.get("auto_subs_enabled")),
        icon=":material/tune:",
    ):
        tab_intro, tab_subs = st.tabs([t("assist_intro_section"), t("assist_subs_section")])
        with tab_intro:
            intro_on = st.checkbox(
                t("auto_intro_skip_enabled"),
                value=bool(saved.get("auto_intro_skip_enabled")),
                help=t("auto_intro_skip_help"),
            )
            intro_dl = st.checkbox(
                t("auto_intro_skip_download"),
                value=bool(saved.get("auto_intro_skip_download", True)),
                help=t("auto_intro_skip_download_help"),
            )
            intro_keep = st.checkbox(
                t("auto_intro_skip_keep_until_watched"),
                value=bool(saved.get("auto_intro_skip_keep_until_watched")),
                help=t("auto_intro_skip_keep_until_watched_help"),
            )
        with tab_subs:
            subs_on = st.checkbox(
                t("auto_subs_enabled"),
                value=bool(saved.get("auto_subs_enabled")),
                help=t("auto_subs_help"),
            )
            prefer_forced = st.checkbox(
                t("auto_subs_prefer_forced"),
                value=bool(saved.get("auto_subs_prefer_forced", True)),
                help=t("auto_subs_prefer_forced_help"),
            )
            lang = st.text_input(
                t("auto_subs_language"),
                value=str(saved.get("auto_subs_language") or "en"),
                help=t("auto_subs_language_help"),
            )
        submitted = st.button(t("save_options"), key="assist_save", icon=":material/save:")

    if submitted:
        updated = update_auto_download_config(
            auto_intro_skip_enabled=bool(intro_on),
            auto_intro_skip_download=bool(intro_dl),
            auto_intro_skip_keep_until_watched=bool(intro_keep),
            auto_subs_enabled=bool(subs_on),
            auto_subs_prefer_forced=bool(prefer_forced),
            auto_subs_language=(lang or "en").strip() or "en",
        )
        st.success(t("assist_settings_saved"))
        if intro_on or subs_on:
            if not (
                updated.get("jellyfin_enabled")
                or updated.get("emby_enabled")
                or updated.get("silo_enabled")
            ):
                st.warning(t("assist_need_media_server"))

    log_lines = status.get("log") or []
    if log_lines:
        with st.expander(t("assist_status_log"), expanded=False):
            st.text("\n".join(str(line) for line in log_lines[-25:]))

    job_lines = read_subtitle_jobs_log(limit=80)
    with st.expander(t("assist_subtitle_jobs_log"), expanded=False):
        st.caption(t("assist_subtitle_jobs_log_help"))
        if job_lines:
            st.text("\n".join(job_lines))
        else:
            st.caption(t("assist_subtitle_jobs_log_empty"))


def render_deepl_quota(saved: dict) -> None:
    key = str(saved.get("deepl_api_key") or "").strip()
    if not key:
        cached = load_deepl_usage_status()
        if cached.get("exhausted"):
            st.warning(t("deepl_quota_exhausted"))
        return
    info = deepl_status_for_ui(saved)
    if info.get("exhausted"):
        st.error(
            t("deepl_quota_exhausted_detail").format(
                used=info.get("character_count", "?"),
                limit=info.get("character_limit", "?"),
            )
        )
        return
    if info.get("error"):
        st.warning(t("deepl_quota_check_failed").format(error=info["error"]))
        return
    count = info.get("character_count")
    limit = info.get("character_limit")
    if isinstance(count, int) and isinstance(limit, int) and limit > 0:
        line = t("deepl_quota_status").format(used=count, limit=limit, remaining=limit - count)
        if info.get("low"):
            st.warning(line)
        else:
            st.caption(line)
