"""Catalog pages: browse movies / series in a grid and download by hand."""
from __future__ import annotations

import os
import re

import streamlit as st

from palantreel.core import (
    DOWNLOAD_MOVIES_PATH,
    build_episode_output,
    build_movie_output,
    episode_num_value,
    exclude_hidden_items,
    format_episode_choice,
    group_catalog_versions,
    iter_season_episodes,
    load_auto_download_config,
)
from palantreel.i18n import t
from palantreel.ui.common import (
    PENDING_DOWNLOAD_KEY,
    SERIES_DEST_OPTIONS,
    dest_label,
    download_episode_items,
    download_movie_item,
    fetch_series_categories,
    fetch_vod_categories,
    filter_by_search,
    get_api,
    load_catalog,
    process_pending_download,
    render_download_history_section,
    render_movie_available_qualities,
    render_quality_catalog,
    visible_categories,
)
from palantreel.ui.theme import render_page_header

GRID_COLUMNS = 4
GRID_PAGE_SIZE = 40

_KINDS = {
    "vod": {
        "cats_state": "vod_cats_all",
        "fetch": fetch_vod_categories,
        "action": "get_vod_streams",
        "id": "stream_id",
        "connect": "connect_movies",
        "connect_hint": "connect_movies_hint",
        "search": "search_movies",
        "search_ph": "search_movies_ph",
        "found": "movies_found",
    },
    "series": {
        "cats_state": "series_cats_all",
        "fetch": fetch_series_categories,
        "action": "get_series",
        "id": "series_id",
        "connect": "connect_series",
        "connect_hint": "connect_series_hint",
        "search": "search_series",
        "search_ph": "search_series_ph",
        "found": "series_found",
    },
}


def _plain_label(name: str) -> str:
    """Button labels are Markdown: escape catalog names so they show as written."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|~:$<>])", r"\\\1", name) or "—"


def page_bounds(total: int, page: int, size: int = GRID_PAGE_SIZE) -> tuple[int, int, int]:
    """Return (clamped page, first index, page count) for a paged grid."""
    pages = max(1, -(-total // size))
    page = min(max(page, 0), pages - 1)
    return page, page * size, pages


def _render_grid(items: list[dict], kind: str) -> None:
    id_key = _KINDS[kind]["id"]
    page_key = f"catalog_page_{kind}"
    page, start, pages = page_bounds(len(items), int(st.session_state.get(page_key) or 0))

    def _pick(item_id: str) -> None:
        st.session_state[f"catalog_pick_{kind}"] = item_id

    def _go(target: int) -> None:
        st.session_state[page_key] = target

    with st.container(key="xd_grid"):
        visible = items[start : start + GRID_PAGE_SIZE]
        for row in range(0, len(visible), GRID_COLUMNS):
            for col, item in zip(st.columns(GRID_COLUMNS), visible[row : row + GRID_COLUMNS]):
                item_id = str(item.get(id_key))
                col.button(
                    _plain_label(str(item.get("name") or "")),
                    key=f"card_{kind}_{item_id}",
                    width="stretch",
                    on_click=_pick,
                    args=(item_id,),
                )
    if pages > 1:
        with st.container(horizontal=True, horizontal_alignment="center"):
            st.button(
                t("page_prev"),
                key=f"prev_{kind}",
                icon=":material/chevron_left:",
                disabled=page == 0,
                on_click=_go,
                args=(page - 1,),
            )
            st.button(
                t("page_of", page=page + 1, pages=pages), key=f"pos_{kind}", type="tertiary"
            )
            st.button(
                t("page_next"),
                key=f"next_{kind}",
                icon=":material/chevron_right:",
                disabled=page >= pages - 1,
                on_click=_go,
                args=(page + 1,),
            )


def _browse(host: str, user: str, pw: str, kind: str, allow_4k: bool):
    """Filters plus grid. Returns (picked item or None, versions by title, categories)."""
    spec = _KINDS[kind]
    pick_key = f"catalog_pick_{kind}"

    def _reset() -> None:
        st.session_state.pop(pick_key, None)
        st.session_state.pop(f"catalog_page_{kind}", None)

    all_cats = st.session_state.get(spec["cats_state"]) or []
    if not all_cats:
        st.info(t(spec["connect_hint"]))
        if not st.button(t(spec["connect"]), key=f"load_{kind}_catalog", type="primary"):
            return None, {}, []
        with st.spinner(t("connecting")):
            all_cats = spec["fetch"](host, user, pw)
        if not all_cats:
            spec["fetch"].clear()
            st.error(t("strm_categories_load_failed"))
            return None, {}, []
        st.session_state[spec["cats_state"]] = all_cats
        st.rerun()

    names = {str(c["category_id"]): c["category_name"] for c in visible_categories(all_cats, kind)}
    col_search, col_cat = st.columns([3, 2])
    search = col_search.text_input(
        t(spec["search"]),
        placeholder=t(spec["search_ph"]),
        key=f"catalog_search_{kind}",
        icon=":material/search:",
        on_change=_reset,
    )
    cat_id = col_cat.selectbox(
        t("category"),
        [None, *names],
        format_func=lambda cid: t("all_categories") if cid is None else names[cid],
        key=f"catalog_category_{kind}",
        on_change=_reset,
    )

    items = load_catalog(host, user, pw, spec["action"], cat_id)
    if cat_id is None:
        items = exclude_hidden_items(items, kind)
    items = filter_by_search(items, search)
    groups = group_catalog_versions(items) if kind == "vod" else {}
    items, total_versions = render_quality_catalog(items, allow_4k)

    picked_id = st.session_state.get(pick_key)
    if picked_id is not None:
        picked = next((i for i in items if str(i.get(spec["id"])) == picked_id), None)
        if picked is not None:
            if st.button(t("back_to_catalog"), icon=":material/arrow_back:"):
                st.session_state.pop(pick_key, None)
                st.rerun()
            st.subheader(_plain_label(str(picked.get("name") or "")))
            return picked, groups, all_cats
        st.session_state.pop(pick_key, None)

    st.caption(t(spec["found"], count=len(items)))
    if total_versions > len(items):
        st.caption(
            t(
                "quality_best_selected",
                count=len(items),
                total=total_versions,
                allow_4k=t("quality_4k_included" if allow_4k else "quality_4k_excluded"),
            )
        )
    if items:
        _render_grid(items, kind)
    else:
        st.info(t("no_results", label=search))
    return None, groups, all_cats


def _render_movie_detail(
    selected_movie: dict,
    version_groups: dict,
    all_cats: list,
    host: str,
    user: str,
    pw: str,
    allow_4k: bool,
) -> None:
    category_map = {
        str(category.get("category_id", "")): category.get("category_name", "")
        for category in all_cats
    }
    selected_movie = render_movie_available_qualities(
        selected_movie,
        version_groups,
        allow_4k,
        host,
        user,
        pw,
        category_map,
    )
    movie_name = selected_movie["name"]
    dest = st.selectbox(
        t("destination"), [DOWNLOAD_MOVIES_PATH], format_func=dest_label
    )

    if st.button(t("download_movie"), key="download_movie", type="primary"):
        ext = selected_movie.get("container_extension", "mp4")
        url = (
            f"{host.rstrip('/')}/movie/{user}/{pw}/"
            f"{selected_movie['stream_id']}.{ext}"
        )
        path, output_file = build_movie_output(movie_name, ext, dest)
        item = {
            "url": url,
            "path": path,
            "output_file": output_file,
            "label": movie_name,
        }
        conflicts = []
        if os.path.exists(output_file):
            conflicts.append(
                {
                    "existing_path": output_file,
                    "new_path": output_file,
                    "new_title": movie_name,
                }
            )

        if conflicts:
            st.session_state[PENDING_DOWNLOAD_KEY] = {
                "kind": "movie",
                "scope_key": f"movie_{selected_movie['stream_id']}",
                "items": [item],
                "conflicts": conflicts,
            }
            st.rerun()
        elif download_movie_item(item):
            st.success(t("movie_done"))


def _render_series_detail(selected_s: dict, host: str, user: str, pw: str) -> None:
    base_params = {"username": user, "password": pw}
    s_name = selected_s["name"]

    info = get_api(
        host,
        {
            **base_params,
            "action": "get_series_info",
            "series_id": selected_s["series_id"],
        },
    )
    if info and "episodes" in info:
        seasons = sorted(info["episodes"].keys(), key=lambda s: int(s))
        series_id = selected_s["series_id"]
        sel_seasons = st.multiselect(
            t("seasons"),
            seasons,
            key=f"manual_seasons_{series_id}",
            help=t("seasons_help"),
        )

        if not sel_seasons:
            st.info(t("select_one_season"))
        else:
            ordered_eps = iter_season_episodes(
                info["episodes"], sel_seasons
            )
            all_eps_key = f"manual_all_eps_{series_id}"
            if all_eps_key not in st.session_state:
                st.session_state[all_eps_key] = True
            select_all = st.checkbox(
                t("select_all_season_episodes"),
                key=all_eps_key,
            )

            chosen = ordered_eps
            if not select_all:
                ep_search = st.text_input(
                    t("search_episode"),
                    placeholder=t("search_episode_ph"),
                    key=f"ep_search_{series_id}",
                )
                ep_labels = [
                    format_episode_choice(season, ep)
                    for season, ep in ordered_eps
                ]
                if ep_search.strip():
                    q = ep_search.strip().lower()
                    ep_labels = [
                        label
                        for label in ep_labels
                        if q in label.lower()
                    ]
                sel_ep = st.multiselect(
                    t("episodes_to_download"),
                    ep_labels,
                    key=f"manual_eps_{series_id}",
                )
                wanted = set(sel_ep)
                chosen = [
                    pair
                    for pair in ordered_eps
                    if format_episode_choice(*pair) in wanted
                ]

            st.caption(
                t(
                    "episodes_queued",
                    count=len(chosen),
                    n_seasons=len(sel_seasons),
                )
            )

            dest_options = [path for _key, path in SERIES_DEST_OPTIONS]
            dest_root = st.selectbox(
                t("destination"), dest_options, format_func=dest_label
            )

            if st.button(t("download_episodes"), key="download_episodes", type="primary"):
                if not chosen:
                    st.warning(t("select_one_episode"))
                else:
                    items = []
                    conflicts = []
                    for season, ep_data in chosen:
                        ext = ep_data.get("container_extension", "mp4")
                        url = (
                            f"{host.rstrip('/')}/series/{user}/{pw}/"
                            f"{ep_data['id']}.{ext}"
                        )
                        path, output_file = build_episode_output(
                            s_name,
                            int(season),
                            episode_num_value(ep_data),
                            ext,
                            dest_root,
                        )
                        filename = os.path.basename(output_file)
                        ep_title = (
                            f"{s_name} — "
                            f"{format_episode_choice(season, ep_data)}"
                        )
                        item = {
                            "url": url,
                            "path": path,
                            "output_file": output_file,
                            "label": filename,
                        }
                        items.append(item)
                        if os.path.exists(output_file):
                            conflicts.append(
                                {
                                    "existing_path": output_file,
                                    "new_path": output_file,
                                    "new_title": ep_title,
                                }
                            )

                    season_scope = "-".join(
                        str(s)
                        for s in sorted(sel_seasons, key=lambda s: int(s))
                    )
                    if conflicts:
                        st.session_state[PENDING_DOWNLOAD_KEY] = {
                            "kind": "episodes",
                            "scope_key": (
                                f"series_{series_id}_s{season_scope}"
                            ),
                            "items": items,
                            "conflicts": conflicts,
                        }
                        st.rerun()
                    else:
                        ok, total = download_episode_items(
                            items, skip_existing=False
                        )
                        if ok == total:
                            st.success(t("all_episodes_done"))
                        elif ok > 0:
                            st.warning(
                                t("episodes_partial", ok=ok, total=total)
                            )


def render_movie_catalog(host: str, user: str, pw: str) -> None:
    render_page_header(t("content_movies"), t("catalog_movies_help"))
    process_pending_download()
    allow_4k = bool(load_auto_download_config().get("allow_4k"))
    movie, groups, all_cats = _browse(host, user, pw, "vod", allow_4k)
    if movie:
        _render_movie_detail(movie, groups, all_cats, host, user, pw, allow_4k)
    st.divider()
    render_download_history_section()


def render_series_catalog(host: str, user: str, pw: str) -> None:
    render_page_header(t("content_series"), t("catalog_series_help"))
    process_pending_download()
    allow_4k = bool(load_auto_download_config().get("allow_4k"))
    series, _groups, _cats = _browse(host, user, pw, "series", allow_4k)
    if series:
        _render_series_detail(series, host, user, pw)
    st.divider()
    render_download_history_section()
