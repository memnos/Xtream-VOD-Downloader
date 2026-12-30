"""First-run setup: shown only until the program has been configured once."""
from __future__ import annotations

import streamlit as st

from palantreel import setup_checks
from palantreel.audio_language import AUDIO_LANGUAGES
from palantreel.core import (
    load_app_settings,
    load_auto_download_config,
    load_credentials,
    load_strm_sync_config,
    save_credentials,
    update_app_settings,
)
from palantreel.i18n import render_lang_selector, get_lang, t
from palantreel.strm.scheduler import reschedule_from_config
from palantreel.strm.sync import start_strm_sync
from palantreel.ui.common import (
    _category_multiselect_options,
    fetch_series_categories,
    fetch_vod_categories,
    test_media_server_connection,
    update_auto_download_config,
    update_strm_sync_config,
)
from palantreel.ui.login import managed_by_env, password_enabled, password_error, set_password, sign_in
from palantreel.ui.theme import render_page_header

DONE = "done"
_SERVER_URLS = {"emby": "http://localhost:8096", "jellyfin": "http://localhost:8096", "silo": "http://127.0.0.1:8090"}


def setup_needed() -> bool:
    """True on a new install, and while a started setup is not finished."""
    state = load_app_settings().get("setup")
    if state is None and load_credentials():
        # Configured before this setup existed.
        update_app_settings(setup=DONE)
        return False
    return state != DONE


def _step() -> int:
    try:
        return max(0, min(len(_STEPS) - 1, int(load_app_settings().get("setup") or 0)))
    except (TypeError, ValueError):
        return 0


def _go(step: int | str) -> None:
    update_app_settings(setup=step)
    st.session_state.pop("setup_retry", None)
    st.rerun()


def _buttons(next_label: str = "", skip: bool = False) -> tuple[bool, bool]:
    with st.container(horizontal=True):
        go = st.form_submit_button(next_label or t("setup_next"), type="primary")
        skipped = skip and st.form_submit_button(t("setup_skip"))
    return go, skipped


def _offer_anyway(message: str, save) -> None:
    """The check failed: explain, and let the user keep the values all the same."""
    st.session_state["setup_retry"] = (_step(), message, save)


def _render_retry() -> None:
    retry = st.session_state.get("setup_retry")
    if not retry or retry[0] != _step():
        return
    st.error(retry[1])
    if st.button(t("setup_anyway"), key="setup_anyway"):
        retry[2]()
        _go(_step() + 1)


def _welcome() -> None:
    render_lang_selector()
    if managed_by_env() or password_enabled():
        st.info(t("password_env") if managed_by_env() else t("setup_password_set"))
        if st.button(t("setup_next"), type="primary", key="setup_welcome_next"):
            _go(1)
        return
    with st.form("setup_welcome"):
        st.markdown(f"**{t('password_title')}**")
        st.caption(t("password_help"))
        new = st.text_input(t("password_new"), type="password", help=t("password_rule"))
        repeated = st.text_input(t("password_repeat"), type="password")
        go, skipped = _buttons(t("setup_set_password"), skip=True)
    if skipped:
        _go(1)
    if go:
        problem = password_error(new, repeated)
        if problem:
            st.error(t(problem))
            return
        set_password(new)
        sign_in()
        _go(1)


def _provider() -> None:
    saved = load_credentials()
    with st.form("setup_provider"):
        host = st.text_input(t("host"), value=saved.get("host") or "")
        user = st.text_input(t("username"), value=saved.get("user") or "")
        password = st.text_input(t("password"), value=saved.get("password") or "", type="password")
        go, _ = _buttons(t("setup_test_next"))
    if not go:
        return
    host, user, password = setup_checks.normalize_url(host), user.strip(), password.strip()
    if not (host and user and password):
        st.error(t("retarget_xtream_missing"))
        return
    with st.spinner(t("connecting")):
        result = setup_checks.check_provider(host, user, password)
    if result == "ok":
        save_credentials(host, user, password)
        _go(2)
    _offer_anyway(t(f"setup_provider_{result}"), lambda: save_credentials(host, user, password))


def _media_server() -> None:
    server = st.radio(
        t("setup_server_choice"), ["silo", "jellyfin", "emby"], format_func=str.capitalize,
        horizontal=True, key="setup_server",
    )
    saved = load_auto_download_config()
    with st.form(f"setup_{server}"):
        url = st.text_input(
            t(f"{server}_url"), value=saved.get(f"{server}_url") or _SERVER_URLS[server],
            help=t(f"{server}_url_help"),
        )
        api_key = st.text_input(
            t(f"{server}_api_key"), value=saved.get(f"{server}_api_key") or "", type="password"
        )
        username = st.text_input(
            t(f"{server}_username"), value=saved.get(f"{server}_username") or "",
            help=t(f"{server}_username_help"),
        )
        go, skipped = _buttons(t("setup_test_next"), skip=True)
    if skipped:
        _go(3)
    if not go:
        return
    if not (url.strip() and api_key.strip() and username.strip()):
        st.error(t("server_test_missing_fields"))
        return

    def save() -> None:
        update_auto_download_config(
            **{
                f"{server}_enabled": True,
                f"{server}_url": setup_checks.normalize_url(url),
                f"{server}_api_key": api_key.strip(),
                f"{server}_username": username.strip(),
            }
        )

    with st.spinner(t("setup_testing")):
        ok, detail = test_media_server_connection(
            server, setup_checks.normalize_url(url), api_key, username
        )
    if ok:
        save()
        _go(3)
    _offer_anyway(t("server_test_fail", server=server.capitalize(), detail=detail), save)


def _titles() -> None:
    saved = load_strm_sync_config()
    options = ["", *AUDIO_LANGUAGES]
    with st.form("setup_titles"):
        api_key = st.text_input(
            t("strm_tmdb_api_key"), value=saved.get("tmdb_api_key") or "", type="password",
            help=t("setup_tmdb_help"),
        )
        audio = st.selectbox(
            t("strm_audio_language"), options,
            index=options.index(saved.get("require_audio_language") or ""),
            format_func=lambda code: AUDIO_LANGUAGES[code][0] if code else t("strm_audio_language_any"),
            help=t("strm_audio_language_help"),
        )
        go, _ = _buttons()
    if not go:
        return
    key = api_key.strip()

    def save() -> None:
        lang = get_lang()
        update_strm_sync_config(
            tmdb_api_key=key,
            use_tmdb=bool(key),
            tmdb_language={"it": "it-IT"}.get(lang, "en-US"),
            require_audio_language=audio,
        )
        update_auto_download_config(auto_subs_language=lang)

    result = setup_checks.check_tmdb(key) if key else "ok"
    if result == "ok":
        save()
        _go(4)
    _offer_anyway(t(f"setup_tmdb_{result}"), save)


def _proxy() -> None:
    saved = load_auto_download_config()
    port = int(saved.get("stream_proxy_port") or 8510)
    suggested = setup_checks.suggest_proxy_host(st.context.headers.get("Host") or "")
    with st.form("setup_proxy"):
        host = st.text_input(
            t("stream_proxy_host"), value=saved.get("stream_proxy_host") or suggested,
            placeholder="192.168.1.10", help=t("stream_proxy_host_help"),
        )
        go, _ = _buttons(t("setup_test_next"))
    if not go:
        return
    host = host.strip().removeprefix("http://").removeprefix("https://").strip("/")
    if not host:
        st.error(t("setup_proxy_missing"))
        return

    def save() -> None:
        update_auto_download_config(stream_proxy_enabled=True, stream_proxy_host=host)

    with st.spinner(t("setup_testing")):
        result = setup_checks.check_proxy(host, port)
    if result == "ok":
        save()
        _go(5)
    _offer_anyway(t("setup_proxy_unreachable", host=host, port=port), save)


def _library() -> None:
    creds = load_credentials()
    login = tuple(str(creds.get(key) or "") for key in ("host", "user", "password"))
    if st.button(t("strm_load_categories"), key="setup_load_categories"):
        with st.spinner(t("loading")):
            fetch_vod_categories.clear()
            fetch_series_categories.clear()
            st.session_state["setup_categories"] = (
                fetch_vod_categories(*login), fetch_series_categories(*login)
            )
        if not any(st.session_state["setup_categories"]):
            st.error(t("strm_categories_load_failed"))
    vod, series = st.session_state.get("setup_categories") or ([], [])
    vod_labels, vod_ids = _category_multiselect_options(vod, "vod")
    series_labels, series_ids = _category_multiselect_options(series, "series")
    with st.form("setup_library"):
        movies = st.checkbox(t("strm_sync_movies"), value=True)
        chosen_vod = st.multiselect(t("strm_movie_categories"), vod_labels, disabled=not vod_labels)
        shows = st.checkbox(t("strm_sync_series"), value=True)
        chosen_series = st.multiselect(
            t("strm_series_categories"), series_labels, disabled=not series_labels
        )
        nightly = st.checkbox(t("setup_nightly"), value=True)
        with st.container(horizontal=True):
            start = st.form_submit_button(t("setup_start_sync"), type="primary")
            finish = st.form_submit_button(t("setup_finish"))
    if not (start or finish):
        return
    if start and not (movies or shows):
        st.warning(t("strm_nothing_selected"))
        return
    config = update_strm_sync_config(
        sync_movies=movies,
        sync_series=shows,
        vod_category_ids=[vod_ids[label] for label in chosen_vod],
        series_category_ids=[series_ids[label] for label in chosen_series],
        schedule_enabled=nightly,
        schedule_mode="daily",
        schedule_hour=3,
        schedule_minute=0,
    )
    reschedule_from_config(config, from_now=True)
    if start:
        start_strm_sync(*login, {**config, "verify_existing_urls": False})
    st.session_state["setup_just_done"] = True
    _go(DONE)


_STEPS = (
    ("welcome", _welcome),
    ("provider", _provider),
    ("server", _media_server),
    ("titles", _titles),
    ("proxy", _proxy),
    ("library", _library),
)


def render_setup() -> None:
    step = _step()
    name, render = _STEPS[step]
    with st.container(horizontal_alignment="center"), st.container(width=640):
        st.progress((step + 1) / len(_STEPS), text=t("setup_step", step=step + 1, total=len(_STEPS)))
        render_page_header(t(f"setup_{name}_title"), t(f"setup_{name}_help"))
        render()
        _render_retry()
        with st.container(horizontal=True):
            if step and st.button(t("setup_back"), type="tertiary", icon=":material/arrow_back:"):
                _go(step - 1)
            if st.button(t("setup_leave"), type="tertiary", key="setup_leave", help=t("setup_leave_help")):
                _go(DONE)
