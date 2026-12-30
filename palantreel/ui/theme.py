"""Visual theme for the Streamlit UI (colors live in .streamlit/config.toml)."""
from __future__ import annotations

import html
from pathlib import Path

import streamlit as st

from palantreel.i18n import t

_CSS = """
<style>
  header[data-testid="stHeader"] { background: transparent; }
  [data-testid="stMainBlockContainer"] { padding-top: 2.6rem; max-width: 1280px; }
  [data-testid="stSidebar"] { border-right: 1px solid #232838; }
  [data-testid="stNavSectionHeader"] { color: #9aa3b8; letter-spacing: 0.02em; }

  .xd-page { margin: 0 0 1.1rem; }
  .xd-page h1 {
    margin: 0; padding: 0;
    font-size: 1.85rem; line-height: 1.15; font-weight: 700; letter-spacing: -0.02em;
    color: #f4f6fc;
  }
  .xd-page p { margin: 0.4rem 0 0; color: #a5adc1; font-size: 0.97rem; max-width: 78ch; }

  .xd-server {
    display: flex; align-items: center; gap: 0.75rem;
    padding: 0.85rem 1rem; border-radius: 14px;
    background: #181c28; border: 1px solid #282e40;
  }
  .xd-dot { width: 10px; height: 10px; border-radius: 50%; flex: 0 0 10px; background: #667089; }
  .xd-dot.on { background: #34d399; box-shadow: 0 0 0 4px rgba(52, 211, 153, 0.16); }
  .xd-server b { display: block; font-weight: 600; color: #f4f6fc; line-height: 1.25; }
  .xd-server span { font-size: 0.88rem; color: #a5adc1; }

  [data-testid="stMain"] [data-testid="stMetric"] {
    background: #181c28; border: 1px solid #282e40; border-radius: 14px;
    padding: 0.7rem 0.9rem 0.55rem;
  }

  /* Catalog grid: name-only cards */
  .st-key-xd_grid button {
    height: 5.2rem; justify-content: flex-start; text-align: left;
    padding: 0.7rem 0.95rem; border-radius: 14px;
    background: #181c28; border: 1px solid #282e40;
    transition: background 0.15s, border-color 0.15s;
  }
  .st-key-xd_grid button:hover, .st-key-xd_grid button:focus-visible {
    background: #232940; border-color: #8b7cff; color: #ffffff;
  }
  .st-key-xd_grid button > div { justify-content: flex-start; width: 100%; }
  .st-key-xd_grid button p {
    text-align: left; font-weight: 500; line-height: 1.3; white-space: normal;
    display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;
  }
[data-testid="stSidebarLogo"], [data-testid="stHeaderLogo"] { height: 44px; max-width: 100%; }
</style>
"""


APP_NAME = "Palantreel"
TAGLINE = "One stone to stream them all."
ICON_PATH = str(Path(__file__).resolve().parents[2] / "assets" / "palantreel.svg")


def _logo() -> str:
    """The icon with name and tagline beside it, drawn from the same file as the tab icon."""
    with open(ICON_PATH, encoding="utf-8") as handle:
        shapes = handle.read().split(">", 1)[1].rsplit("</svg>", 1)[0]
    font = 'font-family="Outfit, sans-serif"'
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="220" height="44" viewBox="0 0 220 44">'
        f'<g transform="scale(.44)">{shapes}</g>'
        f'<text x="54" y="22" fill="#f4f6fc" {font} font-size="20" font-weight="600">{APP_NAME}</text>'
        f'<text x="54" y="38" fill="#a9afc6" {font} font-size="11">{TAGLINE}</text>'
        "</svg>"
    )


def inject_theme() -> None:
    st.html(_CSS)
    st.logo(_logo(), size="large")


def render_brand(version: str) -> None:
    st.sidebar.caption(t("build", version=version))


def render_page_header(title: str, subtitle: str = "", details: str = "") -> None:
    sub = f"<p>{html.escape(subtitle)}</p>" if subtitle else ""
    st.html(f'<div class="xd-page"><h1>{html.escape(title)}</h1>{sub}</div>')
    if details:
        with st.popover(t("how_it_works"), type="tertiary", icon=":material/help:"):
            st.markdown(details)


def render_server_card(name: str, active: bool, status: str) -> None:
    dot = "xd-dot on" if active else "xd-dot"
    st.html(
        f'<div class="xd-server"><div class="{dot}"></div>'
        f"<div><b>{html.escape(name)}</b><span>{html.escape(status)}</span></div></div>"
    )
