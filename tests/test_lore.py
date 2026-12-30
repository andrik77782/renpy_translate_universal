import json
import tempfile
import unittest
from pathlib import Path

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from tests import _bootstrap  # noqa: F401

import pipeline as P


TL_SOURCE = '''translate ukrainian start_z1:
    # Z "Hello there, sister."
    Z "Привіт, сестро."

translate ukrainian start_zt1:
    # Zt "I wonder about her."
    Zt "Цікаво, що вона думає."

translate ukrainian start_w1:
    # W "Yes, brother."
    W "Так, брате."

translate ukrainian start_n1:
    # "The room is dark."
    "Кімната темна."

translate ukrainian strings:
    old "Menu"
    new "Меню"
'''


def _make_profile(tmp, lore_data=None, min_lines=1):
    tmp = Path(tmp)
    workspace = tmp / "workspace"
    tl = workspace / "game" / "tl" / "ukrainian" / "scripts"
    tl.mkdir(parents=True)
    (tl / "a.rpy").write_text(TL_SOURCE, encoding="utf-8")
    glossary_path = tmp / "glossary.json"
    glossary = {
        "style": "Жива українська.",
        "address": "До своїх — «ти».",
        "player": {"rule": "Гравець — Затон, чоловік."},
        "terms": {"cum": "кінчати (дієсл.)", "House": "Дім"},
        "characters": {"Z, Zt": "Затон — чоловік", "W": "Захра — жінка"},
    }
    glossary_path.write_text(json.dumps(glossary, ensure_ascii=False), encoding="utf-8")
    lore_path = tmp / "lore.json"
    if lore_data is not None:
        lore_path.write_text(json.dumps(lore_data, ensure_ascii=False), encoding="utf-8")
    cfg = {
        "workspace": workspace,
        "cache": tmp / "cache" / "translations.jsonl",
        "build_dir": tmp / "build",
        "glossary": glossary_path,
        "lore": lore_path,
        "llm": {"model": "test-model", "base_url": "http://127.0.0.1:9/v1",
                "temperature": 0.1},
        "lore_min_lines": min_lines,
    }
    return cfg


def _glossary_text(glossary_path, rel="scripts/a.rpy"):
    raw = Path(glossary_path).read_text(encoding="utf-8")
    return raw + "\nCurrent script file: " + rel


class LoreSelectionTests(unittest.TestCase):
    def test_selective_context_uses_only_relevant_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            lore_data = {
                "story": "Пустеля і Зета.",
                "narration": "Оповідь від другої особи.",
                "files": {"scripts/a.rpy": {"summary": "Затон приходить додому."}},
                "characters": {
                    "Z, Zt": {"uk": "Затон", "title": "Слідопита пустелі",
                              "gender": "чоловіча", "role": "гравець",
                              "notes": "Zt — думки"},
                    "W": {"uk": "Захра", "gender": "жіноча", "role": "володарка Дому"},
                    "A": {"uk": "Айн", "gender": "жіноча"},
                },
            }
            cfg = _make_profile(tmp, lore_data)
            lore = P.load_lore(cfg)
            payload = {
                "context": [{"speaker": "W", "en": "Come here.", "uk": ""}],
                "lines": [{"id": "0", "speaker": "Z", "en": "We need cum now."}],
            }
            text = P.glossary_prompt(cfg, _glossary_text(cfg["glossary"]), payload)
            self.assertIn("Style: Жива українська.", text)
            self.assertIn("Address: До своїх — «ти».", text)
            self.assertIn("Player: Гравець — Затон, чоловік.", text)
            self.assertIn("Story: Пустеля і Зета.", text)
            self.assertIn("Summary of scripts/a.rpy: Затон приходить додому.", text)
            self.assertIn("- Z, Zt = Затон «Слідопита пустелі»", text)
            self.assertIn("- W = Захра", text)
            self.assertNotIn("Айн", text)
            self.assertIn("- cum → кінчати (дієсл.)", text)
            self.assertNotIn("- House →", text)
            self.assertNotIn("Narration rules:", text)
            self.assertIn("Current script file: scripts/a.rpy", text)
            self.assertEqual(set(lore["characters"]), {"Z, Zt", "W", "A"})

    def test_narration_rule_only_when_batch_has_narration(self):
        with tempfile.TemporaryDirectory() as tmp:
            lore_data = {"narration": "Оповідь від 2-ї особи.",
                         "characters": {"Z": {"uk": "Затон"}}}
            cfg = _make_profile(tmp, lore_data)
            glossary_text = _glossary_text(cfg["glossary"])
            narration_payload = {"lines": [{"id": "0", "speaker": "narrator",
                                            "en": "The room is dark."}]}
            text = P.glossary_prompt(cfg, glossary_text, narration_payload)
            self.assertIn("Narration rules: Оповідь від 2-ї особи.", text)
            dialogue_payload = {"lines": [{"id": "0", "speaker": "Z", "en": "Hi."}]}
            text = P.glossary_prompt(cfg, glossary_text, dialogue_payload)
            self.assertNotIn("Narration rules:", text)

    def test_fallback_without_lore_returns_raw_glossary(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_profile(tmp, lore_data=None)
            glossary_text = _glossary_text(cfg["glossary"])
            payload = {"lines": [{"id": "0", "speaker": "Z", "en": "Hi."}]}
            self.assertEqual(P.glossary_prompt(cfg, glossary_text, payload), glossary_text)
            cfg_missing = {"glossary": Path(tmp) / "missing" / "glossary.json"}
            self.assertEqual(P.glossary_prompt(cfg_missing, "{}", payload), "{}")

    def test_glossary_characters_are_fallback_for_lore(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_profile(tmp, lore_data={"characters": {"W": {"uk": "Захра"}}})
            payload = {"lines": [{"id": "0", "speaker": "Zt", "en": "Hi."}]}
            text = P.glossary_prompt(cfg, _glossary_text(cfg["glossary"]), payload)
            self.assertIn("- Z, Zt — Затон — чоловік", text)
            self.assertNotIn("Захра", text)

    def test_fingerprint_changes_only_when_lore_present(self):
        cfg = {"llm": {"base_url": "http://127.0.0.1:9/v1", "model": "m"},
               "gender": {"enabled": False}, "replaceable": []}
        base = P.cache_fingerprint(cfg, "{}")
        self.assertEqual(base, P.cache_fingerprint(cfg, "{}", None))
        with_lore = P.cache_fingerprint(cfg, "{}", '{"characters": {}}')
        self.assertNotEqual(base, with_lore)
        self.assertNotEqual(with_lore,
                            P.cache_fingerprint(cfg, "{}", '{"characters": {"Z": {}}}'))

    def test_lore_json_validated_early(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "lore.json"
            bad.write_text("{broken", encoding="utf-8")
            cfg = {"lore": bad, "glossary": Path(tmp) / "glossary.json"}
            with self.assertRaises(SystemExit):
                P.load_lore(cfg)


class LoreGenerationTests(unittest.TestCase):
    def _chat(self, calls, fail_reduce=False):
        def chat(cfg, system, user, schema):
            payload = json.loads(user)
            calls.append((system, payload))
            if system == P.MAP_SYSTEM:
                lines = payload.get("lines") or ["?"]
                return {"facts": [
                    {"fact": "This speaker is a character of the story.",
                     "quote": lines[0]},
                    {"fact": "The speaker has a role in the Household.",
                     "quote": lines[-1]},
                ]}
            if fail_reduce:
                return {"uk": "Затон"}
            return {
                "uk": "Затон", "title": "Слідопит пустелі", "gender": "чоловіча",
                "role": "гравець, голова Дому", "relations": "чоловік Захри",
                "address_to": "до своїх — «ти»", "voice": "спокійна перша особа",
                "notes": "", "source": "auto",
            }
        return chat

    def test_collect_dialogue_groups_variants_and_skips_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_profile(tmp, lore_data={})
            glossary = json.loads(Path(cfg["glossary"]).read_text(encoding="utf-8"))
            groups = P.collect_dialogue(cfg, glossary, {}, only=None)
            self.assertIn("Z, Zt", groups)
            self.assertEqual(groups["Z, Zt"]["speakers"], {"Z", "Zt"})
            self.assertEqual(len(groups["Z, Zt"]["lines"]), 2)
            self.assertIn("W", groups)
            self.assertNotIn("narrator", groups)
            self.assertNotIn("UI", groups)

    def test_generate_lore_writes_json_review_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_profile(tmp, lore_data={"characters": {
                "A": {"uk": "Айн", "manual": True},
                "W": {"uk": "Захра", "manual": True},
            }, "story": "Пустеля.", "narration": "Оповідь від 2-ї особи."})
            cfg["lore_min_lines"] = 1
            calls = []
            stats = P.generate_lore(cfg, chat=self._chat(calls))
            lore = json.loads(Path(cfg["lore"]).read_text(encoding="utf-8"))
            self.assertEqual(lore["story"], "Пустеля.")
            self.assertEqual(lore["narration"], "Оповідь від 2-ї особи.")
            self.assertTrue(lore["characters"]["W"]["manual"])
            self.assertNotEqual(lore["characters"]["W"].get("source"), "auto")
            self.assertEqual(lore["characters"]["Z, Zt"]["source"], "auto")
            self.assertEqual(lore["characters"]["Z, Zt"]["uk"], "Затон")
            self.assertIn("characters", lore)
            stats_ok = stats["generated"] >= 1
            self.assertTrue(stats_ok)
            review = Path(cfg["build_dir"], "lore_review.tsv").read_text(encoding="utf-8")
            self.assertIn("Z, Zt", review)
            self.assertIn("manual", review)
            self.assertTrue((Path(cfg["cache"]).parent / "lore_chunks.jsonl").is_file())
            # Second run reuses cached chunk facts: no new map calls.
            map_calls_first = sum(1 for system, _ in calls if system == P.MAP_SYSTEM)
            self.assertGreaterEqual(map_calls_first, 1)
            calls.clear()
            P.generate_lore(cfg, chat=self._chat(calls))
            map_calls_second = sum(1 for system, _ in calls if system == P.MAP_SYSTEM)
            self.assertEqual(map_calls_second, 0)
            self.assertTrue(any(system == P.REDUCE_SYSTEM for system, _ in calls))

    def test_generate_lore_preserves_manual_card_added_during_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_profile(tmp, lore_data={"characters": {}})
            calls = []
            base_chat = self._chat(calls)
            added = []

            def chat(cfg, system, user, schema):
                if system == P.MAP_SYSTEM and not added:
                    path = Path(cfg["lore"])
                    data = json.loads(path.read_text(encoding="utf-8"))
                    data.setdefault("characters", {})["Man"] = {
                        "uk": "Ручний персонаж", "title": "", "gender": "",
                        "role": "", "relations": "", "address_to": "",
                        "voice": "", "notes": "", "source": "manual",
                        "manual": True,
                    }
                    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                    added.append(True)
                return base_chat(cfg, system, user, schema)

            P.generate_lore(cfg, chat=chat)
            lore = json.loads(Path(cfg["lore"]).read_text(encoding="utf-8"))
            self.assertEqual(lore["characters"]["Man"]["uk"], "Ручний персонаж")
            self.assertTrue(lore["characters"]["Man"]["manual"])
            self.assertEqual(lore["characters"]["Man"]["source"], "manual")
            self.assertEqual(lore["characters"]["Z, Zt"]["source"], "auto")
            self.assertEqual(lore["characters"]["W"]["source"], "auto")

    def test_generate_lore_limit_leaves_pending_without_cards(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_profile(tmp, lore_data={})
            cfg["lore_min_lines"] = 2  # only the Z, Zt group qualifies
            calls = []
            stats = P.generate_lore(cfg, chat=self._chat(calls), limit=0)
            lore = json.loads(Path(cfg["lore"]).read_text(encoding="utf-8"))
            self.assertEqual(lore["characters"], {})
            self.assertEqual(stats["pending"], 1)
            self.assertEqual(calls, [])

    def test_reduce_error_is_reported_not_fatal(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_profile(tmp, lore_data={})
            cfg["lore_min_lines"] = 2
            calls = []
            stats = P.generate_lore(cfg, chat=self._chat(calls, fail_reduce=True))
            self.assertEqual(stats["errors"], 1)
            review = Path(cfg["build_dir"], "lore_review.tsv").read_text(encoding="utf-8")
            self.assertIn("error:", review)

    def test_validate_map_requires_verbatim_quote(self):
        lines = ["Hello there, sister.", "I wonder about her."]
        result = {"facts": [
            {"fact": "Zaton greets his sister.", "quote": "Hello there, sister."},
            {"fact": "Paraphrased quote is dropped.", "quote": "Hi sis, how are you?"},
            {"fact": "Missing quote is dropped.", "quote": ""},
            "legacy string fact is dropped",
        ]}
        facts, rejected = P._validate_map(result, lines)
        self.assertEqual(rejected, 3)
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["quote"], "Hello there, sister.")

    def test_generate_lore_uses_only_evidence_backed_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_profile(tmp, lore_data={})
            cfg["lore_min_lines"] = 2
            calls = []

            def chat(cfg, system, user, schema):
                payload = json.loads(user)
                calls.append((system, payload))
                if system == P.MAP_SYSTEM:
                    return {"facts": [
                        {"fact": "Zaton is the player character.",
                         "quote": "Hello there, sister."},
                        {"fact": "Invented fact with fake quote.",
                         "quote": "I am the king of the desert."},
                    ]}
                return {
                    "uk": "Затон", "title": "", "gender": "чоловіча",
                    "role": "", "relations": "", "address_to": "", "voice": "",
                    "notes": "", "source": "auto",
                }

            stats = P.generate_lore(cfg, chat=chat)
            self.assertEqual(stats["rejected_facts"], 1)
            self.assertEqual(stats["errors"], 0)
            reduce_payload = [payload for system, payload in calls
                              if system == P.REDUCE_SYSTEM][0]
            self.assertEqual(len(reduce_payload["facts"]), 1)
            self.assertIn("Hello there, sister.", reduce_payload["facts"][0])
            self.assertNotIn("Invented fact", json.dumps(reduce_payload))

    def test_generate_lore_marks_no_evidence_when_all_facts_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_profile(tmp, lore_data={})
            cfg["lore_min_lines"] = 2

            def chat(cfg, system, user, schema):
                if system == P.MAP_SYSTEM:
                    return {"facts": [{"fact": "Fabricated.",
                                       "quote": "This line does not exist."}]}
                return {"uk": "X", "title": "", "gender": "", "role": "",
                        "relations": "", "address_to": "", "voice": "",
                        "notes": "", "source": "auto"}

            stats = P.generate_lore(cfg, chat=chat)
            self.assertEqual(stats["no_evidence"], 1)
            self.assertEqual(stats["generated"], 0)
            review = Path(cfg["build_dir"], "lore_review.tsv").read_text(encoding="utf-8")
            self.assertIn("no_evidence", review)

    def test_sample_lines_is_even_and_deterministic(self):
        lines = ["line-%d" % i for i in range(1000)]
        self.assertEqual(P.sample_lines(lines, 0), lines)
        self.assertEqual(P.sample_lines(lines[:50], 100), lines[:50])
        sample = P.sample_lines(lines, 100)
        self.assertEqual(len(sample), 100)
        self.assertEqual(sample, P.sample_lines(lines, 100))
        self.assertEqual(sample[0], "line-0")
        self.assertLessEqual(len(P.chunk_lines(sample)), 3)

    def test_merge_lore_keeps_manual_and_sections(self):
        existing = {"story": "S", "characters": {
            "Z": {"uk": "Затон", "manual": True},
            "W": {"uk": "Стара Захра", "source": "auto"},
        }}
        generated = {"Z": {"uk": "Новий Затон", "source": "auto"},
                     "W": {"uk": "Захра", "source": "auto"}}
        merged = P.merge_lore(existing, generated, keys=["Z", "W"])
        self.assertEqual(merged["characters"]["Z"]["uk"], "Затон")
        self.assertEqual(merged["characters"]["W"]["uk"], "Захра")
        self.assertEqual(merged["story"], "S")


class LoreCliTests(unittest.TestCase):
    def test_lore_command_registered(self):
        self.assertIn("lore", P.COMMANDS)
        self.assertEqual(P.COMMANDS["lore"], P.cmd_lore)


if __name__ == "__main__":
    unittest.main()
