"""Series sync from the playlist alone: pairing, file protection, no API burst."""

import os
import tempfile
import unittest
from unittest import mock

from palantreel.strm import sync as strm_sync
from palantreel.core import clear_folder_match_cache
from palantreel.provider_gate import ProviderBusy


CATEGORIES = {"1": "📺 Serie Tv", "2": "Serie 4K", "3": "Serie Anime"}


def playlist(*blocks) -> str:
    """blocks: (name, group, first stream id, [(season, episode), ...])"""
    lines = ["#EXTM3U"]
    for name, group, first_id, episodes in blocks:
        for offset, (season, episode) in enumerate(episodes):
            title = f"{name} S{season:02d} E{episode:02d}"
            lines.append(f'#EXTINF:-1 tvg-name="{title}" group-title="{group}",{title}')
            lines.append(f"http://p.test/series/u/s/{first_id + offset}.mp4")
    return "\n".join(lines)


def show(sid, name, category="1", year="2001", **extra):
    return {
        "series_id": sid,
        "name": name,
        "category_id": category,
        "releaseDate": f"{year}-01-01",
        **extra,
    }


def pair(text, catalog):
    index, _total = strm_sync._parse_m3u_series_index(text)
    assigned, doubtful = strm_sync._assign_m3u_blocks(index, catalog, CATEGORIES)
    ids = {
        sid: [int(e["url"].rsplit("/", 1)[1].split(".")[0]) for e in episodes]
        for sid, episodes in assigned.items()
    }
    return ids, doubtful


TWO = [(1, 1), (1, 2)]


class PairingTest(unittest.TestCase):
    def test_category_separates_same_title(self):
        ids, doubtful = pair(
            playlist(("Zorro", "Serie 4K", 20, TWO), ("Zorro", "? Serie Tv", 10, TWO)),
            [show(1, "Zorro", "1"), show(2, "Zorro", "2")],
        )
        self.assertEqual(ids, {"1": [10, 11], "2": [20, 21]})
        self.assertFalse(doubtful)

    def test_block_of_a_hidden_category_is_not_used(self):
        ids, _ = pair(
            playlist(("Lost", "Serie 4K", 20, TWO), ("Lost", "Serie Tv", 10, TWO)),
            [show(1, "Lost", "1")],
        )
        self.assertEqual(ids, {"1": [10, 11]})

    def test_only_a_hidden_block_means_missing(self):
        ids, doubtful = pair(
            playlist(("Lost", "Serie 4K", 20, TWO)), [show(1, "Lost", "1")]
        )
        self.assertEqual(ids, {})
        self.assertFalse(doubtful)

    def _same_category(self, catalog_order):
        names = [f"Show number {chr(97 + n) * 3}" for n in range(8)]
        blocks = [(n, "Serie Anime", 100 * i, TWO) for i, n in enumerate(names)]
        blocks.insert(2, ("Aria", "Serie Anime", 1000, TWO))
        blocks.insert(6, ("Aria", "Serie Anime", 2000, TWO))
        catalog = [show(10 + i, n, "3") for i, n in enumerate(names)]
        catalog.insert(2, show(70, "Aria", "3"))
        catalog.insert(6, show(60, "Aria", "3"))
        return pair(playlist(*blocks), catalog_order(catalog))

    def test_order_separates_when_confirmed(self):
        ids, doubtful = self._same_category(lambda c: c)
        self.assertEqual((ids["70"][0], ids["60"][0]), (1000, 2000))
        self.assertFalse(doubtful)

    def test_reversed_order_is_followed(self):
        ids, _ = self._same_category(lambda c: c[::-1])
        self.assertEqual((ids["70"][0], ids["60"][0]), (1000, 2000))

    def test_unconfirmed_order_is_uncertain(self):
        def scrambled(catalog):
            out = catalog[::2] + catalog[1::2]
            for n, item in enumerate(out):
                item["series_id"] = (n * 7) % 11 + 100
            return out

        ids, doubtful = self._same_category(scrambled)
        self.assertEqual(len(doubtful), 2)
        self.assertFalse(doubtful & set(ids))

    def test_missing_edition_is_uncertain(self):
        ids, doubtful = pair(
            playlist(("Aria", "Serie Anime", 10, TWO)),
            [show(1, "Aria", "3"), show(2, "Aria", "3")],
        )
        self.assertEqual(ids, {})
        self.assertEqual(doubtful, {"1", "2"})

    def test_unordered_episodes_of_one_series_are_joined(self):
        ids, _ = pair(
            playlist(("Aria", "Serie Anime", 10, [(1, 1), (1, 2), (0, 1)])),
            [show(1, "Aria", "3")],
        )
        self.assertEqual(ids, {"1": [10, 11, 12]})

    def test_non_latin_titles_stay_distinct(self):
        ids, _ = pair(
            playlist(("喰いタン", "Serie Tv", 10, TWO), ("나빌레라", "Serie Tv", 20, TWO)),
            [show(1, "喰いタン"), show(2, "나빌레라")],
        )
        self.assertEqual(ids, {"1": [10, 11], "2": [20, 21]})

    def test_similar_title_needs_a_single_free_candidate(self):
        catalog = [show(1, "Alpha Show Italia"), show(2, "Lost in Space")]
        ids, _ = pair(
            playlist(("Alpha Show", "Serie Tv", 10, TWO), ("Lost", "Serie Tv", 20, TWO)),
            catalog,
        )
        self.assertEqual(ids, {"1": [10, 11]})


class CatalogYearTest(unittest.TestCase):
    def _resolve(self, results, year, listed=1, lengths=None):
        client = mock.Mock()
        client.search_series.side_effect = lambda _name, year=None: results.get(year)
        client.is_valid_tv_episode.side_effect = (
            lambda tmdb_id, _season, episode: episode <= (lengths or {}).get(tmdb_id, 99)
        )
        episodes = [{"season": 1, "episode": n + 1} for n in range(listed)]
        match, _hint = strm_sync._resolve_catalog_series_naming(
            "Solo", client, {}, year, episodes
        )
        return match["title"] if match else None

    def test_declared_year_corrects_a_wrong_match(self):
        results = {
            None: {"title": "Solo Leveling", "year": 2024, "tmdb_id": 1},
            2016: {"title": "Solo", "year": 2016, "tmdb_id": 2},
        }
        self.assertEqual(self._resolve(results, 2016), "Solo")
        self.assertEqual(self._resolve(results, 2024), "Solo Leveling")
        self.assertEqual(self._resolve(results, None), "Solo Leveling")

    def test_wrong_declared_year_does_not_lose_episodes(self):
        results = {
            None: {"title": "Melrose 1992", "year": 1992, "tmdb_id": 1},
            2009: {"title": "Melrose 2009", "year": 2009, "tmdb_id": 2},
        }
        self.assertEqual(
            self._resolve(results, 2009, listed=30, lengths={1: 40, 2: 18}),
            "Melrose 1992",
        )

    def test_plain_match_stays_when_the_year_finds_nothing(self):
        results = {None: {"title": "Festival", "year": 2023, "tmdb_id": 1}}
        self.assertEqual(self._resolve(results, 1951), "Festival")


class FullSyncTest(unittest.TestCase):
    def tearDown(self):
        clear_folder_match_cache()

    def _run(
        self, tmp, text, catalog, source="m3u_api_fallback", api=None, tmdb=None, language=""
    ):
        out = os.path.join(tmp, "series")
        os.makedirs(out, exist_ok=True)
        config = {
            "sync_movies": False,
            "sync_series": True,
            "series_output": out,
            "movies_output": "",
            "series_source": source,
            "update_existing": True,
            "remove_missing": True,
            "cleanup_min_ratio": 0.1,
            "use_tmdb": False,
            "require_audio_language": language,
        }
        saved = {}
        index = strm_sync._parse_m3u_series_index(text) if text else None
        patches = [
            mock.patch.object(strm_sync, "load_strm_sync_config", return_value=config),
            mock.patch.object(strm_sync, "load_strm_sync_status", return_value={}),
            mock.patch.object(
                strm_sync, "_save_status", side_effect=lambda s: saved.update(s)
            ),
            mock.patch.object(strm_sync, "_write_sync_pid"),
            mock.patch.object(strm_sync, "_clear_sync_pid"),
            mock.patch.object(strm_sync, "_start_sync_heartbeat"),
            mock.patch.object(strm_sync, "_build_tmdb_client", return_value=tmdb),
            mock.patch.object(strm_sync, "_fetch_categories", return_value=CATEGORIES),
            mock.patch.object(strm_sync, "_fetch_series_catalog", return_value=catalog),
            mock.patch.object(
                strm_sync, "exclude_hidden_items", side_effect=lambda items, _k: items
            ),
            mock.patch.object(
                strm_sync,
                "_download_m3u_series_index",
                side_effect=None if index else RuntimeError("down"),
                return_value=(*index, "live") if index else None,
            ),
            mock.patch.object(strm_sync, "load_auto_download_config", return_value={}),
            mock.patch.object(
                strm_sync,
                "resolve_episode_play_url",
                side_effect=lambda **kw: kw["remote_url"],
            ),
            mock.patch.object(
                strm_sync, "_SERIES_SYNC_STATE_FILE", os.path.join(tmp, "state.json")
            ),
            mock.patch.object(
                strm_sync,
                "get_series_info",
                side_effect=api or AssertionError("series API must not be called"),
            ),
            mock.patch(
                "palantreel.strm.season_audio.STATE_FILE",
                os.path.join(tmp, "season_audio.json"),
            ),
            mock.patch("palantreel.core.STRM_SERIES_PATH", out),
            mock.patch("palantreel.core.SERIES_DOWNLOAD_PATHS", (os.path.join(tmp, "dl"),)),
            mock.patch("palantreel.subtitles.auto_subtitles.queue_forced_subs_for_new_movies", return_value=""),
            mock.patch("palantreel.strm.seasons.record_touched_season_from_strm"),
            mock.patch("palantreel.strm.seasons.start_season_analysis", return_value=True),
            mock.patch("palantreel.convert_4k_movies.run_post_sync_4k_convert"),
            mock.patch("palantreel.stream_proxy.flush_proxy_registry"),
            mock.patch(
                "palantreel.continue_download.scan_and_enqueue_continue_downloads",
                return_value={"skipped": True},
            ),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        strm_sync.run_strm_sync("http://p.test", "u", "s")
        for patch in patches:
            patch.stop()
        self.doCleanups()
        return saved, out

    def _files(self, root):
        found = {}
        for folder, _dirs, files in os.walk(root):
            for name in files:
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as handle:
                    found[os.path.relpath(path, root)] = handle.read().strip()
        return found

    def _existing(self, tmp, show_name):
        folder = os.path.join(tmp, "series", show_name, "Season 01")
        os.makedirs(folder)
        with open(
            os.path.join(folder, f"{show_name} - S01E01.strm"), "w", encoding="utf-8"
        ) as handle:
            handle.write("http://p.test/series/u/s/1.mp4\n")

    def test_editions_get_their_own_folder_without_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            status, out = self._run(
                tmp,
                playlist(("Zorro", "Serie Tv", 10, TWO), ("Zorro", "Serie 4K", 20, TWO)),
                [show(1, "Zorro", "1", "1957"), show(2, "Zorro", "2", "2024")],
            )
            files = self._files(out)
        self.assertEqual(status["phase"], "done", status.get("last_error"))
        self.assertEqual(status["episodes_created"], 4)
        self.assertEqual(status["series_from_m3u"], 2)
        self.assertIn("/10.mp4", files["Zorro/Season 01/Zorro - S01E01.strm"])
        self.assertIn(
            "/20.mp4", files["Zorro (2024)/Season 01/Zorro (2024) - S01E01.strm"]
        )

    def test_skipped_series_keep_files_and_dropped_series_lose_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._existing(tmp, "Not Listed")
            self._existing(tmp, "Aria (2005)")
            self._existing(tmp, "Gone From Provider")
            status, out = self._run(
                tmp,
                playlist(("Alpha", "Serie Tv", 10, TWO), ("Aria", "Serie Anime", 30, TWO)),
                [
                    show(1, "Alpha"),
                    show(2, "Not Listed"),
                    show(3, "Aria", "3", "2005"),
                    show(4, "Aria", "3", "2016"),
                ],
            )
            folders = {path.split("/")[0] for path in self._files(out)}
        self.assertEqual(folders, {"Alpha", "Not Listed", "Aria (2005)"})
        self.assertEqual(status["series_m3u_missing"], 1)
        log = "\n".join(status["log"])
        self.assertIn("not in playlist: 1 — Not Listed", log)
        self.assertIn("uncertain playlist match: 2", log)

    def test_series_unknown_to_tmdb_keeps_its_files(self):
        client = mock.Mock(lookups=0, cache_hits=0)
        client.search_series.return_value = None
        with tempfile.TemporaryDirectory() as tmp:
            self._existing(tmp, "Spazio 1999 [2694]")
            self._existing(tmp, "Gone From Provider")
            status, out = self._run(
                tmp,
                playlist(("Spazio 1999", "Serie Tv", 10, TWO)),
                [show(2694, "Spazio 1999")],
                tmdb=client,
            )
            folders = {path.split("/")[0] for path in self._files(out)}
        self.assertEqual(status["series_unmatched"], 1)
        self.assertEqual(folders, {"Spazio 1999 [2694]"})

    def _probe(self, tags):
        """tags: stream id -> audio language, or an exception for a busy provider."""

        def probe(url, **_kw):
            tag = tags[int(url.rsplit("/", 1)[1].split(".")[0])]
            if isinstance(tag, Exception):
                raise tag
            return {"streams": [{"type": "Audio", "language": tag}]}

        return mock.patch(
            "palantreel.strm.season_audio.probe_stream_media_info", side_effect=probe
        )

    def test_new_season_without_the_required_audio_is_not_added(self):
        two_seasons = [(1, 1), (1, 2), (2, 1), (2, 2)]
        text = playlist(("Queen", "Serie Tv", 10, two_seasons))
        catalog = [show(1, "Queen", last_modified="5")]
        with tempfile.TemporaryDirectory() as tmp:
            self._existing(tmp, "Queen")
            with self._probe({12: "por"}) as probe:
                status, out = self._run(tmp, text, catalog, language="it")
                self._run(tmp, text, catalog, language="it")
                self.assertEqual(probe.call_count, 1)
            files = set(self._files(out))
            self.assertEqual(
                files,
                {f"Queen/Season 01/Queen - S01E0{n}.strm" for n in (1, 2)},
            )
            self.assertIn("audio language missing: 1 — Queen S02", "\n".join(status["log"]))
            # Rule off: the season comes back although the series did not change.
            self._run(tmp, text, catalog)
            self.assertEqual(len(self._files(out)), 4)

    def test_postponed_season_is_added_by_the_next_sync(self):
        text = playlist(("Queen", "Serie Tv", 10, [(1, 1), (2, 1)]))
        catalog = [show(1, "Queen", last_modified="5")]
        with tempfile.TemporaryDirectory() as tmp:
            self._existing(tmp, "Queen")
            with self._probe({11: ProviderBusy("busy")}):
                _status, out = self._run(tmp, text, catalog, language="it")
            self.assertEqual(len(self._files(out)), 1)
            with self._probe({11: "ita"}):
                self._run(tmp, text, catalog, language="it")
            self.assertEqual(len(self._files(out)), 2)

    def test_api_source_applies_the_audio_rule(self):
        def episodes(*_args):
            return {
                "info": {},
                "episodes": {
                    str(s): [{"id": 9 + s, "episode_num": 1, "container_extension": "mp4"}]
                    for s in (1, 2)
                },
            }

        with tempfile.TemporaryDirectory() as tmp:
            self._existing(tmp, "Other")
            with self._probe({10: "ita", 11: "spa"}):
                _status, out = self._run(
                    tmp, "", [show(1, "Queen")], source="api", api=episodes, language="it"
                )
            files = set(self._files(out))
        self.assertIn("Queen/Season 01/Queen - S01E01.strm", files)
        self.assertNotIn("Queen/Season 02/Queen - S02E01.strm", files)

    def test_first_sync_of_an_empty_library_reads_no_audio(self):
        text = playlist(("Queen", "Serie Tv", 10, TWO))
        with tempfile.TemporaryDirectory() as tmp, self._probe({}) as probe:
            _status, out = self._run(tmp, text, [show(1, "Queen")], language="it")
            self.assertEqual(len(self._files(out)), 2)
            probe.assert_not_called()

    def test_two_editions_in_one_folder_do_not_rewrite_each_other(self):
        text = playlist(("Seven", "Serie Tv", 10, TWO), ("Seven", "Serie 4K", 20, TWO))
        catalog = [show(1, "Seven", "1"), show(2, "Seven", "2")]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            strm_sync, "disambiguated_series_title", side_effect=lambda name, *_a: name
        ):
            first, out = self._run(tmp, text, catalog)
            before = self._files(out)
            second, _ = self._run(tmp, text, catalog)
            after = self._files(out)
        self.assertEqual(first["episodes_created"], 2)
        self.assertEqual(second["episodes_updated"], 0)
        self.assertEqual(before, after)

    def test_playlist_mode_without_playlist_removes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._existing(tmp, "Alpha")
            status, out = self._run(tmp, "", [show(1, "Alpha")], source="m3u")
            files = self._files(out)
        self.assertEqual(len(files), 1)
        self.assertTrue(status["cleanup_skipped"])

    def test_blocked_api_reports_the_error_and_removes_nothing(self):
        def blocked(*_args):
            raise RuntimeError("404 for url http://p.test/x?username=u1&password=s1")

        catalog = [show(n, f"Show {chr(97 + n) * 4}") for n in range(20)]
        with tempfile.TemporaryDirectory() as tmp:
            self._existing(tmp, "Alpha")
            status, out = self._run(tmp, "", catalog, source="api", api=blocked)
            files = self._files(out)
        self.assertEqual(status["phase"], "done")
        self.assertIn("404", status["last_error"])
        self.assertNotIn("s1", status["last_error"])
        self.assertEqual(len(files), 1)


if __name__ == "__main__":
    unittest.main()
