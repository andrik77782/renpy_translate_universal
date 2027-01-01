"""GPU-free tests for the deterministic hunspell spellcheck gate."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P
from renpy_tl import spellcheck


class FakeDictionary:
    def __init__(self, known):
        self.known = set(known)
        self.calls = 0

    def lookup(self, word):
        self.calls += 1
        return word in self.known


KNOWN = {
    "похмуре", "місиво", "принаймні", "гнітюче", "нас", "троє", "він", "один",
    "хто", "хай", "йому", "біс", "не", "діставай", "мене", "текст", "слово",
    "хазім", "хто-небудь", "будь-що", "м-м", "там", "таке", "спочатку",
}
DICT_DIR = ROOT / "tests" / "_fake_dict_dir"


def make_cfg(dict_dir=DICT_DIR, **spellcheck_extra):
    section = {"enabled": True, "dict_dir": str(dict_dir),
               "allow_words": [], "allow_stems": []}
    section.update(spellcheck_extra)
    return {"spellcheck": section}


class SpellcheckUnitTests(unittest.TestCase):
    def setUp(self):
        spellcheck.reset_cache()
        self.addCleanup(spellcheck.reset_cache)
        spellcheck._DICTIONARY_CACHE[str(DICT_DIR)] = FakeDictionary(KNOWN)

    def test_disabled_section_returns_nothing(self):
        self.assertEqual(spellcheck.unknown_words("похуре", {}), [])
        self.assertEqual(spellcheck.unknown_words(
            "похуре", {"spellcheck": {"enabled": False}}), [])
        self.assertEqual(spellcheck.spellcheck_errors("похуре", {}), [])

    def test_missing_dictionary_never_breaks(self):
        cfg = make_cfg(ROOT / "tests" / "_no_such_dict_dir")
        self.assertEqual(spellcheck.unknown_words("похуре", cfg), [])
        self.assertEqual(spellcheck.spellcheck_errors("похуре", cfg), [])

    def test_detects_invented_words(self):
        cfg = make_cfg()
        self.assertEqual(spellcheck.unknown_words("Там таке похуре й гнітюче", cfg),
                         ["похуре"])
        errors = spellcheck.spellcheck_errors("Там таке похуре й гнітюче", cfg)
        self.assertTrue(any("похуре" in e and "dictionary" in e for e in errors), errors)

    def test_case_and_capitalized_lookup(self):
        cfg = make_cfg()
        self.assertEqual(spellcheck.unknown_words(
            "Принаймні, спочатку. Похмуре місиво.", cfg), [])
        self.assertEqual(spellcheck.unknown_words("Принайменш, спочатку.", cfg),
                         ["Принайменш"])

    def test_tags_placeholders_urls_sounds_and_latin_are_skipped(self):
        cfg = make_cfg()
        text = ("{i}Текст{/i} [persistent.da] http://example.com/foo "
                "*Агх* EPB {a=site}Текст{/a} {b}Текст{/b}")
        self.assertEqual(spellcheck.unknown_words(text, cfg), [])

    def test_hyphenated_words_checked_whole_then_parts(self):
        cfg = make_cfg()
        self.assertEqual(spellcheck.unknown_words("хто-небудь будь-що", cfg), [])
        self.assertEqual(spellcheck.unknown_words("Текст-невідоме", cfg),
                         ["Текст-невідоме"])

    def test_apostrophes_and_repeated_tokens(self):
        cfg = make_cfg()
        self.assertEqual(spellcheck.unknown_words("похуре і похуре", cfg), ["похуре"])

    def test_glossary_lore_and_canonical_names_are_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            glossary = base / "glossary.json"
            glossary.write_text(json.dumps({
                "characters": {"A": {"uk": "Рабія"}},
                "terms": {"Zeta": "Зета (місто-держава)"},
            }, ensure_ascii=False), encoding="utf-8")
            lore = base / "lore.json"
            lore.write_text(json.dumps({"M": {"uk": "Мернейт"}}, ensure_ascii=False),
                            encoding="utf-8")
            cache_dir = base / "cache"
            cache_dir.mkdir()
            (cache_dir / "canonical.json").write_text(json.dumps(
                {"Z": {"name_uk": "Затон"}}, ensure_ascii=False), encoding="utf-8")
            cfg = make_cfg()
            cfg.update({"glossary": glossary, "lore": lore,
                        "cache": cache_dir / "translations.jsonl"})
            self.assertEqual(spellcheck.unknown_words(
                "Рабія Рабією Мернейт Затону Зета", cfg), [])
            self.assertEqual(spellcheck.unknown_words("Рабія мірнейт", cfg), ["мірнейт"])

    def test_manual_allow_words_and_stems(self):
        cfg = make_cfg(allow_words=["бля"], allow_stems=["трах"])
        self.assertEqual(spellcheck.unknown_words("бля трахати трахаєш", cfg), [])
        self.assertEqual(spellcheck.unknown_words("похуре", cfg), ["похуре"])

    def test_glossary_argument_is_trusted(self):
        cfg = make_cfg()
        glossary = json.dumps({"characters": {"K": {"uk": "Хазіме"}}}, ensure_ascii=False)
        self.assertEqual(spellcheck.unknown_words("Хазіме", cfg, glossary), [])
        self.assertEqual(spellcheck.unknown_words("Хазім", cfg, glossary), [])


class SpellcheckIntegrationTests(unittest.TestCase):
    def setUp(self):
        spellcheck.reset_cache()
        self.addCleanup(spellcheck.reset_cache)
        spellcheck._DICTIONARY_CACHE[str(DICT_DIR)] = FakeDictionary(KNOWN)

    def test_batch_gate_rejects_and_retries_unknown_word(self):
        item = P.Item("k", "It is gloomy there.", "narrator", 0, (0, 0), "")
        calls = []

        def fake_ask(_cfg, _glossary, payload, *args, **kwargs):
            calls.append(payload)
            if len(calls) == 1:
                return {"0": "Там таке похуре."}
            return {"0": "Там таке похмуре."}

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch(make_cfg(), "", [item], [], 2, failures)
        self.assertEqual(len(calls), 2)
        self.assertIn("Unknown Ukrainian word", calls[1]["lines"][0].get("note", ""))
        self.assertEqual(result["k"], "Там таке похмуре.")
        self.assertEqual(failures, [])

    def test_qa_scan_unknown_word_is_warning_and_respects_allowlist(self):
        from qa import qa_scan
        row = {"key": "k1", "file": "scripts/x.rpy", "line": 3, "speaker": "narrator",
               "origin": "cache", "en": "Gloomy.", "uk": "Похуре."}
        findings = qa_scan.row_findings(row, make_cfg())
        hits = [f for f in findings if f["category"] == "unknown_word"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["severity"], "warning")
        self.assertIn("похуре", hits[0]["detail"].casefold())
        allow_cfg = make_cfg()
        allow_cfg["warning_allowlist"] = ["k1"]
        self.assertEqual(
            [f for f in qa_scan.row_findings(row, allow_cfg)
             if f["category"] == "unknown_word"], [])

    def test_qa_scan_disabled_config_adds_no_findings(self):
        from qa import qa_scan
        row = {"key": "k1", "file": "scripts/x.rpy", "line": 3, "speaker": "narrator",
               "origin": "cache", "en": "Gloomy.", "uk": "Похуре."}
        findings = qa_scan.row_findings(row, {})
        self.assertEqual([f for f in findings if f["category"] == "unknown_word"], [])


def _real_dictionary_ready():
    try:
        from spylls.hunspell import Dictionary  # noqa: F401
    except Exception:
        return False
    base = ROOT / "assets" / "hunspell" / "uk_UA"
    return (base / "uk_UA.aff").is_file() and (base / "uk_UA.dic").is_file()


@unittest.skipUnless(_real_dictionary_ready(), "spylls or uk_UA dictionary missing")
class RealDictionaryTests(unittest.TestCase):
    def test_real_dictionary_flags_invented_words(self):
        spellcheck.reset_cache()
        self.addCleanup(spellcheck.reset_cache)
        cfg = make_cfg(ROOT / "assets" / "hunspell" / "uk_UA")
        self.assertEqual(spellcheck.unknown_words("Таке похмуре місиво", cfg), [])
        self.assertEqual(spellcheck.unknown_words("Таке похуре", cfg), ["похуре"])
        self.assertEqual(spellcheck.unknown_words("Потворщину. Принайменш", cfg),
                         ["Потворщину", "Принайменш"])


if __name__ == "__main__":
    unittest.main()
