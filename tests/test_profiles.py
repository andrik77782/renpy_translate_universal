import argparse
import json
import pickle
import tempfile
import unittest
import zlib
from pathlib import Path

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from tests import _bootstrap  # noqa: F401

import pipeline as P


class ProfileTests(unittest.TestCase):
    def test_profile_shares_tools_and_fonts_without_game_specifics(self):
        with tempfile.TemporaryDirectory(dir=str(P.ROOT)) as tmp:
            profile = P.cmd_init_profile("demo", tmp)
            cfg = P.load_config(profile / "config.json")
            for key, path in (("sdk_dir", "renpy-sdk"), ("fonts_dir", "assets/fonts"),
                              ("unrpyc", "tools/unrpyc-master/unrpyc.py")):
                self.assertEqual(cfg[key].resolve(), (P.ROOT / path).resolve())
            self.assertEqual(cfg["workspace"], profile.resolve() / "workspace")
            self.assertFalse(cfg["gender"]["enabled"])
            self.assertEqual(cfg["replaceable"], [])
            raw = json.loads((profile / "config.json").read_text(encoding="utf-8"))
            for key in ("sdk_dir", "fonts_dir", "unrpyc"):
                self.assertTrue(Path(raw[key]).is_absolute(), key)
            self.assertEqual(cfg["release_readme"], profile.resolve() / "release_README.md")
            self.assertTrue((profile / "release_README.md").is_file())

    def test_system_extra_is_appended(self):
        base = P.system_prompt({"gender": {"enabled": False}})
        extra = P.system_prompt({"gender": {"enabled": False},
                                 "system_extra": "Use «ви» for strangers."})
        self.assertEqual(extra, base + "\nUse «ви» for strangers.")
        self.assertEqual(P.system_prompt({"gender": {"enabled": False},
                                          "system_extra": "  "}), base)


class ExtractPriorityTests(unittest.TestCase):
    def test_loose_file_overrides_archived_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            game = tmp / "game" / "game"
            game.mkdir(parents=True)
            (game / "a.rpy").write_bytes(b"loose")
            data = b"archived"
            header = len(b"RPA-3.0 %016x %08x\n" % (0, 0))
            index = {"a.rpy": [(header, len(data))], "b.rpy": [(header, len(data))]}
            (game / "x.rpa").write_bytes(
                b"RPA-3.0 %016x %08x\n" % (header + len(data), 0)
                + data + zlib.compress(pickle.dumps(index, 2)))
            P.cmd_extract({"game_dir": tmp / "game", "workspace": tmp / "ws"},
                          argparse.Namespace(force=False))
            self.assertEqual((tmp / "ws" / "game" / "a.rpy").read_bytes(), b"loose")
            self.assertEqual((tmp / "ws" / "game" / "b.rpy").read_bytes(), b"archived")


if __name__ == "__main__":
    unittest.main()
