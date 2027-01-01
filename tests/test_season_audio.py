import os
import tempfile
import unittest
from unittest import mock

from palantreel.provider_gate import ProviderBusy
from palantreel.strm import season_audio
from palantreel.strm.season_audio import OK, POSTPONED, REFUSED, SeasonAudioGate


def media(*languages):
    return {"streams": [{"type": "Audio", "language": lang} for lang in languages]}


class SeasonAudioGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.state = os.path.join(self.tmp, "season_audio.json")
        patcher = mock.patch.object(season_audio, "probe_stream_media_info")
        self.probe = patcher.start()
        self.addCleanup(patcher.stop)

    def gate(self, language="it", **kwargs):
        return SeasonAudioGate(language, state_file=self.state, **kwargs)

    def check(self, gate, season=2, modified="100", series="7"):
        folder = os.path.join(self.tmp, series, f"Season {season:02d}")
        return gate.check(series, modified, season, folder, "http://p.test/1.mkv", "Show")

    def test_one_probe_decides_the_whole_season(self):
        self.probe.return_value = media("por")
        gate = self.gate()
        self.assertEqual([self.check(gate), self.check(gate)], [REFUSED, REFUSED])
        self.assertEqual(self.probe.call_count, 1)
        self.assertEqual(gate.refused, ["Show S02"])

    def test_italian_among_others_and_unknown_languages_are_kept(self):
        for tags in (("eng", "ita"), ("und",), ()):
            self.probe.return_value = media(*tags)
            self.assertEqual(self.check(self.gate()), OK, tags)

    def test_rule_off_or_season_in_library_never_probes(self):
        self.assertEqual(self.check(self.gate("")), OK)
        self.assertEqual(self.check(self.gate(active=False)), OK)
        folder = os.path.join(self.tmp, "7", "Season 02")
        os.makedirs(folder)
        open(os.path.join(folder, "a.strm"), "w").close()
        self.assertEqual(self.check(self.gate()), OK)
        downloaded = self.gate()
        downloaded.note_local("7", 3)
        self.assertEqual(self.check(downloaded, season=3), OK)
        self.probe.assert_not_called()

    def test_refusal_is_remembered_until_the_series_changes(self):
        self.probe.return_value = media("por")
        gate = self.gate()
        self.check(gate)
        gate.save()
        self.assertEqual(self.check(self.gate()), REFUSED)
        self.assertEqual(self.probe.call_count, 1)
        self.probe.return_value = media("ita")
        gate = self.gate()
        self.assertEqual(self.check(gate, modified="200"), OK)
        gate.save()
        self.assertEqual(self.gate()._state, {})

    def test_changing_the_language_revisits_refused_series(self):
        self.probe.return_value = media("por")
        gate = self.gate()
        self.check(gate)
        gate.save()
        self.assertFalse(self.gate().needs_revisit("7"))
        for language in ("", "pt"):
            gate = self.gate(language)
            self.assertTrue(gate.needs_revisit("7"))
            self.assertEqual(self.check(gate), OK)
            gate.forget_old_language("7")
            self.assertFalse(gate.needs_revisit("7"))

    def test_checks_per_sync_are_limited(self):
        self.probe.return_value = media("ita")
        gate = self.gate()
        results = [self.check(gate, season=n) for n in range(1, 33)]
        self.assertEqual(results.count(OK), 30)
        self.assertEqual(results[30:], [POSTPONED, POSTPONED])
        self.assertEqual(self.probe.call_count, 30)

    def test_busy_provider_stops_the_checks(self):
        self.probe.side_effect = ProviderBusy("busy")
        gate = self.gate()
        self.assertEqual([self.check(gate, season=n) for n in (1, 2)], [POSTPONED] * 2)
        self.assertEqual(self.probe.call_count, 1)

    def test_provider_down_stops_after_three_failures(self):
        self.probe.return_value = None
        gate = self.gate()
        for n in range(1, 6):
            self.assertEqual(self.check(gate, season=n), POSTPONED)
        self.assertEqual(self.probe.call_count, 3)

    def test_unreadable_season_is_kept_at_the_third_sync(self):
        self.probe.return_value = None
        results = []
        for _ in range(3):
            gate = self.gate()
            results.append(self.check(gate))
            gate.save()
        self.assertEqual(results, [POSTPONED, POSTPONED, OK])


if __name__ == "__main__":
    unittest.main()
