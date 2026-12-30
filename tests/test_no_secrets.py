"""Fails when a tracked file holds something that looks like a real key or a personal path."""
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HEX_KEY = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{32}(?![0-9A-Za-z])")
NAMED_KEY = re.compile(
    r"""(?:key|token|secret|passw(?:or)?d)\w*["']?\s*[:=,]\s*["']([A-Za-z0-9_\-]{20,})["']""", re.I
)
HOME_PATH = re.compile(r"/home/(?!user\b)[a-z][a-z0-9_-]+/")


def _looks_random(value: str) -> bool:
    return bool(re.search(r"\d", value) and re.search(r"[A-Z]", value) and re.search(r"[a-z]", value))


class NoSecretsTest(unittest.TestCase):
    def test_tracked_files(self):
        try:
            listed = subprocess.run(
                ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
            ).stdout.split("\n")
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("not a git checkout")
        found = []
        for name in filter(None, listed):
            try:
                with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
                    lines = handle.read().splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            for number, line in enumerate(lines, 1):
                if (
                    HEX_KEY.search(line)
                    or HOME_PATH.search(line)
                    or any(_looks_random(value) for value in NAMED_KEY.findall(line))
                ):
                    found.append(f"{name}:{number}")
        self.assertEqual(found, [], "possible key or personal path")


if __name__ == "__main__":
    unittest.main()
