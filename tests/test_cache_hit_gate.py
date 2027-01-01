"""GPU-free tests: cache hits in cmd_translate must also pass the batch gate."""
import contextlib, io, json, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P

SCRIPT = (
    'translate ukrainian start:\n\n'
    '    # e "Ngh..."\n    e ""\n\n'
    '    # e "Hello there"\n    e ""\n'
)


class CacheHitGateTests(unittest.TestCase):
    def _setup(self, root, cached_rows):
        tl = root / "game/tl/ukrainian"
        tl.mkdir(parents=True)
        script = tl / "script.rpy"
        script.write_text(SCRIPT, encoding="utf-8")
        cfg = {
            "workspace": root, "cache": root / "cache.jsonl",
            "glossary": root / "glossary.json", "build_dir": root / "build",
            "llm": {"base_url": "http://localhost/v1", "model": "m"},
        }
        # The same fingerprint cmd_translate computes for this file.
        file_glossary = "{}" + "\nCurrent script file: script.rpy"
        fp = P.cache_fingerprint(cfg, file_glossary, None)
        _lines, items = P.parse(SCRIPT)
        rows = [{"fp": fp, "key": items[i].key, "uk": uk}
                for i, uk in cached_rows]
        (root / "cache.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8")
        return cfg, script

    def _run(self, cfg, script):
        args = SimpleNamespace(limit=None, only=None, force=False)
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            calls.append(payload)
            return {"0": "Ах..."}

        with mock.patch.object(P, "ask_llm", side_effect=fake_ask), \
                contextlib.redirect_stdout(io.StringIO()):
            P.cmd_translate(cfg, args)
        return calls, script

    def test_stale_cache_entry_violating_gate_is_retranslated(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            # "Нгх..." violates interjection_transliteration for source "Ngh...".
            cfg, script = self._setup(root, [(0, "Нгх..."), (1, "Привіт")])
            calls, script = self._run(cfg, script)
            # The violating cache row was not used as a hit -> LLM called once.
            self.assertEqual(len(calls), 1)
            items = P.parse(script.read_text(encoding="utf-8"))[1]
            self.assertEqual(items[0].current, "Ах...")
            self.assertEqual(items[1].current, "Привіт")

    def test_valid_cache_entry_is_used_without_llm(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg, script = self._setup(root, [(0, "Ах..."), (1, "Привіт")])
            calls, script = self._run(cfg, script)
            # Both rows are valid cache hits -> ask_llm never called.
            self.assertEqual(calls, [])
            items = P.parse(script.read_text(encoding="utf-8"))[1]
            self.assertEqual(items[0].current, "Ах...")
            self.assertEqual(items[1].current, "Привіт")


if __name__ == "__main__":
    unittest.main()