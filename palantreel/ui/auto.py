"""Automatic download UI section."""
from __future__ import annotations

from datetime import timedelta

import streamlit as st

from palantreel.core import (
    DEFAULT_SERIES_DEST,
    live_cooldown_remaining,
    load_auto_download_config,
    load_playback_history,
    load_watcher_status,
)
from palantreel.deletion import (
    clear_deletion_dismissals,
    delete_series_downloads_and_restore_strm,
    dismiss_deletion_prompt,
    folder_has_video_files,
    load_deletion_prompts,
    remove_deletion_prompt,
    scan_completed_series_prompts,
)
from palantreel.i18n import t, translate_history_type
from palantreel.ui.common import (
    SERIES_DEST_OPTIONS,
    link_to_page,
    render_download_history_section,
    series_dest_index,
    update_auto_download_config,
)
from palantreel.ui.theme import render_page_header


def render_deletion_prompts() -> None:
    from palantreel.deletion import deletion_prompt_identity

    raw_prompts = load_deletion_prompts().get("pending", [])
    prompts = []
    for item in raw_prompts:
        paths = [p for p in (item.get("paths") or []) if folder_has_video_files(p)]
        if not paths:
            # Stale prompt (already deleted on disk) — drop it quietly.
            sid = str(item.get("series_id") or "")
            season = item.get("season")
            if sid:
                remove_deletion_prompt(sid, season=season if season not in (None, "") else None)
            continue
        prompts.append({**item, "paths": paths})
    if not prompts:
        return

    st.subheader(t("series_completed"))
    st.caption(t("series_completed_help"))

    for item in prompts:
        series_id = item.get("series_id", "")
        series_name = item.get("series_name", t("series_default"))
        paths = item.get("paths", [])
        season_raw = item.get("season")
        try:
            season = int(season_raw) if season_raw not in (None, "") else None
        except (TypeError, ValueError):
            season = None
        identity = deletion_prompt_identity(series_id, season)
        if season is not None:
            title = t("season_completed_title", name=series_name, season=season)
        else:
            title = series_name
        st.warning(f"**{title}** — {t('folders_to_delete', count=len(paths))}")
        for path in paths:
            st.code(path, language=None)

        col_yes, col_no = st.columns(2)
        with col_yes:
            if st.button(t("btn_delete_yes"), key=f"delete_series_yes_{identity}"):
                prompt = remove_deletion_prompt(series_id, season=season)
                if prompt:
                    with st.spinner(t("deleting_and_restoring_strm")):
                        result = delete_series_downloads_and_restore_strm(
                            prompt.get("paths", []),
                            series_name=series_name,
                        )
                    deleted = result.get("deleted") or []
                    restore = result.get("restore") or {}
                    display_name = title
                    if deleted:
                        st.success(
                            t(
                                "deleted_series_restored",
                                name=display_name,
                                episodes=len(result.get("episodes") or []),
                                created=len(restore.get("created") or [])
                                + len(restore.get("updated") or []),
                                missing=len(restore.get("missing") or []),
                            )
                        )
                        if restore.get("errors"):
                            st.warning(
                                t(
                                    "restore_strm_errors",
                                    detail="; ".join(str(e) for e in restore["errors"][:5]),
                                )
                            )
                        if restore.get("missing"):
                            st.info(
                                t(
                                    "restore_strm_missing",
                                    detail=", ".join(restore["missing"][:12]),
                                )
                            )
                    else:
                        st.info(t("no_files_series", name=display_name))
                st.rerun()
        with col_no:
            if st.button(t("btn_delete_no"), key=f"delete_series_no_{identity}"):
                dismiss_deletion_prompt(series_id, season=season)
                st.rerun()
        st.divider()


@st.fragment(run_every=timedelta(seconds=1))
def render_auto_download_live_panel() -> None:
    status = load_watcher_status()
    config = load_auto_download_config()

    col_a, col_b, col_c, col_d, col_e = st.columns(5)
    col_a.metric(
        t("metric_watcher"),
        t("watcher_running") if status.get("running") else t("watcher_stopped"),
    )
    col_b.metric(
        t("metric_playback"),
        t("playback_yes") if status.get("playback_active") else t("playback_no"),
    )
    col_c.metric(
        t("metric_download"),
        t("download_paused")
        if status.get("download_paused")
        else (t("download_active") if status.get("downloading") else t("download_none")),
    )
    col_d.metric(t("metric_queue"), status.get("queue_size", 0))
    col_e.metric(t("metric_cooldown"), f"{live_cooldown_remaining(status)}s")

    if status.get("current_playing"):
        st.info(t("now_playing", title=status["current_playing"]))

    active_download = status.get("current_download", "")
    if status.get("downloading") or (status.get("download_paused") and active_download):
        if status.get("download_paused"):
            st.info(t("download_paused_title", title=active_download))
        else:
            st.info(t("downloading", label=active_download))
        progress_value = min(max(float(status.get("download_progress") or 0), 0.0), 1.0)
        progress_text = status.get("download_progress_text") or f"{progress_value * 100:.1f}%"
        st.progress(progress_value, text=progress_text)
    if status.get("last_action"):
        st.caption(t("last_action", action=status["last_action"]))
    if status.get("last_error"):
        err = status["last_error"]
        st.error(err)
        server_urls = [config.get("emby_url", ""), config.get("jellyfin_url", "")]
        if any("localhost" in url for url in server_urls) and "Connection refused" in err:
            st.info(t("connection_refused_help"))


@st.fragment(run_every=timedelta(seconds=2))
def _render_history_and_log() -> None:
    history = load_playback_history().get("items", [])
    st.markdown(t("recent_playback"))
    if not history:
        st.caption(t("no_playback_yet"))
    else:
        rows = []
        for entry in history:
            source = entry.get("source", "")
            source_label = t("source_strm") if source == "strm" else t("source_local")
            rows.append(
                t(
                    "playback_line",
                    title=entry.get("title", "—"),
                    type=translate_history_type(entry.get("type", "")),
                    source=source_label,
                    time=entry.get("finished_at", ""),
                )
            )
        st.markdown("\n".join(rows))

    render_download_history_section()

    log_lines = load_watcher_status().get("log", [])
    if log_lines:
        with st.expander(t("log_watcher")):
            st.code("\n".join(reversed(log_lines)), language=None)


def _render_options(saved: dict) -> None:
    series_labels = [t(key) for key, _path in SERIES_DEST_OPTIONS]
    with st.expander(
        t("options"), expanded=not saved.get("enabled"), icon=":material/tune:"
    ):
        tab_main, tab_prefetch, tab_cleanup = st.tabs(
            [t("auto_tab_main"), t("auto_tab_prefetch"), t("auto_tab_cleanup")]
        )
        with tab_main:
            enabled = st.checkbox(t("enable_auto"), value=saved.get("enabled", False))
            continue_incomplete = st.checkbox(
                t("continue_download_incomplete"),
                value=saved.get("continue_download_incomplete", True),
                help=t("continue_download_incomplete_help"),
            )
            series_dest_label = st.selectbox(
                t("series_dest_auto"),
                series_labels,
                index=series_dest_index(saved.get("series_dest", DEFAULT_SERIES_DEST)),
            )
            col1, col2 = st.columns(2)
            with col1:
                cooldown = st.number_input(
                    t("cooldown_seconds"),
                    min_value=30,
                    max_value=600,
                    value=int(saved.get("cooldown_seconds", 90)),
                )
            with col2:
                poll_interval = st.number_input(
                    t("poll_interval"),
                    min_value=10,
                    max_value=120,
                    value=int(saved.get("poll_interval_seconds", 20)),
                )

        with tab_prefetch:
            prefetch_playing = st.checkbox(
                t("prefetch_playing_strm"),
                value=saved.get("prefetch_playing_strm", False),
                help=t("prefetch_playing_strm_help"),
            )
            prefetch_auto_switch = st.checkbox(
                t("prefetch_auto_switch"),
                value=saved.get("prefetch_auto_switch", True),
                help=t("prefetch_auto_switch_help"),
            )
            col_pf1, col_pf2, col_pf3 = st.columns(3)
            with col_pf1:
                prefetch_buffer_seconds = st.number_input(
                    t("prefetch_buffer_seconds"),
                    min_value=30,
                    max_value=600,
                    value=int(saved.get("prefetch_buffer_seconds", 120)),
                    help=t("prefetch_buffer_seconds_help"),
                )
            with col_pf2:
                prefetch_buffer_mb = st.number_input(
                    t("prefetch_buffer_mb"),
                    min_value=10,
                    max_value=500,
                    value=int(saved.get("prefetch_buffer_mb", 20)),
                    help=t("prefetch_buffer_mb_help"),
                )
            with col_pf3:
                prefetch_max_wait = st.number_input(
                    t("prefetch_max_wait_seconds"),
                    min_value=60,
                    max_value=900,
                    value=int(saved.get("prefetch_max_wait_seconds", 180)),
                    help=t("prefetch_max_wait_seconds_help"),
                )
            prefetch_min_ratio = st.number_input(
                t("prefetch_min_speed_ratio"),
                min_value=1.05,
                max_value=5.0,
                step=0.05,
                value=float(saved.get("prefetch_min_speed_ratio", 1.3)),
                help=t("prefetch_min_speed_ratio_help"),
            )

        with tab_cleanup:
            prompt_delete = st.checkbox(
                t("prompt_delete_completed"),
                value=saved.get("prompt_delete_completed", True),
                help=t("prompt_delete_help"),
            )
            cleanup_watched_movies = st.checkbox(
                t("cleanup_watched_movie_downloads"),
                value=saved.get("cleanup_watched_movie_downloads", True),
                help=t("cleanup_watched_movie_downloads_help"),
            )
            watched_threshold = st.number_input(
                t("watched_movie_threshold"),
                min_value=0.50,
                max_value=0.99,
                step=0.01,
                value=float(saved.get("watched_movie_threshold", 0.90)),
                help=t("watched_movie_threshold_help"),
            )

        if st.button(t("save_options"), key="auto_save", icon=":material/save:"):
            update_auto_download_config(
                enabled=enabled,
                continue_download_incomplete=continue_incomplete,
                series_dest=SERIES_DEST_OPTIONS[series_labels.index(series_dest_label)][1],
                cooldown_seconds=int(cooldown),
                poll_interval_seconds=int(poll_interval),
                prefetch_playing_strm=prefetch_playing,
                prefetch_auto_switch=prefetch_auto_switch,
                prefetch_buffer_seconds=int(prefetch_buffer_seconds),
                prefetch_buffer_mb=int(prefetch_buffer_mb),
                prefetch_max_wait_seconds=int(prefetch_max_wait),
                prefetch_min_speed_ratio=float(prefetch_min_ratio),
                prompt_delete_completed=prompt_delete,
                cleanup_watched_movie_downloads=cleanup_watched_movies,
                watched_movie_threshold=float(watched_threshold),
            )
            st.success(t("auto_settings_saved"))


def _render_deletion_tools() -> None:
    pending_n = len(load_deletion_prompts().get("pending") or [])
    if pending_n:
        st.info(t("deletions_pending", count=pending_n))
        link_to_page("home", t("open_home"))
    dismissed_n = len(load_deletion_prompts().get("dismissed") or [])
    col_rescan, col_undismiss = st.columns(2)
    with col_rescan:
        if st.button(t("rescan_completed_series"), use_container_width=True):
            added = _rescan_completed_series_now(load_auto_download_config())
            if added:
                st.success(t("rescan_completed_series_added", count=added))
            else:
                st.info(t("rescan_completed_series_none"))
            st.rerun()
    with col_undismiss:
        if st.button(
            t("clear_deletion_dismissals", count=dismissed_n),
            use_container_width=True,
            disabled=dismissed_n <= 0,
        ):
            cleared = clear_deletion_dismissals()
            st.success(t("clear_deletion_dismissals_done", count=cleared))
            st.rerun()


def render_auto_download_section() -> None:
    render_page_header(t("auto_download_title"), t("auto_download_sub"), t("auto_download_help"))
    saved = load_auto_download_config()
    if not any(saved.get(f"{server}_enabled") for server in ("emby", "jellyfin", "silo")):
        st.warning(t("assist_need_media_server"))
        link_to_page("connections", t("open_connections"))

    render_auto_download_live_panel()
    _render_options(saved)
    _render_deletion_tools()
    st.divider()
    _render_history_and_log()


def _rescan_completed_series_now(config: dict) -> int:
    """Run deletion scan against each enabled media server; return prompts added."""
    total = 0
    servers = (
        ("emby", "emby_enabled", "emby_url", "emby_api_key", "emby_username"),
        ("jellyfin", "jellyfin_enabled", "jellyfin_url", "jellyfin_api_key", "jellyfin_username"),
        ("silo", "silo_enabled", "silo_url", "silo_api_key", "silo_username"),
    )
    for server_id, enabled_key, url_key, key_key, user_key in servers:
        if not config.get(enabled_key):
            continue
        url = str(config.get(url_key) or "").strip()
        api_key = str(config.get(key_key) or "").strip()
        username = str(config.get(user_key) or "").strip()
        if not url or not api_key or not username:
            continue
        try:
            if server_id == "silo":
                from palantreel.servers.silo_client import SiloClient

                client = SiloClient(url, api_key)
            else:
                from palantreel.servers.emby_watcher import MediaServerClient

                client = MediaServerClient(url, api_key, server_id)
            user_id = client.resolve_user_id(username)
            if not user_id:
                continue
            total += scan_completed_series_prompts(client, user_id)
        except Exception:
            continue
    return total
