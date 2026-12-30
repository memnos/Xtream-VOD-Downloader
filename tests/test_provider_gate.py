import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import requests

from palantreel import core
from palantreel import provider_gate
from palantreel.strm import sync as strm_sync
from palantreel.servers.emby_watcher import AutoDownloadWatcher, QueueItem

URL = "http://prov.example/movie/u/p/1.mkv"


class GateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for patcher in (
            patch.object(core, "DATA_DIR", self.tmp.name),
            patch.object(core, "WATCHER_STATUS_FILE", os.path.join(self.tmp.name, "w.json")),
            patch.object(provider_gate, "_proxy_streaming", return_value=False),
            patch.object(provider_gate, "_gave_up_at", 0.0),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)


class ApiPauseTest(GateCase):
    def _reply(self, status, body=None):
        reply = MagicMock(status_code=status)
        reply.json.return_value = body
        if status >= 400:
            reply.raise_for_status.side_effect = requests.HTTPError(
                "404 Client Error: Not Found for url: http://h/x?password=SECRET", response=reply
            )
        return reply

    def _call(self, host="http://h"):
        return core.request_xtream_api(host, {"username": "u", "password": "SECRET"})

    def test_block_is_asked_once_then_left_alone_until_the_pause_ends(self):
        with patch("palantreel.core.requests.get", return_value=self._reply(404)) as get:
            with self.assertRaises(RuntimeError) as caught:
                self._call()
            self.assertNotIn("SECRET", str(caught.exception))
            with self.assertRaises(provider_gate.ProviderPaused):
                self._call()
            self.assertEqual(get.call_count, 1)
            with self.assertRaises(RuntimeError):
                self._call("http://other")
            self.assertEqual(get.call_count, 2)
        self.assertTrue(provider_gate.api_pause("http://h/", "u"))

    def test_success_ends_the_pause(self):
        provider_gate.note_api_blocked("http://h", "u")
        path = os.path.join(self.tmp.name, "provider_pause.json")
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        next(iter(data.values()))["until"] = 0
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        with patch("palantreel.core.requests.get", return_value=self._reply(200, [1])):
            self.assertEqual(self._call(), [1])
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {})


    def test_refused_stream_asks_for_a_check_that_success_clears(self):
        self.assertEqual(provider_gate.needs_check("http://h", "u"), 0)
        provider_gate.note_stream_refused("http://h", "u")
        self.assertFalse(provider_gate.api_pause("http://h", "u"))
        self.assertGreater(provider_gate.needs_check("http://h", "u"), 0)
        with patch("palantreel.core.requests.get", return_value=self._reply(404)):
            with self.assertRaises(RuntimeError):
                self._call()
        self.assertTrue(provider_gate.api_pause("http://h", "u"))
        self.assertEqual(provider_gate.needs_check("http://h", "u"), 0)
        provider_gate.note_api_ok("http://h", "u")
        self.assertFalse(provider_gate.api_pause("http://h", "u"))


class StreamTurnTest(GateCase):
    def test_busy_while_someone_watches_or_downloads(self):
        for key in ("xtream_stream_active", "downloading"):
            with open(core.WATCHER_STATUS_FILE, "w", encoding="utf-8") as handle:
                json.dump({key: True}, handle)
            with self.assertRaises(provider_gate.ProviderBusy):
                with provider_gate.stream_turn(URL, wait=0):
                    pass
        os.remove(core.WATCHER_STATUS_FILE)
        with provider_gate.stream_turn(URL, wait=0):
            pass
        provider_gate.note_play()
        with self.assertRaises(provider_gate.ProviderBusy):
            with provider_gate.stream_turn(URL, wait=0):
                pass

    def test_proxy_url_needs_no_turn(self):
        provider_gate.note_play()
        with provider_gate.stream_turn("http://lan:8510/p/movie/ab", wait=0):
            pass

    def test_turn_is_exclusive_between_processes(self):
        code = (
            "from palantreel import provider_gate as g\n"
            "g._proxy_streaming=lambda:False\n"
            "try:\n"
            f"    with g.stream_turn({URL!r}, wait=0): print('taken')\n"
            "except g.ProviderBusy: print('busy')\n"
        )
        env = {**os.environ, "DATA_DIR": self.tmp.name, "PYTHONPATH": os.getcwd()}

        def other():
            return subprocess.run(
                [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30
            ).stdout.strip()

        with provider_gate.stream_turn(URL, wait=0):
            self.assertEqual(other(), "busy")
            started = time.time()
            provider_gate.wait_for_turn(0.5)
            self.assertGreaterEqual(time.time() - started, 0.5)
        self.assertEqual(other(), "taken")

    def test_busy_sync_neither_writes_nor_discards(self):
        strm = os.path.join(self.tmp.name, "m", "A (2026)", "A (2026).strm")
        with patch.object(strm_sync, "_resolve_movie_paths", return_value=(strm, "")), \
                patch.object(strm_sync, "resolve_movie_play_url", return_value=URL), \
                patch.object(strm_sync, "_skip_strm_when_local_exists", return_value=None), \
                patch.object(strm_sync, "probe_stream_media_info",
                             side_effect=provider_gate.ProviderBusy), \
                patch("palantreel.strm.discarded_movie_streams.mark_movie_stream_discarded") as discard:
            result = strm_sync._sync_movie_version_group(
                [{"stream_id": 1, "name": "A (2026)", "container_extension": "mkv"}],
                "http://prov.example", "u", "p", self.tmp.name, update_existing=True,
                tmdb_client=None, config={}, allow_4k=True, discarded_store={"streams": {}},
            )
        self.assertEqual(result, ("skipped", strm))
        self.assertFalse(os.path.exists(strm))
        discard.assert_not_called()


class RepeatedSearchTest(GateCase):
    def test_proxied_strm_resolves_without_searching_the_catalog(self):
        strm = os.path.join(self.tmp.name, "Andor - S02E05.strm")
        core.write_strm(strm, "http://lan:8510/p/episode/8ebd640d16cf6679eecf")
        entry = {"remote_url": "http://prov.example:24000/series/u/p/777.mkv"}
        with patch("palantreel.stream_proxy.get_episode_proxy_entry", return_value=entry):
            match = core.resolve_episode_from_strm_path(strm, "http://prov.example:24000")
        self.assertEqual((match["episode_id"], match["url"]), ("777", entry["remote_url"]))
        with patch("palantreel.stream_proxy.get_episode_proxy_entry", return_value=None):
            self.assertIsNone(core.resolve_episode_from_strm_path(strm, "http://prov.example"))

    def test_missing_episode_is_not_queued_again_for_a_day(self):
        watcher = AutoDownloadWatcher()
        item = QueueItem(series_name="Andor", season=2, episode=5, label="Andor S02E05")
        with patch("palantreel.servers.emby_watcher.find_xtream_episode", return_value=None):
            self.assertIsNone(watcher._prepare_download(item, self.tmp.name, "http://h", "u", "p"))
        self.assertEqual(watcher._queue_episode_items([item]), 0)
        watcher._not_found_until.clear()
        self.assertEqual(watcher._queue_episode_items([item]), 1)


if __name__ == "__main__":
    unittest.main()
