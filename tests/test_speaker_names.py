"""GPU-free tests for the deterministic speaker-name QA detector."""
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
import qa_scan as qa
from qa import qa_speaker_names as SN
from renpy_tl import parser as PR

VARIABLES_RPY = """\
define Fa = Character(_("Fangs"), color="#000")
define Faw = Character(_("Fangs (whispering)"), color="#000")
define An = Character(_("Anya"), color="#000")
define A = Character(_("Ain"), color="#000")
define Bru = Character(_("The Brute"), color="#000")
define Decm = Character(_("Decaying man"), color="#000")
define Gen = Character(_("General"), color="#000")
define Wmn = Character(_("Woman"), color="#000")
"""

DEFAULT_STRINGS = {
    "Fangs": "Ікла",
    "Fangs (whispering)": "Ікла (пошепки)",
    "Anya": "Аня",
    "Ain": "Айн",
    "The Brute": "Виродок",
    "Decaying man": "Тлінний чоловік",
    "General": "Генерал",
    "Woman": "Жінка",
}

GLOSSARY = {
    "characters": {
        "Fa, Faw": "Ікла — жіноча; ватажка рейдерів.",
        "An": "Аня — жіноча; рейдерка.",
        "A, Aw": "Айн — жіноча; протеже.",
        "Bru": "Виродок — чоловік; боєць на арені.",
        "Decm": "Тлінний чоловік — чоловік; ватажок Згнилих.",
        "Gen": "Генерал — чоловік; військовий.",
    },
}


def _strings_block(translations):
    parts = ["translate ukrainian strings:\n"]
    for en, uk in translations.items():
        parts.append('\n    old "%s"\n    new "%s"\n' % (en, uk))
    return "".join(parts)


def _dialogue_block(pairs):
    parts = ["translate ukrainian start:\n"]
    for speaker, en, uk in pairs:
        parts.append('\n    # %s "%s"\n    %s "%s"\n' % (speaker, en, speaker, uk))
    return "".join(parts)


def _make_profile(tmp, strings=None, dialogue=()):
    profile = Path(tmp)
    game = profile / "workspace" / "game"
    (game / "scripts").mkdir(parents=True)
    tl = game / "tl" / "ukrainian" / "scripts"
    tl.mkdir(parents=True)
    (game / "scripts" / "01_variables.rpy").write_text(
        VARIABLES_RPY, encoding="utf-8")
    (tl / "01_variables.rpy").write_text(
        _strings_block(strings if strings is not None else DEFAULT_STRINGS),
        encoding="utf-8")
    (tl / "dialogue.rpy").write_text(_dialogue_block(dialogue), encoding="utf-8")
    glossary = profile / "glossary.json"
    glossary.write_text(json.dumps(GLOSSARY, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    return {
        "workspace": profile / "workspace",
        "game_dir": game,
        "cache": profile / "cache" / "translations.jsonl",
        "build_dir": profile / "build",
        "glossary": glossary,
        "lore": profile / "lore.json",
        "llm": {"model": "test", "base_url": "http://127.0.0.1:9/v1"},
    }


class SpeakerNameTests(unittest.TestCase):
    def test_display_name_pairs_normalization(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_profile(d)
            pairs = SN.display_name_pairs(cfg)
            self.assertEqual(set(pairs), {"Fangs", "Anya", "Ain",
                                          "The Brute", "Decaying man",
                                          "General"})
            self.assertEqual(pairs["Fangs"], {"Ікла"})
            self.assertNotIn("Fangs (whispering)", pairs)
            self.assertNotIn("Woman", pairs)  # generic label
            self.assertEqual(pairs["The Brute"], {"Виродок"})

    def test_fangs_conflict_flagged(self):
        row = {"key": "start:0:x", "file": "d.rpy", "line": 3,
               "speaker": "Fa", "origin": "cache",
               "en": "You called, Fangs?", "uk": "Ти кликала, Фенгс?"}
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_profile(d)
            results = SN.name_conflicts([row], cfg)
        self.assertEqual(len(results), 1)
        self.assertIs(results[0][0], row)
        self.assertIn("«Fangs»", results[0][1])
        self.assertIn("«Ікла»", results[0][1])

    def test_fangs_case_forms_are_ok(self):
        rows = [
            {"key": "s%d" % i, "file": "d.rpy", "line": i, "speaker": "Fa",
             "origin": "cache", "en": "You called, Fangs?", "uk": uk}
            for i, uk in enumerate(("Ти кликала, Ікла?", "З Іклами",
                                    "Боялися Іклів"), start=1)
        ]
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_profile(d)
            self.assertEqual(SN.name_conflicts(rows, cfg), [])

    def test_anya_case_forms(self):
        ok = ("Де Аня?", "Бачив Аню.", "Сказав Анею.", "Думав про Ані.")
        rows = [
            {"key": "s%d" % i, "file": "d.rpy", "line": i, "speaker": "An",
             "origin": "cache", "en": "Where is Anya?", "uk": uk}
            for i, uk in enumerate(ok, start=1)
        ]
        bad = {"key": "s9", "file": "d.rpy", "line": 9, "speaker": "An",
               "origin": "cache", "en": "Where is Anya?", "uk": "Де Анья?"}
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_profile(d)
            self.assertEqual(SN.name_conflicts(rows, cfg), [])
            results = SN.name_conflicts([bad], cfg)
        self.assertEqual(len(results), 1)
        self.assertIn("«Anya»", results[0][1])
        self.assertIn("«Аня»", results[0][1])

    def test_the_brute_article_and_forms(self):
        rows = [
            {"key": "s1", "file": "d.rpy", "line": 1, "speaker": "Bru",
             "origin": "cache", "en": "the Brute is coming",
             "uk": "Ось іде Виродка."},
            {"key": "s2", "file": "d.rpy", "line": 2, "speaker": "Bru",
             "origin": "cache", "en": "The Brute is coming",
             "uk": "Ось іде Виродок."},
        ]
        bad = {"key": "s3", "file": "d.rpy", "line": 3, "speaker": "Bru",
               "origin": "cache", "en": "the Brute is coming",
               "uk": "Ось іде Громило."}
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_profile(d)
            self.assertEqual(SN.name_conflicts(rows, cfg), [])
            results = SN.name_conflicts([bad], cfg)
        self.assertEqual(len(results), 1)
        self.assertIn("«The Brute»", results[0][1])
        self.assertIn("«Виродок»", results[0][1])

    def test_false_positives_are_not_caught(self):
        rows = [
            {"key": "s1", "file": "d.rpy", "line": 1, "speaker": "A",
             "origin": "cache", "en": "Ain't it work in general?",
             "uk": "Хіп щось не працює загалом?"},
        ]
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_profile(d)
            self.assertEqual(SN.name_conflicts(rows, cfg), [])

    def test_display_name_conflict_detail(self):
        strings = dict(DEFAULT_STRINGS, **{"Fangs": "Фенгс"})
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_profile(d, strings=strings)
            rows, _findings, _summary = qa.scan(cfg)
            results = SN.name_conflicts(rows, cfg)
        details = [detail for _row, detail in results
                   if detail.startswith("розбіжність")]
        self.assertEqual(len(details), 1)
        self.assertIn("«Fangs»", details[0])
        self.assertIn("«Фенгс»", details[0])
        self.assertIn("«Ікла»", details[0])

    def test_scan_integration_and_allowlist(self):
        dialogue = (("Fa", "You called, Fangs?", "Ти кликала, Фенгс?"),)
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_profile(d, dialogue=dialogue)
            rows, findings, _summary = qa.scan(cfg)
            named = [f for f in findings if f["category"] == "speaker_name"]
            self.assertEqual(len(named), 1)
            self.assertEqual(named[0]["severity"], "warning")
            self.assertIn("«Ікла»", named[0]["detail"])
            cfg["warning_allowlist"] = [named[0]["key"]]
            _rows, findings, _summary = qa.scan(cfg)
            self.assertEqual(
                [f for f in findings if f["category"] == "speaker_name"], [])
            with mock.patch.object(SN.cn, "_game_dir", return_value=None):
                _rows, findings, _summary = qa.scan(cfg)
            self.assertEqual(
                [f for f in findings if f["category"] == "speaker_name"], [])


if __name__ == "__main__":
    unittest.main()