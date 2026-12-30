"""Every page renders, and saving one page never touches the settings of another."""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from palantreel import core
from palantreel.ui import common as ui_common
from palantreel.ui import manual as ui_manual

AUTO = {
    "enabled": True,
    "allow_4k": True,
    "jellyfin_enabled": True,
    "jellyfin_url": "http://jf:8096",
    "stream_proxy_enabled": True,
    "stream_proxy_host": "media",
    "stream_proxy_port": 8599,
    "stream_proxy_download": True,
    "auto_subs_enabled": True,
    "opensubtitles_username": "someone",
}
STRM = {
    "vod_category_ids": ["7", "9"],
    "series_category_ids": ["3"],
    "tmdb_api_key": "tmdb-key",
    "push_new_movies_to_jellyfin": True,
}


def _page(call: str) -> AppTest:
    module, func = call.split(".")
    return AppTest.from_string(f"from palantreel.ui import {module}\n{module}.{func}", default_timeout=60)


class UiPagesTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        for name, data in (
            ("AUTO_DOWNLOAD_FILE", AUTO),
            ("STRM_SYNC_FILE", STRM),
            ("CREDENTIALS_FILE", {"host": "http://x", "user": "u", "password": "p"}),
            ("HIDDEN_CATEGORIES_FILE", {"vod": ["1"], "series": []}),
        ):
            path = os.path.join(self._dir.name, name)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            patcher = patch.object(core, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _click(self, app: AppTest, key: str) -> AppTest:
        app.button(key=key).click()
        app.run()
        self.assertFalse(app.exception)
        return app

    def test_saving_auto_options_keeps_proxy_and_connections(self):
        app = _page("auto.render_auto_download_section()").run()
        self.assertFalse(app.exception)
        self._click(app, "auto_save")
        saved = core.load_auto_download_config()
        for key, value in AUTO.items():
            self.assertEqual(saved[key], value, key)

    def test_saving_assist_options_keeps_proxy(self):
        app = _page("assist.render_playback_assist_section()").run()
        self._click(app, "assist_save")
        saved = core.load_auto_download_config()
        for key, value in AUTO.items():
            self.assertEqual(saved[key], value, key)

    def test_proxy_page_saves_only_proxy(self):
        app = _page("settings.render_proxy_settings()").run()
        app.number_input[0].set_value(8511)
        self._click(app, "proxy_save")
        saved = core.load_auto_download_config()
        self.assertEqual(saved["stream_proxy_port"], 8511)
        for key, value in AUTO.items():
            if key != "stream_proxy_port":
                self.assertEqual(saved[key], value, key)

    def test_sync_save_keeps_categories_not_loaded_and_foreign_keys(self):
        with patch("palantreel.ui.strm.reschedule_from_config", return_value=""):
            app = _page('strm.render_strm_sync_section("http://x", "u", "p")').run()
            self.assertFalse(app.exception)
            self._click(app, "strm_save")
        saved = core.load_strm_sync_config()
        for key, value in STRM.items():
            self.assertEqual(saved[key], value, key)

    def test_hidden_categories_refill_after_leaving_the_page(self):
        cats = [
            {"category_id": "1", "category_name": "A"},
            {"category_id": "2", "category_name": "B"},
        ]
        app = _page('common.render_hidden_categories_panel("h", "u", "p")')
        app.session_state["vod_cats_all"] = cats
        # What an earlier visit leaves behind once Streamlit has dropped the widget.
        app.session_state["hidden_vod_categories_ready"] = True
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.multiselect(key="hidden_vod_categories").value, ["A"])


class CatalogGridTest(unittest.TestCase):
    def test_page_bounds(self):
        self.assertEqual(ui_manual.page_bounds(0, 0, 40), (0, 0, 1))
        self.assertEqual(ui_manual.page_bounds(81, 1, 40), (1, 40, 3))
        self.assertEqual(ui_manual.page_bounds(81, 9, 40), (2, 80, 3))

    def test_names_are_shown_literally(self):
        self.assertEqual(ui_manual._plain_label("[IT] A*B"), "\\[IT\\] A\\*B")


if __name__ == "__main__":
    unittest.main()
