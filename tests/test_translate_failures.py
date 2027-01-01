"""GPU-free tests: retries=2 default, failures marked untranslated, failure artifacts."""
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
    '    # e "Good line"\n    e ""\n\n'
    '    # e "Bad line"\n    e "Стара білида"\n'
)


class RetriesDefaultTests(unittest.TestCase):
    def test_translate_batch_retries_bad_line_exactly_twice(self):
        item = P.Item("k", "Hello", "narrator", 0, (0, 0), "")
        with mock.patch.object(P, "ask_llm", return_value={"0": "bad"}) as ask, \
                mock.patch.object(P, "restore", side_effect=ValueError("зламаний синтаксис")):
            failures = []
            result = P.translate_batch({}, "", [item], [], 2, failures)
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(result, {})
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0][0].key, "k")
        self.assertIn("зламаний синтаксис", failures[0][1])

    def test_cmd_translate_default_retries_is_two(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            (tl / "script.rpy").write_text(
                'translate ukrainian start:\n\n    # e "Hello"\n    e ""\n',
                encoding="utf-8")
            cfg = {"workspace": root, "cache": root / "cache.jsonl",
                   "glossary": root / "glossary.json",
                   "llm": {"base_url": "http://localhost/v1", "model": "m"}}
            args = SimpleNamespace(limit=None, only=None, force=False)
            seen = []

            def fake_batch(_cfg, _glossary, batch, _context, retries, _failures):
                seen.append(retries)
                return {}

            with mock.patch.object(P, "translate_batch", side_effect=fake_batch), \
                    contextlib.redirect_stdout(io.StringIO()):
                P.cmd_translate(cfg, args)
        self.assertEqual(seen, [2])


class FailureArtifactTests(unittest.TestCase):
    def _cfg(self, root):
        return {
            "workspace": root, "cache": root / "cache.jsonl",
            "glossary": root / "glossary.json", "build_dir": root / "build",
            "llm": {"base_url": "http://localhost/v1", "model": "m"},
        }

    def test_failed_line_marked_untranslated_and_artifacts_written(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            script = tl / "script.rpy"
            script.write_text(SCRIPT, encoding="utf-8")
            cfg = self._cfg(root)
            args = SimpleNamespace(limit=None, only=None, force=True)
            calls = []

            def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
                calls.append(payload)
                if len(calls) == 1:
                    return {"0": "Гаразд", "1": "bad"}
                return {"0": "bad"}

            def fake_restore(translated, *_args):
                if translated == "bad":
                    raise ValueError("зламаний синтаксис")
                return translated

            output = io.StringIO()
            with mock.patch.object(P, "ask_llm", side_effect=fake_ask), \
                    mock.patch.object(P, "restore", side_effect=fake_restore), \
                    contextlib.redirect_stdout(output):
                with self.assertRaises(SystemExit) as exc:
                    P.cmd_translate(cfg, args)
            self.assertEqual(exc.exception.code, 2)

            # Default retries = 2: the bad line was attempted exactly twice.
            self.assertEqual(len(calls), 2)
            items = P.parse(script.read_text(encoding="utf-8"))[1]
            self.assertEqual(items[0].current, "Гаразд")
            # Failed line is blanked so scan/validate see it as untranslated.
            self.assertEqual(items[1].current, "")
            # Cache never receives the empty value.
            cache_text = (root / "cache.jsonl").read_text(encoding="utf-8")
            self.assertIn(items[0].key, cache_text)
            self.assertNotIn(items[1].key, cache_text)

            # Artifacts: TSV with key/file/reason and a keys file.
            tsv = root / "build" / "translation_failures.tsv"
            keys = root / "build" / "translation_failures_keys.txt"
            self.assertTrue(tsv.exists())
            self.assertTrue(keys.exists())
            rows = [line.split("\t") for line in tsv.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[0], ["file", "key", "line", "speaker", "en", "reason"])
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][0], "script.rpy")
            self.assertEqual(rows[1][1], items[1].key)
            self.assertEqual(rows[1][2], str(items[1].line + 1))  # 1-based
            self.assertIn("зламаний синтаксис", rows[1][5])
            self.assertEqual(keys.read_text(encoding="utf-8").splitlines(),
                             [items[1].key])
            self.assertIn("--keys", output.getvalue())

            # A fully successful rerun rewrites both artifacts without stale keys.
            args2 = SimpleNamespace(limit=None, only=None, force=False)
            calls.clear()

            def fake_ask2(_cfg, _glossary, payload, **kwargs):
                calls.append(payload)
                return {row["id"]: "Нова білида" for row in payload["lines"]}

            with mock.patch.object(P, "ask_llm", side_effect=fake_ask2), \
                    mock.patch.object(P, "restore",
                                      side_effect=lambda translated, *_a: translated), \
                    contextlib.redirect_stdout(io.StringIO()):
                P.cmd_translate(cfg, args2)
            items = P.parse(script.read_text(encoding="utf-8"))[1]
            self.assertEqual(items[0].current, "Гаразд")
            self.assertEqual(items[1].current, "Нова білида")
            self.assertEqual(keys.read_text(encoding="utf-8"), "")
            self.assertEqual(tsv.read_text(encoding="utf-8").splitlines(),
                             ["file\tkey\tline\tspeaker\ten\treason"])

    def test_manual_key_is_not_blanked_by_failure(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            script = tl / "script.rpy"
            script.write_text(
                'translate ukrainian start:\n\n'
                '    # e "Manual"\n    e ""\n\n'
                '    # e "Failing"\n    e ""\n', encoding="utf-8")
            items = P.parse(script.read_text(encoding="utf-8"))[1]
            manual_item, failing_item = items
            cfg = self._cfg(root)
            (root / "manual.jsonl").write_text(
                json.dumps({"key": manual_item.key, "uk": "Ручний переклад"}) + "\n",
                encoding="utf-8")
            args = SimpleNamespace(limit=None, only=None, force=False)

            def fake_batch(_cfg, _glossary, batch, _context, _retries, failures):
                failures.append((failing_item, "тестовий збій"))
                return {}

            with mock.patch.object(P, "translate_batch", side_effect=fake_batch), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    P.cmd_translate(cfg, args)
            self.assertEqual(exc.exception.code, 2)
            items = P.parse(script.read_text(encoding="utf-8"))[1]
            # Manual override survives; only the failed line is blanked.
            self.assertEqual(items[0].current, "Ручний переклад")
            self.assertEqual(items[1].current, "")


if __name__ == "__main__":
    unittest.main()