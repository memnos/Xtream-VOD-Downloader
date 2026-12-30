"""First-run setup and web UI password."""
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

import requests
from streamlit.testing.v1 import AppTest

from palantreel import core
from palantreel import setup_checks
from palantreel.ui import login as ui_login

SETUP = "from palantreel.ui import login as ui_login, setup as ui_setup\nui_login.require_login()\nif ui_setup.setup_needed():\n    ui_setup.render_setup()\nelse:\n    import streamlit as st\n    st.title('app')"


class _Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name in ("APP_SETTINGS_FILE", "CREDENTIALS_FILE", "AUTO_DOWNLOAD_FILE", "STRM_SYNC_FILE"):
            patcher = patch.object(core, name, os.path.join(folder.name, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for key in ("UI_PASSWORD", "UI_LANG"):
            os.environ.pop(key, None)

    def _app(self, signed_in=False):
        # AppTest keeps leftovers of the page before st.rerun(): each step starts afresh.
        app = AppTest.from_string(SETUP, default_timeout=60)
        if signed_in:
            app.session_state["_signed_in"] = True
        app.run()
        self.assertFalse(app.exception)
        return app

    def _press(self, app, label):
        next(b for b in app.button if b.label == label).click()
        app.run()
        self.assertFalse(app.exception)
        return app


class LoginTest(_Base):
    def test_only_a_hash_is_stored_and_checked(self):
        ui_login.set_password("correct horse")
        self.assertNotIn("correct horse", json.dumps(core.load_app_settings()))
        self.assertTrue(ui_login.check_password("correct horse"))
        self.assertFalse(ui_login.check_password("wrong"))

    def test_token_expires_and_dies_with_the_password(self):
        ui_login.set_password("correct horse")
        token = ui_login.session_token()
        self.assertTrue(ui_login.token_valid(token))
        self.assertFalse(ui_login.token_valid(ui_login.session_token(time.time() - ui_login.REMEMBER_SECONDS - 5)))
        self.assertFalse(ui_login.token_valid("9999999999." + token.split(".")[1]))
        self.assertFalse(ui_login.token_valid(""))
        ui_login.set_password("another horse")
        self.assertFalse(ui_login.token_valid(token))

    def test_login_blocks_until_the_right_password(self):
        core.update_app_settings(setup="done")
        ui_login.set_password("correct horse")
        app = self._app()
        self.assertFalse(app.title)
        with patch("palantreel.ui.login.time.sleep"):
            app.text_input[0].set_value("wrong one")
            self._press(app, "Sign in")
        self.assertFalse(app.title)
        app.text_input[0].set_value("correct horse")
        self._press(app, "Sign in")
        self.assertEqual(app.title[0].value, "app")

    def test_a_damaged_settings_file_does_not_open_the_pages(self):
        with open(core.APP_SETTINGS_FILE, "w", encoding="utf-8") as handle:
            handle.write("{")
        app = AppTest.from_string(SETUP, default_timeout=60).run()
        self.assertTrue(app.exception)
        self.assertFalse(app.title)


class DataPermissionsTest(unittest.TestCase):
    def test_only_the_owner_reads_the_data_folder(self):
        with tempfile.TemporaryDirectory() as root:
            data, media = os.path.join(root, "data"), os.path.join(root, "data-media")
            os.makedirs(media)
            path = os.path.join(data, "xtream_credentials.json")
            with patch.object(core, "DATA_DIR", data):
                core._save_json_file(path, {})
                core._apply_path_permissions(media, os.getuid(), os.getgid())
            mode = lambda p: os.stat(p).st_mode & 0o777
            self.assertEqual((mode(data), mode(path)), (0o700, 0o600))
            self.assertEqual(mode(media), core.DIR_MODE)


class SetupTest(_Base):
    def test_existing_installs_never_see_it(self):
        core.save_credentials("http://x", "u", "p")
        self.assertEqual(self._app().title[0].value, "app")
        core.clear_credentials()
        self.assertEqual(self._app().title[0].value, "app")

    def test_whole_path(self):
        app = self._app()
        app.text_input[0].set_value("correct horse")
        app.text_input[1].set_value("correct horse")
        self._press(app, "Set the password")
        app = self._app(True)
        for box, value in zip(app.text_input, ("provider.test:80", "u", "p")):
            box.set_value(value)
        with patch("palantreel.setup_checks.check_provider", return_value="refused"):
            self._press(app, "Test and continue")
        self.assertTrue(app.error)
        self.assertEqual(core.load_credentials(), {})
        with patch("palantreel.setup_checks.check_provider", return_value="ok"):
            self._press(app, "Test and continue")
        self.assertEqual(core.load_credentials()["host"], "http://provider.test:80")

        # A reload half way resumes from the same step, after the login.
        app = self._app()
        app.text_input[0].set_value("correct horse")
        self._press(app, "Sign in")
        self._press(self._app(True), "Skip this step")
        app = self._app(True)
        app.selectbox[0].set_value("es")
        self._press(app, "Continue")
        app = self._app(True)
        app.text_input[0].set_value("192.168.1.10")
        with patch("palantreel.setup_checks.check_proxy", return_value="unreachable"):
            self._press(app, "Test and continue")
        self._press(app, "Keep these values and continue")
        self.assertEqual(core.load_auto_download_config()["stream_proxy_host"], "192.168.1.10")

        app = self._app(True)
        cats = [{"category_id": "7", "category_name": "Films"}]
        with patch("palantreel.ui.setup.fetch_vod_categories", return_value=cats) as vod, patch(
            "palantreel.ui.setup.fetch_series_categories", return_value=[]
        ):
            vod.clear = lambda: None
            from palantreel.ui import setup as ui_setup

            ui_setup.fetch_series_categories.clear = lambda: None
            self._press(app, "Load categories")
        app.multiselect[0].set_value(["Films"])
        with patch("palantreel.ui.setup.start_strm_sync") as sync, patch("palantreel.ui.setup.reschedule_from_config"):
            self._press(app, "Finish and sync now")
        self.assertEqual(sync.call_args.args[:3], ("http://provider.test:80", "u", "p"))
        saved = core.load_strm_sync_config()
        self.assertEqual(saved["vod_category_ids"], ["7"])
        self.assertEqual(saved["require_audio_language"], "es")
        self.assertTrue(saved["schedule_enabled"])
        self.assertEqual(self._app(True).title[0].value, "app")

    def test_leaving_is_final(self):
        self._press(self._app(), "Leave the setup")
        self.assertEqual(self._app().title[0].value, "app")


class ChecksTest(unittest.TestCase):
    def test_provider_answers(self):
        class Reply:
            ok = True

            def __init__(self, code, body=None):
                self.status_code, self.body = code, body

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise requests.HTTPError("no")

            def json(self):
                return self.body

        for reply, expected in (
            (Reply(200, {"user_info": {"auth": 1}}), "ok"),
            (Reply(200, {"user_info": {"auth": 0}}), "refused"),
            (Reply(401), "refused"),
            (Reply(500), "unreachable"),
            (Reply(200, []), "unreachable"),
        ):
            with patch("palantreel.setup_checks.requests.get", return_value=reply) as get:
                self.assertEqual(setup_checks.check_provider("h", "u", "p"), expected)
                get.assert_called_once()

    def test_proxy_host_suggestion(self):
        self.assertEqual(setup_checks.suggest_proxy_host("media:8501"), "media")
        self.assertEqual(setup_checks.suggest_proxy_host("192.168.1.10:8501"), "192.168.1.10")
        self.assertNotIn(setup_checks.suggest_proxy_host("localhost:8501"), ("localhost", "127.0.0.1"))


if __name__ == "__main__":
    unittest.main()
