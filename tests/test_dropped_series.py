"""Series dropped on Silo: deletion prompts, provider check and blocked downloads."""
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests

from palantreel import core, deletion
from palantreel.servers.emby_watcher import MediaSession, QueueItem
from palantreel.servers import emby_watcher
from palantreel.servers.silo_client import SiloClient
from palantreel.strm import sync

ANDOR = {"content_id": "series-tmdb-83867", "dropped_at": "2026-12-31T15:53:32Z"}
FOLDER = "Andor (2022) [tmdbid-83867]"
KOREAN = {"series_id": 1560, "name": "나빌레라"}
CATALOG = [KOREAN, {"series_id": 4202, "name": "Star Wars: Andor", "releaseDate": "2022-09-21"}]


class DroppedSeriesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(core.clear_folder_match_cache)
        self.tv = os.path.join(tmp.name, "tv")
        self.strm = os.path.join(tmp.name, "strm")
        self.season = os.path.join(self.tv, FOLDER, "Season 02")
        os.makedirs(self.season)
        for number in (5, 6):
            self._write(f"Andor - S02E0{number} [LOCAL].mkv")
            self._write(f"Andor - S02E0{number} [LOCAL].nfo")
        self.state = {"4202": {"folder": f"/strm/series/{FOLDER}"}}
        for target, name, value in (
            (deletion, "DELETION_PROMPTS_FILE", os.path.join(tmp.name, "prompts.json")),
            (deletion, "SERIES_DOWNLOAD_ROOTS", (self.tv,)),
            (deletion, "SERIES_DOWNLOAD_PATHS", (self.tv,)),
            (deletion, "load_credentials", lambda: {"host": "http://x", "user": "u", "password": "p"}),
            (deletion, "load_auto_download_config", lambda: {}),
            (deletion, "load_strm_sync_config", lambda: {"series_output": self.strm}),
            (deletion, "fetch_series_catalog", lambda *a: CATALOG),
            (deletion, "get_series_info", self._info),
            (deletion, "notify_media_servers_after_local_download", lambda *a, **k: []),
            (deletion, "request_silo_rescan_after_local_delete", lambda *a: []),
            (sync, "_load_series_sync_state", lambda: self.state),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.provider = {5: 50, 6: 60}

    def _write(self, name):
        with open(os.path.join(self.season, name), "wb") as handle:
            handle.write(b"x")

    def _info(self, _host, _user, _password, series_id):
        self.assertEqual(series_id, 4202)
        return {
            "episodes": {
                "2": [
                    {"id": i, "episode_num": n, "container_extension": "mkv"}
                    for n, i in self.provider.items()
                ]
            }
        }

    def _pending(self):
        return deletion.load_deletion_prompts()["pending"]

    def test_prompt_is_added_once_and_survives_the_airing_check(self):
        self.assertEqual(deletion.sync_dropped_series_prompts([ANDOR])["added"], 1)
        self.assertEqual(deletion.sync_dropped_series_prompts([ANDOR])["added"], 0)
        with patch.object(deletion, "series_production_finished", return_value=False):
            self.assertEqual(deletion.prune_incomplete_deletion_prompts(), 0)
        (prompt,) = self._pending()
        self.assertEqual(prompt["series_name"], "Andor")
        self.assertEqual(prompt["paths"], [os.path.join(self.tv, FOLDER)])

    def test_watching_again_withdraws_the_prompt(self):
        deletion.sync_dropped_series_prompts([ANDOR])
        self.assertEqual(deletion.sync_dropped_series_prompts([])["removed"], 1)
        self.assertEqual(self._pending(), [])

    def test_no_lasts_until_the_series_is_dropped_again(self):
        deletion.sync_dropped_series_prompts([ANDOR])
        deletion.dismiss_deletion_prompt(self._pending()[0]["series_id"])
        self.assertEqual(deletion.sync_dropped_series_prompts([ANDOR])["added"], 0)
        again = {**ANDOR, "dropped_at": "2027-01-05T10:00:00Z"}
        self.assertEqual(deletion.sync_dropped_series_prompts([again])["added"], 1)

    def test_yes_restores_the_strm_of_the_right_series(self):
        deletion.sync_dropped_series_prompts([ANDOR])
        result = deletion.confirm_deletion_prompt(self._pending()[0]["series_id"])
        self.assertEqual(result["kept"], [])
        self.assertFalse(os.path.exists(os.path.join(self.tv, FOLDER)))
        self.assertEqual(len(result["restore"]["created"]), 2)
        with open(result["restore"]["created"][0], encoding="utf-8") as handle:
            self.assertIn("/series/u/p/50.mkv", handle.read())
        self.assertEqual(deletion.load_deletion_prompts(), {"pending": [], "dismissed": []})

    def test_episode_missing_on_the_provider_is_kept(self):
        self.provider = {5: 50}
        deletion.sync_dropped_series_prompts([ANDOR])
        result = deletion.confirm_deletion_prompt(self._pending()[0]["series_id"])
        self.assertEqual(result["kept"], ["S02E06"])
        self.assertEqual(
            sorted(os.listdir(self.season)),
            ["Andor - S02E06 [LOCAL].mkv", "Andor - S02E06 [LOCAL].nfo"],
        )
        # Already answered: the kept file does not bring the prompt back.
        self.assertEqual(deletion.sync_dropped_series_prompts([ANDOR])["added"], 0)

    def test_provider_down_deletes_nothing_and_keeps_the_prompt(self):
        deletion.sync_dropped_series_prompts([ANDOR])
        with patch.object(deletion, "fetch_series_catalog", side_effect=RuntimeError("down")):
            result = deletion.confirm_deletion_prompt(self._pending()[0]["series_id"])
        self.assertEqual(result["deleted"], [])
        self.assertEqual(len(os.listdir(self.season)), 4)
        self.assertEqual(len(self._pending()), 1)
        self.assertEqual(deletion.load_deletion_prompts()["dismissed"], [])

    def test_uncertain_match_deletes_nothing(self):
        self.state = {}
        result = deletion.delete_series_downloads_and_restore_strm(
            [os.path.join(self.tv, FOLDER)], series_name="Andor"
        )
        self.assertEqual(result["restore"]["errors"], ["xtream_series_not_found"])
        self.assertEqual(len(os.listdir(self.season)), 4)

    def test_same_title_of_another_year_is_not_a_match(self):
        catalog = [{"series_id": 1, "name": "Battlestar Galactica", "releaseDate": "1978-09-17"}]
        match = deletion._match_provider_series
        args = {"allow_4k": False}
        self.assertIsNone(match(catalog, "Battlestar Galactica", "Battlestar Galactica (2004)", **args))
        self.assertIsNotNone(match(catalog, "Battlestar Galactica", "Battlestar Galactica (1978)", **args))

    def test_title_without_latin_letters_never_matches(self):
        with patch.object(core, "fetch_series_catalog", return_value=[KOREAN]):
            self.assertIsNone(core.find_xtream_series("h", "u", "p", "Andor"))

    def _watcher(self, client):
        watcher_class = next(
            c for c in vars(emby_watcher).values() if hasattr(c, "_refresh_dropped_series")
        )
        watcher = watcher_class()
        watcher._log = MagicMock()
        return watcher, [MediaSession("silo", client, "7", "me")]

    def test_downloads_are_blocked_and_a_failed_read_changes_nothing(self):
        client = MagicMock()
        client.list_dropped_series.return_value = [ANDOR]
        watcher, sessions = self._watcher(client)
        config = {"silo_enabled": True}
        tagged = QueueItem("Andor (2022)", 2, 7, "", f"/strm/series/{FOLDER}/a.strm")
        untagged = QueueItem("Andor (2022)", 2, 8, "", "")
        other = QueueItem("Condor (2018)", 1, 1, "", "/strm/series/Condor (2018) [tmdbid-71146]/a.strm")
        with patch.object(emby_watcher, "SERIES_DOWNLOAD_PATHS", (self.tv,)):
            watcher._queue_episode_items([tagged, untagged, other])
            watcher._refresh_dropped_series(sessions, config)
            self.assertEqual(watcher._queue, [other])
            self.assertEqual(len(self._pending()), 1)

            client.list_dropped_series.side_effect = requests.ConnectionError("down")
            watcher._last_dropped_check = 0
            watcher._refresh_dropped_series(sessions, config)
            self.assertTrue(watcher._is_dropped(tagged))
            self.assertEqual(len(self._pending()), 1)

            watcher._watching_item = MagicMock(
                strm_path="", item_path="", series_id="series-tmdb-83867"
            )
            self.assertFalse(watcher._is_dropped(tagged))

    def test_silo_client_reads_only_dropped_series(self):
        client = SiloClient("http://silo", "sa_test")
        client._profile_id_cache = "p1"
        rows = [
            {"series_id": "series-tmdb-83867", "dismissed_at": "d", "dropped_series": True},
            {"item_id": "movie-tmdb-1", "dismissed_at": "d", "dropped_series": False},
        ]
        with patch.object(client, "_get", return_value={"items": rows}) as get:
            found = client.list_dropped_series("7")
        self.assertEqual(found, [{"content_id": "series-tmdb-83867", "dropped_at": "d"}])
        get.assert_called_once_with("/api/v2/admin/users/7/profiles/p1/home/dismissals")
        with patch.object(client, "_get", return_value={}), self.assertRaises(requests.RequestException):
            client.list_dropped_series("7")


if __name__ == "__main__":
    unittest.main()
