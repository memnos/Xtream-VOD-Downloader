import os
import tempfile
import unittest
from unittest.mock import patch

from palantreel.strm import sync as strm_sync


SAMPLE_M3U = """#EXTM3U
#EXTINF:-1 tvg-name="Alpha Show S01E01",Alpha Show S01E01
http://example.test/series/u/p/101.mp4
#EXTINF:-1 tvg-name="Alpha Show S01E02",Alpha Show S01E02
http://example.test/series/u/p/102.mkv
#EXTINF:-1,Not an episode
http://example.test/movie/u/p/9.mp4
"""


class M3USyncHelpersTest(unittest.TestCase):
    def test_parse_m3u_series_index_keeps_series_episodes(self):
        index, total = strm_sync._parse_m3u_series_index(SAMPLE_M3U)
        self.assertEqual(total, 2)
        episodes = index[strm_sync._series_key("Alpha Show")]
        self.assertEqual(len(episodes), 2)
        self.assertEqual(episodes[0]["season"], 1)
        self.assertEqual(episodes[0]["episode"], 1)
        self.assertEqual(episodes[1]["ext"], "mkv")

    def test_m3u_urls_include_get_php_and_playlist_path(self):
        urls = strm_sync._m3u_urls("http://provider.test:80/", "user name", "p@ss")
        self.assertEqual(len(urls), 4)
        self.assertIn("type=m3u_plus&output=ts", urls[0])
        self.assertIn("/playlist/user%20name/p%40ss/m3u_plus", urls[3])

    def test_redact_provider_url_hides_credentials(self):
        raw = (
            "404 Client Error for url: "
            "http://provider.test/get.php?username=alice&password=secret&type=m3u_plus"
        )
        redacted = strm_sync._redact_provider_url(raw)
        self.assertNotIn("alice", redacted)
        self.assertNotIn("secret", redacted)
        self.assertIn("username=***", redacted)
        self.assertIn("password=***", redacted)

    def test_download_uses_cached_playlist_when_live_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, "series_m3u_cache.m3u")
            with open(cache_path, "w", encoding="utf-8") as handle:
                handle.write(SAMPLE_M3U)
            with patch.object(strm_sync, "_M3U_CACHE_FILE", cache_path), patch.object(
                strm_sync,
                "_download_m3u_text",
                side_effect=RuntimeError("provider down"),
            ):
                index, total, origin = strm_sync._download_m3u_series_index(
                    "http://provider.test", "u", "p"
                )
        self.assertEqual(origin, "cache")
        self.assertEqual(total, 2)
        self.assertTrue(index)

    def test_unchanged_series_requires_matching_last_modified_and_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.path.join(tmp, "Alpha Show")
            season = os.path.join(folder, "Season 01")
            os.makedirs(season)
            strm_path = os.path.join(season, "Alpha Show - S01E01.strm")
            with open(strm_path, "w", encoding="utf-8") as handle:
                handle.write("http://proxy.test/p/episode/1\n")
            series = {"series_id": 7, "last_modified": "1700000000"}
            state = {"7": {"last_modified": "1700000000", "folder": folder}}
            self.assertEqual(
                strm_sync._series_unchanged_folder(series, "7", state),
                folder,
            )
            series["last_modified"] = "1700000001"
            self.assertEqual(strm_sync._series_unchanged_folder(series, "7", state), "")

    def test_silo_scan_folders_collapse_season_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            show = os.path.join(tmp, "Alpha Show")
            season = os.path.join(show, "Season 01")
            os.makedirs(season)
            episode = os.path.join(season, "Alpha Show - S01E01.strm")
            movie_dir = os.path.join(tmp, "Film")
            os.makedirs(movie_dir)
            movie = os.path.join(movie_dir, "Film.strm")
            folders = strm_sync._silo_scan_folders_for_strm_paths(
                [episode, movie, episode]
            )
            self.assertEqual(
                folders,
                [os.path.realpath(show), os.path.realpath(movie_dir)],
            )


if __name__ == "__main__":
    unittest.main()
