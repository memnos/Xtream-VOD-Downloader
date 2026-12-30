"""Settings pages: connections, general, playback proxy, maintenance."""
from __future__ import annotations

import os

import streamlit as st

from palantreel.core import (
    STRM_OUTPUT_MOVIES_PATH,
    STRM_OUTPUT_SERIES_PATH,
    clear_credentials,
    load_auto_download_config,
    load_credentials,
    load_strm_sync_config,
    save_credentials,
)
from palantreel.i18n import render_lang_selector, t
from palantreel.ui.assist import render_deepl_quota
from palantreel.ui.common import (
    clear_pending_download,
    get_xtream_credentials,
    render_hidden_categories_panel,
    require_xtream_credentials,
    show_media_server_test_result,
    test_media_server_connection,
    update_auto_download_config,
    update_strm_sync_config,
)
from palantreel.ui.login import render_password_settings
from palantreel.ui.theme import render_page_header

_MEDIA_SERVERS = {
    "emby": {"url": "", "placeholder": "http://localhost:8096"},
    "jellyfin": {"url": "", "placeholder": "http://localhost:8096"},
    "silo": {"url": "http://127.0.0.1:8090", "placeholder": "http://127.0.0.1:8090"},
}


def _render_xtream() -> None:
    saved_host, saved_user, saved_password = get_xtream_credentials()
    with st.form("xtream_form", border=False):
        host = st.text_input(t("host"), value=saved_host)
        user = st.text_input(t("username"), value=saved_user)
        password = st.text_input(t("password"), value=saved_password, type="password")
        remember = st.checkbox(
            t("remember_creds"),
            value="xtream_session_creds" not in st.session_state,
            help=t("remember_creds_help"),
        )
        submitted = st.form_submit_button(t("btn_save_plain"), type="primary")
    if submitted:
        host, user, password = host.strip(), user.strip(), password.strip()
        if not (host and user and password):
            st.error(t("retarget_xtream_missing"))
        elif remember:
            save_credentials(host, user, password)
            st.session_state.pop("xtream_session_creds", None)
            st.success(t("connection_saved"))
        else:
            clear_credentials()
            st.session_state["xtream_session_creds"] = {
                "host": host,
                "user": user,
                "password": password,
            }
            st.success(t("xtream_session_only"))
    if load_credentials() and st.button(t("clear_creds"), icon=":material/delete:"):
        clear_credentials()
        st.session_state.pop("xtream_session_creds", None)
        st.rerun()


def _render_media_server(server: str, saved: dict) -> None:
    defaults = _MEDIA_SERVERS[server]
    with st.form(f"{server}_form", border=False):
        enabled = st.checkbox(
            t(f"enable_{server}"), value=bool(saved.get(f"{server}_enabled"))
        )
        url = st.text_input(
            t(f"{server}_url"),
            value=saved.get(f"{server}_url") or defaults["url"],
            placeholder=defaults["placeholder"],
            help=t(f"{server}_url_help"),
        )
        api_key = st.text_input(
            t(f"{server}_api_key"), value=saved.get(f"{server}_api_key", ""), type="password"
        )
        username = st.text_input(
            t(f"{server}_username"),
            value=saved.get(f"{server}_username", ""),
            help=t(f"{server}_username_help"),
        )
        with st.container(horizontal=True):
            submitted = st.form_submit_button(t("btn_save_plain"), type="primary")
            tested = st.form_submit_button(t("test_connection"))
    if submitted:
        update_auto_download_config(
            **{
                f"{server}_enabled": enabled,
                f"{server}_url": url.strip() or defaults["url"],
                f"{server}_api_key": api_key.strip(),
                f"{server}_username": username.strip(),
            }
        )
        st.success(t("connection_saved"))
    if tested:
        with st.spinner(t("connecting")):
            ok, detail = test_media_server_connection(server, url, api_key, username)
        show_media_server_test_result(server, ok, detail)


def _render_tmdb() -> None:
    saved = load_strm_sync_config()
    with st.form("tmdb_form", border=False):
        api_key = st.text_input(
            t("strm_tmdb_api_key"),
            value=saved.get("tmdb_api_key", ""),
            type="password",
            help=t("strm_tmdb_api_key_help"),
        )
        submitted = st.form_submit_button(t("btn_save_plain"), type="primary")
    if submitted:
        update_strm_sync_config(tmdb_api_key=api_key.strip())
        st.success(t("connection_saved"))


def _render_opensubtitles(saved: dict) -> None:
    st.caption(t("opensubtitles_help"))
    with st.form("opensubtitles_form", border=False):
        username = st.text_input(
            t("opensubtitles_username"), value=str(saved.get("opensubtitles_username") or "")
        )
        password = st.text_input(
            t("opensubtitles_password"),
            value=str(saved.get("opensubtitles_password") or ""),
            type="password",
        )
        api_key = st.text_input(
            t("opensubtitles_api_key"),
            value=str(saved.get("opensubtitles_api_key") or ""),
            type="password",
            help=t("opensubtitles_api_key_help"),
        )
        submitted = st.form_submit_button(t("btn_save_plain"), type="primary")
    if submitted:
        update_auto_download_config(
            opensubtitles_username=username.strip(),
            opensubtitles_password=password.strip(),
            opensubtitles_api_key=api_key.strip()
            or str(saved.get("opensubtitles_api_key") or ""),
        )
        st.success(t("connection_saved"))


def _render_deepl(saved: dict) -> None:
    st.caption(t("deepl_help"))
    with st.form("deepl_form", border=False):
        api_key = st.text_input(
            t("deepl_api_key"),
            value=str(saved.get("deepl_api_key") or ""),
            type="password",
            help=t("deepl_api_key_help"),
        )
        submitted = st.form_submit_button(t("btn_save_plain"), type="primary")
    if submitted:
        update_auto_download_config(deepl_api_key=api_key.strip())
        st.success(t("connection_saved"))


def render_connections() -> None:
    render_page_header(t("nav_connections"), t("connections_help"))
    saved = load_auto_download_config()
    tabs = st.tabs(["Xtream", "Emby", "Jellyfin", "Silo", "TMDB", "OpenSubtitles", "DeepL"])
    with tabs[0]:
        _render_xtream()
    for tab, server in zip(tabs[1:4], _MEDIA_SERVERS):
        with tab:
            _render_media_server(server, saved)
    with tabs[4]:
        _render_tmdb()
    with tabs[5]:
        _render_opensubtitles(saved)
    with tabs[6]:
        _render_deepl(saved)


def _save_allow_4k_downloads() -> None:
    update_auto_download_config(allow_4k=bool(st.session_state["allow_4k_downloads"]))


def render_general_settings() -> None:
    render_page_header(t("nav_general"), t("general_help"))
    render_lang_selector()
    st.checkbox(
        t("allow_4k_downloads"),
        value=bool(load_auto_download_config().get("allow_4k")),
        key="allow_4k_downloads",
        help=t("include_4k_help"),
        on_change=_save_allow_4k_downloads,
    )
    st.divider()
    render_password_settings()
    st.divider()
    st.subheader(t("hidden_categories"))
    host, user, password = require_xtream_credentials()
    render_hidden_categories_panel(host, user, password)


def _rewrite_strms_to_proxy(config: dict) -> None:
    from palantreel.stream_proxy import (
        rewrite_existing_episode_strms_to_proxy,
        rewrite_existing_movie_strms_to_proxy,
    )

    rewrite = rewrite_existing_movie_strms_to_proxy(config=config)
    st.info(
        t("stream_proxy_rewrite_result").format(
            updated=rewrite.get("updated", 0),
            scanned=rewrite.get("scanned", 0),
            skipped=rewrite.get("skipped", 0),
        )
    )
    ep_rewrite = rewrite_existing_episode_strms_to_proxy(config=config)
    st.info(
        t("stream_proxy_rewrite_episodes_result").format(
            updated=ep_rewrite.get("updated", 0),
            scanned=ep_rewrite.get("scanned", 0),
            skipped=ep_rewrite.get("skipped", 0),
        )
    )
    if rewrite.get("errors"):
        st.warning("; ".join(str(e) for e in rewrite["errors"][:5]))


def render_proxy_settings() -> None:
    render_page_header(t("nav_proxy"), t("proxy_help"))
    saved = load_auto_download_config()
    stream_proxy_on = st.checkbox(
        t("stream_proxy_enabled"),
        value=saved.get("stream_proxy_enabled", True),
        help=t("stream_proxy_enabled_help"),
    )
    stream_proxy_host_val = st.text_input(
        t("stream_proxy_host"),
        value=str(saved.get("stream_proxy_host") or ""),
        placeholder="media  or  192.168.1.10",
        help=t("stream_proxy_host_help"),
    )
    stream_proxy_port_val = st.number_input(
        t("stream_proxy_port"),
        min_value=1,
        max_value=65535,
        value=int(saved.get("stream_proxy_port") or 8510),
        help=t("stream_proxy_port_help"),
    )
    stream_proxy_download = st.checkbox(
        t("stream_proxy_download"),
        value=bool(saved.get("stream_proxy_download", False)),
        help=t("stream_proxy_download_help"),
    )
    stream_proxy_rewrite = st.checkbox(
        t("stream_proxy_rewrite_strms"),
        value=False,
        help=t("stream_proxy_rewrite_strms_help"),
    )

    if st.button(t("btn_save_plain"), key="proxy_save", type="primary"):
        config = update_auto_download_config(
            stream_proxy_enabled=stream_proxy_on,
            stream_proxy_host=stream_proxy_host_val.strip(),
            stream_proxy_port=int(stream_proxy_port_val),
            stream_proxy_download=stream_proxy_download,
        )
        st.success(t("proxy_saved"))
        if stream_proxy_on and stream_proxy_host_val.strip() and stream_proxy_rewrite:
            _rewrite_strms_to_proxy(config)


def _render_retarget() -> None:
    st.subheader(t("retarget_xtream"))
    st.caption(t("retarget_xtream_help"))
    host, user, password = get_xtream_credentials()
    if host:
        st.code(host, language=None)
    if not st.button(t("retarget_xtream"), help=t("retarget_xtream_button_help")):
        return
    if not (host and user and password):
        st.error(t("retarget_xtream_missing"))
        return

    from palantreel.xtream_retarget import retarget_xtream_library

    with st.spinner(t("retarget_xtream_running")):
        retarget = retarget_xtream_library(host, user, password, save_creds=True)
    if not retarget.get("ok"):
        errs = ", ".join(str(e) for e in (retarget.get("errors") or [])[:3])
        st.error(t("retarget_xtream_failed", detail=errs or "unknown"))
        return
    st.success(
        t(
            "retarget_xtream_done",
            strm=int(retarget.get("strm_updated") or 0),
            proxy=int(retarget.get("strm_proxy") or 0),
            registry=int(retarget.get("registry_movies") or 0)
            + int(retarget.get("registry_episodes") or 0),
            sidecar=int(retarget.get("sidecar_updated") or 0),
            auth=str(retarget.get("auth") or ""),
        )
    )
    st.info(t("retarget_xtream_no_silo"))


def _render_promote_library() -> None:
    saved = load_strm_sync_config()
    st.subheader(t("strm_promote_title"))
    st.caption(t("strm_promote_help"))
    col_src, col_dst = st.columns(2)
    with col_src:
        promote_src = st.text_input(
            t("strm_promote_src"),
            value=saved.get("movies_output", STRM_OUTPUT_MOVIES_PATH),
            key="strm_promote_src_movies",
        )
        promote_src_series = st.text_input(
            t("strm_promote_src_series"),
            value=saved.get("series_output", STRM_OUTPUT_SERIES_PATH),
            key="strm_promote_src_series",
        )
    with col_dst:
        promote_dst = st.text_input(
            t("strm_promote_dst"),
            value=STRM_OUTPUT_MOVIES_PATH,
            key="strm_promote_dst_movies",
        )
        promote_dst_series = st.text_input(
            t("strm_promote_dst_series"),
            value=STRM_OUTPUT_SERIES_PATH,
            key="strm_promote_dst_series",
        )
    if st.button(t("strm_promote_button"), key="strm_promote_button"):
        from palantreel.core import move_strm_library

        total_moved = 0
        errors = []
        for src, dst in (
            (promote_src.strip(), promote_dst.strip()),
            (promote_src_series.strip(), promote_dst_series.strip()),
        ):
            if not src or not dst:
                continue
            if os.path.realpath(src) == os.path.realpath(dst):
                errors.append(t("strm_promote_same_path", path=src))
                continue
            try:
                res = move_strm_library(src, dst, overwrite=True)
                total_moved += res["moved"]
            except OSError as exc:
                errors.append(str(exc))
        if errors:
            st.error(" · ".join(errors))
        st.success(t("strm_promote_done", moved=total_moved))


def _render_unlock() -> None:
    st.subheader(t("unlock_ui"))
    st.caption(t("unlock_ui_help"))
    if st.button(t("unlock_ui")):
        clear_pending_download()
        st.session_state.pop("vod_cats_all", None)
        st.session_state.pop("series_cats_all", None)
        st.success(t("unlock_ui_done"))


def render_maintenance() -> None:
    render_page_header(t("nav_maintenance"), t("maintenance_help"))
    for render in (_render_retarget, _render_promote_library, _render_unlock):
        with st.container(border=True):
            render()
