"""The intro analysis is for Jellyfin only; subtitles are for every server."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from palantreel.servers.emby_watcher import AutoDownloadWatcher

SKIP = "palantreel.subtitles.intro_skip"


class PlaybackAssistTest(unittest.TestCase):
    def _play(self, server, intro=True, subs=True):
        watcher = AutoDownloadWatcher()
        playing = SimpleNamespace(
            item_type="Episode", season=1, episode=2, series_id="s", item_id="i",
            server_id=server, item_path="", blocks_download=True,
        )
        session = SimpleNamespace(server_id=server, user_id="u", client=None)
        config = {"auto_intro_skip_enabled": intro, "auto_subs_enabled": subs}
        strm = "/strm/series/Show (2020)/Season 01/Show S01E02.strm"
        with patch.object(watcher, "_resolve_playing_strm_path", return_value=strm), \
                patch(f"{SKIP}.schedule_intro_job", return_value=True) as job, \
                patch(f"{SKIP}.save_intro_season_backfill") as backfill:
            watcher._maybe_schedule_playback_assist(playing, session, config)
        used = (watcher._deferred_xtream_assist or {}).get("config")
        self.assertEqual(config["auto_intro_skip_enabled"], intro)
        return job.called, backfill.called, used

    def test_jellyfin_gets_both(self):
        job, backfill, used = self._play("jellyfin")
        self.assertTrue(job and backfill and used["auto_intro_skip_enabled"])

    def test_other_servers_get_subtitles_only(self):
        for server in ("silo", "emby"):
            job, backfill, used = self._play(server)
            self.assertTrue(job and used["auto_subs_enabled"], server)
            self.assertFalse(backfill or used["auto_intro_skip_enabled"], server)

    def test_nothing_to_do_without_subtitles(self):
        self.assertEqual(self._play("silo", subs=False), (False, False, None))

    def test_backfill_skips_other_servers(self):
        rows = [{"series_id": s, "series_folder": s, "from_season": 1, "server": s} for s in ("silo", "jellyfin")]
        watcher = AutoDownloadWatcher()
        with patch(f"{SKIP}.load_intro_season_backfills", return_value=rows), \
                patch("palantreel.strm.seasons._build_jellyfin_client", return_value=(object(), "u")), \
                patch("palantreel.servers.emby_watcher.load_auto_download_config",
                      return_value={"auto_intro_skip_enabled": True}), \
                patch(f"{SKIP}.ensure_remaining_series_intros", return_value={}) as run:
            watcher._run_intro_season_backfills()
        self.assertEqual([c.kwargs["series_id"] for c in run.call_args_list], ["jellyfin"])


if __name__ == "__main__":
    unittest.main()
