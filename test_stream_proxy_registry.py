"""Proxy registry cache reloads when another process replaces the file."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import patch

import stream_proxy


def _movie(key: str) -> dict:
    return {"key": key, "kind": "movie", "folder": key, "remote_url": "http://example/" + key}


class ProxyRegistryReloadTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmpdir.name, "proxy_registry.json")
        self._patcher = patch.object(stream_proxy, "PROXY_REGISTRY_FILE", self.path)
        self._patcher.start()
        self._saved = (
            stream_proxy._REGISTRY_CACHE,
            stream_proxy._REGISTRY_LOADED_NS,
            stream_proxy._REGISTRY_DIRTY,
        )
        stream_proxy._REGISTRY_CACHE = None
        stream_proxy._REGISTRY_LOADED_NS = None
        stream_proxy._REGISTRY_DIRTY = 0

    def tearDown(self):
        stream_proxy._REGISTRY_CACHE = self._saved[0]
        stream_proxy._REGISTRY_LOADED_NS = self._saved[1]
        stream_proxy._REGISTRY_DIRTY = self._saved[2]
        self._patcher.stop()
        self._tmpdir.cleanup()

    def _write(self, movies: dict, mtime_ns: int) -> None:
        payload = {"movies": movies, "episodes": {}}
        tmp = self.path + ".writing"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
        os.replace(tmp, self.path)
        os.utime(self.path, ns=(mtime_ns, mtime_ns))

    def test_external_write_is_visible_when_cache_is_clean(self):
        self._write({"aaa": _movie("aaa")}, 1_000_000_000)
        self.assertEqual(stream_proxy.get_movie_proxy_entry("aaa")["key"], "aaa")
        self.assertIsNone(stream_proxy.get_movie_proxy_entry("bbb"))

        self._write({"aaa": _movie("aaa"), "bbb": _movie("bbb")}, 2_000_000_000)
        self.assertEqual(stream_proxy.get_movie_proxy_entry("bbb")["key"], "bbb")
        self.assertEqual(stream_proxy.get_movie_proxy_entry("aaa")["key"], "aaa")

    def test_dirty_cache_is_not_replaced_by_external_write(self):
        self._write({"aaa": _movie("aaa")}, 1_000_000_000)
        self.assertIsNotNone(stream_proxy.get_movie_proxy_entry("aaa"))

        stream_proxy._REGISTRY_CACHE["movies"]["localonly"] = _movie("localonly")
        stream_proxy._REGISTRY_DIRTY = 1
        self._write({"external": _movie("external")}, 3_000_000_000)

        self.assertEqual(stream_proxy.get_movie_proxy_entry("localonly")["key"], "localonly")
        self.assertIsNotNone(stream_proxy.get_movie_proxy_entry("aaa"))
        self.assertIsNone(stream_proxy.get_movie_proxy_entry("external"))

    def test_save_does_not_reread_unchanged_file(self):
        self._write({"aaa": _movie("aaa")}, 1_000_000_000)
        self.assertIsNotNone(stream_proxy.get_movie_proxy_entry("aaa"))

        stream_proxy._REGISTRY_CACHE["movies"]["saved"] = _movie("saved")
        with stream_proxy._REGISTRY_LOCK:
            stream_proxy._save_registry(stream_proxy._REGISTRY_CACHE)

        def _fail_load(path, default):
            raise AssertionError(f"registry reread from {path}")

        with patch.object(stream_proxy, "load_json_file", _fail_load):
            self.assertEqual(stream_proxy.get_movie_proxy_entry("saved")["key"], "saved")
            self.assertEqual(stream_proxy.get_movie_proxy_entry("aaa")["key"], "aaa")

        self.assertEqual(stream_proxy._REGISTRY_LOADED_NS, stream_proxy._registry_mtime_ns())
        self.assertEqual(stream_proxy._REGISTRY_DIRTY, 0)


if __name__ == "__main__":
    unittest.main()
