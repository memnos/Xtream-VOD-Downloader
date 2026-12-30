"""Same-title Xtream series must not share one library folder."""

import os
import tempfile
import unittest
from unittest import mock

from palantreel.core import clear_folder_match_cache
from palantreel.strm.sync import _sync_series_item, disambiguated_series_title


def _series_info(series_id: int, year: str, episode_ids: list[int]) -> dict:
    return {
        "info": {
            "name": "Orgoglio e pregiudizio",
            "releaseDate": f"{year}-12-03" if year == "2026" else f"{year}-09-24",
        },
        "episodes": {
            "1": [
                {
                    "id": episode_id,
                    "episode_num": index + 1,
                    "container_extension": "mp4",
                    "title": f"Episodio {index + 1}",
                }
                for index, episode_id in enumerate(episode_ids)
            ]
        },
    }


class DisambiguatedTitleTest(unittest.TestCase):
    def test_oldest_edition_keeps_plain_title(self):
        peers = [("2448", 1995), ("10705", 2026)]
        self.assertEqual(
            disambiguated_series_title("Orgoglio e pregiudizio", "2448", 1995, peers),
            "Orgoglio e pregiudizio",
        )
        self.assertEqual(
            disambiguated_series_title("Orgoglio e pregiudizio", "10705", 2026, peers),
            "Orgoglio e pregiudizio (2026)",
        )

    def test_unique_series_stays_plain(self):
        self.assertEqual(
            disambiguated_series_title("Only One", "5", 2010, [("5", 2010)]),
            "Only One",
        )


class SameTitleSyncTest(unittest.TestCase):
    def tearDown(self):
        clear_folder_match_cache()

    def test_2026_series_gets_its_own_folder_when_1995_owns_the_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            classic_dir = os.path.join(tmp, "Orgoglio e pregiudizio", "Season 01")
            os.makedirs(classic_dir)
            classic_file = os.path.join(
                classic_dir, "Orgoglio e pregiudizio - S01E01.strm"
            )
            classic_url = "http://panel.example/series/user/secret/343185.mp4"
            with open(classic_file, "w", encoding="utf-8") as handle:
                handle.write(classic_url + "\n")

            info = _series_info(10705, "2026", [524294])
            with mock.patch("palantreel.core.STRM_SERIES_PATH", tmp), mock.patch(
                "palantreel.core.SERIES_DOWNLOAD_PATHS", (os.path.join(tmp, "downloads"),)
            ), mock.patch(
                "palantreel.strm.sync.resolve_episode_play_url",
                side_effect=lambda **kwargs: kwargs["remote_url"],
            ), mock.patch(
                "palantreel.strm.sync.load_auto_download_config", return_value={}
            ):
                counts = _sync_series_item(
                    {"series_id": 10705, "name": "Orgoglio e pregiudizio"},
                    "http://panel.example",
                    "user",
                    "secret",
                    tmp,
                    update_existing=True,
                    tmdb_client=None,
                    config={"use_tmdb": False},
                    preloaded_info=info,
                )

            modern_file = os.path.join(
                tmp,
                "Orgoglio e pregiudizio (2026)",
                "Season 01",
                "Orgoglio e pregiudizio (2026) - S01E01.strm",
            )
            self.assertEqual(counts["created"], 1)
            self.assertEqual(counts["updated"], 0)
            self.assertEqual(counts["split_folder"], "Orgoglio e pregiudizio (2026)")
            self.assertTrue(os.path.isfile(modern_file))
            with open(modern_file, encoding="utf-8") as handle:
                self.assertIn("524294", handle.read())
            with open(classic_file, encoding="utf-8") as handle:
                self.assertEqual(handle.read().strip(), classic_url)

    def test_oldest_edition_rewrites_the_shared_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            classic_dir = os.path.join(tmp, "Orgoglio e pregiudizio", "Season 01")
            os.makedirs(classic_dir)
            classic_file = os.path.join(
                classic_dir, "Orgoglio e pregiudizio - S01E01.strm"
            )
            with open(classic_file, "w", encoding="utf-8") as handle:
                handle.write("http://panel.example/series/user/secret/524294.mp4\n")

            info = _series_info(2448, "1995", [343185])
            with mock.patch("palantreel.core.STRM_SERIES_PATH", tmp), mock.patch(
                "palantreel.core.SERIES_DOWNLOAD_PATHS", (os.path.join(tmp, "downloads"),)
            ), mock.patch(
                "palantreel.strm.sync.resolve_episode_play_url",
                side_effect=lambda **kwargs: kwargs["remote_url"],
            ), mock.patch(
                "palantreel.strm.sync.load_auto_download_config", return_value={}
            ):
                counts = _sync_series_item(
                    {"series_id": 2448, "name": "Orgoglio e pregiudizio"},
                    "http://panel.example",
                    "user",
                    "secret",
                    tmp,
                    update_existing=True,
                    tmdb_client=None,
                    config={"use_tmdb": False},
                    preloaded_info=info,
                    keep_shared_folder=True,
                )

            self.assertEqual(counts["split_folder"], "")
            self.assertFalse(
                os.path.isdir(os.path.join(tmp, "Orgoglio e pregiudizio (1995)"))
            )
            with open(classic_file, encoding="utf-8") as handle:
                self.assertIn("343185", handle.read())
            self.assertEqual(counts["updated"], 1)


if __name__ == "__main__":
    unittest.main()
