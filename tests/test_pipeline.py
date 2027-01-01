"""End-to-end test with a fake game, fake Ren'Py SDK and fake LLM. python tests/test_pipeline.py"""
import contextlib, io, json, pickle, tempfile, threading, unittest, zipfile, zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P
from qa import qa_scan as qa

TEMPLATE = '''translate ukrainian start_1a:

    # voice "v/a.ogg"
    # e happy "Hi, [name]! {b}Bold{/b} \\"quote\\"\\nnext"
    voice "v/a.ogg"
    e happy ""

translate ukrainian start_2b:

    # "Cove" "Wait (what)?" with vpunch
    "Cove" "" with vpunch

translate ukrainian start_3c:

    # e "Manual line"
    e "Ручний переклад"

translate ukrainian strings:

    old "Start"
    new ""

    old "gui/icon.png"
    new ""
'''
SDK = '''import sys, pathlib
game, cmd = pathlib.Path(sys.argv[1]) / "game", sys.argv[2]
if cmd == "translate":
    f = game / "tl" / "ukrainian" / "script.rpy"
    if not f.exists():
        f.parent.mkdir(parents=True)
        f.write_text(%r, encoding="utf-8")
''' % TEMPLATE
CALLS = []


class LLM(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        lines = json.loads(body["messages"][1]["content"])["lines"]
        CALLS.append(len(lines))
        rows = [{"id": x["id"], "uk": "UK " + x["en"]} for x in lines]
        if len(CALLS) == 1:
            rows[0]["uk"] = "lost placeholders {oops"   # must be rejected and retried
        data = json.dumps({"choices": [{"message": {"content": json.dumps({"translations": rows})}}]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def make_rpa(path, files, key=0x42424242):
    blob, index = bytearray(b" " * 34), {}
    for name, data in files.items():
        index[name] = [(len(blob) ^ key, len(data) ^ key, b"")]
        blob += data
    offset = len(blob)
    blob += zlib.compress(pickle.dumps(index, 2))
    blob[:34] = b"RPA-3.0 %016x %08x\n" % (offset, key)
    path.write_bytes(bytes(blob))


class Test(unittest.TestCase):
    def test_qa_wrappers_propagate_main_exit_code(self):
        import subprocess, sys

        for name in ("qa_scan", "qa_technical", "qa_judge", "qa_repair", "qa_calibrate"):
            with self.subTest(wrapper=name):
                script = (
                    f"import runpy; import qa.{name} as m; "
                    "m.main = lambda: 1; "
                    f"runpy.run_path('{name}.py', run_name='__main__')"
                )
                completed = subprocess.run(
                    [sys.executable, "-B", "-c", script], cwd=ROOT,
                    capture_output=True, text=True, timeout=30)
                self.assertEqual(
                    completed.returncode, 1,
                    f"{name}: stdout={completed.stdout!r}, stderr={completed.stderr!r}")

    def test_qa_wrappers_treat_non_int_main_result_as_success(self):
        import subprocess, sys

        for name in ("qa_scan", "qa_technical", "qa_judge", "qa_repair", "qa_calibrate"):
            for result in ({"stats": 1}, None):
                with self.subTest(wrapper=name, result=result):
                    script = (
                        f"import runpy; import qa.{name} as m; "
                        f"m.main = lambda: {result!r}; "
                        f"runpy.run_path('{name}.py', run_name='__main__')"
                    )
                    completed = subprocess.run(
                        [sys.executable, "-B", "-c", script], cwd=ROOT,
                        capture_output=True, text=True, timeout=30)
                    self.assertEqual(
                        completed.returncode, 0,
                        f"{name}: stdout={completed.stdout!r}, stderr={completed.stderr!r}")
                    self.assertEqual(completed.stderr, "")

    def test_cli_help_survives_cp1251_console(self):
        import os, subprocess, sys
        env = dict(os.environ, PYTHONIOENCODING="cp1251")
        completed = subprocess.run(
            [sys.executable, "-B", "pipeline.py", "--help"], cwd=ROOT,
            capture_output=True, env=env, timeout=30)
        self.assertEqual(completed.returncode, 0,
                         completed.stderr.decode("utf-8", "replace"))

    def test_force_requires_file_scope(self):
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "config.json"
            config.write_text('{"llm":{"base_url":"http://localhost","model":"m"}}',
                              encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "лише разом із --only"):
                P.main(["translate", "--force", "--config", str(config)])

    def test_replaceable_words_are_configurable(self):
        cfg = {"replaceable": ["choice_word"]}
        self.assertTrue(P.replaceable("[choice_word]", cfg))
        self.assertFalse(P.replaceable("[they]", cfg))
        item = P.Item("key", "You are [choice_word].", "narrator", 0, (0, 0), "")
        with mock.patch.object(P, "ask_llm", return_value={"0": "Тобі пасує."}) as ask:
            result = P.translate_batch(cfg, "", [item], [], 1, [])
        self.assertEqual(result["key"], "Тобі пасує.")
        payload = ask.call_args.args[2]
        self.assertEqual(payload["lines"][0]["optional"], ["[[VAR_0]]"])

    def test_run_renpy_uses_closed_stdin_and_configured_timeout(self):
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "renpy.py").write_text("", encoding="utf-8")
            cfg = {"sdk_dir": root, "workspace": root / "workspace", "renpy_timeout": 9}
            result = SimpleNamespace(stdout="lint output")
            with mock.patch.object(P, "sdk_python", return_value="python"), \
                    mock.patch.object(P.subprocess, "run", return_value=result) as run:
                self.assertIs(P.run_renpy(cfg, "lint"), result)
            self.assertEqual(run.call_args.kwargs["stdin"], P.subprocess.DEVNULL)
            self.assertEqual(run.call_args.kwargs["timeout"], 9)

    def test_run_renpy_reports_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "renpy.py").write_text("", encoding="utf-8")
            cfg = {"sdk_dir": root, "workspace": root / "workspace", "renpy_timeout": 3}
            expired = P.subprocess.TimeoutExpired(cmd=["renpy"], timeout=3)
            with mock.patch.object(P, "sdk_python", return_value="python"), \
                    mock.patch.object(P.subprocess, "run", side_effect=expired):
                with self.assertRaisesRegex(SystemExit, "timed out after 3 seconds"):
                    P.run_renpy(cfg, "lint")

    def test_new_tl_lint_lines_ignores_inherited_game_warnings(self):
        output = (
            "game/Step 1/prologue5b.rpy:3193 Could not evaluate 'waiter' in the who part of a say statement.\n"
            "game/tl/ukrainian/Step 1/prologue5b.rpy:4297 Could not evaluate 'waiter' in the who part of a say statement.\n"
            "game/tl/ukrainian/fonts.rpy:1 New syntax problem\n"
        )
        self.assertEqual(P.new_tl_lint_lines(output),
                         ["game/tl/ukrainian/fonts.rpy:1 New syntax problem"])

    def test_unrpyc_uses_closed_stdin_and_configured_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / "source/game"
            source.mkdir(parents=True)
            (source / "script.rpyc").write_bytes(b"compiled")
            tool = root / "unrpyc.py"
            tool.write_text("", encoding="utf-8")
            cfg = {
                "game_dir": root / "source",
                "workspace": root / "workspace",
                "unrpyc": tool,
                "renpy_timeout": 11,
            }

            def fake_unrpyc(command, **_kwargs):
                Path(command[-1]).with_suffix(".rpy").write_text(
                    "label start:\n", encoding="utf-8")
                return None

            with mock.patch.object(P, "sdk_python", return_value="python"), \
                    mock.patch.object(P.subprocess, "run", side_effect=fake_unrpyc) as run:
                P.cmd_extract(cfg, type("Args", (), {"force": False})())
            self.assertEqual(run.call_args.kwargs["stdin"], P.subprocess.DEVNULL)
            self.assertEqual(run.call_args.kwargs["timeout"], 11)

    def test_extract_force_cleans_old_scripts_and_preserves_tl(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / "source/game"
            source.mkdir(parents=True)
            (source / "script.rpyc").write_bytes(b"new compiled")
            dest = root / "workspace/game"
            (dest / "tl/ukrainian").mkdir(parents=True)
            preserved = dest / "tl/ukrainian/manual.rpy"
            preserved.write_text("manual", encoding="utf-8")
            (dest / "script.rpy").write_text("old script", encoding="utf-8")
            (dest / "stale.rpy").write_text("stale", encoding="utf-8")
            tool = root / "unrpyc.py"
            tool.write_text("", encoding="utf-8")
            cfg = {
                "game_dir": root / "source",
                "workspace": root / "workspace",
                "unrpyc": tool,
            }

            def fake_unrpyc(command, **_kwargs):
                Path(command[-1]).with_suffix(".rpy").write_text(
                    "new script", encoding="utf-8")
                return None

            with mock.patch.object(P, "sdk_python", return_value="python"), \
                    mock.patch.object(P.subprocess, "run", side_effect=fake_unrpyc) as run:
                P.cmd_extract(cfg, type("Args", (), {"force": True})())

            self.assertEqual(run.call_count, 1)
            self.assertEqual((dest / "script.rpy").read_text(encoding="utf-8"), "new script")
            self.assertFalse((dest / "stale.rpy").exists())
            self.assertEqual(preserved.read_text(encoding="utf-8"), "manual")

    def test_extract_rpa_does_not_overwrite_translations(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            archive = root / "patch.rpa"
            make_rpa(archive, {
                "tl/ukrainian/script.rpy": b"archive translation",
                "script.rpy": b"game script",
            })
            dest = root / "workspace/game"
            translated = dest / "tl/ukrainian/script.rpy"
            translated.parent.mkdir(parents=True)
            translated.write_bytes(b"manual translation")

            count = P.extract_rpa(archive, dest)

            self.assertEqual(count, 1)
            self.assertEqual(translated.read_bytes(), b"manual translation")
            self.assertEqual((dest / "script.rpy").read_bytes(), b"game script")

    def test_write_atomic_retries_permission_error(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "output.txt"
            replace = P.os.replace
            attempts = []

            def replace_with_retries(source, destination):
                attempts.append((source, destination))
                if len(attempts) < 3:
                    raise PermissionError("busy")
                return replace(source, destination)

            with mock.patch.object(P.os, "replace", side_effect=replace_with_retries), \
                    mock.patch.object(P.time, "sleep") as sleep, \
                    mock.patch.object(P.os, "fsync", wraps=P.os.fsync) as fsync:
                P.write_atomic(target, "complete")
            self.assertEqual(target.read_text(encoding="utf-8"), "complete")
            self.assertEqual(len(attempts), 3)
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual([call.args for call in sleep.call_args_list], [(0.2,), (0.2,)])
            fsync.assert_called_once()

    def test_save_cache_reads_only_trailing_byte(self):
        with tempfile.TemporaryDirectory() as d:
            cache_path = Path(d) / "cache.jsonl"
            cache_path.write_bytes(b'{"key":"torn"')
            with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("full read")):
                P.save_cache(cache_path, [("new-key", "uk")], "fp")
            rows = cache_path.read_bytes().splitlines()
            self.assertEqual(json.loads(rows[-1]),
                             {"key": "new-key", "uk": "uk", "fp": "fp"})
            self.assertEqual(rows[0], b'{"key":"torn"')

    def test_cache_fingerprint_invalidates_old_entries(self):
        cfg = {"llm": {"base_url": "http://localhost/v1", "model": "model-a"}}
        fingerprint = P.cache_fingerprint(cfg, "{}")
        self.assertEqual(fingerprint, P.cache_fingerprint(cfg, "{}"))
        changed_glossary = P.cache_fingerprint(cfg, '{"name": "new"}')
        changed_model = P.cache_fingerprint(
            {"llm": {"base_url": "http://localhost/v1", "model": "model-b"}}, "{}")
        with mock.patch.object(P, "SYSTEM", P.SYSTEM + "\nAdditional prompt rule."):
            changed_prompt = P.cache_fingerprint(cfg, "{}")
        self.assertNotEqual(fingerprint, changed_glossary)
        self.assertNotEqual(fingerprint, changed_model)
        self.assertNotEqual(fingerprint, changed_prompt)

        with tempfile.TemporaryDirectory() as d:
            cache_path = Path(d) / "cache.jsonl"
            cache_path.write_text('{"key":"line-key","uk":"legacy"}\n', encoding="utf-8")
            self.assertEqual(P.load_cache(cache_path), {})
            P.save_cache(cache_path, [("line-key", "cached")], fingerprint)
            cache = P.load_cache(cache_path)
            self.assertEqual(cache[(fingerprint, "line-key")], "cached")
            self.assertNotIn((changed_glossary, "line-key"), cache)

    def test_cached_translation_is_revalidated_before_use(self):
        source_text = (
            'translate ukrainian start:\n\n'
            '    # e "You imagined it."\n'
            '    e ""\n'
        )
        corrected = "{ukg=ти уявив|ти уявила|ти уявили}."
        cases = (
            # An added interpolation is a hard error and must be retranslated.
            ("Ти уявив це [name].", 1),
            # Gender heuristics are warnings, so a cached row remains usable.
            ("Ти уявив це.", 0),
            ("Ти просто йдеш.", 0),
        )
        for cached, expected_calls in cases:
            with self.subTest(cached=cached), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                tl = root / "game/tl/ukrainian"
                tl.mkdir(parents=True)
                path = tl / "script.rpy"
                path.write_text(source_text, encoding="utf-8")
                cfg = {
                    "workspace": root,
                    "cache": root / "cache.jsonl",
                    "glossary": root / "glossary.json",
                    "retries": 1,
                    "llm": {"base_url": "http://localhost/v1", "model": "m"},
                }
                item = P.parse(source_text)[1][0]
                file_glossary = "{}\nCurrent script file: script.rpy"
                fingerprint = P.cache_fingerprint(cfg, file_glossary)
                P.save_cache(cfg["cache"], [(item.key, cached)], fingerprint)
                args = type("Args", (), {
                    "limit": None, "only": None, "force": False,
                })()
                with mock.patch.object(P, "ask_llm", return_value={"0": corrected}) as ask:
                    P.cmd_translate(cfg, args)
                self.assertEqual(ask.call_count, expected_calls)
                self.assertIn(corrected if expected_calls else cached,
                              P.parse(path.read_text(encoding="utf-8"))[1][0].current)

    def test_manual_override_rewrites_rpy_without_llm(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            source_text = (
                'translate ukrainian start:\n\n'
                '    # e "Hello"\n'
                '    e "Старий"\n'
            )
            path.write_text(source_text, encoding="utf-8")
            item = P.parse(source_text)[1][0]
            cache_dir = root / "cache"
            P.append_manual(cache_dir / "manual.jsonl",
                            [{"key": item.key, "uk": "Привіт"}])
            cfg = {
                "workspace": root, "cache": cache_dir / "translations.jsonl",
                "glossary": root / "glossary.json",
                "llm": {"base_url": "http://localhost/v1", "model": "m"},
            }
            args = type("Args", (), {"limit": None, "only": None, "force": False})()
            with mock.patch.object(P, "ask_llm") as ask:
                P.cmd_translate(cfg, args)
            ask.assert_not_called()
            current = P.parse(path.read_text(encoding="utf-8"))[1][0].current
            self.assertEqual(current, "Привіт")

    def test_manual_override_skips_heuristic_validation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            source_text = (
                'translate ukrainian start:\n\n'
                '    # e "You imagined it."\n'
                '    e ""\n'
            )
            path.write_text(source_text, encoding="utf-8")
            item = P.parse(source_text)[1][0]
            cache_dir = root / "cache"
            P.append_manual(cache_dir / "manual.jsonl",
                            [{"key": item.key, "uk": "Ти уявив…"}])
            cfg = {
                "workspace": root, "cache": cache_dir / "translations.jsonl",
                "glossary": root / "glossary.json",
                "llm": {"base_url": "http://localhost/v1", "model": "m"},
            }
            args = type("Args", (), {"limit": None, "only": None, "force": False})()
            with mock.patch.object(P, "ask_llm") as ask:
                P.cmd_translate(cfg, args)
            ask.assert_not_called()
            current = P.parse(path.read_text(encoding="utf-8"))[1][0].current
            self.assertEqual(current, "Ти уявив…")

    def test_invalid_manual_override_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            source_text = (
                'translate ukrainian start:\n\n'
                '    # e "Hello [name]"\n'
                '    e ""\n'
            )
            path.write_text(source_text, encoding="utf-8")
            item = P.parse(source_text)[1][0]
            cache_dir = root / "cache"
            P.append_manual(cache_dir / "manual.jsonl",
                            [{"key": item.key, "uk": "Привіт"}])
            cfg = {
                "workspace": root, "cache": cache_dir / "translations.jsonl",
                "glossary": root / "glossary.json",
                "llm": {"base_url": "http://localhost/v1", "model": "m"},
            }
            args = type("Args", (), {"limit": None, "only": None, "force": False})()
            with mock.patch.object(P, "ask_llm", return_value={"0": "Привіт [name]"}) as ask:
                P.cmd_translate(cfg, args)
            ask.assert_called_once()
            current = P.parse(path.read_text(encoding="utf-8"))[1][0].current
            self.assertEqual(current, "Привіт [name]")

    def test_import_review_appends_valid_and_rejects_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            source_text = (
                'translate ukrainian first:\n\n'
                '    # e "Hello"\n'
                '    e ""\n\n'
                'translate ukrainian second:\n\n'
                '    # e "Hello [name]"\n'
                '    e ""\n'
            )
            path.write_text(source_text, encoding="utf-8")
            items = P.parse(source_text)[1]
            tsv = root / "review.tsv"
            tsv.write_text(
                "key\tuk\n" + items[0].key + "\tПривіт\n"
                + items[1].key + "\tБез змінної\n", encoding="utf-8")
            cfg = {"workspace": root, "cache": root / "cache/translations.jsonl",
                   "glossary": root / "glossary.json"}
            args = type("Args", (), {"file": str(tsv), "only": None})()
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.cmd_import_review(cfg, args)
            self.assertIn("imported=1 rejected=1", output.getvalue())
            manual = P.load_manual(root / "cache/manual.jsonl")
            self.assertEqual(manual, {items[0].key: "Привіт"})

    def test_import_review_manual_trusts_heuristics(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            source_text = (
                'translate ukrainian first:\n\n'
                '    # e "You imagined it."\n'
                '    e "Ти уявив…"\n\n'
                'translate ukrainian second:\n\n'
                '    # e "Hello [name]"\n'
                '    e ""\n'
            )
            path.write_text(source_text, encoding="utf-8")
            items = P.parse(source_text)[1]
            cfg = {"workspace": root, "cache": root / "cache/translations.jsonl",
                   "glossary": root / "glossary.json"}
            valid_tsv = root / "valid.tsv"
            valid_tsv.write_text(
                "key\tuk\n" + items[0].key + "\tТи уявив…\n", encoding="utf-8")
            args = type("Args", (), {"file": str(valid_tsv), "only": None})()
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.cmd_import_review(cfg, args)
            self.assertIn("imported=1 rejected=0", output.getvalue())
            manual_path = root / "cache/manual.jsonl"
            self.assertEqual(P.load_manual(manual_path),
                             {items[0].key: "Ти уявив…"})

            invalid_tsv = root / "invalid.tsv"
            invalid_tsv.write_text(
                "key\tuk\n" + items[1].key + "\tБез змінної\n", encoding="utf-8")
            args = type("Args", (), {"file": str(invalid_tsv), "only": None})()
            output = io.StringIO()
            with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as raised:
                P.cmd_import_review(cfg, args)
            self.assertEqual(raised.exception.code, 2)
            self.assertIn("imported=0 rejected=1", output.getvalue())
            self.assertEqual(P.load_manual(manual_path),
                             {items[0].key: "Ти уявив…"})

    def test_apply_manual_jsonl_rewrites_workspace_idempotently(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            source_text = (
                'translate ukrainian first:\n\n'
                '    # e "Hello"\n'
                '    e "Старе"\n\n'
                'translate ukrainian second:\n\n'
                '    # e "Hello [name]"\n'
                '    e ""\n'
            )
            path.write_text(source_text, encoding="utf-8")
            first = P.parse(source_text)[1][0]
            manual_path = root / "cache/manual.jsonl"
            P.append_manual(manual_path, [
                {"key": first.key, "uk": "Старий варіант"},
                {"key": first.key, "uk": "Привіт"},
            ])
            cfg = {"workspace": root, "cache": root / "cache/translations.jsonl",
                   "glossary": root / "glossary.json"}
            args = type("Args", (), {"file": None, "only": None})()
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.cmd_apply(cfg, args)
            self.assertIn("manual=1, файлів=1, рядків=1", output.getvalue())
            self.assertEqual(P.parse(path.read_text(encoding="utf-8"))[1][0].current,
                             "Привіт")
            text_after = path.read_text(encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.cmd_apply(cfg, args)
            self.assertIn("manual=1, файлів=0, рядків=0", output.getvalue())
            self.assertEqual(path.read_text(encoding="utf-8"), text_after)

    def test_apply_tsv_imports_valid_rows_and_skips_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            source_text = (
                'translate ukrainian first:\n\n'
                '    # e "Hello"\n'
                '    e ""\n\n'
                'translate ukrainian second:\n\n'
                '    # e "Hello [name]"\n'
                '    e ""\n'
            )
            path.write_text(source_text, encoding="utf-8")
            items = P.parse(source_text)[1]
            tsv = root / "review.tsv"
            tsv.write_text(
                "key\tuk\n" + items[0].key + "\tПривіт\n"
                + items[1].key + "\tБез змінної\n", encoding="utf-8")
            cfg = {"workspace": root, "cache": root / "cache/translations.jsonl",
                   "glossary": root / "glossary.json"}
            args = type("Args", (), {"file": str(tsv), "only": None})()
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.cmd_apply(cfg, args)
            self.assertIn("imported=1 rejected=1", output.getvalue())
            self.assertIn("файлів=1, рядків=1", output.getvalue())
            self.assertEqual(P.load_manual(root / "cache/manual.jsonl"),
                             {items[0].key: "Привіт"})
            parsed = P.parse(path.read_text(encoding="utf-8"))[1]
            self.assertEqual((parsed[0].current, parsed[1].current), ("Привіт", ""))
            self.assertIs(P.COMMANDS["apply"], P.cmd_apply)

    def test_review_exports_source_and_translation_by_key(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            source_text = (
                'translate ukrainian start:\n\n'
                '    # e "Hello"\n'
                '    e ""\n'
            )
            path.write_text(source_text, encoding="utf-8")
            item = P.parse(source_text)[1][0]
            cache = root / "cache/translations.jsonl"
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps(
                {"key": item.key, "uk": "Привіт", "fp": "unknown"},
                ensure_ascii=False) + "\n", encoding="utf-8")
            output = root / "logs/review.tsv"
            cfg = {"workspace": root, "cache": cache,
                   "glossary": root / "glossary.json"}
            args = type("Args", (), {
                "only": None, "out": str(output), "config": None,
            })()
            with mock.patch.object(P, "review_config_candidates", return_value=[]):
                P.cmd_review(cfg, args)
            with open(output, encoding="utf-8", newline="") as f:
                rows = list(P.csv.DictReader(f, delimiter="\t"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["key"], item.key)
            self.assertEqual(rows[0]["en"], "Hello")
            self.assertEqual(rows[0]["uk"], "Привіт")

    def test_review_resolves_profile_config_and_lore_fingerprint(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            profile = root / "profile"
            tl = profile / "workspace/game/tl/ukrainian"
            tl.mkdir(parents=True)
            source_text = (
                'translate ukrainian start:\n\n'
                '    # e "Hello"\n'
                '    e ""\n'
            )
            (tl / "script.rpy").write_text(source_text, encoding="utf-8")
            item = P.parse(source_text)[1][0]
            glossary_text = "{}\n"
            lore_text = '{"characters": {"Z": {"uk": "Затон"}}}\n'
            P.write_atomic(profile / "glossary.json", glossary_text)
            P.write_atomic(profile / "lore.json", lore_text)
            config_path = profile / "config.json"
            P.write_atomic(config_path, json.dumps({
                "workspace": "workspace",
                "cache": "cache/translations.jsonl",
                "glossary": "glossary.json",
                "lore": "lore.json",
                "llm": {"base_url": "http://localhost/v1", "model": "review-model"},
            }))
            cfg = P.load_config(config_path)
            fingerprint = P.cache_fingerprint(
                cfg, glossary_text + "\nCurrent script file: script.rpy", lore_text)
            P.save_cache(cfg["cache"], [(item.key, "Привіт")], fingerprint)
            output = root / "review.tsv"
            args = type("Args", (), {
                "only": None, "out": str(output), "config": str(config_path),
            })()
            P.cmd_review(cfg, args)
            with open(output, encoding="utf-8", newline="") as f:
                rows = list(P.csv.DictReader(f, delimiter="\t"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["model"], "review-model")
            self.assertEqual(rows[0]["config"], "config.json")

    def test_speaker_genders_reads_json_part(self):
        glossary = '{"speaker_gender": {"m": ["Z"], "f": ["S"]}}\nCurrent script file: x.rpy'
        self.assertEqual(P.speaker_genders(glossary), {"Z": "m", "S": "f"})

    def test_speaker_genders_returns_empty_for_invalid_glossary(self):
        for glossary in ("{}", "не json", '{"speaker_gender": 5}'):
            with self.subTest(glossary=glossary):
                self.assertEqual(P.speaker_genders(glossary), {})

    def test_translate_batch_adds_speaker_gender_to_payload(self):
        items = [
            P.Item("z", "Hello", "Z", 0, (0, 0), ""),
            P.Item("x", "Goodbye", "X", 1, (0, 0), ""),
        ]
        glossary = '{"speaker_gender": {"m": ["Z"]}}\nCurrent script file: x.rpy'
        context = [{"speaker": "S", "en": "Context"}]
        payloads = []

        def fake_ask(_cfg, _glossary, payload, **kwargs):
            payloads.append(payload)
            return {row["id"]: "Привіт" for row in payload["lines"]}

        with mock.patch.object(P, "ask_llm", side_effect=fake_ask), \
                mock.patch.object(P, "restore", side_effect=lambda translated, *_args: translated):
            P.translate_batch({}, glossary, items, context, 1, [])
            P.translate_batch({}, "{}", [items[1]], [], 1, [])
        self.assertEqual(len(payloads), 2)
        rows = payloads[0]["lines"]
        self.assertEqual(rows[0]["gender"], "m")
        self.assertNotIn("gender", rows[1])
        self.assertIs(payloads[0]["context"], context)
        self.assertNotIn("gender", payloads[1]["lines"][0])

    def test_ask_llm_speaker_gender_system_rule(self):
        translated = {"translations": [{"id": "0", "uk": "Привіт"}]}
        response = json.dumps({"choices": [{"message": {"content": json.dumps(translated)}}]}).encode("utf-8")
        opener = mock.Mock()
        opener.open.side_effect = [io.BytesIO(response), io.BytesIO(response)]
        cfg = {"retries": 1, "llm": {
            "base_url": "http://local/v1", "model": "m", "json_schema": False,
        }}
        glossary = '{"speaker_gender": {"m": ["Z"]}}\nCurrent script file: x.rpy'
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P, "_last_request", 0.0):
            P.ask_llm(cfg, glossary, {"lines": [{"id": "0"}]})
            P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        bodies = [json.loads(call.args[0].data.decode("utf-8"))
                  for call in opener.open.call_args_list]
        self.assertIn("Speaker gender:", bodies[0]["messages"][0]["content"])
        self.assertNotIn("Speaker gender:", bodies[1]["messages"][0]["content"])

    def test_translate_batch_catches_index_error_from_ask_llm(self):
        class Item:
            key = "k"
            speaker = None
            source = "OK!"
        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=IndexError("list index out of range")), \
                mock.patch.object(P, "_prepare_expression_literals", return_value=({}, {})):
            result = P.translate_batch({}, "", [Item()], [], 1, failures)
        self.assertEqual(result, {})
        self.assertEqual(len(failures), 1)

    def test_translate_batch_rejects_zero_retries(self):
        item = P.Item("key", "Hello", "narrator", 0, (0, 5), "")
        with self.assertRaisesRegex(ValueError, "retries"):
            P.translate_batch({}, "", [item], [], 0, [])

    def test_translate_batch_retry_includes_rejection_note(self):
        items = [
            P.Item("bad", "You imagined.", "narrator", 0, (0, 0), ""),
            P.Item("good", "They walked.", "narrator", 1, (0, 0), ""),
        ]
        payloads = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            payloads.append(payload)
            if len(payloads) == 1:
                return {"0": "Ти уявив {oops", "1": "Він йшов."}
            return {"0": "Ти {ukg=уявив|уявила|уявили}."}

        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch({}, "", items, [], 2, [])
        self.assertEqual(len(payloads), 2)
        self.assertNotIn("note", payloads[0]["lines"][0])
        self.assertNotIn("note", payloads[0]["lines"][1])
        self.assertEqual(len(payloads[1]["lines"]), 1)
        self.assertIn("зайві дужки", payloads[1]["lines"][0]["note"])
        self.assertEqual(result["good"], "Він йшов.")

    def test_equal_ukg_forms_are_collapsed(self):
        source = "You lived."
        tag = "{ukg=живеш|живеш|живеш}"
        self.assertEqual(P.restore(tag, source, []), "живеш")
        self.assertEqual(P.line_errors(source, tag), [])
        collapsed = P.restore("Ти {ukg=йшов|йшов|йшов}.", "You walked.", [])
        self.assertEqual(collapsed, "Ти йшов.")
        self.assertEqual(P.line_hard_errors("You walked.", collapsed), [])
        different = "{ukg=бачив|бачила|бачило}"
        self.assertEqual(P.restore(different, "You saw.", []), different)

    def test_conditional_tag_order_and_gluing_are_validated(self):
        source = "{if=flag}Yes {else}No {/else}friend"
        reordered = "{else}No {/else}friend{if=flag}Yes "
        glued = "{if=flag}Привіт{else}Пока {/else}друже"
        self.assertTrue(any("змінено порядок умовних тегів" in error
                            for error in P.line_errors(source, reordered, manual=True)))
        self.assertTrue(any("злиплися слова" in error
                            for error in P.line_errors(source, glued, manual=True)))

    def test_conditional_branches_may_have_ukrainian_affixes(self):
        valid = (
            "{if=flag}Mrs.{else}Mr.{/else}",
            "{if=flag}пані{else}пана{/else}",
            "{if=flag}detective{else}lawyer{/else}'s",
            "{if=flag}детектив{else}юрист{/else}а",
            "most {if=flag}impressive{else}important{/else} things",
            "най{if=flag}більш вражаючих{else}важливіших{/else} речей",
        )
        for text in valid:
            with self.subTest(text=text):
                self.assertFalse(P.new_conditional_gluing(text, text))
        self.assertTrue(P.new_conditional_gluing(
            "{if=flag}Yes {else}No {/else}friend",
            "{if=flag}Привіт{else}Пока {/else}друже"))

    def test_conditional_gluing_compares_source_boundaries(self):
        valid_pairs = (
            # An empty branch may be followed directly by the next word.
            ("a jacket{else}a matching set{/else} in",
             "куртка{else}{/else}підходящі в"),
            # Ukrainian possessive affixes are not glued English words.
            ("detective{else}lawyer{/else}'s",
             "детектив{else}юрист{/else}а"),
            # «най» is a prefix, not a separate word before the conditional.
            ("most {if=flag}impressive{else}important{/else} things",
             "най{if=flag}більш вражаючих{else}важливіших{/else} речей"),
        )
        for source, current in valid_pairs:
            with self.subTest(current=current):
                self.assertFalse(P.new_conditional_gluing(source, current))
        self.assertTrue(P.new_conditional_gluing(
            "He could carry {if=flag}drink{/if} with his hand {if=flag}hands{/if}",
            "Він міг би нести {if=flag}напої{/if}своїми {if=flag}руками{/if}"))

    def test_translate_failure_reports_file_line_and_exits_nonzero(self):
        from types import SimpleNamespace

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

            def fail_batch(_cfg, _glossary, batch, _context, _retries, failures):
                failures.append((batch[0], "test failure"))
                return {}

            output = io.StringIO()
            with mock.patch.object(P, "translate_batch", side_effect=fail_batch), \
                    contextlib.redirect_stdout(output):
                with self.assertRaises(SystemExit) as exc:
                    P.cmd_translate(cfg, args)
            self.assertEqual(exc.exception.code, 2)
            self.assertIn("script.rpy:4", output.getvalue())
            self.assertIn("key=start:0:", output.getvalue())

    def test_completed_batch_is_written_before_a_later_failure(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            path.write_text(
                'translate ukrainian start:\n\n'
                '    # e "First"\n    e ""\n\n'
                '    # e "Second"\n    e ""\n', encoding="utf-8")
            cfg = {
                "workspace": root, "cache": root / "cache.jsonl",
                "glossary": root / "glossary.json", "batch_size": 1, "retries": 1,
                "llm": {"base_url": "http://localhost/v1", "model": "m"},
            }
            args = type("Args", (), {"limit": None, "only": None, "force": False})()
            calls = []

            def fake_batch(_cfg, _glossary, batch, _context, _retries, _failures):
                calls.append(batch[0].key)
                if len(calls) == 1:
                    return {batch[0].key: "Перший"}
                raise SystemExit(2)

            with mock.patch.object(P, "translate_batch", side_effect=fake_batch):
                with self.assertRaises(SystemExit):
                    P.cmd_translate(cfg, args)
            items = P.parse(path.read_text(encoding="utf-8"))[1]
            self.assertEqual([item.current for item in items], ["Перший", ""])
            self.assertEqual(len(calls), 2)

    def test_protect_literal_closing_brackets(self):
        for source in ("A lone ] bracket", "{{literal}}", "{{x}"):
            with self.subTest(source=source):
                masked, tokens = P.protect(source)
                self.assertEqual(P.restore(masked, source, tokens), source)

    def test_protect_strftime_directives(self):
        source = "%A %B %a %b"
        masked, tokens = P.protect(source)
        self.assertEqual([token for _, token in tokens], ["%A", "%B", "%a", "%b"])
        self.assertEqual(P.restore(masked, source, tokens), source)

    def test_translate_batch_does_not_split_small_remainder(self):
        items = [
            P.Item("0", "Good 0", "narrator", 0, (0, 0), ""),
            P.Item("1", "Bad 1", "narrator", 1, (0, 0), ""),
            P.Item("2", "Good 2", "narrator", 2, (0, 0), ""),
        ]

        def fake_ask(_cfg, _glossary, payload, **kwargs):
            return {row["id"]: ("bad" if row["en"].startswith("Bad") else "добре")
                    for row in payload["lines"]}

        def fake_restore(translated, *_args):
            if translated == "bad":
                raise ValueError("rejected translation")
            return translated

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask) as ask, \
                mock.patch.object(P, "restore", side_effect=fake_restore):
            result = P.translate_batch({}, "", items, [], 1, failures)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0][0].key, "1")
        self.assertIn("rejected translation", failures[0][1])
        self.assertEqual(set(result), {"0", "2"})

    def test_translate_batch_splits_systematic_failure(self):
        items = [
            P.Item(str(i), "Bad %d" % i, "narrator", i, (0, 0), "")
            for i in range(4)
        ]

        def fake_ask(_cfg, _glossary, payload, **kwargs):
            if len(payload["lines"]) > 2:
                raise ValueError("count mismatch")
            return {row["id"]: "добре" for row in payload["lines"]}

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask) as ask, \
                mock.patch.object(P, "restore", side_effect=lambda translated, *_args: translated):
            result = P.translate_batch({}, "", items, [], 1, failures)
        self.assertGreater(ask.call_count, 1)
        self.assertEqual(set(result), {"0", "1", "2", "3"})
        self.assertEqual(failures, [])

    def test_translate_batch_line_rejections_do_not_split(self):
        items = [
            P.Item(str(i), ("Bad %d" % i if i < 3 else "Good %d" % i),
                   "narrator", i, (0, 0), "")
            for i in range(4)
        ]

        def fake_ask(_cfg, _glossary, payload, **kwargs):
            return {row["id"]: ("bad" if row["en"].startswith("Bad") else "добре")
                    for row in payload["lines"]}

        def fake_restore(translated, *_args):
            if translated == "bad":
                raise ValueError("rejected translation")
            return translated

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask) as ask, \
                mock.patch.object(P, "restore", side_effect=fake_restore):
            result = P.translate_batch({}, "", items, [], 1, failures)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(len(failures), 3)
        self.assertEqual({item.key for item, _why in failures}, {"0", "1", "2"})
        self.assertEqual(result, {"3": "добре"})

    def test_translate_batch_single_failure_does_not_recurse(self):
        item = P.Item("0", "Bad 0", "narrator", 0, (0, 0), "")
        failures = []
        with mock.patch.object(P, "ask_llm", return_value={"0": "bad"}) as ask, \
                mock.patch.object(P, "restore", side_effect=ValueError("rejected translation")):
            result = P.translate_batch({}, "", [item], [], 1, failures)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(result, {})
        self.assertEqual(len(failures), 1)
        self.assertIn("rejected translation", failures[0][1])

    def test_ask_llm_daily_quota_fails_without_sleep(self):
        for body in ("Generate content requests per day limit exceeded",
                     "Generate content requests PerDay limit exceeded"):
            with self.subTest(body=body):
                error = P.urllib.error.HTTPError(
                    "http://local", 429, "limited", {}, io.BytesIO(body.encode("utf-8")))
                opener = mock.Mock()
                opener.open.side_effect = error
                cfg = {"retries": 3, "llm": {
                    "base_url": "http://local/v1", "model": "m", "json_schema": False,
                    "rate_limit_retries": 3,
                }}
                with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                        mock.patch.object(P.time, "sleep") as sleep:
                    with self.assertRaises(SystemExit) as exc:
                        P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
                self.assertIn("денна квота API вичерпана", str(exc.exception))
                opener.open.assert_called_once()
                sleep.assert_not_called()

    def test_ask_llm_minute_quota_keeps_retry_path(self):
        translated = {"translations": [{"id": "0", "uk": "Привіт"}]}
        response = json.dumps({"choices": [{"message": {"content": json.dumps(translated)}}]}).encode("utf-8")
        error = P.urllib.error.HTTPError(
            "http://local", 429, "limited", {},
            io.BytesIO(b"exceeded your current quota; please retry in 30s"))
        opener = mock.Mock()
        opener.open.side_effect = [error, io.BytesIO(response)]
        cfg = {"retries": 1, "llm": {
            "base_url": "http://local/v1", "model": "m", "json_schema": False,
            "rate_limit_retries": 1, "rate_limit_wait": 30,
        }}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep") as sleep, \
                mock.patch.object(P, "_last_request", 0.0), \
                contextlib.redirect_stdout(io.StringIO()):
            result = P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        self.assertEqual(result, {"0": "Привіт"})
        self.assertEqual(opener.open.call_count, 2)
        sleep.assert_called_once_with(30.0)

    def test_ask_llm_retries_transient_http_error(self):
        translated = {"translations": [{"id": "0", "uk": "Вітаю"}]}
        response_body = json.dumps({
            "choices": [{"message": {"content": json.dumps(translated)}}]
        }).encode("utf-8")
        opener = mock.Mock()
        opener.open.side_effect = [
            P.urllib.error.HTTPError("http://local", 503, "busy", {}, io.BytesIO(b"busy")),
            io.BytesIO(response_body),
        ]
        cfg = {"retries": 2, "llm": {"base_url": "http://local/v1", "model": "m",
                                     "json_schema": False}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep") as sleep:
            self.assertEqual(P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]}),
                             {"0": "Вітаю"})
        self.assertEqual(opener.open.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_ask_llm_retries_network_error(self):
        translated = {"translations": [{"id": "0", "uk": "Вітаю"}]}
        response_body = json.dumps({
            "choices": [{"message": {"content": json.dumps(translated)}}]
        }).encode("utf-8")
        opener = mock.Mock()
        opener.open.side_effect = [
            P.urllib.error.URLError("temporary disconnect"),
            io.BytesIO(response_body),
        ]
        cfg = {"retries": 2, "llm": {"base_url": "http://local/v1", "model": "m",
                                     "json_schema": False}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep"):
            self.assertEqual(P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]}),
                             {"0": "Вітаю"})
        self.assertEqual(opener.open.call_count, 2)

    def test_ask_llm_retries_incomplete_read(self):
        translated = {"translations": [{"id": "0", "uk": "Вітаю"}]}
        response_body = json.dumps({
            "choices": [{"message": {"content": json.dumps(translated)}}]
        }).encode("utf-8")
        opener = mock.Mock()
        opener.open.side_effect = [
            P.http.client.IncompleteRead(b"partial", 100),
            io.BytesIO(response_body),
        ]
        cfg = {"retries": 2, "llm": {"base_url": "http://local/v1", "model": "m",
                                     "json_schema": False}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep"):
            self.assertEqual(P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]}),
                             {"0": "Вітаю"})
        self.assertEqual(opener.open.call_count, 2)

    def test_ask_llm_does_not_retry_client_error(self):
        opener = mock.Mock()
        opener.open.side_effect = P.urllib.error.HTTPError(
            "http://local", 400, "bad request", {}, io.BytesIO(b"bad request"))
        cfg = {"retries": 3, "llm": {"base_url": "http://local/v1", "model": "m",
                                 "json_schema": False}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep") as sleep:
            with self.assertRaises(SystemExit):
                P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        self.assertEqual(opener.open.call_count, 1)
        sleep.assert_not_called()

    def test_tags_nest_supports_plain_and_validates_it(self):
        source = "{b}Bold {plain}plain{/plain} bold{/b}"
        valid = "{b}Жирний {plain}звичайний{/plain} жирний{/b}"
        broken = "{b}Жирний {plain}звичайний{/b}"
        self.assertTrue(P.tags_nest(source))
        self.assertEqual(P.line_errors(source, valid, {}, "e", manual=True), [])
        self.assertTrue(any("теги/змінні не збігаються" in error
                            for error in P.line_errors(source, broken, {}, "e", manual=True)))

    def test_restore_var_demasking(self):
        source = ("Well, either way, that meant every one of you would be going to the dance hall. "
                  "[qiu.nickname]'s parents had already promised to drive you. You couldn't miss it.")
        masked, tokens = P.protect(source)
        self.assertIn("[[VAR_0]]", masked)
        uk = ("Ну, в будь-якому разі, це означало, що всі ви підете до танцювальної зали. "
              "[qiu.nickname]'s батьки вже пообіцяли вас підвезти. Ви не могли це пропустити.")
        restored = P.restore(uk, source, tokens)
        self.assertIn("[qiu.nickname]", restored)
        with self.assertRaises(ValueError):
            P.restore(uk.replace("[qiu.nickname]", ""), source, tokens)
        with self.assertRaises(ValueError):
            P.restore(uk.replace("[qiu.nickname]", "[[VAR_0]] [[VAR_0]]"), source, tokens)

    def test_gender_restore(self):
        source = "On a moment you imagined, as if everything were..."
        _, tokens = P.protect(source)
        rejected = (
            "На мить ти уявив, як би все було…",
            "Ти знав, що це нормально; ти вже так робив, але Тамарак — ні.",
            "Ти ніколи не знав.",
        )
        for uk in rejected:
            with self.subTest(uk=uk):
                self.assertEqual(P.restore(uk, source, tokens), uk)
                self.assertEqual(P.line_hard_errors(source, uk), [])
                self.assertTrue(P.line_errors(source, uk))
        accepted = (
            "На мить {ukg=ти уявив|ти уявила|ти уявили}, як би все було…",
            "Ти просто йдеш поруч із ними.",
            "Коли ми були тут дуже давно, ти {ukg=сказав|сказала|сказали}, що є особлива річ",
        )
        for uk in accepted:
            with self.subTest(uk=uk):
                P.restore(uk, source, tokens)

    def test_untagged_gender(self):
        self.assertIsNone(P.untagged_gender("Ти вже знаєш"))
        self.assertEqual(P.untagged_gender("Ти вже так робив"), "робив")
        self.assertIsNone(P.untagged_gender("Ти знов тут?"))
        self.assertIsNone(P.untagged_gender("Ти інколи там."))
        self.assertIsNone(P.untagged_gender("Ти тепло вдягнений."))
        self.assertEqual(P.untagged_gender("Ти знов приїхав."), "приїхав")
        self.assertEqual(P.untagged_gender("Ти ніколи не знав."), "знав")
        self.assertEqual(P.untagged_gender("Ти ніколи не приїхав."), "приїхав")
        self.assertEqual(P.untagged_gender("Ти навколо бачив?"), "бачив")
        self.assertEqual(P.untagged_gender("Ти світло згадав."), "згадав")

    def test_slash_gender(self):
        source = "You walked."
        rejected = (
            "Ти просто йшов/йшла поруч із ними.",
            "На мить ти уявив/уявила… коли ти вперше сюди приїхав/приїхала…",
        )
        for uk in rejected:
            with self.subTest(uk=uk):
                self.assertIsNotNone(P.slash_gender(uk))
                self.assertTrue(any("через слеш" in error
                                    for error in P.line_errors(source, uk)))
                self.assertEqual(P.restore(uk, source, []), uk)
                self.assertEqual(P.line_hard_errors(source, uk), [])
        for uk in ("Так/ні", "він/вона"):
            with self.subTest(accepted=uk):
                self.assertIsNone(P.slash_gender(uk))
                self.assertEqual(P.line_errors(source, uk), [])
        self.assertEqual(P.slash_gender("Він рад/рада"), "рад/рада")

    def test_line_errors_manual_skips_heuristics_but_keeps_syntax(self):
        rows = (
            ("Thank you, Tamarack. You're a very grown-up girl.",
             "Ти дуже доросла дівчинка.", "tam"),
            ("You each walked one after another.", "Ви йшли один за одним.", "narrator"),
            ("This is between you.", "Це між вами.", "narrator"),
        )
        for source, current, speaker in rows:
            with self.subTest(current=current):
                self.assertTrue(P.line_errors(source, current, None, speaker))
                self.assertEqual(P.line_errors(source, current, None, speaker, manual=True), [])
        strict = (
            ("Hello [name]!", "Привіт!", "теги/змінні"),
            ("Hello {b}world{/b}!", "Привіт!", "теги/змінні"),
            ("You imagined it.", "{ukg=чол|жін}", "некоректний {ukg="),
        )
        for source, current, message in strict:
            with self.subTest(message=message, current=current):
                errors = P.line_errors(source, current, manual=True)
                self.assertTrue(any(message in error for error in errors), errors)

    def test_line_errors_rejects_text_that_breaks_the_rpy_literal(self):
        for manual in (False, True):
            for bad in ('Він сказав "привіт".', "один\nдва", "кінець\\", 'a\\\\"b'):
                self.assertTrue(P.line_errors("He said hi.", bad, {}, "e", manual=manual), bad)
            self.assertEqual(
                P.line_errors("He said hi.", 'Він сказав \\"привіт\\".', {}, "e", manual=manual), [])

    def test_untagged_gender_ignores_lookalike_words(self):
        for text in ("Ти знаєш, коли я прийду?", "Ти їдеш у Львів.", "Ти бачиш крила?",
                     "Ти біля школи.", "Ти пам’ятаєш, коли це було?", "Ти знаєш правила",
                     "Ти хочеш тепла", "Ти п'єш із горла"):
            self.assertIsNone(P.untagged_gender(text), text)
        self.assertEqual(P.untagged_gender("Ти, Сашо, пішов."), "пішов")
        self.assertEqual(P.untagged_gender("ТИ ПІШОВ!"), "ПІШОВ")
        self.assertEqual(P.untagged_gender("Ти знаєш, коли прийшов."), "прийшов")
        self.assertEqual(P.untagged_gender("Ти вже давно тут не був."), "був")
        self.assertEqual(P.untagged_gender("ти, мабуть, дуже втомлена."), "втомлена")

    def test_untagged_gender_real_clause_regressions(self):
        # These words look like past-tense forms, but the player is not their
        # subject (or the word is an adverbial participle/noun).
        for text in (
            "Хоча Тамарак і ти все ще не були членами клубу.",
            "Ось ти вже в Голден-Гроув, коли прийшла зима.",
            "Ти розгублено дивишся перед собою.",
            "О, ти хочеш запросити наших нових сусідів? Цю та Тамарак?",
            "Ти не підійдеш навіть на п'ять футів до дошки оголошень.",
            "Ти невдоволено тупаєш ніжкою.",
        ):
            with self.subTest(text=text):
                self.assertIsNone(P.untagged_gender(text), text)
        for text, expected in (
            ("Ти й уявити не міг, що тобі доведеться там спати.", "міг"),
            ("Може, тому ти ніколи й не хотів казати, що ми друзі.", "хотів"),
            ("Ти ніколи раніше не бачив його наживо.", "бачив"),
            ("Ти б ніколи не дозволила школі стати проблемою.", "дозволила"),
        ):
            with self.subTest(text=text):
                self.assertEqual(P.untagged_gender(text), expected)

    def test_untagged_gender_employee_in_reporting_clause(self):
        ukg = "{ukg=прошепотів|прошепотіла|прошепотіло}"
        rows = (
            ("\"{i}Psst, do you remember it{/i}?\" You whispered "
              "so the employee wouldn't hear.",
             "«{i}Пс, ти пам'ятаєш це{/i}?» — " + ukg +
             " ти, щоб працівник не почув."),
            ("\"{i}Psst, do you remember it, [opal.name!c]{/i}?\" You whispered "
              "so the employee wouldn't hear.",
             "«{i}Пс, ти пам'ятаєш це, [opal.name!c]{/i}?» — " + ukg +
             " ти, щоб працівник не почув."),
        )
        self.assertEqual(
            P.untagged_gender("— прошепотів ти, щоб працівник не почув."),
            "прошепотів",
        )
        for source, current in rows:
            with self.subTest(current=current):
                self.assertIsNone(P.untagged_gender(current))
                self.assertEqual(P.line_errors(source, current), [])
        self.assertEqual(
            P.untagged_gender("Ти прошепотів, щоб працівник не почув."),
            "прошепотів",
        )

    def test_untagged_gender_stops_at_pronouns_after_player(self):
        for text in (
            "{if=not p.is_wordless}Ти{else}Вони{/else} розмовляли й розмовляли.",
            "Але Даррен був навіть більшим невтішником, ніж ти. Він зітхав через ці нудні й занадто довгі дорослі вітання.",
            "Тамарак була куди прямолінійнішою, ніж ти. Вона прямо вказала на Цю.",
            "Він краще розв'язував суперечки, ніж ти. Він керував єдиним кафе у маленькому містечку.",
        ):
            self.assertIsNone(P.untagged_gender(text), text)

    def test_line_errors_normalizes_interpolation_tokens(self):
        source = "My [opal.term!l] said hi."
        current = "Моя [opal.term:ins] сказала привіт."
        self.assertEqual(P.line_errors(source, current, manual=True), [])

    def test_line_errors_still_rejects_lost_normalized_variable(self):
        source = "My [opal.term] said hi [p.name]."
        current = "Моя [opal.term] сказала привіт."
        errors = P.line_errors(source, current, manual=True)
        self.assertTrue(any("теги/змінні не збігаються" in error for error in errors), errors)

    def test_gemma100_real_pairs_accepted(self):
        rows = (
            (
                "a354a361",
                "That was another thing you had in common, you guessed.",
                "Це була ще одна спільна риса, на твою думку.",
            ),
            (
                "cf056133",
                "Too bad for him, and good for you! You could drink milk by the gallon if you wanted.",
                "Шкода для нього, і добре для тебе! Ти міг(-ла/-ло) пити молоко галонами, якби захотів(-ла/-ло).",
            ),
            (
                "48f554ba",
                "You'd just witnessed an incredible downside of being so well-known: everybody was aware of what you weren't supposed to be doing and could call you out on it.",
                "Ти щойно став(-ла/-ло) свідком неймовірного мінуса того, щоб бути таким відомим: усі знають, чого тобі не слід робити, і можуть вказати на це.",
            ),
            (
                "5db1c062",
                "Tamarack couldn't remain quiet any longer. You were honestly surprised she'd waited as long as she did.",
                "Тамарак більше не могла мовчати. Ти щиро здивувався(-лась/-лося), що вона чекала так довго.",
            ),
        )
        for key, source, current in rows:
            with self.subTest(key=key):
                self.assertEqual(P.line_errors(source, current, None, "narrator"), [])
                self.assertEqual(P.restore(current, source, [], None, "narrator"), current)

    def test_player_formal(self):
        source = ("You were simply walking alongside them. Your own two feet were your only way around the world. "
                  "Unless [opal.name!c] could drive you somewhere.")
        current = ("Ви просто йшли поруч із ними. Ваші власні дві ноги були єдиним способом пересуватися світом. "
                   "Хіба що [opal.name!c] міг би вас кудись відвезти.")
        self.assertEqual(P.player_formal(current, source, "narrator"), "ви")
        self.assertTrue(any("звертання «ви»" in error
                            for error in P.line_errors(source, current, speaker="narrator")))

        plural_source = ("Riding meant {if=s1end.using_wheels}you'd{else}someone could{/else} get into a heated building again sooner, "
                         "and pumping one or two legs as hard as {if=s1end.using_wheels}you three{else}they{/else} could protected "
                         "{if=s1end.using_wheels}yourselves{else}Tamarack and Qiu{/else} from turning into popsicles stuck on the side of the street.")
        plural_current = ("Їхати означало {if=s1end.using_wheels}ви б{else}хтось міг{/else} швидше потрапити в тепле приміщення, "
                          "і напружувати одну чи дві ноги так сильно, як {if=s1end.using_wheels}ви троє{else}вони{/else} могли, "
                          "захищало {if=s1end.using_wheels}вас{else}Тамарак і Цю{/else} від перетворення на бурульки, "
                          "що застрягли на узбіччі вулиці.")
        self.assertIsNone(P.player_formal(plural_current, plural_source, "narrator"))
        self.assertFalse(any("замість «ти»" in error
                             for error in P.line_errors(plural_source, plural_current, speaker="narrator")))

        for speaker in ("tam", None):
            with self.subTest(speaker=speaker):
                self.assertIsNone(P.player_formal("Ви йшли.", "You walked.", speaker))
                self.assertEqual(P.line_errors("You walked.", "Ви йшли.", speaker=speaker), [])
        self.assertIsNone(P.player_formal("Ви йшли.", "They walked.", "narrator"))
        self.assertEqual(P.line_errors("They walked.", "Ви йшли.", speaker="narrator"), [])

    def test_player_formal_restore(self):
        source = "For a moment, you imagined what it might have been like..."
        _, tokens = P.protect(source)
        current = "На мить ви уявили…"
        self.assertEqual(P.restore(current, source, tokens, speaker="narrator"), current)
        self.assertEqual(P.line_hard_errors(source, current, speaker="narrator"), [])
        self.assertTrue(any("звертання «ви»" in warning
                            for warning in P.line_errors(source, current, speaker="narrator")))

    def test_player_formal_plural_real_lines(self):
        rows = (
            (
                "You didn't get why she was that bothered. Neither of you said {i}when{/i} it'd happen.",
                "Тобі не було зрозуміло, чому вона так переймається. Жоден із вас не сказав{i}, коли це станеться{/i}.",
            ),
            (
                "Qiu tipped his own head back. He stared at the canopy your group walked under, and scooted{if=s1end.using_wheels and prologue.ride!='scooter'}, and also {if=prologue.ride!='bike'}skated{else}biked{/else}{/if} under.",
                "Цю закинув голову назад. Він дивився на навіс, під яким пройшла ваша група, і проїхав на самокаті{if=s1end.using_wheels and prologue.ride!='scooter'}, а також {if=prologue.ride!='bike'}поковзався{else}проїхав на велосипеді{/else}{/if} під ним.",
            ),
            (
                "Well, either way, that meant every one of you would be going to the dance hall. [qiu.nickname]'s parents had already promised to drive you. You couldn't miss it.",
                "Отже, так чи інакше, це означало, що всі ви підете до танцювального залу. Батьки [qiu.nickname] уже пообіцяли підвезти вас. Ви не могли це пропустити.",
            ),
        )
        for source, current in rows:
            with self.subTest(source=source[:45]):
                self.assertEqual(P.line_errors(source, current, None, "narrator"), [])

    def test_player_formal_var_plural_real_lines_1153_1657(self):
        rows = (
            (1153, "That was right. Qiu and you were already great friends.",
             "Це було правдою. Цю і ви вже були чудовими друзями."),
            (1657, "You and [opal.term!l] kept walking together up the stairs. In the hall, your paths parted ways.",
             "Ви та [opal.term!l] продовжували йти разом сходами. У залі ваші шляхи розійшлися."),
        )
        for line, source, current in rows:
            with self.subTest(line=line):
                self.assertIsNone(P.player_formal(current, source, "narrator"))
                self.assertEqual(P.line_errors(source, current, None, "narrator"), [])

    def test_player_formal_plural_fall_end1_real_lines(self):
        rows = (
            (
                "fall_end1_824b3bd6",
                "It wasn't unusual for three very different people to leave at the exact same time. Obviously, you'd be going the same way.",
                "Не було нічого незвичайного в тому, що троє дуже різних людей вирушили додому одночасно. Звісно, ви йшли тим самим шляхом.",
            ),
            (
                "fall_end1_c5f4e8f5",
                "It was one of those unusual afternoons where three very different people left at the exact same time, and obviously you'd be going the same way.",
                "Був один із тих незвичайних днів, коли троє дуже різних людей вирушили додому одночасно, і, звісно, ви йшли тим самим шляхом.",
            ),
        )
        for key, source, current in rows:
            with self.subTest(key=key):
                self.assertIsNone(P.player_formal(current, source, "narrator"))
                self.assertEqual(P.line_errors(source, current, None, "narrator"), [])

    def test_player_formal_real_singular_lines(self):
        rows = (
            (
                "What had you done for that many weeks?! You couldn't remember a lot of specifics off the top of your head. It mushed together into flashes of a classroom, a bedroom, and {if=prologue.forest_opinion=='like'}forest paths{else}sidewalks{/else}.",
                "Що ви робили стільки тижнів?! Ви не могли згадати багато конкретики з голови. Все злилося в спогади про клас, спальню і {if=prologue.forest_opinion=='like'}лісові стежки{else}тротуари{/else}.",
            ),
        )
        for source, current in rows:
            with self.subTest(source=source[:45]):
                errors = P.line_errors(source, current, None, "narrator")
                self.assertTrue(any("замість «ти»" in error for error in errors), errors)

    def test_stray_branch(self):
        source = ("Tamarack drifted down the road on {if=mix.tam_sticker or wheels_moment.played}her{else}a{/else} "
                  "sticker-covered scooter.")
        current = ("Тамарак пливла дорогою на {if=mix.tam_sticker or wheels_moment.played}своєму{else}а{/else} "
                   "вкритому наліпками скутері.")
        disabled = {"gender": {"enabled": False}}
        _, tokens = P.protect(source)
        self.assertEqual(P.stray_branch(current), "а")
        self.assertTrue(any("зайвий артикль/літера в гілці" in error
                            for error in P.line_errors(source, current, disabled, "narrator")))
        masked_current, _ = P.protect(current)
        with self.assertRaisesRegex(ValueError, "зайвий артикль/літера в гілці"):
            P.restore(masked_current, source, tokens, disabled, "narrator")

        accepted = (
            ("{if=x}her{else}a{/else}", "{if=x}її{else}{/else}"),
            ("{if=x}he{else}she{/if}", "{if=x}я{else}він{/if}"),
            ("{if=x}the {/if}word", "{if=x}a {/if}word"),
        )
        for accepted_source, accepted_current in accepted:
            with self.subTest(current=accepted_current):
                _, tokens = P.protect(accepted_source)
                self.assertIsNone(P.stray_branch(accepted_current))
                masked_current, _ = P.protect(accepted_current)
                P.restore(masked_current, accepted_source, tokens, disabled)
                self.assertFalse(any("зайвий артикль/літера в гілці" in error
                                     for error in P.line_errors(accepted_source, accepted_current, disabled)))
        for branch in ("a", "an", "the", "а", "о"):
            with self.subTest(branch=branch):
                self.assertEqual(P.stray_branch("{if=x}%s{/if}" % branch), branch)

    def test_gender_skip_restore(self):
        source = "You're here again."
        _, tokens = P.protect(source)
        P.restore("Ти знов тут?", source, tokens)

    def test_gender_rpy_fallbacks(self):
        from types import SimpleNamespace
        ns = {
            "renpy": SimpleNamespace(TEXT_TEXT="text"),
            "config": SimpleNamespace(self_closing_custom_text_tags={}),
            "store": SimpleNamespace(pronoun="he/him"),
        }
        body = P.gender_rpy({"gender": {}}).split("\n", 1)[1]
        body = "\n".join(line[4:] if line.startswith("    ") else line
                         for line in body.splitlines())
        exec(body, ns)
        tag = ns["_uk_gender_tag"]

        def render(argument, pronoun):
            ns["store"].pronoun = pronoun
            return tag(None, argument)[0][1]

        self.assertEqual(render("ч|ж|н", "he/him"), "ч")
        self.assertEqual(render("ч|ж|н", "she/her"), "ж")
        for pronoun in ("they/them", None, "custom"):
            self.assertEqual(render("ч|ж|н", pronoun), "н")
        self.assertEqual(render("a||c", "she/her"), "c")
        self.assertEqual(render("a|b", "they/them"), "b")

    def test_gender_config_custom_variable_and_disabled_mode(self):
        from types import SimpleNamespace

        cfg = {"gender": {
            "enabled": True,
            "pronoun_variable": "player_gender",
            "masculine_values": ["masc"],
            "feminine_values": ["fem"],
        }}
        ns = {
            "renpy": SimpleNamespace(TEXT_TEXT="text"),
            "config": SimpleNamespace(self_closing_custom_text_tags={}),
            "store": SimpleNamespace(player_gender="fem"),
        }
        body = P.gender_rpy(cfg).split("\n", 1)[1]
        body = "\n".join(line[4:] if line.startswith("    ") else line
                         for line in body.splitlines())
        exec(body, ns)
        tag = ns["_uk_gender_tag"]
        self.assertEqual(tag(None, "ч|ж|н")[0][1], "ж")
        ns["store"].player_gender = "masc"
        self.assertEqual(tag(None, "ч|ж|н")[0][1], "ч")

        disabled = {"gender": {"enabled": False}}
        source = "You imagined it."
        _, tokens = P.protect(source)
        P.restore("Ти уявив це.", source, tokens, disabled)
        disabled_prompt = P.system_prompt(disabled)
        self.assertNotIn(P.GENDER_SYSTEM, disabled_prompt)
        self.assertNotIn("{ukg", disabled_prompt)
        enabled = {"gender": {"enabled": True,
                              "pronoun_variable": "player_gender",
                              "masculine_values": ["masc"],
                              "feminine_values": ["fem"]}}
        self.assertIn("{ukg", P.system_prompt(enabled))
        self.assertNotIn("{ukg", P.SYSTEM)
        self.assertIsNone(P.gender_rpy(disabled))
        with self.assertRaisesRegex(ValueError, "gender.enabled=false"):
            P.restore("{ukg=ти уявив|ти уявила|ти уявили}", source, tokens, disabled)
        self.assertEqual(P.line_errors(source, "Ти уявив це.", disabled), [])
        self.assertTrue(P.line_errors(
            source, "{ukg=ти уявив|ти уявила|ти уявили}", disabled))

    def test_gender_disabled_removes_generated_runtime_tag(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            (root / "game").mkdir(exist_ok=True)
            generated = tl / "uk_gender.rpy"
            generated.write_text("old generated tag", encoding="utf-8")
            cfg = {
                "workspace": root,
                "fonts_dir": P.ROOT / "assets/fonts",
                "gender": {"enabled": False},
            }
            P.write_extras(cfg)
            self.assertFalse(generated.exists())

    def test_write_extras_copies_uk_terms_asset(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            cfg = {
                "workspace": root,
                "fonts_dir": P.ROOT / "assets/fonts",
                "gender": {"enabled": False},
            }
            asset = P.ROOT / "assets/tl/uk_terms.rpy"
            copy = tl / "uk_terms.rpy"
            self.assertTrue(asset.is_file())
            # The asset is opt-in; an unconfigured profile gets no copy.
            P.write_extras(cfg)
            self.assertFalse(copy.exists())
            self.assertNotIn("uk_terms.rpy", P.get_generated_files(cfg))

            cfg["uk_terms"] = asset
            P.write_extras(cfg)
            self.assertTrue(copy.is_file())
            self.assertEqual(copy.read_bytes(), asset.read_bytes())
            self.assertIn("uk_terms.rpy", P.get_generated_files(cfg))
            copy.write_text("stale", encoding="utf-8")
            P.write_extras(cfg)
            self.assertEqual(copy.read_bytes(), asset.read_bytes())

            cfg["uk_terms"] = root / "missing-terms.rpy"
            with self.assertRaisesRegex(SystemExit, "немає uk_terms"):
                P.write_extras(cfg)

    def test_write_extras_custom_terms_and_other_language(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/polish"
            tl.mkdir(parents=True)
            cfg = {
                "workspace": root,
                "tl_language": "polish",
                "fonts_dir": P.ROOT / "assets/fonts",
                "gender": {"enabled": False},
            }
            P.write_extras(cfg)
            self.assertFalse((tl / "uk_terms.rpy").exists())
            custom = root / "custom_terms.rpy"
            custom.write_text("# custom\n", encoding="utf-8")
            cfg["uk_terms"] = custom
            P.write_extras(cfg)
            self.assertEqual((tl / "uk_terms.rpy").read_text(encoding="utf-8"), "# custom\n")

    def test_init_lang_sets_language_without_redefining_config(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            cfg = {
                "workspace": root,
                "fonts_dir": P.ROOT / "assets/fonts",
                "gender": {"enabled": False},
            }
            P.write_extras(cfg)
            text = (tl / "init_lang.rpy").read_text(encoding="utf-8")
            self.assertNotIn("define config.language", text)
            self.assertIn('config.language = "ukrainian"', text)
            self.assertIn('_preferences.language = "ukrainian"', text)

    def test_check_files_gender(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            path = tl / "script.rpy"
            cfg = {"workspace": root}

            def check(current):
                text = ('translate ukrainian start:\n\n'
                        '    # e "You imagined it."\n'
                        '    e "%s"\n') % current
                path.write_text(text, encoding="utf-8")
                warnings = []
                errors, empty = P.check_files(cfg, warnings=warnings)
                return errors, warnings, empty

            errors, warnings, _ = check("Ти уявив…")
            self.assertEqual(errors, [])
            self.assertTrue(any("родова форма" in w and "ukg" in w for w in warnings), warnings)
            errors, warnings, _ = check("На мить {ukg=ти уявив|ти уявила|ти уявили}, як би все було…")
            self.assertEqual(errors, [], errors)
            self.assertEqual(warnings, [], warnings)
            errors, warnings, _ = check("Ти {ukg=лише|}…")
            self.assertTrue(any("некоректний {ukg=" in e for e in errors), errors)

    def test_check_files_manual_match_skips_heuristics(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            path = tl / "script.rpy"
            source_text = (
                'translate ukrainian start:\n\n'
                '    # e "You imagined it."\n'
                '    e "Ти уявив…"\n'
            )
            path.write_text(source_text, encoding="utf-8")
            item = P.parse(source_text)[1][0]
            cfg = {"workspace": root, "cache": root / "cache/translations.jsonl"}

            warnings = []
            errors, _ = P.check_files(cfg, warnings=warnings)
            self.assertEqual(errors, [])
            self.assertTrue(any("родова форма" in warning for warning in warnings), warnings)
            P.append_manual(root / "cache/manual.jsonl",
                            [{"key": item.key, "uk": item.current}])
            warnings = []
            errors, _ = P.check_files(cfg, warnings=warnings)
            self.assertEqual(errors, [], errors)
            self.assertEqual(warnings, [], warnings)

    def test_warning_allowlist_suppresses_verified_gender_keys(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            path = tl / "script.rpy"
            text = ('translate ukrainian start:\n\n'
                    '    # e "You imagined it."\n'
                    '    e "Ти уявив…"\n')
            path.write_text(text, encoding="utf-8")
            item = P.parse(text)[1][0]
            warnings = []
            P.check_files({"workspace": root}, warnings=warnings)
            self.assertTrue(warnings)
            warnings = []
            cfg = {"workspace": root, "warning_allowlist": [item.key]}
            errors, _ = P.check_files(cfg, warnings=warnings)
            self.assertEqual(errors, [])
            self.assertEqual(warnings, [])

    def test_validate_warning_only_exits_zero_and_broken_tag_exits_one(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            path = tl / "script.rpy"
            cfg = {"workspace": root, "cache": root / "cache/translations.jsonl",
                   "glossary": root / "glossary.json", "build_dir": root / "build"}
            args = type("Args", (), {"report": None, "only": None})()
            fake_run = type("Run", (), {"returncode": 0, "stdout": ""})()
            path.write_text(
                'translate ukrainian start:\n\n'
                '    # e "You imagined it."\n'
                '    e "Ти уявив…"\n',
                encoding="utf-8",
            )
            with mock.patch.object(P, "write_extras"), \
                    mock.patch.object(P, "run_renpy", return_value=fake_run):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    empty = P.cmd_validate(cfg, args)
            self.assertEqual(empty, 0)
            self.assertIn("попереджень 1", out.getvalue())
            path.write_text(
                'translate ukrainian start:\n\n'
                '    # e "Hello [name]!"\n'
                '    e "Привіт!"\n',
                encoding="utf-8",
            )
            with mock.patch.object(P, "write_extras"), \
                    mock.patch.object(P, "run_renpy", return_value=fake_run):
                with contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit) as exc:
                        P.cmd_validate(cfg, args)
            self.assertEqual(exc.exception.code, 1)

    def test_qa_speaker_gender_is_warning_and_honors_allowlist(self):
        row = {"key": "k1", "file": "script.rpy", "line": 1, "speaker": "Z",
               "origin": "cache", "en": "I came.", "uk": "Я прийшла."}
        findings = qa.row_findings(row, {}, {"Z": "m"})
        gender = [f for f in findings if f["category"] == "speaker_gender"]
        self.assertEqual(len(gender), 1)
        self.assertEqual(gender[0]["severity"], "warning")
        findings = qa.row_findings(row, {"warning_allowlist": ["k1"]}, {"Z": "m"})
        self.assertEqual([f for f in findings if f["category"] == "speaker_gender"], [])

    def test_translate_limit_zero_does_not_call_llm_or_rewrite_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            path = tl / "script.rpy"
            original = (
                'translate ukrainian start:\n\n'
                '    # e "Hello"\n'
                '    e ""\n'
            )
            path.write_text(original, encoding="utf-8")
            cfg = {
                "workspace": root,
                "cache": root / "cache.jsonl",
                "glossary": root / "glossary.json",
                "llm": {"base_url": "http://localhost/v1", "model": "m"},
            }
            args = type("Args", (), {"limit": 0, "only": None, "force": False})()
            with mock.patch.object(P, "ask_llm") as ask:
                P.cmd_translate(cfg, args)
            ask.assert_not_called()
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_translate_rejects_negative_limit(self):
        args = type("Args", (), {"limit": -1})()
        with self.assertRaisesRegex(SystemExit, "--limit має бути >= 0"):
            P.cmd_translate({}, args)

    def test_translate_rejects_invalid_batch_size(self):
        for bad in (0, -1, 2.5, "20", True, None):
            with self.subTest(batch_size=bad):
                args = type("Args", (), {"limit": None, "only": None, "force": False})()
                with mock.patch.object(P, "ask_llm") as ask:
                    with self.assertRaisesRegex(
                            SystemExit, "batch_size має бути цілим числом більше 0"):
                        P.cmd_translate({"batch_size": bad}, args)
                ask.assert_not_called()

    def test_translate_valid_batch_size_controls_chunk_size(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            path = tl / "script.rpy"
            path.write_text(
                'translate ukrainian s1:\n\n'
                '    # e "Hello"\n'
                '    e ""\n\n'
                'translate ukrainian s2:\n\n'
                '    # e "Goodbye"\n'
                '    e ""\n\n'
                'translate ukrainian s3:\n\n'
                '    # e "Morning"\n'
                '    e ""\n',
                encoding="utf-8",
            )
            cfg = {
                "workspace": root,
                "cache": root / "cache/translations.jsonl",
                "glossary": root / "glossary.json",
                "batch_size": 2,
                "retries": 1,
                "llm": {"base_url": "http://localhost/v1", "model": "m"},
            }
            args = type("Args", (), {"limit": None, "only": None, "force": False})()
            batches = []
            translations = {"Hello": "Привіт", "Goodbye": "Бувай", "Morning": "Ранок"}

            def fake_ask(_cfg, _glossary, payload, **kwargs):
                rows = payload["lines"]
                batches.append([row["en"] for row in rows])
                return {row["id"]: translations[row["en"]] for row in rows}

            with mock.patch.object(P, "ask_llm", side_effect=fake_ask) as ask:
                P.cmd_translate(cfg, args)
            self.assertEqual(ask.call_count, 2)
            self.assertEqual(batches, [["Hello", "Goodbye"], ["Morning"]])
            currents = [it.current for it in P.parse(path.read_text(encoding="utf-8"))[1]]
            self.assertEqual(currents, ["Привіт", "Бувай", "Ранок"])

    def test_translate_workers_translates_all_batches_and_validates(self):
        for bad in (0, -1, True, "2"):
            with self.subTest(translate_workers=bad):
                args = type("Args", (), {"limit": None, "only": None, "force": False})()
                with self.assertRaisesRegex(SystemExit, "translate_workers"):
                    P.cmd_translate({"translate_workers": bad}, args)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            path = tl / "script.rpy"
            words = ["One", "Two", "Three", "Four", "Five"]
            path.write_text("".join(
                'translate ukrainian s%d:\n\n    # e "%s"\n    e ""\n\n' % (n, w)
                for n, w in enumerate(words)), encoding="utf-8")
            cfg = {"workspace": root, "cache": root / "cache/translations.jsonl",
                   "glossary": root / "glossary.json", "batch_size": 1, "retries": 1,
                   "translate_workers": 3,
                   "llm": {"base_url": "http://localhost/v1", "model": "m"}}
            args = type("Args", (), {"limit": None, "only": None, "force": False})()

            def fake_ask(_cfg, _glossary, payload, **kwargs):
                return {row["id"]: row["en"].upper() + "!" for row in payload["lines"]}

            with mock.patch.object(P, "ask_llm", side_effect=fake_ask) as ask:
                P.cmd_translate(cfg, args)
            self.assertEqual(ask.call_count, 5)
            currents = [it.current for it in P.parse(path.read_text(encoding="utf-8"))[1]]
            self.assertEqual(currents, [w.upper() + "!" for w in words])

    def test_translate_keys_retranslates_only_selected_done_key(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            source_text = (
                'translate ukrainian first:\n\n'
                '    # e "Hello"\n'
                '    e "Старий"\n\n'
                'translate ukrainian second:\n\n'
                '    # e "Goodbye"\n'
                '    e "Прощання"\n'
            )
            path.write_text(source_text, encoding="utf-8")
            items = P.parse(source_text)[1]
            keys = root / "keys.txt"
            keys.write_text("\n" + items[0].key + "\n\n", encoding="utf-8")
            cfg = {
                "workspace": root, "cache": root / "cache/translations.jsonl",
                "glossary": root / "glossary.json",
                "llm": {"base_url": "http://localhost/v1", "model": "m"},
            }
            # A cached row must not suppress a requested --keys retranslations.
            file_glossary = "{}\nCurrent script file: script.rpy"
            fingerprint = P.cache_fingerprint(cfg, file_glossary)
            P.save_cache(cfg["cache"], [(items[0].key, "Кешований")], fingerprint)
            args = type("Args", (), {
                "limit": None, "only": None, "force": False, "keys": str(keys),
            })()
            with mock.patch.object(P, "ask_llm", return_value={"0": "Привіт"}) as ask:
                P.cmd_translate(cfg, args)
            ask.assert_called_once()
            payload = ask.call_args[0][2]
            self.assertEqual([row["en"] for row in payload["lines"]], ["Hello"])
            currents = [it.current for it in P.parse(path.read_text(encoding="utf-8"))[1]]
            self.assertEqual(currents, ["Привіт", "Прощання"])

    def test_translate_rejects_force_with_keys(self):
        args = type("Args", (), {"limit": None, "force": True, "keys": "keys.txt"})()
        with self.assertRaisesRegex(SystemExit, "--force із --keys заборонено"):
            P.cmd_translate({}, args)

    def test_load_cache_skips_invalid_rows(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cache.jsonl"
            valid = json.dumps(
                {"fp": "fp", "key": "key", "uk": "Привіт"}, ensure_ascii=False
            ).encode("utf-8")
            path.write_bytes(
                b'{"fp":"bad","key":"bad","uk":"' + bytes([0xFF]) + b'"}\n'
                + b"null\n[]\n123\n" + valid + b"\n"
            )
            self.assertEqual(P.load_cache(path), {("fp", "key"): "Привіт"})

    def test_write_atomic_cleans_temp_after_permission_error(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "output.txt"
            with mock.patch.object(P.os, "replace", side_effect=PermissionError("busy")), \
                    mock.patch.object(P.time, "sleep"):
                with self.assertRaises(PermissionError):
                    P.write_atomic(target, "complete")
            self.assertFalse(target.exists())
            self.assertEqual(list(Path(d).glob("*.tmp")), [])

    def test_parse_style_header_with_optional_name(self):
        text = (
            'translate ukrainian start:\n'
            '    # e "Hello"\n'
            '    e ""\n\n'
            'translate ukrainian style default:\n'
            '    # e "Should not become an item"\n'
            '    font "x.ttf"\n\n'
            'translate ukrainian strings:\n'
            '    old "Start"\n'
            '    new ""\n'
        )
        items = P.parse(text)[1]
        self.assertEqual([item.source for item in items], ["Hello", "Start"])
        self.assertEqual([item.key.split(":")[0] for item in items], ["start", "strings"])

    def test_translatable_technical_dlc_font_string(self):
        self.assertFalse(P.translatable("DLC{font=DejaVuSans.ttf}★"))
        self.assertTrue(P.translatable("DLC"))
        self.assertTrue(P.translatable("Normal Latin text"))

    def test_check_files_skips_unchanged_technical_dlc_font_string(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            (tl / "ui_strings.rpy").write_text(
                'translate ukrainian strings:\n\n'
                '    old "DLC{font=DejaVuSans.ttf}★"\n'
                '    new "DLC{font=DejaVuSans.ttf}★"\n',
                encoding="utf-8",
            )
            errors, empty = P.check_files({"workspace": root})
            self.assertEqual(errors, [])
            self.assertEqual(empty, 0)

    def test_check_files_accepts_translation_equal_to_source(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            (tl / "script.rpy").write_text(
                'translate ukrainian start:\n\n'
                '    # e "Okay"\n'
                '    e "Okay"\n',
                encoding="utf-8",
            )
            errors, empty = P.check_files({"workspace": root})
            self.assertEqual(errors, [])
            self.assertEqual(empty, 0)

    def test_check_files_counts_empty_translation_as_empty(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            (tl / "script.rpy").write_text(
                'translate ukrainian start:\n\n'
                '    # e "Okay"\n'
                '    e ""\n',
                encoding="utf-8",
            )
            errors, empty = P.check_files({"workspace": root})
            self.assertEqual(errors, [])
            self.assertEqual(empty, 1)

    def test_validate_report_is_importable_after_uk_fix(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            (tl / "script.rpy").write_text(
                'translate ukrainian start:\n\n'
                '    # e "Hello [name]!"\n'
                '    e "Привіт!"\n',
                encoding="utf-8",
            )
            cfg = {"workspace": root, "cache": root / "cache/translations.jsonl",
                   "glossary": root / "glossary.json", "build_dir": root / "build"}
            report = root / "errors.tsv"
            args = type("Args", (), {"report": str(report), "only": None})()
            fake_run = type("Run", (), {"returncode": 0, "stdout": ""})()
            with mock.patch.object(P, "write_extras"), \
                    mock.patch.object(P, "run_renpy", return_value=fake_run):
                with contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit) as exc:
                        P.cmd_validate(cfg, args)
            self.assertEqual(exc.exception.code, 1)
            lines = report.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0].split("\t"),
                             ["file", "key", "en", "uk", "reason"])
            self.assertEqual(len(lines), 2)
            fields = lines[1].split("\t")
            self.assertEqual(len(fields), 5)
            self.assertEqual(fields[0], "script.rpy")
            self.assertEqual(fields[2], "Hello [name]!")
            self.assertEqual(fields[3], "Привіт!")
            self.assertIn("теги/змінні", fields[4])
            fields[3] = "Привіт, [name]!"
            report.write_text(lines[0] + "\n" + "\t".join(fields) + "\n",
                              encoding="utf-8")
            valid, rejected = P.collect_review_rows(cfg, str(report))
            self.assertEqual(rejected, 0)
            self.assertEqual(valid, [{"key": fields[1],
                                      "uk": fields[3]}])

    def test_all_reaches_build_after_translate_failures(self):
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "config.json"
            config.write_text("{}", encoding="utf-8")
            calls = []

            def stage(name, code=None):
                def run(_cfg, _args):
                    calls.append(name)
                    if code is not None:
                        raise SystemExit(code)
                return run

            commands = {name: stage(name)
                        for name in ("extract", "templates", "ui", "translate", "build")}
            commands["translate"] = stage("translate", 2)
            with mock.patch.dict(P.COMMANDS, commands):
                P.main(["all", "--config", str(config)])

            self.assertEqual(calls, ["extract", "templates", "ui", "translate", "build"])

    def test_all(self):
        srv = HTTPServer(("127.0.0.1", 0), LLM)
        server_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        server_thread.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(server_thread.join, 2)
        self.addCleanup(srv.shutdown)
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "steam/game").mkdir(parents=True)
            make_rpa(d / "steam/game/a.rpa", {"script.rpy": b"label start:\n", "fonts/Fancy-Bold.ttf": b"x"})
            (d / "sdk").mkdir()
            (d / "sdk/renpy.py").write_text(SDK, encoding="utf-8")
            (d / "release_README.md").write_text("# Demo\n", encoding="utf-8")
            cfg = {"game_dir": "steam", "sdk_dir": "sdk", "workspace": "ws", "cache": "c.jsonl",
                   "glossary": "g.json", "fonts_dir": str(P.ROOT / "assets/fonts"), "build_dir": "build",
                   "release_readme": "release_README.md",
                   "llm": {"base_url": "http://127.0.0.1:%d/v1" % srv.server_port, "model": "m"}}
            # The fake LLM answers "UK " + source; exempt those Latin tokens
            # from the latin gate (short token + common English words).
            (d / "g.json").write_text(json.dumps(
                {"do_not_translate": ["UK", "Wait", "what", "Start"]}),
                encoding="utf-8")
            (d / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
            run = lambda *a: P.main(list(a) + ["--config", str(d / "config.json")])
            run("all")
            tl = d / "ws/game/tl/ukrainian"
            text = (tl / "script.rpy").read_text(encoding="utf-8")
            self.assertIn('e happy "UK Hi, [name]! {b}Bold{/b} \\"quote\\"\\nnext"', text)
            self.assertIn('voice "v/a.ogg"', text)
            self.assertIn('"Cove" "UK Wait (what)?" with vpunch', text)
            self.assertIn('e "Ручний переклад"', text)
            self.assertIn('new "UK Start"', text)
            self.assertIn('new "gui/icon.png"', text)
            compile((tl / "fonts.rpy").read_text().split("translate")[0].replace("init 999 python:", "if 1:"), "f", "exec")
            self.assertIn("fonts/Fancy-Bold.ttf", (tl / "fonts.rpy").read_text())
            with zipfile.ZipFile(d / "build/ukrainian_patch.zip") as archive:
                names = archive.namelist()
                self.assertEqual(names.count("README.md"), 1)
                self.assertTrue(all(n == "README.md" or n.startswith("game/tl/ukrainian/") for n in names))
                self.assertIn("game/tl/ukrainian/init_lang.rpy", names)
                self.assertIn("game/tl/ukrainian/fonts/OFL.txt", names)
                self.assertNotIn("index.html", names)
                self.assertIsNone(archive.testzip())
                self.assertEqual(archive.read("README.md"), (d / "release_README.md").read_bytes())
            self.assertFalse((d / "steam/game/tl").exists())
            # second run: nothing is sent again, cache restores a reset file
            n = len(CALLS)
            run("translate")
            (tl / "script.rpy").write_text(TEMPLATE, encoding="utf-8")
            run("translate")
            self.assertEqual(len(CALLS), n)
            self.assertEqual((tl / "script.rpy").read_text(encoding="utf-8").count('"UK '), 3)
            # without release_readme the archive contains only game/
            cfg.pop("release_readme")
            (d / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
            run("build", "--allow-partial")
            with zipfile.ZipFile(d / "build/ukrainian_patch.zip") as archive:
                names = archive.namelist()
                self.assertNotIn("README.md", names)
                self.assertTrue(all(n.startswith("game/tl/ukrainian/") for n in names))
                self.assertIsNone(archive.testzip())


    def test_ask_llm_rate_limit_retries(self):
        translated = {"translations": [{"id": "0", "uk": "Привіт"}]}
        response = json.dumps({"choices": [{"message": {"content": json.dumps(translated)}}]}).encode("utf-8")

        def rate_limited():
            return P.urllib.error.HTTPError(
                "http://local", 429, "limited", {"Retry-After": "1"}, io.BytesIO(b"limited"))

        opener = mock.Mock()
        opener.open.side_effect = [rate_limited(), rate_limited(), io.BytesIO(response)]
        cfg = {"retries": 1, "llm": {"base_url": "http://local/v1", "model": "m",
                                     "json_schema": False}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep") as sleep, \
                mock.patch.object(P, "_last_request", 0.0), \
                contextlib.redirect_stdout(io.StringIO()):
            result = P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        self.assertEqual(result, {"0": "Привіт"})
        self.assertEqual(opener.open.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1.0, 1.0])

    def test_ask_llm_rate_limit_retries_exhausted(self):
        def rate_limited():
            return P.urllib.error.HTTPError(
                "http://local", 429, "limited", {"Retry-After": "1"}, io.BytesIO(b"limited"))

        opener = mock.Mock()
        opener.open.side_effect = [rate_limited(), rate_limited()]
        cfg = {"retries": 1, "llm": {"base_url": "http://local/v1", "model": "m",
                                     "json_schema": False, "rate_limit_retries": 1}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep") as sleep, \
                mock.patch.object(P, "_last_request", 0.0), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        self.assertEqual(opener.open.call_count, 2)
        sleep.assert_called_once_with(1.0)

    def test_ask_llm_api_key_env(self):
        translated = {"translations": [{"id": "0", "uk": "Привіт"}]}
        response = json.dumps({"choices": [{"message": {"content": json.dumps(translated)}}]}).encode("utf-8")
        opener = mock.Mock()
        opener.open.return_value = io.BytesIO(response)
        cfg = {"retries": 1, "llm": {"base_url": "http://local/v1", "model": "m",
                                     "json_schema": False, "api_key_env": "RENPY_TEST_API_KEY"}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.dict(P.os.environ, {"RENPY_TEST_API_KEY": "  secret  "}), \
                mock.patch.object(P, "_last_request", 0.0):
            P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")

        for value in ("", None):
            with self.subTest(value=value):
                empty_opener = mock.Mock()
                env = {} if value is None else {"RENPY_TEST_API_KEY": value}
                with mock.patch.object(P.urllib.request, "build_opener", return_value=empty_opener), \
                        mock.patch.dict(P.os.environ, env, clear=True):
                    with self.assertRaisesRegex(SystemExit, "RENPY_TEST_API_KEY"):
                        P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
                empty_opener.open.assert_not_called()

    def test_ask_llm_min_interval_seconds(self):
        translated = {"translations": [{"id": "0", "uk": "Привіт"}]}
        response = json.dumps({"choices": [{"message": {"content": json.dumps(translated)}}]}).encode("utf-8")
        clock = {"now": 100.0}
        sleeps = []

        def monotonic():
            return clock["now"]

        def sleep(seconds):
            sleeps.append(seconds)
            clock["now"] += seconds

        opener = mock.Mock()
        opener.open.side_effect = lambda *args, **kwargs: io.BytesIO(response)
        cfg = {"retries": 1, "llm": {"base_url": "http://local/v1", "model": "m",
                                     "json_schema": False, "min_interval_seconds": 2}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P, "_last_request", 100.0), \
                mock.patch.object(P.time, "monotonic", side_effect=monotonic), \
                mock.patch.object(P.time, "sleep", side_effect=sleep):
            for _ in range(2):
                P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        self.assertEqual(sleeps, [2.0, 2.0])

        sleeps.clear()
        clock["now"] = 100.0
        cfg["llm"]["min_interval_seconds"] = 0
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P, "_last_request", 100.0), \
                mock.patch.object(P.time, "monotonic", side_effect=monotonic), \
                mock.patch.object(P.time, "sleep", side_effect=sleep):
            for _ in range(2):
                P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        self.assertEqual(sleeps, [])

    def test_strict_ukg_forms(self):
        source = "You imagined it."
        rejected = (
            "{ukg=чол|жін}",
            "{ukg=чол||нейтр}",
            "{ukg=чол|жін|нейтр|зайве}",
            "{ukg=||}",
        )
        for tag in rejected:
            with self.subTest(tag=tag):
                self.assertEqual(len(P.ukg_errors(tag)), 1)
                with self.assertRaisesRegex(ValueError, "некоректний {ukg="):
                    P.restore(tag, source, [])
                self.assertTrue(any("некоректний {ukg=" in error
                                    for error in P.line_errors(source, tag)))
        accepted = "{ukg=чол|жін|нейтр}"
        self.assertEqual(P.ukg_errors(accepted), [])
        P.restore(accepted, source, [])
        self.assertEqual(P.line_errors(source, accepted), [])


    def test_ukg_rejects_placeholders_and_short_forms(self):
        source = "You imagined it."
        rejected = (
            "{ukg=masculine|feminine|neutral}",
            "{ukg=male|female|neutral}",
            "{ukg=чоловіча|жіноча|нейтральна}",
            "{ukg=ла|ла|ло}",
            "{ukg=о|а|е}",
            "{ukg=в|ла|в(-ла)}",
            "{ukg=цей|ця|це}",
        )
        for tag in rejected:
            with self.subTest(tag=tag):
                self.assertTrue(P.ukg_errors(tag))
                with self.assertRaisesRegex(ValueError, "некоректний {ukg="):
                    P.restore(tag, source, [])
                self.assertTrue(any("некоректний {ukg=" in error
                                    for error in P.line_errors(source, tag)))
        for tag in ("{ukg=пішов|пішла|пішло}", "{ukg=впевнений|впевнена|впевнене}"):
            with self.subTest(tag=tag):
                self.assertEqual(P.ukg_errors(tag), [])
                P.restore(tag, source, [])
                self.assertEqual(P.line_errors(source, tag), [])

    def test_ukg_short_form_iv_is_allowed(self):
        tag = "{ukg=їв|їла|їло}"
        self.assertEqual(P.ukg_errors(tag), [])
        source = "You would have eaten forever if not her."
        current = "Ти {ukg=їв|їла|їло} би їх вічно, якби не вона."
        for manual in (True, False):
            with self.subTest(manual=manual):
                self.assertEqual(P.line_errors(source, current, manual=manual), [])
        for rejected in (
            "{ukg=ла|ла|ло}",
            "{ukg=їв|ї|їло}",
            "{ukg=їв|ла|ло}",
            "{ukg=masculine|feminine|neutral}",
        ):
            with self.subTest(tag=rejected):
                self.assertTrue(P.ukg_errors(rejected))

    def test_ukg_rejects_mixed_reflexivity(self):
        source = "You shrugged your shoulders."
        rejected = (
            ("Ти просто {ukg=знизав|знизала|знизалося} плечима.",
             "{ukg=знизав|знизала|знизалося}"),
            ("Ти якраз {ukg=збирав|збиралася|збиралося} запитати про те саме.",
             "{ukg=збирав|збиралася|збиралося}"),
        )
        for current, tag in rejected:
            with self.subTest(tag=tag):
                self.assertEqual(P.ukg_reflex_errors(current), [tag])
                for manual in (False, True):
                    errors = P.line_errors(source, current, manual=manual)
                    self.assertIn(
                        "неузгоджена зворо́тність (ся/сь) у {ukg=...}: %s" % current,
                        errors,
                    )

    def test_ukg_accepts_consistent_reflexivity(self):
        source = "You touched your chin."
        accepted = (
            "Ти просто {ukg=знизав|знизала|знизало} плечима.",
            "Ти {ukg=торкнувся|торкнулася|торкнулося} підборіддя.",
        )
        for current in accepted:
            with self.subTest(current=current):
                self.assertEqual(P.ukg_reflex_errors(current), [])
                for manual in (False, True):
                    self.assertEqual(P.line_errors(source, current, manual=manual), [])

    def test_pipe_outside_ukg_rejects_literal_run(self):
        source = "You moved on to other snacks."
        current = "Ти перейшов|перейшла|перейшло до інших снеків."
        self.assertEqual(P.pipe_outside_ukg(current), ["перейшов|перейшла|перейшло"])
        for manual in (False, True):
            with self.subTest(manual=manual):
                errors = P.line_errors(source, current, manual=manual)
                self.assertIn("літеральний | поза {ukg=...}: перейшов|перейшла|перейшло", errors)

    def test_pipe_outside_ukg_accepts_ukg_tag(self):
        source = "You moved on to other snacks."
        current = "Ти {ukg=перейшов|перейшла|перейшло} до інших снеків."
        self.assertEqual(P.pipe_outside_ukg(current), [])
        self.assertEqual(P.line_errors(source, current, manual=True), [])
        self.assertFalse(any("літеральний | поза {ukg=...}" in error
                             for error in P.line_errors(source, current)))

    def test_slash_gender_triplets_and_controls(self):
        rejected = (
            "Ти похитав/ла/ло головою.",
            "Ти не міг/могла/могло цього пропустити.",
            "Ти впевнений/впевнена",
        )
        for text in rejected:
            with self.subTest(text=text):
                self.assertIsNotNone(P.slash_gender(text))
        for text in (
            "Встановити займенники вона/її",
            "Увімкнути/вимкнути відображення аудіо",
            "Права вгору/спереду, ліва вниз",
        ):
            with self.subTest(text=text):
                self.assertIsNone(P.slash_gender(text))

    def test_paren_gender_and_validation(self):
        for text in ("Ти пішов(-ла) додому.", "Я думал(-а), що так.", "Щасливий(-а)"):
            with self.subTest(text=text):
                self.assertIsNotNone(P.paren_gender(text))
        for text in ("(тег)", "Ти {ukg=пішов|пішла|пішло} (потім) пішов."):
            with self.subTest(text=text):
                self.assertIsNone(P.paren_gender(text))
        source = "You walked home."
        current = "Ти пішов(-ла) додому."
        self.assertTrue(any("родова форма в дужках" in error
                            for error in P.line_errors(source, current)))
        self.assertEqual(P.restore(current, source, []), current)
        self.assertEqual(P.line_hard_errors(source, current), [])

    def test_gender_prompts_require_complete_forms(self):
        self.assertIn("{ukg=пішов|пішла|пішло}", P.GENDER_SYSTEM)
        self.assertNotIn("{ukg=masculine|feminine|neutral}", P.GENDER_SYSTEM)
        self.assertNotIn("{ukg=masculine|feminine|neutral}", P.SYSTEM)

    def test_system_prompt_forbids_interjection_transliteration(self):
        self.assertIn("ngh, hnghr", P.SYSTEM)
        self.assertIn("«нгх»", P.SYSTEM)
        self.assertIn("Ох…", P.SYSTEM)

    def test_system_prompt_forbids_slurp_transliteration(self):
        self.assertIn("хлюп", P.SYSTEM)
        self.assertIn("сльоп", P.SYSTEM)
        self.assertIn("шльоп", P.SYSTEM)

    def test_translatable_technical_ui_and_nested_brackets(self):
        for source in ("Enter", "%b %d, %H:%M", "DejaVu Sans", "[rr_mc_votes[0]]."):
            with self.subTest(source=source):
                self.assertIs(P.translatable(source), False)
        self.assertIs(P.translatable("Hello there."), True)
        self.assertIs(P.translatable("[rr_mc_votes[0]]. Вітаю"), True)


    def test_get_tl_language(self):
        self.assertEqual(P.get_tl_language({}), "ukrainian")
        self.assertEqual(P.get_tl_language({"tl_language": "polish"}), "polish")

    def test_get_generated_files(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = {
                "workspace": root,
                "tl_language": "polish",
                "extra_rpy": ["custom.rpy"],
                "gender": {"enabled": True},
            }
            self.assertEqual(P.get_generated_files(cfg), {
                "fonts.rpy", "init_lang.rpy", "po_gender.rpy", "custom.rpy",
            })
            cfg["gender"]["enabled"] = False
            self.assertEqual(P.get_generated_files(cfg), {
                "fonts.rpy", "init_lang.rpy", "custom.rpy",
            })
            terms = root / "game/tl/ukrainian/uk_terms.rpy"
            terms.parent.mkdir(parents=True)
            terms.write_text("", encoding="utf-8")
            self.assertIn("uk_terms.rpy", P.get_generated_files({
                "workspace": root, "gender": {"enabled": False},
            }))

    def test_archive_name(self):
        self.assertEqual(P.get_archive_name({}), "ukrainian_patch.zip")
        self.assertEqual(P.get_archive_name({"tl_language": "polish"}), "polish_patch.zip")
        self.assertEqual(P.get_archive_name({"archive_name": "custom.zip"}), "custom.zip")

    def test_init_profile(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with mock.patch.object(P, "ROOT", root):
                P.main(["init-profile", "demo"])
                profile = root / "profiles/demo"
                self.assertEqual(P.find_profile_config("demo"), profile / "config.json")
            config = json.loads((profile / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(config["tl_language"], "ukrainian")
            self.assertEqual(config["archive_name"], "demo_ukrainian_patch.zip")
            self.assertEqual(config["glossary"], "glossary.json")
            self.assertIn("game_dir", config)
            self.assertIn("sdk_dir", config)
            self.assertEqual(json.loads((profile / "glossary.json").read_text(encoding="utf-8")), {})
            self.assertIn("extract --profile demo", (profile / "README.md").read_text(encoding="utf-8"))


class SpeakerGenderQATest(unittest.TestCase):
    def test_speaker_gender_male_speaker_female_form(self):
        details = qa.speaker_gender_details(
            {"speaker": "Z", "uk": "Я виховала двох дівчат, Королево Мерніт."},
            {"Z": "m"})
        self.assertEqual(len(details), 1)
        self.assertIn("виховала", details[0])

    def test_speaker_gender_skips_adverbs(self):
        details = qa.speaker_gender_details(
            {"speaker": "Z", "uk": "Бачила і знаю, тому я й здивована, що не зустріла..."},
            {"Z": "m"})
        self.assertEqual(len(details), 1)
        self.assertIn("здивована", details[0])

    def test_speaker_gender_female_speaker_masculine_form(self):
        details = qa.speaker_gender_details(
            {"speaker": "W", "uk": "Я радий, що ти прийшла."}, {"W": "f"})
        self.assertEqual(len(details), 1)
        self.assertIn("радий", details[0])

    def test_speaker_gender_ignores_other_subject_clause(self):
        details = qa.speaker_gender_details(
            {"speaker": "Z", "uk": "Наскільки я розумію, ти не завжди була рабинею."},
            {"Z": "m"})
        self.assertEqual(details, [])

    def test_speaker_gender_ignores_plural_noun(self):
        details = qa.speaker_gender_details(
            {"speaker": "St", "uk": "Я отримала від учителів кілька добрих відповідей."},
            {"St": "f"})
        self.assertEqual(details, [])

    def test_speaker_gender_ignores_unlisted_intervening_word(self):
        details = qa.speaker_gender_details(
            {"speaker": "S", "uk": "Коли я кілька разів була в небезпеці."}, {"S": "f"})
        self.assertEqual(details, [])

    def test_speaker_gender_ignores_noun_after_verb(self):
        details = qa.speaker_gender_details(
            {"speaker": "Q", "uk": "Я розумію його гнів."}, {"Q": "f"})
        self.assertEqual(details, [])

    def test_speaker_gender_matching_female_form_is_not_flagged(self):
        details = qa.speaker_gender_details(
            {"speaker": "E", "uk": "Я зобов'язана зробити так, щоб ти був цілком задоволений."},
            {"E": "f"})
        self.assertEqual(details, [])

    def test_speaker_gender_ignores_speaker_outside_map(self):
        details = qa.speaker_gender_details(
            {"speaker": "G", "uk": "Я виховала двох дівчат."}, {"Z": "m"})
        self.assertEqual(details, [])

    def test_load_speaker_genders_broken_or_missing_glossary(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "glossary.json"
            self.assertEqual(qa.load_speaker_genders({"glossary": path}), {})
            path.write_text("не json", encoding="utf-8")
            self.assertEqual(qa.load_speaker_genders({"glossary": path}), {})
            path.write_text("{}", encoding="utf-8")
            self.assertEqual(qa.load_speaker_genders({"glossary": path}), {})


class GenderAndGluingRegressionTest(unittest.TestCase):
    def test_gender_after_unlisted_words(self):
        for text, word in (("Ти вчора пішов.", "пішов"), ("Ти справді хотів цього?", "хотів"),
                           ("Ти мене бачив?", "бачив"), ("Ти нарешті прийшла.", "прийшла"),
                           ("Ти також був там.", "був"), ("Ти цілий день спав.", "спав"),
                           ("Ти сьогодні дуже пізно прийшов.", "прийшов")):
            self.assertEqual(P.untagged_gender(text), word, text)

    def test_glued_words_are_reported(self):
        for source, text in (("I am{if=x} not{/if} here.", "Я{if=x}не{/if} тут."),
                             ("Go{if=x} now{/if}.", "Іди{if=x}зараз{/if}."),
                             ("I {if=x}really {/if}know.", "Я {if=x}справді{/if}знаю.")):
            self.assertTrue(P.new_conditional_gluing(source, text), text)

    def test_alternative_branches_do_not_glue(self):
        for text in ("з {if=x}пані{else}пана{/else} Бауманна",
                     "своїх {if=x}друзів{else}сусідів{/else}!"):
            self.assertFalse(P.new_conditional_gluing("{if=x}Mrs.{else}Mr.{/else}", text), text)

    def test_gender_false_positives_from_real_script(self):
        for text in ("Ти й твій супротивник відступили.", "Ти з твоєю сестрою йшли за нею.",
                     "Ти не проти, щоб тебе втішили.", "Ти потер втомлені руки.",
                     "Ти не бачитимеш цих розділів.", "Ти цілуєш їх у ніс.",
                     "Ти простежиш, щоб ніхто не був грубим."):
            found = P.untagged_gender(text)
            self.assertIn(found, (None, "потер"), text)

    def test_affixes_are_allowed(self):
        for source, text in (("Ready{if=f}!{/if}", "Готов{if=f}а{/if}!"),
                             ("The {if=x}best{/if}.", "Най{if=x}кращий{/if}.")):
            self.assertFalse(P.new_conditional_gluing(source, text), text)


class BuildPartialWarningTests(unittest.TestCase):
    def _cfg(self, root):
        tl = root / "game" / "tl" / "ukrainian"
        tl.mkdir(parents=True)
        (tl / "script.rpy").write_text(
            'translate ukrainian start_1:\n\n'
            '    # e "Hello"\n    e "Привіт"\n\n'
            '    # e "Old line"\n    e ""\n',
            encoding="utf-8")
        return {"workspace": root, "build_dir": root / "build",
                "tl_language": "ukrainian", "glossary": root / "glossary.json"}

    def test_allow_partial_warns_and_lists_untranslated_rows(self):
        from types import SimpleNamespace
        import renpy_tl.build as B
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = self._cfg(root)
            output = io.StringIO()
            with mock.patch.object(B, "cmd_validate", return_value=1), \
                    contextlib.redirect_stdout(output):
                B.cmd_build(cfg, SimpleNamespace(allow_partial=True))
            text = output.getvalue()
            self.assertIn("УВАГА: 1 рядків без перекладу", text)
            self.assertIn("англійський оригінал", text)
            report = root / "build" / "untranslated.tsv"
            self.assertTrue(report.is_file())
            lines = report.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], "file\tkey\ten")
            self.assertEqual(len(lines), 2)
            self.assertIn("Old line", lines[1])
            self.assertIn("script.rpy", lines[1])
            with zipfile.ZipFile(root / "build" / "ukrainian_patch.zip") as archive:
                content = archive.read("game/tl/ukrainian/script.rpy").decode("utf-8")
            self.assertIn("Привіт", content)
            self.assertIn("Old line", content)

    def test_without_allow_partial_still_fails(self):
        from types import SimpleNamespace
        import renpy_tl.build as B
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = self._cfg(root)
            with mock.patch.object(B, "cmd_validate", return_value=1):
                with self.assertRaises(SystemExit):
                    B.cmd_build(cfg, SimpleNamespace(allow_partial=False))
            self.assertFalse((root / "build" / "ukrainian_patch.zip").exists())


if __name__ == "__main__":
    unittest.main()
