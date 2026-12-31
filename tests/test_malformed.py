"""GPU-free regressions for malformed translation lines and lint parsing."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

from renpy_tl import llm as llm_module
from renpy_tl import validator as validator_module
from renpy_tl.parser import malformed_lines


class MalformedLinesTests(unittest.TestCase):
    def test_strings_lines_require_a_complete_literal(self):
        message = "зламаний рядок old/new: лапки, \\ у кінці або зайвий текст"
        text = (
            'translate ukrainian strings:\n'
            '    old "Start"\n'
            '    new "abc"def""\n'
            '    new "abc' + '\\' + '\n'
        )
        self.assertEqual(
            malformed_lines(text, "ukrainian"),
            [(3, message), (4, message)],
        )

    def test_dialogue_errors_and_allowed_suffixes(self):
        text = (
            'translate ukrainian start:\n'
            '    e "abc\n'
            '    e "abc" trailing\n'
            '    e "abc" # comment\n'
            '    e "abc" with vpunch\n'
            '    "Cove" "" with vpunch\n'
            '    define value = "unterminated\n'
        )
        self.assertEqual(
            malformed_lines(text, "ukrainian"),
            [
                (2, "незакритий рядок (немає закривних лапок)"),
                (3, "зайвий текст після лапок: trailing"),
            ],
        )

    def test_multiple_suffix_is_allowed(self):
        text = (
            'translate ukrainian start:\n'
            '    Ne "{i}*цілує*{/i}" (multiple=2)\n'
            '    Ne "x" (multiple=2) with dissolve\n'
            '    Ne "x" ( multiple = 2 ) with dissolve\n'
        )
        self.assertEqual(malformed_lines(text, "ukrainian"), [])

    def test_invalid_multiple_suffix_still_fails(self):
        text = (
            'translate ukrainian start:\n'
            '    Ne "x" (multiple=)\n'
            '    Ne "x" (multiple=x)\n'
            '    Ne "x" garbage\n'
        )
        self.assertEqual(
            malformed_lines(text, "ukrainian"),
            [
                (2, "зайвий текст після лапок: (multiple=)"),
                (3, "зайвий текст після лапок: (multiple=x)"),
                (4, "зайвий текст після лапок: garbage"),
            ],
        )


class ValidateAndApplyTests(unittest.TestCase):
    @staticmethod
    def cfg(root):
        return {
            "workspace": root,
            "cache": root / "cache/translations.jsonl",
            "glossary": root / "glossary.json",
            "build_dir": root / "build",
        }

    def test_validate_rejects_broken_old_new_lines(self):
        for suffix in ('    new "abc"def""\n', '    new "abc' + '\\' + '\n'):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                path = root / "game/tl/ukrainian/script.rpy"
                path.parent.mkdir(parents=True)
                path.write_text(
                    "translate ukrainian strings:\n\n" + suffix,
                    encoding="utf-8",
                )
                fake_run = SimpleNamespace(returncode=0, stdout="")
                output = io.StringIO()
                with mock.patch.object(validator_module, "write_extras"), \
                        mock.patch.object(validator_module, "run_renpy", return_value=fake_run) as run:
                    with contextlib.redirect_stdout(output):
                        with self.assertRaises(SystemExit) as raised:
                            validator_module.cmd_validate(
                                self.cfg(root), SimpleNamespace(report=None))
                self.assertEqual(raised.exception.code, 1)
                self.assertIn("зламаний рядок old/new", output.getvalue())
                run.assert_called_once_with(self.cfg(root), "lint", "--error-code", "--no-orphan-tl")

    def test_apply_leaves_broken_file_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            text = (
                'translate ukrainian start:\n\n'
                '    # e "Hello"\n'
                '    e "Привіт"\n\n'
                'translate ukrainian strings:\n\n'
                '    new "abc"def""\n'
            )
            path.write_text(text, encoding="utf-8")
            item = llm_module.parse(text, "ukrainian")[1][0]
            manual = root / "cache/manual.jsonl"
            manual.parent.mkdir(parents=True)
            manual.write_text(
                json.dumps({"key": item.key, "uk": "Змінене"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            before = path.read_bytes()
            with self.assertRaises(SystemExit) as raised:
                llm_module.cmd_apply(
                    self.cfg(root), SimpleNamespace(file=None, only=None))
            self.assertIn("script.rpy:", str(raised.exception))
            self.assertEqual(path.read_bytes(), before)

    def test_new_style_lint_diagnostic_stops_validate(self):
        diagnostic = 'File "game/tl/ukrainian/bad.rpy", line 3: could not parse string\n'
        self.assertEqual(
            validator_module.new_tl_lint_lines(diagnostic),
            ["game/tl/ukrainian/bad.rpy:3 could not parse string"],
        )
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            path.write_text(
                'translate ukrainian start:\n\n'
                '    # e "Hello"\n'
                '    e "Привіт"\n',
                encoding="utf-8",
            )
            fake_run = SimpleNamespace(returncode=0, stdout=diagnostic)
            output = io.StringIO()
            with mock.patch.object(validator_module, "write_extras"), \
                    mock.patch.object(validator_module, "run_renpy", return_value=fake_run) as run:
                with contextlib.redirect_stdout(output):
                    with self.assertRaises(SystemExit) as raised:
                        validator_module.cmd_validate(
                            self.cfg(root), SimpleNamespace(report=None))
            self.assertEqual(raised.exception.code, 1)
            self.assertIn("game/tl/ukrainian/bad.rpy:3 could not parse string", output.getvalue())
            run.assert_called_once_with(self.cfg(root), "lint", "--error-code", "--no-orphan-tl")

    def test_lint_returncode_still_fails_validate(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "game/tl/ukrainian/script.rpy"
            path.parent.mkdir(parents=True)
            path.write_text(
                'translate ukrainian start:\n\n'
                '    # e "Hello"\n'
                '    e "Привіт"\n',
                encoding="utf-8",
            )
            fake_run = SimpleNamespace(returncode=1, stdout="")
            output = io.StringIO()
            with mock.patch.object(validator_module, "write_extras"), \
                    mock.patch.object(validator_module, "run_renpy", return_value=fake_run) as run:
                with contextlib.redirect_stdout(output):
                    with self.assertRaises(SystemExit) as raised:
                        validator_module.cmd_validate(
                            self.cfg(root), SimpleNamespace(report=None))
            self.assertEqual(raised.exception.code, 1)
            self.assertIn("lint: є проблеми", output.getvalue())
            run.assert_called_once_with(
                self.cfg(root), "lint", "--error-code", "--no-orphan-tl")



if __name__ == "__main__":
    unittest.main()