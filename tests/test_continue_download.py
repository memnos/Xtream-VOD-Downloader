import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from palantreel import continue_download


class ContinueDownloadTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = self._tmpdir.name
        self.dl = os.path.join(self.root, "download")
        self.strm = os.path.join(self.root, "strm")
        self.pending = os.path.join(self.root, "pending.json")
        self.watched = os.path.join(self.root, "watched_episodes.json")
        os.makedirs(self.dl)
        os.makedirs(self.strm)
        self._patches = [
            patch.object(continue_download, "PENDING_AUTO_DOWNLOADS_FILE", self.pending),
            patch.object(continue_download, "WATCHED_EPISODES_FILE", self.watched),
            patch.object(continue_download, "SERIES_DOWNLOAD_PATHS", (self.dl,)),
            patch("palantreel.core.SERIES_DOWNLOAD_PATHS", (self.dl,)),
            patch(
                "palantreel.continue_download.load_auto_download_config",
                return_value={"enabled": True, "continue_download_incomplete": True},
            ),
            patch(
                "palantreel.continue_download.load_strm_sync_config",
                return_value={"series_output": self.strm},
            ),
        ]
        for p in self._patches:
            p.start()
        continue_download.save_pending_auto_downloads({"items": []})

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmpdir.cleanup()

    def _make_hotd(self):
        series = "House of the Dragon (2022) [tmdbid-94997]"
        local_season = os.path.join(self.dl, series, "Season 03")
        strm_season = os.path.join(self.strm, series, "Season 03")
        os.makedirs(local_season)
        os.makedirs(strm_season)
        for ep in (2, 3, 4, 5):
            with open(
                os.path.join(
                    local_season,
                    f"{series} - S03E{ep:02d} [LOCAL].mkv",
                ),
                "wb",
            ) as handle:
                handle.write(b"x")
        for ep in (1, 6, 7):
            open(
                os.path.join(strm_season, f"House of the Dragon (2022) - S03E{ep:02d}.strm"),
                "w",
            ).close()
        # Older seasons as strm only — must NOT be queued
        s01 = os.path.join(self.strm, series, "Season 01")
        os.makedirs(s01)
        open(os.path.join(s01, "House of the Dragon (2022) - S01E01.strm"), "w").close()
        return os.path.join(self.dl, series)

    def test_watermark_and_newer_only(self):
        folder = self._make_hotd()
        self.assertEqual(continue_download.local_episode_watermark(folder), (3, 5))
        newer = continue_download.find_newer_strm_episodes_for_series(
            folder, strm_root=self.strm
        )
        keys = [(i["season"], i["episode"]) for i in newer]
        self.assertEqual(keys, [(3, 6), (3, 7)])

    def _recent(self, days_ago=10):
        when = datetime.now(timezone.utc) - timedelta(days=days_ago)
        return when.strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_scan_enqueues(self):
        self._make_hotd()
        self._write_watched(
            [
                {
                    "title": "House of the Dragon",
                    "year": 2022,
                    "content_id": "series-tmdb-94997",
                    "tmdb_id": 94997,
                    "season": 3,
                    "episode": 5,
                    "last_watched_at": self._recent(),
                }
            ]
        )
        result = continue_download.scan_and_enqueue_continue_downloads(strm_root=self.strm)
        self.assertEqual(result["episodes"], 2)
        self.assertEqual(result["queued"], 2)
        pending = continue_download.take_pending_auto_downloads()
        self.assertEqual(len(pending), 2)
        self.assertEqual(
            {(p["season"], p["episode"]) for p in pending},
            {(3, 6), (3, 7)},
        )
        self.assertEqual(continue_download.take_pending_auto_downloads(), [])

    def test_scan_requeues_part_file(self):
        folder = self._make_hotd()
        season = os.path.join(folder, "Season 03")
        series = "House of the Dragon (2022) [tmdbid-94997]"
        final = os.path.join(season, f"{series} - S03E02 [LOCAL].mkv")
        os.remove(final)
        with open(final + ".part", "wb") as handle:
            handle.write(b"x" * 100)
        self._write_watched(
            [
                {
                    "title": "House of the Dragon",
                    "year": 2022,
                    "content_id": "series-tmdb-94997",
                    "tmdb_id": 94997,
                    "season": 3,
                    "episode": 5,
                    "last_watched_at": self._recent(),
                }
            ]
        )
        items = continue_download.find_incomplete_local_episodes(folder)
        self.assertEqual([(i["season"], i["episode"]) for i in items], [(3, 2)])
        result = continue_download.scan_and_enqueue_continue_downloads(
            strm_root=self.strm
        )
        pending = continue_download.take_pending_auto_downloads()
        self.assertIn((3, 2), {(p["season"], p["episode"]) for p in pending})
        self.assertGreaterEqual(result["queued"], 1)

    def _make_greys_strm(self, episodes=(1, 2, 3, 4)):
        series = "Grey's Anatomy (2005) [tmdbid-1416]"
        season = os.path.join(self.strm, series, "Season 23")
        os.makedirs(season)
        for ep in episodes:
            open(
                os.path.join(season, f"Grey's Anatomy (2005) - S23E{ep:02d}.strm"),
                "w",
            ).close()
        return series

    def _write_watched(self, rows):
        continue_download.save_watched_episodes(rows)

    def test_strm_only_series_queues_after_last_watched(self):
        self._make_greys_strm()
        self._write_watched(
            [
                {
                    "title": "Grey's Anatomy",
                    "year": 2005,
                    "content_id": "series-tmdb-1416",
                    "tmdb_id": 1416,
                    "season": 23,
                    "episode": 2,
                    "last_watched_at": self._recent(),
                }
            ]
        )
        result = continue_download.scan_and_enqueue_continue_downloads(strm_root=self.strm)
        pending = continue_download.take_pending_auto_downloads()
        self.assertEqual(
            {(p["season"], p["episode"]) for p in pending},
            {(23, 3), (23, 4)},
        )
        self.assertEqual(result["queued"], 2)

    def test_never_watched_strm_series_is_not_queued(self):
        self._make_greys_strm()
        other = "Station 19 (2018) [tmdbid-76773]"
        season = os.path.join(self.strm, other, "Season 01")
        os.makedirs(season)
        open(os.path.join(season, "Station 19 (2018) - S01E01.strm"), "w").close()
        self._write_watched([])
        result = continue_download.scan_and_enqueue_continue_downloads(strm_root=self.strm)
        self.assertEqual(result["episodes"], 0)
        self.assertEqual(continue_download.take_pending_auto_downloads(), [])

    def test_already_local_episode_after_watched_is_skipped(self):
        series = self._make_greys_strm()
        local_season = os.path.join(self.dl, series, "Season 23")
        os.makedirs(local_season)
        with open(
            os.path.join(local_season, f"{series} - S23E03 [LOCAL].mkv"),
            "wb",
        ) as handle:
            handle.write(b"x")
        self._write_watched(
            [
                {
                    "title": "Grey's Anatomy",
                    "year": 2005,
                    "content_id": "series-tmdb-1416",
                    "tmdb_id": 1416,
                    "season": 23,
                    "episode": 2,
                    "last_watched_at": self._recent(),
                }
            ]
        )
        continue_download.scan_and_enqueue_continue_downloads(strm_root=self.strm)
        pending = continue_download.take_pending_auto_downloads()
        self.assertEqual(
            {(p["season"], p["episode"]) for p in pending},
            {(23, 4)},
        )

    def test_series_watched_three_years_ago_is_excluded(self):
        self._make_greys_strm()
        old = datetime.now(timezone.utc) - timedelta(days=365 * 3)
        self._write_watched(
            [
                {
                    "title": "Grey's Anatomy",
                    "year": 2005,
                    "content_id": "series-tmdb-1416",
                    "tmdb_id": 1416,
                    "season": 23,
                    "episode": 2,
                    "last_watched_at": old.strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            ]
        )
        result = continue_download.scan_and_enqueue_continue_downloads(strm_root=self.strm)
        self.assertEqual(result["episodes"], 0)
        self.assertEqual(continue_download.take_pending_auto_downloads(), [])

    def test_recently_watched_series_queues_after_last_watched(self):
        self._make_greys_strm()
        self._write_watched(
            [
                {
                    "title": "Grey's Anatomy",
                    "year": 2005,
                    "content_id": "series-tmdb-1416",
                    "tmdb_id": 1416,
                    "season": 23,
                    "episode": 2,
                    "last_watched_at": self._recent(30),
                }
            ]
        )
        continue_download.scan_and_enqueue_continue_downloads(strm_root=self.strm)
        pending = continue_download.take_pending_auto_downloads()
        self.assertEqual(
            {(p["season"], p["episode"]) for p in pending},
            {(23, 3), (23, 4)},
        )

    def test_not_interested_recent_series_is_excluded(self):
        self._make_greys_strm()
        self._write_watched(
            [
                {
                    "title": "Grey's Anatomy",
                    "year": 2005,
                    "content_id": "series-tmdb-1416",
                    "tmdb_id": 1416,
                    "season": 23,
                    "episode": 2,
                    "last_watched_at": self._recent(),
                    "not_interested": True,
                }
            ]
        )
        result = continue_download.scan_and_enqueue_continue_downloads(strm_root=self.strm)
        self.assertEqual(result["episodes"], 0)
        self.assertEqual(continue_download.take_pending_auto_downloads(), [])


class PartFileCompletionTest(unittest.TestCase):
    def test_part_file_is_incomplete_until_renamed(self):
        from palantreel.core import local_download_should_resume

        with tempfile.TemporaryDirectory() as tmp:
            final = os.path.join(tmp, "Show - S01E02 [LOCAL].mkv")
            part = final + ".part"
            with open(part, "wb") as handle:
                handle.write(b"x" * 50)
            self.assertTrue(local_download_should_resume(final))
            self.assertTrue(local_download_should_resume(part))
            os.replace(part, final)
            self.assertFalse(local_download_should_resume(final))


class TmdbEndedGateTest(unittest.TestCase):
    def test_production_finished_requires_ended(self):
        from palantreel.deletion import series_production_finished

        class FakeClient:
            def __init__(self, ended):
                self._ended = ended

            def is_tv_series_ended(self, tid):
                return self._ended

            def save_cache(self):
                pass

        with patch("palantreel.deletion._tmdb_client_for_status", return_value=FakeClient(False)):
            self.assertFalse(
                series_production_finished(
                    ["/download/tv/House of the Dragon (2022) [tmdbid-94997]"]
                )
            )
        with patch("palantreel.deletion._tmdb_client_for_status", return_value=FakeClient(True)):
            self.assertTrue(
                series_production_finished(
                    ["/download/tv/Show (2020) [tmdbid-1]"]
                )
            )
        with patch("palantreel.deletion._tmdb_client_for_status", return_value=None):
            self.assertFalse(
                series_production_finished(["/download/tv/Show (2020) [tmdbid-1]"])
            )


if __name__ == "__main__":
    unittest.main()
