import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from tests import _bootstrap  # noqa: F401

import pipeline as P


SOURCE = (
    'translate ukrainian start:\n\n'
    '    # e "Hello"\n'
    '    e ""\n'
)


def _make_project(tmp, glossary_text="{}"):
    root = Path(tmp)
    path = root / "game/tl/ukrainian/script.rpy"
    path.parent.mkdir(parents=True)
    path.write_text(SOURCE, encoding="utf-8")
    glossary = root / "glossary.json"
    glossary.write_text(glossary_text, encoding="utf-8")
    cfg = {
        "workspace": root,
        "cache": root / "cache/translations.jsonl",
        "glossary": glossary,
        "llm": {"base_url": "http://localhost/v1", "model": "model-a"},
    }
    return cfg, path


class CacheStatusTests(unittest.TestCase):
    def test_fingerprint_golden_constants(self):
        cfg = {"llm": {"base_url": "http://localhost/v1", "model": "model-a"}}
        self.assertEqual(
            P.cache_fingerprint(cfg, "{}"),
            "cf60d4424fad7f1814e48c430c88f58fa0eddf2febad46a3f6dcf9f19759503b")
        self.assertEqual(
            P.cache_fingerprint(cfg, "{}", '{"characters":{}}'),
            "cfa6d3e98a29f466826b845da2a242ccf35317a355be5d4c3ccfbecff3214857")
        inputs = P.fingerprint_inputs(cfg, "{}")
        self.assertEqual(set(inputs),
                         {"format", "system", "glossary", "gender", "replaceable",
                          "llm", "bank"})

    def test_describe_changes_names_each_input(self):
        cfg = {"llm": {"base_url": "http://localhost/v1", "model": "model-a"}}
        base = P.fingerprint_inputs(cfg, "{}")
        reasons = P.describe_fingerprint_changes(base, P.fingerprint_inputs(cfg, '{"a": 1}'))
        self.assertTrue(any("глосарій" in r and "байт" in r for r in reasons), reasons)
        other = {"llm": {"base_url": "http://localhost/v1", "model": "model-b"}}
        self.assertIn("llm.model: model-a → model-b",
                      P.describe_fingerprint_changes(base, P.fingerprint_inputs(other, "{}")))
        with mock.patch.object(P, "CACHE_FORMAT", 4):
            self.assertIn("формат кешу: 3 → 4",
                          P.describe_fingerprint_changes(base, P.fingerprint_inputs(cfg, "{}")))
        with_lore = P.fingerprint_inputs(cfg, "{}", '{"characters":{}}')
        lore_reasons = P.describe_fingerprint_changes(base, with_lore)
        self.assertTrue(any(r.startswith("lore.json") and "додано" in r for r in lore_reasons),
                        lore_reasons)
        self.assertTrue(any(r.startswith("версія відбору контексту") and "додано" in r
                            for r in lore_reasons), lore_reasons)
        lore_changed = P.describe_fingerprint_changes(
            with_lore, P.fingerprint_inputs(cfg, "{}", '{"characters":{"Z":{}}}'))
        self.assertTrue(any(r.startswith("lore.json") and "байт" in r for r in lore_changed),
                        lore_changed)
        with mock.patch.object(P, "SYSTEM", P.SYSTEM + "\nnew rule"):
            system_reasons = P.describe_fingerprint_changes(base, P.fingerprint_inputs(cfg, "{}"))
        self.assertTrue(any(r.startswith("системний промпт") for r in system_reasons),
                        system_reasons)
        with_gender = dict(cfg, gender={"enabled": True})
        self.assertIn("налаштування роду",
                      P.describe_fingerprint_changes(base, P.fingerprint_inputs(with_gender, "{}")))
        with_repl = dict(cfg, replaceable=["name"])
        self.assertIn("замінні слова (replaceable)",
                      P.describe_fingerprint_changes(base, P.fingerprint_inputs(with_repl, "{}")))
        self.assertEqual(P.describe_fingerprint_changes(base, base), [])

    def test_meta_roundtrip_is_compact(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, _path = _make_project(d)
            glossary_text = '{"secret": "glossary-marker"}'
            lore_text = '{"lore": "lore-marker"}'
            inputs = P.fingerprint_inputs(cfg, glossary_text, lore_text)
            meta = P.load_fingerprints_meta(cfg)
            P.remember_fingerprint(meta, P.cache_fingerprint(cfg, glossary_text, lore_text),
                                   inputs, "script.rpy")
            P.save_fingerprints_meta(cfg, meta)
            path = P.fingerprints_meta_path(cfg)
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertTrue(raw.endswith(b"\n"))
            text = raw.decode("utf-8")
            self.assertNotIn("glossary-marker", text)
            self.assertNotIn("lore-marker", text)
            loaded = P.load_fingerprints_meta(cfg)
            self.assertEqual(len(loaded["fps"]), 1)
            row = next(iter(loaded["fps"].values()))
            self.assertEqual(row["file"], "script.rpy")
            self.assertEqual(row["inputs"]["glossary"]["len"],
                             len(glossary_text.encode("utf-8")))
            self.assertEqual(len(row["inputs"]["glossary"]["sha256"]), 64)
            self.assertEqual(len(row["inputs"]["lore"]["sha256"]), 64)
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(P.load_fingerprints_meta(cfg), {"fps": {}})

    def test_cache_status_reports_reason_after_glossary_change(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, _path = _make_project(d, '{"names": {"A": "one"}}')
            item = P.parse(SOURCE)[1][0]
            file_glossary = '{"names": {"A": "one"}}\nCurrent script file: script.rpy'
            old_inputs = P.fingerprint_inputs(cfg, file_glossary)
            old_fp = P.cache_fingerprint(cfg, file_glossary)
            P.save_cache(cfg["cache"], [(item.key, "Привіт")], old_fp)
            meta = P.load_fingerprints_meta(cfg)
            P.remember_fingerprint(meta, old_fp, old_inputs, "script.rpy")
            P.save_fingerprints_meta(cfg, meta)
            cfg["glossary"].write_text('{"names": {"A": "two"}}', encoding="utf-8")
            status = P.cache_status(cfg)
            self.assertEqual(status["entries"], 1)
            self.assertEqual(status["current"], 0)
            self.assertEqual(status["stale"], 1)
            self.assertTrue(any("глосарій" in r for r in status["reasons"]), status["reasons"])
            self.assertEqual(status["files"][0]["rel"], "script.rpy")
            self.assertEqual(status["files"][0]["keys"], 1)
            args = SimpleNamespace(limit=None, only=None, force=False)
            with mock.patch.object(P, "translate_batch",
                                   return_value={item.key: "Привіт"}), \
                    contextlib.redirect_stdout(io.StringIO()):
                P.cmd_translate(cfg, args)
            status = P.cache_status(cfg)
            self.assertEqual(status["current"], 1)
            self.assertEqual(status["stale"], 1)
            self.assertEqual(len(P.load_fingerprints_meta(cfg)["fps"]), 2)

    def test_load_cache_counts_corrupt_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "translations.jsonl"
            path.write_bytes(
                b'{"fp": "f", "key": "k1", "uk": "ok"}\n'
                b'{"fp": "f", "key": "k2", "uk": "cut\n'
                b'\n'
                b'[1, 2]\n')
            stats = {}
            cache = P.load_cache(path, stats)
            self.assertEqual(cache, {("f", "k1"): "ok"})
            self.assertEqual(stats["skipped"], 2)

    def test_translate_prints_cache_status_and_invalidation(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, _path = _make_project(d)
            item = P.parse(SOURCE)[1][0]
            args = SimpleNamespace(limit=None, only=None, force=False)
            out = io.StringIO()
            with mock.patch.object(P, "translate_batch",
                                   return_value={item.key: "Привіт"}), \
                    contextlib.redirect_stdout(out):
                P.cmd_translate(cfg, args)
            self.assertIn("кеш: порожній", out.getvalue())
            cfg["llm"]["model"] = "model-b"
            out = io.StringIO()
            with mock.patch.object(P, "translate_batch",
                                   return_value={item.key: "Привіт"}), \
                    contextlib.redirect_stdout(out):
                P.cmd_translate(cfg, args)
            text = out.getvalue()
            self.assertIn("кеш: записів", text)
            self.assertIn("застарілих 1", text)
            self.assertIn("причина інвалідації", text)
            self.assertIn("llm.model: model-a → model-b", text)
            self.assertIn("  кеш script.rpy:", text)

    def test_cache_status_cli_registration_and_out(self):
        self.assertIn("cache-status", P.COMMANDS)
        self.assertIs(P.COMMANDS["cache-status"], P.cmd_cache_status)
        with tempfile.TemporaryDirectory() as d:
            cfg, _path = _make_project(d)
            file_glossary = "{}\nCurrent script file: script.rpy"
            old_fp = P.cache_fingerprint(cfg, file_glossary)
            P.save_cache(cfg["cache"], [("k", "Привіт")], old_fp)
            meta = P.load_fingerprints_meta(cfg)
            P.remember_fingerprint(meta, old_fp, P.fingerprint_inputs(cfg, file_glossary),
                                   "script.rpy")
            P.save_fingerprints_meta(cfg, meta)
            cfg["glossary"].write_text('{"a": 1}', encoding="utf-8")
            tsv = Path(d) / "status.tsv"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                P.cmd_cache_status(cfg, SimpleNamespace(only=None, out=str(tsv)))
            self.assertIn("причина інвалідації", out.getvalue())
            rows = tsv.read_text(encoding="utf-8").splitlines()
            self.assertEqual(rows[0], "file\tfp\tkeys\treason")
            self.assertTrue(rows[1].startswith("script.rpy\t" + old_fp + "\t1\t"))
            self.assertIn("глосарій", rows[1])


if __name__ == "__main__":
    unittest.main()
