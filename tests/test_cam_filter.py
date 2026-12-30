import os
import tempfile
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from palantreel.strm import cam_filter
from palantreel import core
from palantreel.strm import sync as strm_sync
from palantreel.strm.discarded_movie_streams import iter_alternate_catalog_versions

DAY = date(2026, 12, 30)


def _why(made, cinema, digital, width=1920, height=800, added=None, today=DAY):
    return cam_filter.suspicion(
        file_date=made, added=added, theatrical=cinema, digital=digital,
        width=width, height=height, today=today,
    )


class LabelTest(unittest.TestCase):
    def test_labels(self):
        for name in ("A (2026) [1080p CAM]", "B (2026) [MD]", "C [720p.CAM] ", "D [m720p] (2026)",
                     "E [HDCAM]", "F [HDTS]", "G [CAM] (2023)"):
            self.assertTrue(cam_filter.is_labelled_cam(name), name)
        for name in ("Body Cam (2020)", "Camera (2026) [1080p]", "Tsotsi [4K]", "MD House (2026)",
                     "Film [720p]", "[Sub-ITA] Cam Girl"):
            self.assertFalse(cam_filter.is_labelled_cam(name), name)


class SuspicionTest(unittest.TestCase):
    cinema = date(2026, 11, 21)
    digital = date(2026, 12, 29)

    def test_file_made_in_the_cinema_window_is_held_even_after_digital_release(self):
        made = date(2026, 12, 7)
        self.assertEqual(_why(made, self.cinema, self.digital), ["dates"])
        self.assertEqual(_why(made, self.cinema, None), ["dates"])

    def test_clean_cases(self):
        self.assertEqual(_why(date(2026, 12, 29), self.cinema, self.digital), [])
        self.assertEqual(_why(date(2027, 1, 20), self.cinema, None, today=date(2027, 1, 21)), [])
        self.assertEqual(_why(date(2026, 11, 1), self.cinema, self.digital), [])
        self.assertEqual(_why(date(2026, 12, 7), None, None), [])

    def test_low_resolution_only_for_recent_movies(self):
        old = date(2010, 1, 1)
        self.assertEqual(_why(date(2026, 12, 30), old, old, 1280, 720), [])
        self.assertEqual(_why(DAY, date(2026, 5, 1), date(2026, 7, 1), 1280, 540), ["low_res"])
        self.assertEqual(_why(DAY, date(2026, 5, 1), date(2026, 7, 1), 1440, 1080), [])

    def test_impossible_file_date_falls_back_to_upload_date(self):
        for made in (None, date(1970, 1, 1), date(2027, 5, 1)):
            self.assertEqual(
                _why(made, self.cinema, None, added=date(2026, 12, 5)), ["dates"]
            )


class HoldTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(core, "DATA_DIR", self.tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        year = date.today().year
        self.item = {"stream_id": 7, "name": f"New ({year})", "container_extension": "mkv"}
        self.strm = os.path.join(self.tmp.name, "m", f"New ({year}) [tmdbid-9]", f"New ({year}).strm")
        self.tmdb = MagicMock()
        today = date.today().isoformat()
        self.tmdb.get_movie_release_dates.return_value = {"theatrical": today, "digital": ""}
        self.media = {"duration": 6000.0, "size": 10, "created_at": today, "width": 1920,
                      "height": 800, "streams": []}

    def _sync(self, versions=None):
        with patch.object(strm_sync, "probe_stream_media_info", return_value=self.media), \
                patch.object(strm_sync, "_resolve_movie_paths", return_value=(self.strm, "")), \
                patch.object(strm_sync, "resolve_movie_play_url", return_value="http://x/7.mkv"), \
                patch.object(strm_sync, "_skip_strm_when_local_exists", return_value=None):
            return strm_sync._sync_movie_version_group(
                versions or [self.item], "http://x", "u", "p", self.tmp.name,
                update_existing=True, tmdb_client=self.tmdb, config={}, allow_4k=True,
                discarded_store={"streams": {}},
            )[0]

    def test_suspect_is_not_written_and_stays_out_of_every_version_choice(self):
        self.assertEqual(self._sync([self.item, dict(self.item)]), "held")
        self.assertFalse(os.path.exists(self.strm))
        self.assertEqual(
            iter_alternate_catalog_versions([self.item], allow_4k=True, store={"streams": {}}), []
        )

    def test_clean_file_is_written(self):
        self.tmdb.get_movie_release_dates.return_value["digital"] = "2020-01-01"
        self.assertEqual(self._sync(), "created")

    def _recheck(self):
        with patch.object(core, "probe_stream_media_info", return_value=self.media):
            return cam_filter.recheck_held([self.item], "http://x", "u", "p", self.tmdb)

    def test_rejected_movie_returns_only_when_the_file_changes(self):
        self._sync()
        cam_filter.mark_cam("7")
        self.tmdb.get_movie_release_dates.return_value["digital"] = "2020-01-01"
        self.assertEqual(self._recheck(), 0)
        self.assertTrue(cam_filter.is_held(7))
        self.media["size"] = 99
        self.assertEqual(self._recheck(), 1)
        self.assertEqual(self._sync(), "created")

    def test_pending_movie_is_freed_by_a_corrected_date(self):
        self._sync()
        self.assertEqual(self._recheck(), 0)
        self.tmdb.get_movie_release_dates.return_value["digital"] = "2020-01-01"
        self.assertEqual(self._recheck(), 1)
        self.assertFalse(cam_filter.is_held(7))

    def test_good_version_as_a_new_file_clears_the_list(self):
        self._sync()
        self.assertEqual([k for k, _ in cam_filter.pending_movies()], ["7"])
        better = {**self.item, "stream_id": 8}
        self.tmdb.get_movie_release_dates.return_value["digital"] = "2020-01-01"
        self.assertEqual(self._sync([self.item, better]), "created")
        self.assertEqual(cam_filter.pending_movies(), [])
        # The doubtful file must not replace the good one later on.
        self.assertTrue(cam_filter.is_held(7))
        with patch.object(core, "probe_stream_media_info") as probe:
            cam_filter.recheck_held([self.item, better], "http://x", "u", "p", self.tmdb)
        probe.assert_not_called()
        self.assertTrue(cam_filter.is_held(7))

    def test_file_withdrawn_by_the_provider_leaves_the_list(self):
        self._sync()
        cam_filter.recheck_held([], "http://x", "u", "p", self.tmdb)
        self.assertEqual(len(cam_filter.pending_movies()), 1)
        cam_filter.recheck_held([{"stream_id": 99}], "http://x", "u", "p", self.tmdb)
        self.assertEqual(cam_filter.load_entries(), {})

    def test_approve_writes_the_strm_and_is_remembered(self):
        self._sync()
        with patch("palantreel.stream_proxy.resolve_movie_play_url", return_value="http://x/7.mkv"), \
                patch.object(core, "notify_media_servers_after_local_download"), \
                patch.object(core, "request_silo_rescan_after_local_delete") as rescan:
            self.assertTrue(cam_filter.approve("7", "http://x", "u", "p"))
        rescan.assert_called_once()
        self.assertTrue(os.path.isfile(self.strm))
        os.remove(self.strm)
        self.assertEqual(self._sync(), "created")


class HomeTest(unittest.TestCase):
    def test_decision_buttons(self):
        from streamlit.testing.v1 import AppTest

        with tempfile.TemporaryDirectory() as tmp, patch.object(core, "DATA_DIR", tmp):
            cam_filter._save_entry(7, {"status": "pending", "name": "New [x]", "reasons": ["dates"]})
            app = AppTest.from_string("from palantreel.ui import home\nhome._render_held_movies()").run()
            self.assertFalse(app.exception)
            app.button(key="cam_bad_7").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(cam_filter.load_entries()["7"]["status"], "cam")
            self.assertTrue(app.button(key="cam_undo_7"))


if __name__ == "__main__":
    unittest.main()
