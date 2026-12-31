"""Palantreel — Streamlit UI entry point: page map and navigation only."""
from __future__ import annotations

import streamlit as st

from palantreel.core import ensure_download_tree_permissions, load_strm_sync_config
from palantreel.i18n import t
from palantreel.ui.assist import render_playback_assist_section
from palantreel.ui.auto import render_auto_download_section
from palantreel.ui.common import require_xtream_credentials
from palantreel.ui.duration import render_strm_duration_audit_section
from palantreel.ui.home import render_home
from palantreel.ui.local_movies import render_local_movies_section
from palantreel.ui.login import require_login
from palantreel.ui.manual import render_movie_catalog, render_series_catalog
from palantreel.ui.settings import (
    render_connections,
    render_general_settings,
    render_maintenance,
    render_proxy_settings,
)
from palantreel.ui.setup import render_setup, setup_needed
from palantreel.ui.strm import render_strm_complete_seasons, render_strm_sync_section
from palantreel.ui.subtitles import render_subtitle_request_section
from palantreel.ui.theme import ICON_PATH, inject_theme, render_brand

APP_VERSION = "3.5.2"


def _movies_page() -> None:
    render_movie_catalog(*require_xtream_credentials())


def _series_page() -> None:
    render_series_catalog(*require_xtream_credentials())


def _sync_page() -> None:
    render_strm_sync_section(*require_xtream_credentials())


def _seasons_page() -> None:
    render_strm_complete_seasons(load_strm_sync_config())


def _durations_page() -> None:
    render_strm_duration_audit_section(load_strm_sync_config())


# section title key -> (page key / URL, title key, icon, render function)
PAGE_MAP = {
    "": [("home", "nav_home", "home", render_home)],
    "nav_catalog": [
        ("movies", "content_movies", "movie", _movies_page),
        ("series", "content_series", "live_tv", _series_page),
    ],
    "nav_library": [
        ("sync", "nav_sync", "sync", _sync_page),
        ("seasons", "nav_seasons", "checklist", _seasons_page),
        ("local-movies", "nav_local_movies", "hard_drive", render_local_movies_section),
        ("durations", "nav_durations", "timer", _durations_page),
    ],
    "nav_automation": [
        ("auto-download", "nav_auto_download", "cloud_download", render_auto_download_section),
        ("intro-subtitles", "nav_assist", "closed_caption", render_playback_assist_section),
        (
            "request-subtitles",
            "nav_request_subtitles",
            "subtitles",
            render_subtitle_request_section,
        ),
    ],
    "nav_settings": [
        ("connections", "nav_connections", "cable", render_connections),
        ("general", "nav_general", "tune", render_general_settings),
        ("proxy", "nav_proxy", "swap_horiz", render_proxy_settings),
        ("maintenance", "nav_maintenance", "build", render_maintenance),
    ],
}


def main() -> None:
    st.set_page_config(page_title=t("page_title"), layout="wide", page_icon=ICON_PATH)
    ensure_download_tree_permissions()
    inject_theme()
    require_login()
    if setup_needed():
        st.navigation([st.Page(render_setup, title=t("page_title"), url_path="setup")], position="hidden").run()
        return

    pages = {}
    navigation = {}
    for section_key, entries in PAGE_MAP.items():
        section = []
        for key, title_key, icon, render in entries:
            page = st.Page(
                render,
                title=t(title_key),
                icon=f":material/{icon}:",
                url_path=key,
                default=key == "home",
            )
            pages[key] = page
            section.append(page)
        navigation[t(section_key) if section_key else ""] = section
    # Lets any page link to another one by key (see palantreel/ui/common.py).
    st.session_state["_pages"] = pages

    current = st.navigation(navigation, position="sidebar", expanded=True)
    render_brand(APP_VERSION)
    current.run()


main()
