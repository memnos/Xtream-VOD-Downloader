import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests

from palantreel import core
from palantreel.core import clear_folder_match_cache

from palantreel.servers import library_strm_watch
from palantreel.servers.silo_client import SiloClient
from palantreel.servers.library_strm_watch import (
    cleanup_superseded_strm,
    relative_library_dir,
    silo_scan_path,
    tick_library_strm_watch,
)


class LibraryStrmWatchTest(unittest.TestCase):
    def tearDown(self):
        clear_folder_match_cache()

    def test_silo_scan_path_uses_configured_library_root(self):
        libraries = [
            {"id": 1, "type": "movies", "enabled": True, "paths": ["/mnt/union/Movies"]},
            {"id": 2, "type": "series", "enabled": True, "paths": ["/mnt/union/Serie_Tv"]},
        ]
        self.assertEqual(
            silo_scan_path("movies", "Heart (2026) [tmdbid-1]", libraries),
            "/mnt/union/Movies/Heart (2026) [tmdbid-1]",
        )
        self.assertEqual(
            silo_scan_path("series", "Show (2022)/Season 01", libraries),
            "/mnt/union/Serie_Tv/Show (2022)/Season 01",
        )
        self.assertIsNone(silo_scan_path("movies", "", libraries))

    def test_settled_mediarium_movie_removes_strm(self):
        with tempfile.TemporaryDirectory() as tmp:
            movies = os.path.join(tmp, "movies")
            strm_root = os.path.join(tmp, "strm")
            data = os.path.join(tmp, "data")
            title = "Heart of the Beast (2026) [tmdbid-1263337]"
            folder = os.path.join(movies, title)
            strm_dir = os.path.join(strm_root, title)
            os.makedirs(folder)
            os.makedirs(strm_dir)
            os.makedirs(data)
            local = os.path.join(folder, f"{title}.mkv")
            strm = os.path.join(strm_dir, f"{title}.strm")
            with open(local, "wb") as handle:
                handle.write(b"video-bytes")
            with open(strm, "w", encoding="utf-8") as handle:
                handle.write("http://example/movie\n")

            with patch.object(core, "DOWNLOAD_MOVIES_PATH", movies), patch.object(
                core, "STRM_OUTPUT_MOVIES_PATH", strm_root
            ), patch.object(core, "DOWNLOAD_TV_PATH", os.path.join(tmp, "tv")), patch.object(
                core, "STRM_OUTPUT_SERIES_PATH", os.path.join(tmp, "strm-series")
            ), patch.object(core, "DATA_DIR", data), patch.object(
                library_strm_watch, "MIN_VIDEO_BYTES", 1
            ), patch.object(library_strm_watch, "SETTLE_SECONDS", 0), patch.object(
                library_strm_watch, "request_silo_rescan"
            ) as rescan, patch.object(
                library_strm_watch, "notify_media_servers_after_local_download",
                return_value=[],
            ):
                clear_folder_match_cache()
                result = tick_library_strm_watch()

            self.assertEqual(result["removed"], 1)
            self.assertFalse(os.path.exists(strm))
            self.assertTrue(rescan.called)
            scanned = rescan.call_args[0][0]
            self.assertIn(local, scanned)
            self.assertTrue(any(path.endswith(".strm") for path in scanned))

    def test_settled_episode_without_local_marker_removes_strm(self):
        with tempfile.TemporaryDirectory() as tmp:
            tv = os.path.join(tmp, "tv")
            strm_root = os.path.join(tmp, "strm")
            data = os.path.join(tmp, "data")
            series = "Show (2022) [tmdbid-9]"
            os.makedirs(os.path.join(tv, series, "Season 01"))
            os.makedirs(os.path.join(strm_root, series, "Season 01"))
            os.makedirs(data)
            local = os.path.join(
                tv, series, "Season 01", "Show.S01E02.1080p.mkv"
            )
            strm = os.path.join(
                strm_root, series, "Season 01", "Show - S01E02.strm"
            )
            with open(local, "wb") as handle:
                handle.write(b"video-bytes")
            with open(strm, "w", encoding="utf-8") as handle:
                handle.write("http://example/episode\n")

            with patch.object(core, "DOWNLOAD_TV_PATH", tv), patch.object(
                core, "STRM_OUTPUT_SERIES_PATH", strm_root
            ), patch.object(
                core, "DOWNLOAD_MOVIES_PATH", os.path.join(tmp, "movies")
            ), patch.object(
                core, "STRM_OUTPUT_MOVIES_PATH", os.path.join(tmp, "strm-movies")
            ), patch.object(core, "DATA_DIR", data), patch.object(
                library_strm_watch, "MIN_VIDEO_BYTES", 1
            ), patch.object(library_strm_watch, "SETTLE_SECONDS", 0), patch.object(
                library_strm_watch, "request_silo_rescan"
            ), patch.object(
                library_strm_watch, "notify_media_servers_after_local_download",
                return_value=[],
            ):
                clear_folder_match_cache()
                result = tick_library_strm_watch()
                self.assertEqual(
                    relative_library_dir(local),
                    ("series", f"{series}/Season 01"),
                )

            self.assertEqual(result["removed"], 1)
            self.assertFalse(os.path.exists(strm))

    def test_growing_file_is_not_removed_until_size_is_stable(self):
        with tempfile.TemporaryDirectory() as tmp:
            movies = os.path.join(tmp, "movies")
            strm_root = os.path.join(tmp, "strm")
            data = os.path.join(tmp, "data")
            title = "Growing (2026)"
            os.makedirs(os.path.join(movies, title))
            os.makedirs(os.path.join(strm_root, title))
            os.makedirs(data)
            local = os.path.join(movies, title, f"{title}.mkv")
            strm = os.path.join(strm_root, title, f"{title}.strm")
            with open(local, "wb") as handle:
                handle.write(b"aa")
            with open(strm, "w", encoding="utf-8") as handle:
                handle.write("http://example/movie\n")

            patches = (
                patch.object(core, "DOWNLOAD_MOVIES_PATH", movies),
                patch.object(core, "STRM_OUTPUT_MOVIES_PATH", strm_root),
                patch.object(core, "DOWNLOAD_TV_PATH", os.path.join(tmp, "tv")),
                patch.object(core, "STRM_OUTPUT_SERIES_PATH", os.path.join(tmp, "series")),
                patch.object(core, "DATA_DIR", data),
                patch.object(library_strm_watch, "MIN_VIDEO_BYTES", 1),
                patch.object(library_strm_watch, "SETTLE_SECONDS", 30),
                patch.object(library_strm_watch, "request_silo_rescan"),
                patch.object(
                    library_strm_watch,
                    "notify_media_servers_after_local_download",
                    return_value=[],
                ),
            )
            for item in patches:
                item.start()
            self.addCleanup(lambda: [item.stop() for item in patches])
            clear_folder_match_cache()
            with patch.object(library_strm_watch.time, "time", return_value=1000.0):
                first = tick_library_strm_watch()
            self.assertEqual(first["removed"], 0)
            self.assertTrue(os.path.exists(strm))
            with open(local, "ab") as handle:
                handle.write(b"bb")
            with patch.object(library_strm_watch.time, "time", return_value=1010.0):
                second = tick_library_strm_watch()
            self.assertEqual(second["removed"], 0)
            self.assertTrue(os.path.exists(strm))
            with patch.object(library_strm_watch.time, "time", return_value=1040.0):
                third = tick_library_strm_watch()
            self.assertEqual(third["removed"], 1)
            self.assertFalse(os.path.exists(strm))

    def test_request_silo_rescan_posts_union_path(self):
        client = MagicMock()
        client.list_libraries.return_value = [
            {"type": "movies", "enabled": True, "paths": ["/mnt/union/Movies"]}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            movies = os.path.join(tmp, "movies")
            title = "Heart (2026)"
            folder = os.path.join(movies, title)
            os.makedirs(folder)
            local = os.path.join(folder, "movie.mkv")
            with open(local, "wb") as handle:
                handle.write(b"x")
            with patch.object(core, "DOWNLOAD_MOVIES_PATH", movies), patch.object(
                core, "STRM_OUTPUT_MOVIES_PATH", os.path.join(tmp, "strm")
            ), patch.object(
                library_strm_watch, "_silo_client", return_value=client
            ):
                strm = os.path.join(tmp, "strm", title, f"{title}.strm")
                library_strm_watch.request_silo_rescan([local, strm])
        client.request_scan.assert_called_once_with(f"/mnt/union/Movies/{title}")

    def _rescan_series(self, client, count):
        client.list_libraries.return_value = [
            {"id": "2", "type": "series", "enabled": True, "paths": ["/mnt/union/Tv"]}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            folders = [os.path.join(tmp, "strm", f"Show {n}") for n in range(count)]
            for folder in folders:
                os.makedirs(folder)
            with patch.object(
                core, "STRM_OUTPUT_SERIES_PATH", os.path.join(tmp, "strm")
            ), patch.object(library_strm_watch, "_silo_client", return_value=client):
                return library_strm_watch.request_silo_rescan(folders)

    def _finalize_episode(self, client):
        client.list_libraries.return_value = [
            {"id": "2", "type": "series", "enabled": True, "paths": ["/mnt/union/Tv"]}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            tv, strm_root = os.path.join(tmp, "tv"), os.path.join(tmp, "strm")
            show = "Teheran (2020) [tmdbid-1]"
            for root in (tv, strm_root):
                os.makedirs(os.path.join(root, show, "Season 03"))
            local = os.path.join(tv, show, "Season 03", "Teheran - S03E01 [LOCAL].mp4")
            strm = os.path.join(strm_root, show, "Season 03", "Teheran - S03E01.strm")
            for path in (local, strm):
                with open(path, "wb") as handle:
                    handle.write(b"x")
            with patch.object(core, "DOWNLOAD_TV_PATH", tv), patch.object(
                core, "STRM_OUTPUT_SERIES_PATH", strm_root
            ), patch.object(
                core, "notify_media_servers_after_local_download", return_value=[]
            ), patch.object(library_strm_watch, "_silo_client", return_value=client):
                result = core.finalize_after_local_download(local, strm_path=strm)
            self.assertFalse(os.path.exists(strm))
            self.assertTrue(os.path.exists(local))
        return result

    def test_finished_download_asks_silo_to_scan_the_season(self):
        client = MagicMock()
        result = self._finalize_episode(client)
        client.request_scan.assert_called_once_with(
            "/mnt/union/Tv/Teheran (2020) [tmdbid-1]/Season 03"
        )
        self.assertEqual(result["notify"], ["silo:ok scans=1"])

    def _delete_season(self, client, *, restored=True):
        from palantreel import deletion

        client.list_libraries.return_value = [
            {"id": "2", "type": "series", "enabled": True, "paths": ["/mnt/union/Tv"]}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            tv, strm_root = os.path.join(tmp, "tv"), os.path.join(tmp, "strm")
            show = "Teheran (2020) [tmdbid-1]"
            season = os.path.join(tv, show, "Season 03")
            strm_season = os.path.join(strm_root, show, "Season 03")
            os.makedirs(season)
            os.makedirs(strm_season if restored else os.path.dirname(strm_season))
            for number in (1, 2):
                name = f"Teheran - S03E0{number} [LOCAL].mp4"
                with open(os.path.join(season, name), "wb") as handle:
                    handle.write(b"x")
            targets = [
                os.path.join(strm_season, f"Teheran - S03E0{n}.strm") for n in (1, 2)
            ]
            with patch.object(core, "DOWNLOAD_TV_PATH", tv), patch.object(
                core, "STRM_OUTPUT_SERIES_PATH", strm_root
            ), patch.object(deletion, "SERIES_DOWNLOAD_ROOTS", (tv,)), patch.object(
                deletion, "SERIES_DOWNLOAD_PATHS", (tv,)
            ), patch.object(
                deletion,
                "restore_strm_for_episodes",
                return_value={"targets": targets if restored else []},
            ), patch.object(
                deletion,
                "load_provider_episodes",
                return_value={"episodes": {(3, 1): {}, (3, 2): {}}, "error": ""},
            ), patch.object(
                deletion, "notify_media_servers_after_local_download", return_value=[]
            ), patch.object(library_strm_watch, "_silo_client", return_value=client):
                result = deletion.delete_series_downloads_and_restore_strm(
                    [season], series_name="Teheran"
                )
            self.assertFalse(os.path.isdir(season))
        return result

    def test_deleted_season_asks_silo_to_scan_it_once(self):
        client = MagicMock()
        result = self._delete_season(client)
        client.request_scan.assert_called_once_with(
            "/mnt/union/Tv/Teheran (2020) [tmdbid-1]/Season 03"
        )
        self.assertEqual(result["notify"], ["silo:ok scans=1"])

    def test_deleted_season_without_strm_scans_the_series_folder(self):
        client = MagicMock()
        self._delete_season(client, restored=False)
        client.request_scan.assert_called_once_with(
            "/mnt/union/Tv/Teheran (2020) [tmdbid-1]"
        )

    def test_silo_error_does_not_fail_the_deletion(self):
        client = MagicMock()
        client.request_scan.side_effect = RuntimeError("down")
        self.assertEqual(self._delete_season(client)["notify"], ["silo:failed=1"])

    def test_deleted_movie_asks_silo_to_scan_its_folder(self):
        client = MagicMock()
        client.list_libraries.return_value = [
            {"id": "1", "type": "movies", "enabled": True, "paths": ["/mnt/union/Movies"]}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            movies, strm_root = os.path.join(tmp, "movies"), os.path.join(tmp, "strm")
            title = "Alpha (2022) [tmdbid-9]"
            os.makedirs(os.path.join(movies, title))
            local = os.path.join(movies, title, f"{title} [LOCAL].mkv")
            with open(local, "wb") as handle:
                handle.write(b"x")
            strm = os.path.join(strm_root, title, f"{title}.strm")
            core.write_movie_strm_url_sidecar(
                local, "http://xtream.example/movie/u/p/42.mkv", strm_path=strm
            )
            with patch.object(core, "DOWNLOAD_MOVIES_PATH", movies), patch.object(
                core, "STRM_OUTPUT_MOVIES_PATH", strm_root
            ), patch.object(
                core, "notify_media_servers_after_local_download", return_value=[]
            ), patch.object(library_strm_watch, "_silo_client", return_value=client):
                result = core.delete_movie_local_and_restore_strm(local)
            self.assertTrue(os.path.isfile(strm))
        client.request_scan.assert_called_once_with(f"/mnt/union/Movies/{title}")
        self.assertEqual(result["notify"], ["silo:ok scans=1"])

    def test_silo_error_does_not_fail_the_download(self):
        client = MagicMock()
        client.request_scan.side_effect = RuntimeError("down")
        self.assertEqual(self._finalize_episode(client)["notify"], ["silo:failed=1"])

    def test_few_folders_are_scanned_one_by_one(self):
        client = MagicMock()
        result = self._rescan_series(client, library_strm_watch.MAX_FOLDER_SCANS)
        self.assertEqual(
            client.request_scan.call_count, library_strm_watch.MAX_FOLDER_SCANS
        )
        client.request_library_scan.assert_not_called()
        self.assertEqual(result["failed"], 0)

    def test_many_folders_become_one_library_scan(self):
        client = MagicMock()
        result = self._rescan_series(client, library_strm_watch.MAX_FOLDER_SCANS + 1)
        client.request_scan.assert_not_called()
        client.request_library_scan.assert_called_once_with("2")
        self.assertEqual(result, {"folders": 0, "libraries": 1, "failed": 0})

    def test_rate_limited_folder_falls_back_to_library_scan(self):
        client = MagicMock()
        refused = requests.HTTPError("429", response=MagicMock(status_code=429))
        client.request_scan.side_effect = [None, refused]
        result = self._rescan_series(client, 5)
        self.assertEqual(client.request_scan.call_count, 2)
        client.request_library_scan.assert_called_once_with("2")
        self.assertEqual(result, {"folders": 1, "libraries": 1, "failed": 0})

    def test_other_errors_do_not_stop_the_remaining_folders(self):
        client = MagicMock()
        client.request_scan.side_effect = [RuntimeError("no"), None, None]
        result = self._rescan_series(client, 3)
        client.request_library_scan.assert_not_called()
        self.assertEqual(result, {"folders": 2, "libraries": 0, "failed": 1})

    def test_refused_library_scan_is_reported(self):
        client = MagicMock()
        client.request_library_scan.side_effect = RuntimeError("no")
        result = self._rescan_series(client, 60)
        self.assertEqual(result, {"folders": 0, "libraries": 0, "failed": 60})

    def test_scan_post_is_repeated_after_429(self):
        busy = MagicMock(status_code=429, headers={"Retry-After": "1"})
        accepted = MagicMock(status_code=202, headers={}, content=b"")
        client = SiloClient("http://silo.test", "k")
        with patch("palantreel.servers.silo_client.requests.request", side_effect=[busy, accepted]) as req, patch(
            "palantreel.servers.silo_client.time.sleep"
        ):
            client.request_library_scan("2")
        self.assertEqual(req.call_count, 2)
        self.assertEqual(req.call_args.kwargs["json"], {"library_id": "2"})

    def test_cleanup_ignores_video_outside_the_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            stray = os.path.join(tmp, "notes.mkv")
            with open(stray, "wb") as handle:
                handle.write(b"video")
            with patch.object(core, "DOWNLOAD_MOVIES_PATH", os.path.join(tmp, "movies")), patch.object(
                core, "DOWNLOAD_TV_PATH", os.path.join(tmp, "tv")
            ), patch.object(
                core, "STRM_OUTPUT_MOVIES_PATH", os.path.join(tmp, "strm-m")
            ), patch.object(
                core, "STRM_OUTPUT_SERIES_PATH", os.path.join(tmp, "strm-s")
            ):
                self.assertEqual(cleanup_superseded_strm(stray), [])


if __name__ == "__main__":
    unittest.main()
