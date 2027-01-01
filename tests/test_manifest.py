import contextlib
import csv
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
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


def _args(**values):
    defaults = {"update": False, "limit": None, "only": None, "force": False,
                "keys": None, "changed": False}
    defaults.update(values)
    return type("Args", (), defaults)()


def _project(tmp):
    root = Path(tmp)
    tl = root / "game/tl/ukrainian"
    tl.mkdir(parents=True)
    for name in ("script.rpy", "other.rpy"):
        (tl / name).write_text(SOURCE, encoding="utf-8")
        (root / "game" / name).write_text("source " + name, encoding="utf-8")
    glossary = root / "glossary.json"
    glossary.write_text("{}\n", encoding="utf-8")
    cfg = {
        "workspace": root,
        "cache": root / "cache/translations.jsonl",
        "glossary": glossary,
        "build_dir": root / "build",
        "llm": {"base_url": "http://localhost/v1", "model": "m"},
    }
    return cfg


class ManifestTests(unittest.TestCase):
    def test_compute_manifest_filters_and_sorts_sources(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = {"workspace": root, "cache": root / "cache/translations.jsonl"}
            game = root / "game"
            files = {
                "scripts/a.rpy": b"a",
                "scripts/b.RPY": b"b",
                "scripts/c.rpym": b"c",
                "scripts/d.rpyc": b"d",
                "scripts/e.png": b"e",
                "scripts/f_ren.py": b"f",
                "tl/ukrainian/ignored.rpy": b"ignored",
                "saves/ignored.rpy": b"ignored",
                "cache/ignored.rpy": b"ignored",
            }
            for rel, data in files.items():
                path = game / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            data = P.compute_manifest(cfg)
            expected = ["scripts/a.rpy", "scripts/b.RPY", "scripts/c.rpym"]
            self.assertEqual(list(data["files"]), expected)
            self.assertEqual(data["version"], 1)
            for rel in expected:
                self.assertEqual(data["files"][rel],
                                 hashlib.sha256(files[rel]).hexdigest())

    def test_manifest_update_is_atomic_utf8_and_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _project(d)
            with contextlib.redirect_stdout(io.StringIO()):
                P.cmd_manifest(cfg, _args(update=True))
            path = P.manifest_path(cfg)
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertTrue(raw.endswith(b"\n"))
            data = json.loads(raw.decode("utf-8"))
            self.assertEqual(data["version"], 1)
            with contextlib.redirect_stdout(io.StringIO()):
                P.cmd_manifest(cfg, _args(update=True))
            self.assertEqual(path.read_bytes(), raw)

    def test_diff_manifests_sorts_all_statuses(self):
        old = {"z.rpy": "0", "b.rpy": "1", "same.rpy": "x"}
        new = {"c.rpy": "2", "a.rpy": "3", "b.rpy": "4", "same.rpy": "x"}
        self.assertEqual(P.diff_manifests(old, new), {
            "added": ["a.rpy", "c.rpy"], "changed": ["b.rpy"], "removed": ["z.rpy"],
        })

    def test_manifest_without_saved_file_requests_update(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _project(d)
            with self.assertRaisesRegex(SystemExit, "manifest --update"):
                P.cmd_manifest(cfg, _args())

    def test_manifest_report_contains_change_hashes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = _project(root)
            with contextlib.redirect_stdout(io.StringIO()):
                P.cmd_manifest(cfg, _args(update=True))
            old = P.load_manifest(P.manifest_path(cfg))["files"]
            (root / "game/script.rpy").write_text("changed", encoding="utf-8")
            (root / "game/new.rpym").write_text("new", encoding="utf-8")
            (root / "game/other.rpy").unlink()
            with contextlib.redirect_stdout(io.StringIO()):
                P.cmd_manifest(cfg, _args())
            report = root / "build/source_changes.tsv"
            raw = report.read_text(encoding="utf-8")
            self.assertEqual(raw.splitlines()[0], "status\tfile\told_sha256\tnew_sha256")
            rows = {row["file"]: row for row in csv.DictReader(
                io.StringIO(raw), delimiter="\t")}
            self.assertEqual(set(rows), {"script.rpy", "other.rpy", "new.rpym"})
            self.assertEqual(rows["script.rpy"]["status"], "changed")
            self.assertEqual(rows["script.rpy"]["old_sha256"], old["script.rpy"])
            self.assertEqual(rows["script.rpy"]["new_sha256"],
                             hashlib.sha256(b"changed").hexdigest())
            self.assertEqual(rows["other.rpy"]["status"], "removed")
            self.assertEqual(rows["other.rpy"]["old_sha256"], old["other.rpy"])
            self.assertEqual(rows["other.rpy"]["new_sha256"], "")
            self.assertEqual(rows["new.rpym"]["status"], "added")
            self.assertEqual(rows["new.rpym"]["old_sha256"], "")
            self.assertEqual(rows["new.rpym"]["new_sha256"],
                             hashlib.sha256(b"new").hexdigest())

    def test_translate_changed_processes_only_changed_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = _project(root)
            with contextlib.redirect_stdout(io.StringIO()):
                P.cmd_manifest(cfg, _args(update=True))
            (root / "game/script.rpy").write_text("changed", encoding="utf-8")
            calls = []

            def fake_ask(_cfg, glossary, payload, **kwargs):
                calls.append(glossary)
                return {row["id"]: "Привіт" for row in payload["lines"]}

            with mock.patch.object(P, "ask_llm", side_effect=fake_ask) as ask:
                with contextlib.redirect_stdout(io.StringIO()):
                    P.cmd_translate(cfg, _args(changed=True))
            ask.assert_called_once()
            self.assertIn("Current script file: script.rpy", calls[0])
            script = root / "game/tl/ukrainian/script.rpy"
            other = root / "game/tl/ukrainian/other.rpy"
            self.assertEqual([it.current for it in P.parse(
                script.read_text(encoding="utf-8"))[1]], ["Привіт"])
            self.assertEqual([it.current for it in P.parse(
                other.read_text(encoding="utf-8"))[1]], [""])

    def test_translate_changed_includes_untranslated_ui_strings(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = _project(root)
            with contextlib.redirect_stdout(io.StringIO()):
                P.cmd_manifest(cfg, _args(update=True))
            ui = root / "game/tl/ukrainian/ui_strings.rpy"
            ui.write_text(SOURCE, encoding="utf-8")
            calls = []

            def fake_ask(_cfg, glossary, payload, **kwargs):
                calls.append(glossary)
                return {row["id"]: "Привіт" for row in payload["lines"]}

            with mock.patch.object(P, "ask_llm", side_effect=fake_ask) as ask:
                with contextlib.redirect_stdout(io.StringIO()):
                    P.cmd_translate(cfg, _args(changed=True))
            ask.assert_called_once()
            self.assertIn("Current script file: ui_strings.rpy", calls[0])
            self.assertEqual([it.current for it in P.parse(
                ui.read_text(encoding="utf-8"))[1]], ["Привіт"])

    def test_translate_changed_with_translated_ui_does_not_call_llm(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = _project(root)
            with contextlib.redirect_stdout(io.StringIO()):
                P.cmd_manifest(cfg, _args(update=True))
            ui = root / "game/tl/ukrainian/ui_strings.rpy"
            ui.write_text(SOURCE.replace('e ""', 'e "Привіт"'), encoding="utf-8")
            with mock.patch.object(P, "ask_llm") as ask:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    result = P.cmd_translate(cfg, _args(changed=True))
            self.assertEqual(result, 0)
            ask.assert_not_called()
            self.assertIn("translate: змінених джерел немає", out.getvalue())

    def test_translate_changed_without_manifest_requests_update(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _project(d)
            with self.assertRaisesRegex(SystemExit, "manifest --update"):
                P.cmd_translate(cfg, _args(changed=True))

    def test_translate_changed_with_no_changes_does_not_call_llm(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _project(d)
            with contextlib.redirect_stdout(io.StringIO()):
                P.cmd_manifest(cfg, _args(update=True))
            with mock.patch.object(P, "ask_llm") as ask:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    P.cmd_translate(cfg, _args(changed=True))
            ask.assert_not_called()
            self.assertIn("translate: змінених джерел немає", out.getvalue())

    def test_cli_registers_manifest_and_accepts_changed(self):
        self.assertIn("manifest", P.COMMANDS)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            config = root / "config.json"
            config.write_text(json.dumps({
                "workspace": str(root), "cache": str(root / "cache/translations.jsonl"),
                "glossary": str(root / "glossary.json"),
                "llm": {"base_url": "http://localhost/v1", "model": "m"},
            }), encoding="utf-8")
            seen = {}

            def fake_translate(_cfg, args):
                seen["changed"] = args.changed

            with mock.patch.dict(P.COMMANDS, {"translate": fake_translate}):
                P.main(["translate", "--changed", "--config", str(config)])
            self.assertTrue(seen["changed"])


if __name__ == "__main__":
    unittest.main()
