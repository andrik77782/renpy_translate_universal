import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import qa_technical as qa


class QA01CoreTests(unittest.TestCase):
    def test_player_valid_and_issue_schema(self):
        self.assertEqual(qa.check_pair("Hello, [player]!", "Привіт, [player]!"), [])
        issues = qa.check_pair("Hello, [player]!", "Привіт!")
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(set(issue), {"code", "severity", "source", "translation", "message"})
        self.assertEqual(issue["code"], "QA-01")
        self.assertEqual(issue["severity"], "ERROR")
        self.assertEqual(issue["source"], "Hello, [player]!")
        self.assertEqual(issue["translation"], "Привіт!")
        self.assertIn("[player]", issue["message"])

    def test_renamed_interpolation_is_error(self):
        issues = qa.check_pair("Hello, [player]!", "Привіт, [name]!")
        self.assertEqual(len(issues), 1)
        self.assertIn("[player]", issues[0]["message"])
        self.assertIn("[name]", issues[0]["message"])

    def test_qiu_nickname(self):
        source = "[qiu.nickname] says hello"
        self.assertEqual(qa.check_pair(source, "[qiu.nickname] каже привіт"), [])
        self.assertEqual(len(qa.check_pair(source, "Хтось каже привіт")), 1)

    def test_var_placeholder(self):
        self.assertEqual(qa.check_pair("Value [VAR_0]", "Значення [VAR_0]"), [])
        self.assertEqual(len(qa.check_pair("Value [VAR_0]", "Значення")), 1)

    def test_duplicate_multiset(self):
        source = "[name] loves [name]"
        self.assertEqual(qa.check_pair(source, "[name] кохає [name]"), [])
        issues = qa.check_pair(source, "[name] кохає")
        self.assertEqual(len(issues), 1)
        self.assertIn("EN=2, UK=1", issues[0]["message"])

    def test_literal_double_open_bracket_is_not_variable(self):
        self.assertEqual(qa.interpolation_tokens("Use [[ for a bracket"), [])
        self.assertEqual(qa.check_pair(
            "Use [[ for a bracket", "Використай [[ для дужки"), [])

    def test_nested_brackets_are_one_interpolation(self):
        source = "[outer[inner]] and [a[b[c]]]"
        self.assertEqual(qa.interpolation_tokens(source), ["[outer[inner]]", "[a[b[c]]]"])
        self.assertEqual(qa.check_pair(source, "[outer[inner]] і [a[b[c]]]"), [])
        self.assertEqual(len(qa.check_pair(source, "[outer] і [a[b[c]]]")), 1)

    def test_escape_sequences(self):
        self.assertEqual(qa.interpolation_tokens(r"\[player]"), [])
        self.assertEqual(qa.interpolation_tokens(r"\\[player]"), ["[player]"])
        self.assertEqual(qa.interpolation_tokens(r"[foo\]bar]"), [r"[foo\]bar]"])
        self.assertEqual(qa.check_pair(r"\[player]", r"\[player]"), [])

    def test_service_markers_and_tags_are_not_raw_variables(self):
        text = "[[VAR_0]] [[TAG_0]] {color=[player]}"
        self.assertEqual(qa.interpolation_tokens(text), [])
        self.assertEqual(qa.interpolation_tokens("[VAR_0]"), ["[VAR_0]"])

    def test_malformed_interpolation_produces_diagnostic(self):
        issues = qa.check_pair("Broken [player", "Broken [player")
        self.assertEqual(len(issues), 1)
        self.assertIn("незакрита", issues[0]["message"])


class QA01AdapterTests(unittest.TestCase):
    def _workspace(self, root, name, text):
        tl = Path(root) / "game" / "tl" / "ukrainian"
        tl.mkdir(parents=True, exist_ok=True)
        path = tl / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_real_dialogue_format_and_physical_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._workspace(
                tmp, "script.rpy",
                'translate ukrainian start:\n\n'
                '    # e "Hello, [player]!"\n'
                '    e "Привіт!"\n')
            before = path.read_bytes()
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["line"], 4)
            self.assertEqual(issues[0]["file"], "script.rpy")
            self.assertEqual(issues[0]["line"], 4)
            self.assertEqual(summary["checked_pairs"], 1)
            self.assertEqual(path.read_bytes(), before)

    def test_real_old_new_format_and_physical_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "Hello, [player]!"\n'
                '    new "Привіт!"\n')
            before = path.read_bytes()
            rows, issues, _ = qa.scan({"workspace": tmp})
            self.assertEqual(rows[0]["line"], 3)
            self.assertEqual(issues[0]["line"], 3)
            self.assertEqual(issues[0]["speaker"], "UI")
            self.assertEqual(path.read_bytes(), before)

    def test_cli_dry_run_does_not_write_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "script.rpy",
                'translate ukrainian strings:\n'
                '    old "Hello, [player]!"\n'
                '    new "Привіт!"\n')
            config = Path(tmp) / "config.json"
            config.write_text(json.dumps({"workspace": tmp}), encoding="utf-8")
            out = Path(tmp) / "report.json"
            with contextlib.redirect_stdout(io.StringIO()):
                result = qa.main(["--config", str(config), "--dry-run", "--out", str(out)])
            self.assertEqual(result, 1)
            self.assertFalse(out.exists())



class QA02CoreTests(unittest.TestCase):
    def assert_qa02(self, source, translation):
        issues = qa.check_tags_pair(source, translation)
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(set(issue), {"code", "severity", "source", "translation", "message"})
        self.assertEqual(issue["code"], "QA-02")
        self.assertEqual(issue["severity"], "ERROR")
        self.assertEqual(issue["source"], source)
        self.assertEqual(issue["translation"], translation)
        return issue

    def test_valid_formatting_move(self):
        self.assertEqual(qa.check_tags_pair(
            "Hello {b}world{/b}!", "Привіт! {b}світ{/b}"), [])

    def test_valid_nested_reorder(self):
        self.assertEqual(qa.check_tags_pair(
            "{b}Hello {i}world{/i}{/b}",
            "{i}Привіт {b}світ{/b}{/i}"), [])

    def test_lost_opening_and_closing_tags(self):
        issue = self.assert_qa02("{b}Hello{/b}", "Привіт")
        self.assertIn("{/b}", issue["message"])
        self.assertIn("{b}", issue["message"])

    def test_added_tags(self):
        issue = self.assert_qa02("Hello", "{b}Привіт{/b}")
        self.assertIn("додатково", issue["message"])

    def test_duplicate_tags_are_counted(self):
        issue = self.assert_qa02("{b}Hello{/b}", "{b}{b}Привіт{/b}{/b}")
        self.assertIn("EN=1, UK=2", issue["message"])

    def test_color_parameter_change(self):
        issue = self.assert_qa02(
            "{color=#ffffff}Hello{/color}", "{color=#000000}Привіт{/color}")
        self.assertIn("#ffffff", issue["message"])
        self.assertIn("#000000", issue["message"])

    def test_size_parameter_change(self):
        issue = self.assert_qa02(
            "{size=+10}Hello{/size}", "{size=+20}Привіт{/size}")
        self.assertIn("+10", issue["message"])
        self.assertIn("+20", issue["message"])

    def test_missing_close_is_reported_for_both_texts(self):
        issue = self.assert_qa02("{b}Hello", "{b}Привіт")
        self.assertIn("EN (оригінал):", issue["message"])
        self.assertIn("UK:", issue["message"])
        self.assertIn("незакритий", issue["message"])

    def test_crossing_nesting_is_error(self):
        issue = self.assert_qa02(
            "{b}{i}Hello{/i}{/b}", "{b}{i}Привіт{/b}{/i}")
        self.assertIn("UK:", issue["message"])
        self.assertIn("вкладеність", issue["message"])

    def test_original_defect_does_not_hide_valid_translation(self):
        issue = self.assert_qa02("{b}Hello", "{b}Привіт{/b}")
        self.assertIn("EN (оригінал):", issue["message"])
        self.assertNotIn("UK: незакритий", issue["message"])

    def test_translation_defect_with_valid_original(self):
        issue = self.assert_qa02("{b}Hello{/b}", "{b}Привіт")
        self.assertIn("UK:", issue["message"])
        self.assertNotIn("EN (оригінал):", issue["message"])

    def test_independent_defects_are_both_diagnosed(self):
        issue = self.assert_qa02("{b}Hello", "{i}Привіт")
        self.assertIn("EN (оригінал):", issue["message"])
        self.assertIn("UK:", issue["message"])

    def test_service_literal_and_escaped_braces_are_ignored(self):
        text = r"[[TAG_0]] [[VAR_0]] {{b}} \{i\}"
        self.assertEqual(qa.check_tags_pair(text, text), [])
        self.assertEqual(qa.tag_signatures(text), [])

    def test_tags_inside_interpolation_are_ignored(self):
        text = "[foo{b}] and [other{i}]"
        self.assertEqual(qa.tag_signatures(text), [])
        self.assertEqual(qa.check_tags_pair(text, text), [])

    def test_standalone_tags_move_without_stack_errors(self):
        self.assertEqual(qa.check_tags_pair(
            "{w}Hello{p}{nw}", "{nw}Привіт{p}{w}"), [])
        self.assertEqual(len(qa.check_tags_pair("Hello{p}", "Привіт")), 1)

    def test_ukg_conditional_and_unknown_tags_are_not_paired(self):
        text = "{ukg=склав|склала|склало}{if=x}Hello{else}No{/else}{/if}{custom}"
        self.assertEqual(qa.check_tags_pair(text, text), [])

    def test_ukg_in_uk_translation_is_ignored(self):
        source = "You skipped the puzzle."
        translation = "Ти {ukg=пропустив|пропустила|пропустило} пазл."
        self.assertEqual(qa.check_tags_pair(source, translation), [])
        self.assertEqual(qa.tag_signatures(translation), [])

    def test_different_ukg_values_are_ignored(self):
        source = "{ukg=пішов|пішла|пішло}Hello"
        translation = "{ukg=склав|склала|склало}Привіт"
        self.assertEqual(qa.check_tags_pair(source, translation), [])
        self.assertEqual(qa.tag_signatures(source), [])
        self.assertEqual(qa.tag_signatures(translation), [])

    def test_real_b_tag_loss_is_not_hidden_by_ukg(self):
        issue = self.assert_qa02(
            "{b}Hello{/b}", "{ukg=склав|склала|склало}Привіт")
        self.assertIn("{b}", issue["message"])
        self.assertIn("{/b}", issue["message"])
        self.assertNotIn("ukg=", issue["message"])

    def test_unclosed_tag_lexeme_is_error(self):
        issue = self.assert_qa02("Broken {b", "Broken {b")
        self.assertIn("незакритий текстовий тег", issue["message"])


class QA02AdapterTests(unittest.TestCase):
    def _workspace(self, root, text):
        tl = Path(root) / "game" / "tl" / "ukrainian"
        tl.mkdir(parents=True, exist_ok=True)
        path = tl / "ui_strings.rpy"
        path.write_text(text, encoding="utf-8")
        return path

    def test_real_old_new_adapter_has_one_qa02_and_physical_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._workspace(
                tmp,
                'translate ukrainian strings:\n'
                '    old "Hello {b}world{/b}"\n'
                '    new "Привіт"\n')
            before = path.read_bytes()
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(len(rows), 1)
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["code"], "QA-02")
            self.assertEqual(issues[0]["line"], 3)
            self.assertEqual(issues[0]["file"], "ui_strings.rpy")
            self.assertEqual(summary["qa01_issues"], 0)
            self.assertEqual(summary["qa02_issues"], 1)
            self.assertEqual(path.read_bytes(), before)

    def test_empty_fallback_checks_original_without_qa01(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp,
                'translate ukrainian strings:\n'
                '    old "Broken {b}text"\n'
                '    new ""\n')
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(rows, [])
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["code"], "QA-02")
            self.assertEqual(issues[0]["line"], 3)
            self.assertEqual(summary["checked_pairs"], 0)
            self.assertEqual(summary["qa01_issues"], 0)

    def test_identical_fallback_checks_original_without_duplicate_issues(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp,
                'translate ukrainian strings:\n'
                '    old "Broken {b}text"\n'
                '    new "Broken {b}text"\n')
            rows, issues, _summary = qa.scan({"workspace": tmp})
            self.assertEqual(rows, [])
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["code"], "QA-02")
            self.assertEqual(issues[0]["line"], 3)


class QA03CoreTests(unittest.TestCase):
    def assert_qa03(self, source, translation):
        issues = qa.check_identical_pair(source, translation)
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(set(issue), {"code", "severity", "source", "translation", "message"})
        self.assertEqual(issue["code"], "QA-03")
        self.assertEqual(issue["severity"], "WARNING")
        self.assertEqual(issue["source"], source)
        self.assertEqual(issue["translation"], translation)
        self.assertTrue(issue["message"])
        return issue

    def test_positive_schema(self):
        self.assert_qa03("I don't understand.", "I don't understand.")

    def test_ok_negative(self):
        self.assertEqual(qa.check_identical_pair("OK", "OK"), [])

    def test_two_word_threshold(self):
        text = "aaa " + "b" * 12  # 15 letters, but only two words.
        self.assertEqual(qa.check_identical_pair(text, text), [])

    def test_fourteen_letter_threshold(self):
        text = "aaa bbb " + "c" * 8  # 14 letters in three words.
        self.assertEqual(qa.check_identical_pair(text, text), [])

    def test_three_word_fifteen_letter_threshold(self):
        text = "aaa bbb " + "c" * 9  # 15 letters in three words.
        self.assert_qa03(text, text)

    def test_nfkc_casefold_apostrophes_whitespace_and_punctuation(self):
        self.assert_qa03("Ｉ DON’T   understand...", "i don't understand!")

    def test_different_visible_text_is_not_flagged(self):
        self.assertEqual(qa.check_identical_pair(
            "I don't understand.", "Я не розумію."), [])

    def test_nested_interpolation_service_marker_and_word_boundaries(self):
        self.assert_qa03(
            "Hello[outer[inner]][[VAR_0]]brave world", "hello brave world")

    def test_nested_text_tags_are_masked(self):
        self.assert_qa03("Hello {outer{inner}} brave world", "hello brave world")

    def test_escape_sequences_do_not_join_or_hide_words(self):
        self.assert_qa03(r"I don\'t understand.", "I don't understand.")
        self.assert_qa03(r"Hello\nbrave world", "hello brave world")

    def test_empty_and_not_translatable(self):
        self.assertEqual(qa.check_identical_pair("", ""), [])
        self.assertEqual(qa.check_identical_pair("Hello world", ""), [])
        self.assertEqual(qa.check_identical_pair("some_file", "some_file"), [])
        self.assertEqual(qa.check_identical_pair(
            "DLC{font=DejaVuSans.ttf}★", "DLC{font=DejaVuSans.ttf}★"), [])

    def test_technical_ui_names_brands_and_exclamations(self):
        for text in ("Text and Language", "Our Life: Now & Forever",
                     "This is wonderful!", "DejaVu Sans"):
            self.assertEqual(qa.check_identical_pair(text, text), [], text)

    def test_cyrillic_identical_text_is_not_latin_only(self):
        self.assert_qa03("Це є дуже довге речення", "Це є дуже довге речення")


class QA03AdapterTests(unittest.TestCase):
    def _workspace(self, root, name, text):
        tl = Path(root) / "game" / "tl" / "ukrainian"
        tl.mkdir(parents=True, exist_ok=True)
        path = tl / name
        path.write_text(text, encoding="utf-8")
        return path

    def _config(self, root, with_cache=False):
        cfg = {"workspace": str(root)}
        if with_cache:
            cache = Path(root) / "cache"
            cache.mkdir(exist_ok=True)
            cfg["cache"] = str(cache / "translations.jsonl")
        return cfg

    def _key(self, path):
        items = qa.P.parse(path.read_text(encoding="utf-8"), "ukrainian")[1]
        self.assertEqual(len(items), 1)
        return items[0].key

    def _manual(self, cfg, key, uk):
        path = qa.P.manual_cache_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"key": key, "uk": uk}, ensure_ascii=False) + "\n",
                        encoding="utf-8")

    def test_raw_identical_old_new_fallback_and_physical_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "I don\'t understand."\n'
                '    new "I don\'t understand."\n')
            before = path.read_bytes()
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(rows, [])
            self.assertEqual(summary["checked_pairs"], 0)
            self.assertEqual(summary["qa03_checked"], 1)
            self.assertEqual(summary["qa03_issues"], 1)
            self.assertEqual(summary["warnings"], 1)
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["line"], 3)
            self.assertEqual(issues[0]["origin"], "cache")
            self.assertEqual(issues[0]["speaker"], "UI")
            self.assertEqual(path.read_bytes(), before)

    def test_empty_fallback_does_not_check_qa03(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "I don\'t understand."\n'
                '    new ""\n')
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(rows, [])
            self.assertEqual(issues, [])
            self.assertEqual(summary["qa03_checked"], 0)
            self.assertEqual(summary["qa03_issues"], 0)

    def test_real_dialogue_fallback_and_physical_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "script.rpy",
                'translate ukrainian start:\n\n'
                '    # e "I don\'t understand."\n'
                '    e "I don\'t understand."\n')
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(rows, [])
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["line"], 4)
            self.assertEqual(issues[0]["speaker"], "e")
            self.assertEqual(summary["qa03_checked"], 1)

    def test_filled_pair_has_independent_checks_without_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "Hello [player] {b}brave world"\n'
                '    new "hello brave world"\n')
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(len(rows), 1)
            self.assertEqual([issue["code"] for issue in issues],
                             ["QA-01", "QA-02", "QA-03"])
            self.assertEqual(summary["checked_pairs"], 1)
            self.assertEqual(summary["qa03_checked"], 1)
            self.assertEqual(summary["errors"], 2)
            self.assertEqual(summary["warnings"], 1)
            self.assertEqual(summary["issues_total"], 3)

    def test_manual_approved_identical_fallback_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "I don\'t understand."\n'
                '    new "I don\'t understand."\n')
            cfg = self._config(tmp, with_cache=True)
            self._manual(cfg, self._key(path), "I don't understand.")
            rows, issues, summary = qa.scan(cfg)
            self.assertEqual(rows, [])
            self.assertEqual(issues, [])
            self.assertEqual(summary["qa03_checked"], 0)
            self.assertEqual(summary["qa03_issues"], 0)

    def test_manual_origin_for_normalized_identical_filled_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "I DON’T understand."\n'
                '    new "I don\'t understand!"\n')
            cfg = self._config(tmp, with_cache=True)
            self._manual(cfg, self._key(path), "I don't understand!")
            rows, issues, summary = qa.scan(cfg)
            self.assertEqual(len(rows), 1)
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["code"], "QA-03")
            self.assertEqual(issues[0]["origin"], "manual")
            self.assertEqual(summary["errors"], 0)
            self.assertEqual(summary["warnings"], 1)

    def test_cli_warning_only_exit_zero_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "I don\'t understand."\n'
                '    new "I don\'t understand."\n')
            config = Path(tmp) / "config.json"
            config.write_text(json.dumps({"workspace": tmp}), encoding="utf-8")
            out = Path(tmp) / "report.json"
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                result = qa.main(["--config", str(config), "--out", str(out)])
            self.assertEqual(result, 0)
            self.assertIn("QA-03", stdout.getvalue())
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["errors"], 0)
            self.assertEqual(report["summary"]["warnings"], 1)
            self.assertEqual(report["summary"]["qa03_issues"], 1)

    def test_cli_warning_only_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "I don\'t understand."\n'
                '    new "I don\'t understand."\n')
            config = Path(tmp) / "config.json"
            config.write_text(json.dumps({"workspace": tmp}), encoding="utf-8")
            out = Path(tmp) / "report.json"
            with contextlib.redirect_stdout(io.StringIO()):
                result = qa.main(["--config", str(config), "--dry-run", "--out", str(out)])
            self.assertEqual(result, 0)
            self.assertFalse(out.exists())


class QA04CoreTests(unittest.TestCase):
    SOURCE_15 = "aaaaa bbbbb ccccc"
    SOURCE_30 = "aaaaa bbbbb ccccc ddddd eeeee fffff"
    SOURCE_60 = ("aaaaa bbbbb ccccc ddddd eeeee fffff "
                 "ggggg hhhhh iiiii jjjjj kkkkk lllll")
    UK_45 = ("aaaaa bbbbb ccccc ddddd eeeee fffff "
             "ggggg hhhhh iiiii")

    def assert_qa04(self, source, translation):
        issues = qa.check_length_pair(source, translation)
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(set(issue), {"code", "severity", "source", "translation", "message"})
        self.assertEqual(issue["code"], "QA-04")
        self.assertEqual(issue["severity"], "WARNING")
        self.assertEqual(issue["source"], source)
        self.assertEqual(issue["translation"], translation)
        self.assertIn("ratio", issue["message"])
        self.assertIn("0.5", issue["message"])
        self.assertIn("2.0", issue["message"])
        return issue

    def test_ratio_below_half_warning_schema(self):
        issue = self.assert_qa04(self.SOURCE_60, self.SOURCE_15)
        self.assertIn("ratio UK/EN=0.250", issue["message"])
        self.assertIn("EN=60, UK=15", issue["message"])

    def test_ratio_above_two_warning(self):
        issue = self.assert_qa04(self.SOURCE_15, self.UK_45)
        self.assertIn("ratio UK/EN=3.000", issue["message"])

    def test_ratio_exactly_half_is_accepted(self):
        self.assertEqual(qa.check_length_pair(self.SOURCE_30, self.SOURCE_15), [])

    def test_ratio_exactly_two_is_accepted(self):
        self.assertEqual(qa.check_length_pair(self.SOURCE_15, self.SOURCE_30), [])

    def test_empty_and_not_translatable_are_skipped(self):
        self.assertEqual(qa.check_length_pair("", ""), [])
        self.assertEqual(qa.check_length_pair(self.SOURCE_60, ""), [])
        self.assertEqual(qa.check_length_pair("Enter", self.SOURCE_60), [])
        self.assertEqual(qa.check_length_pair("some_file", self.SOURCE_60), [])

    def test_source_and_translation_letter_threshold(self):
        short = "aaa bbb cccccccc"  # 14 letters, three words.
        self.assertEqual(qa.check_length_pair(short, self.SOURCE_60), [])
        self.assertEqual(qa.check_length_pair(self.SOURCE_60, short), [])

    def test_source_and_translation_word_threshold(self):
        short = "aaa " + "b" * 12  # 15 letters, two words.
        self.assertEqual(qa.check_length_pair(short, self.SOURCE_15), [])
        self.assertEqual(qa.check_length_pair(self.SOURCE_60, short), [])

    def test_technical_ui_rows_are_skipped(self):
        self.assertEqual(qa.check_length_pair("Text and Language", self.SOURCE_60), [])
        self.assertEqual(qa.check_length_pair(self.SOURCE_60, "Main Menu Options"), [])

    def test_nested_tokens_tags_and_escapes_are_masked(self):
        source = ("aaaaa bbbbb ccccc [outer[inner]] {outer{inner}} "
                  "ddddd eeeee fffff ggggg hhhhh iiiii jjjjj kkkkk lllll")
        issue = self.assert_qa04(source, self.SOURCE_15)
        self.assertIn("EN=60, UK=15", issue["message"])
        escaped = r"aaaaa\nbbbbb\nccccc ddddd eeeee fffff ggggg hhhhh iiiii jjjjj kkkkk lllll"
        self.assertEqual(len(qa.check_length_pair(escaped, self.SOURCE_15)), 1)

    def test_identical_text_does_not_duplicate_qa03(self):
        source = "I don't understand."
        self.assertEqual(qa.check_length_pair(source, source), [])
        self.assertEqual(len(qa.check_identical_pair(source, source)), 1)

    def test_summary_counts_qa04_and_all_warnings(self):
        rows = [{"file": "script.rpy"}]
        issues = [
            {"code": "QA-01", "severity": "ERROR"},
            {"code": "QA-03", "severity": "WARNING"},
            {"code": "QA-04", "severity": "WARNING"},
        ]
        summary = qa.make_summary(rows, issues, qa03_checked=2, qa04_checked=3)
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(summary["warnings"], 2)
        self.assertEqual(summary["qa04_issues"], 1)
        self.assertEqual(summary["qa04_checked"], 3)


class QA04AdapterTests(unittest.TestCase):
    SOURCE_60 = QA04CoreTests.SOURCE_60
    UK_15 = QA04CoreTests.SOURCE_15

    def _workspace(self, root, name, text):
        tl = Path(root) / "game" / "tl" / "ukrainian"
        tl.mkdir(parents=True, exist_ok=True)
        path = tl / name
        path.write_text(text, encoding="utf-8")
        return path

    def _key(self, path):
        items = qa.P.parse(path.read_text(encoding="utf-8"), "ukrainian")[1]
        self.assertEqual(len(items), 1)
        return items[0].key

    def _manual(self, cfg, key, uk):
        path = qa.P.manual_cache_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"key": key, "uk": uk}, ensure_ascii=False) + "\n",
                        encoding="utf-8")

    def test_real_old_new_adapter_warning_metadata_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "' + self.SOURCE_60 + '"\n'
                '    new "' + self.UK_15 + '"\n')
            before = path.read_bytes()
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(len(rows), 1)
            self.assertEqual([issue["code"] for issue in issues], ["QA-04"])
            self.assertEqual(issues[0]["line"], 3)
            self.assertEqual(issues[0]["file"], "ui_strings.rpy")
            self.assertEqual(issues[0]["origin"], "cache")
            self.assertEqual(summary["checked_pairs"], 1)
            self.assertEqual(summary["qa04_checked"], 1)
            self.assertEqual(summary["qa04_issues"], 1)
            self.assertEqual(summary["warnings"], 1)
            self.assertEqual(summary["errors"], 0)
            self.assertEqual(path.read_bytes(), before)

    def test_real_dialogue_adapter_warning_and_physical_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = ("aaaaa bbbbb ccccc [player] ddddd eeeee fffff "
                      "ggggg hhhhh iiiii jjjjj kkkkk lllll")
            translation = "aaaaa bbbbb ccccc [player]"
            path = self._workspace(
                tmp, "script.rpy",
                'translate ukrainian start:\n\n'
                '    # e "' + source + '"\n'
                '    e "' + translation + '"\n')
            before = path.read_bytes()
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(len(rows), 1)
            self.assertEqual([issue["code"] for issue in issues], ["QA-04"])
            self.assertEqual(issues[0]["line"], 4)
            self.assertEqual(issues[0]["speaker"], "e")
            self.assertEqual(summary["qa04_checked"], 1)
            self.assertEqual(path.read_bytes(), before)

    def test_manual_origin_for_qa04(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "' + self.SOURCE_60 + '"\n'
                '    new "' + self.UK_15 + '"\n')
            cfg = {"workspace": tmp, "cache": str(Path(tmp) / "cache" / "translations.jsonl")}
            self._manual(cfg, self._key(path), self.UK_15)
            _rows, issues, summary = qa.scan(cfg)
            self.assertEqual([issue["code"] for issue in issues], ["QA-04"])
            self.assertEqual(issues[0]["origin"], "manual")
            self.assertEqual(summary["errors"], 0)
            self.assertEqual(summary["warnings"], 1)

    def test_raw_identical_fallback_stays_outside_qa04(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "' + self.SOURCE_60 + '"\n'
                '    new "' + self.SOURCE_60 + '"\n')
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(rows, [])
            self.assertEqual([issue["code"] for issue in issues], ["QA-03"])
            self.assertEqual(summary["qa04_checked"], 0)
            self.assertEqual(summary["qa04_issues"], 0)

    def test_empty_fallback_stays_outside_qa04(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "' + self.SOURCE_60 + '"\n'
                '    new ""\n')
            rows, issues, summary = qa.scan({"workspace": tmp})
            self.assertEqual(rows, [])
            self.assertEqual(issues, [])
            self.assertEqual(summary["qa04_checked"], 0)
            self.assertEqual(summary["qa04_issues"], 0)

    def test_cli_warning_only_exit_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "' + self.SOURCE_60 + '"\n'
                '    new "' + self.UK_15 + '"\n')
            config = Path(tmp) / "config.json"
            config.write_text(json.dumps({"workspace": tmp}), encoding="utf-8")
            out = Path(tmp) / "report.json"
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                result = qa.main(["--config", str(config), "--out", str(out)])
            self.assertEqual(result, 0)
            self.assertIn("QA-04", stdout.getvalue())
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["errors"], 0)
            self.assertEqual(report["summary"]["warnings"], 1)
            self.assertEqual(report["summary"]["qa04_issues"], 1)
            self.assertEqual(report["summary"]["qa04_checked"], 1)


class QA05CoreTests(unittest.TestCase):
    def assert_qa05(self, source, translation, glossary):
        issues = qa.check_glossary_pair(source, translation, glossary)
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(set(issue), {"code", "severity", "source", "translation", "message"})
        self.assertEqual(issue["code"], "QA-05")
        self.assertEqual(issue["severity"], "WARNING")
        self.assertEqual(issue["source"], source)
        self.assertEqual(issue["translation"], translation)
        self.assertTrue(issue["message"])
        return issue

    def test_exact_term_and_warning_schema(self):
        glossary = {"terms": {"Step": "Етап"}}
        self.assertEqual(qa.check_glossary_pair("Visit Step.", "Відвідай Етап.", glossary), [])
        self.assert_qa05("Visit Step.", "Відвідай сусіди.", glossary)

    def test_full_word_boundaries_not_substrings(self):
        glossary = {"terms": {"Step": "Етап"}}
        self.assertEqual(qa.check_glossary_pair("Stepping stones", "Камені", glossary), [])
        self.assert_qa05("Step stones", "Камені", glossary)

    def test_nfkc_and_casefold_normalization(self):
        glossary = {"terms": {"Step": "Етап"}}
        self.assertEqual(qa.check_glossary_pair("ＳＴＥＰ", "етап", glossary), [])

    def test_ukrainian_case_forms_are_accepted(self):
        self.assertEqual(qa.check_glossary_pair(
            "Visit Granny.", "Відвідай бабусі.", {"terms": {"Granny": "бабуся"}}), [])
        self.assertEqual(qa.check_glossary_pair(
            "Family", "Родини", {"terms": {"Family": "Родина"}}), [])

    def test_wrong_term_and_absent_english_term(self):
        glossary = {"terms": {"Step": "Етап"}}
        self.assert_qa05("Step", "Сусіди", glossary)
        self.assertEqual(qa.check_glossary_pair("No term here", "Сусіди", glossary), [])

    def test_alternatives_invalid_rules_and_characters_are_ignored(self):
        glossary = {
            "terms": {
                "Alt": "Альфа|Альфа2", "Empty": "", "List": ["Один", "Один"],
            },
            "characters": {"Qiu": {"uk": "Цю"}},
        }
        self.assertEqual(qa.check_glossary_pair(
            "Alt Empty List Qiu", "Нічого", glossary), [])
        rules, skipped = qa._prepare_glossary(glossary)
        self.assertEqual(rules, [])
        self.assertEqual(skipped, 3)

    def test_renpy_tokens_are_masked_before_matching(self):
        glossary = {"terms": {"Step": "Етап"}}
        self.assertEqual(qa.check_glossary_pair(
            "Step [player] {b}now{/b}", "Етап [player] {b}зараз{/b}", glossary), [])

    def test_empty_not_translatable_and_technical_ui_are_skipped(self):
        glossary = {"terms": {"Enter": "Введення", "Text and Language": "Текст і мова"}}
        self.assertEqual(qa.check_glossary_pair("", "Введення", glossary), [])
        self.assertEqual(qa.check_glossary_pair("Enter", "", glossary), [])
        self.assertEqual(qa.check_glossary_pair("Enter", "Введення", glossary), [])
        self.assertEqual(qa.check_glossary_pair(
            "Text and Language", "Текст і мова", glossary), [])

    def test_phrase_inflection_but_not_longer_wrong_word(self):
        glossary = {"terms": {"Acorn Road": "Ейкорн-Роуд"}}
        self.assertEqual(qa.check_glossary_pair(
            "Acorn Road", "Ейкорн-Роуду", glossary), [])
        self.assert_qa05("Acorn Road", "Ейкорн-Роудний", glossary)

    def test_parenthetical_notes_in_glossary_terms_are_ignored(self):
        glossary = {"terms": {
            "Zeta": "Зета (місто-держава)",
            "Master": "Господар (кличний: Господарю)",
            "Cock": "член (грубо-розмовне; «стовбур» — синонім)",
        }}
        self.assertEqual(qa.check_glossary_pair(
            "Every man in Zeta.", "Кожен чоловік у Зеті.", glossary), [])
        self.assertEqual(qa.check_glossary_pair(
            "Thank you, master.", "Дякую, господарю.", glossary), [])
        self.assertEqual(qa.check_glossary_pair(
            "Serve Master well.", "Служи Господареві добре.", glossary), [])
        self.assertEqual(qa.check_glossary_pair(
            "Your cock.", "Твій член.", glossary), [])
        self.assert_qa05("Master", "Господин", glossary)
        rules, skipped = qa._prepare_glossary({"terms": {
            "Cock": "член (грубо-розмовне; «стовбур» — синонім)"}})
        self.assertEqual(skipped, 0)
        self.assertEqual([rule["translation"] for rule in rules], ["член"])

    def test_adjective_and_instrumental_case_forms_are_accepted(self):
        self.assertEqual(qa.check_glossary_pair(
            "in Old Cairo", "у Старому Каїрі",
            {"terms": {"Old Cairo": "Старий Каїр"}}), [])
        self.assertEqual(qa.check_glossary_pair(
            "The Decayed came", "Згнилими прийшли",
            {"terms": {"Decayed": "Згнилий"}}), [])
        self.assert_qa05("The Decayed came", "Знищені прийшли",
                         {"terms": {"Decayed": "Згнилий"}})

    def test_summary_counts_qa05_and_all_warnings(self):
        rows = [{"file": "script.rpy"}]
        issues = [
            {"code": "QA-01", "severity": "ERROR"},
            {"code": "QA-03", "severity": "WARNING"},
            {"code": "QA-04", "severity": "WARNING"},
            {"code": "QA-05", "severity": "WARNING"},
        ]
        summary = qa.make_summary(
            rows, issues, qa03_checked=2, qa04_checked=3,
            qa05_checked=4, qa05_terms_checked=1, qa05_terms_skipped=2)
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(summary["warnings"], 3)
        self.assertEqual(summary["qa05_issues"], 1)
        self.assertEqual(summary["qa05_checked"], 4)
        self.assertEqual(summary["qa05_terms_checked"], 1)
        self.assertEqual(summary["qa05_terms_skipped"], 2)


class QA05AdapterTests(unittest.TestCase):
    def _workspace(self, root, name, text):
        tl = Path(root) / "game" / "tl" / "ukrainian"
        tl.mkdir(parents=True, exist_ok=True)
        path = tl / name
        path.write_text(text, encoding="utf-8")
        return path

    def _key(self, path):
        items = qa.P.parse(path.read_text(encoding="utf-8"), "ukrainian")[1]
        self.assertEqual(len(items), 1)
        return items[0].key

    def _manual(self, cfg, key, uk):
        path = qa.P.manual_cache_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"key": key, "uk": uk}, ensure_ascii=False) + "\n",
                        encoding="utf-8")

    def test_real_old_new_adapter_cache_origin_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "Visit Step."\n'
                '    new "Відвідай сусіди."\n')
            before = path.read_bytes()
            cfg = {"workspace": tmp, "glossary": {"terms": {"Step": "Етап"}}}
            rows, issues, summary = qa.scan(cfg)
            self.assertEqual(len(rows), 1)
            self.assertEqual([issue["code"] for issue in issues], ["QA-05"])
            self.assertEqual(issues[0]["line"], 3)
            self.assertEqual(issues[0]["origin"], "cache")
            self.assertEqual(summary["qa05_checked"], 1)
            self.assertEqual(summary["qa05_issues"], 1)
            self.assertEqual(summary["qa05_terms_checked"], 1)
            self.assertEqual(summary["qa05_terms_skipped"], 0)
            self.assertEqual(summary["warnings"], 1)
            self.assertEqual(summary["errors"], 0)
            self.assertEqual(path.read_bytes(), before)

    def test_real_dialogue_adapter_manual_origin_and_physical_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._workspace(
                tmp, "script.rpy",
                'translate ukrainian start:\n\n'
                '    # e "Visit Step."\n'
                '    e "Відвідай сусіди."\n')
            cfg = {"workspace": tmp, "cache": str(Path(tmp) / "cache" / "translations.jsonl"),
                   "glossary": {"terms": {"Step": "Етап"}}}
            self._manual(cfg, self._key(path), "Відвідай сусіди.")
            _rows, issues, summary = qa.scan(cfg)
            self.assertEqual([issue["code"] for issue in issues], ["QA-05"])
            self.assertEqual(issues[0]["line"], 4)
            self.assertEqual(issues[0]["speaker"], "e")
            self.assertEqual(issues[0]["origin"], "manual")
            self.assertEqual(summary["qa05_checked"], 1)

    def test_fallback_rows_stay_outside_qa05(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "Visit Step."\n'
                '    new "Visit Step."\n')
            rows, issues, summary = qa.scan(
                {"workspace": tmp, "glossary": {"terms": {"Step": "Етап"}}})
            self.assertEqual(rows, [])
            self.assertEqual([issue["code"] for issue in issues], [])
            self.assertEqual(summary["qa05_checked"], 0)
            self.assertEqual(summary["qa05_issues"], 0)
            self.assertEqual(summary["qa05_terms_checked"], 0)
            self.assertEqual(summary["qa05_terms_skipped"], 1)

    def test_cli_warning_only_exit_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "Visit Step."\n'
                '    new "Відвідай сусіди."\n')
            config = Path(tmp) / "config.json"
            config.write_text(json.dumps(
                {"workspace": tmp, "glossary": "glossary.json"}, ensure_ascii=False),
                encoding="utf-8")
            (Path(tmp) / "glossary.json").write_text(json.dumps(
                {"terms": {"Step": "Етап"}}, ensure_ascii=False), encoding="utf-8")
            out = Path(tmp) / "report.json"
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                result = qa.main(["--config", str(config), "--out", str(out)])
            self.assertEqual(result, 0)
            self.assertIn("QA-05", stdout.getvalue())
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["errors"], 0)
            self.assertEqual(report["summary"]["warnings"], 1)
            self.assertEqual(report["summary"]["qa05_issues"], 1)
            self.assertEqual(report["summary"]["qa05_checked"], 1)

    def test_cli_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(
                tmp, "ui_strings.rpy",
                'translate ukrainian strings:\n'
                '    old "Visit Step."\n'
                '    new "Відвідай сусіди."\n')
            config = Path(tmp) / "config.json"
            config.write_text(json.dumps(
                {"workspace": tmp, "glossary": {"terms": {"Step": "Етап"}}},
                ensure_ascii=False), encoding="utf-8")
            # A dict is accepted by scan, while the CLI needs a JSON file.
            (Path(tmp) / "glossary.json").write_text(json.dumps(
                {"terms": {"Step": "Етап"}}, ensure_ascii=False), encoding="utf-8")
            config.write_text(json.dumps(
                {"workspace": tmp, "glossary": "glossary.json"}, ensure_ascii=False),
                encoding="utf-8")
            out = Path(tmp) / "report.json"
            with contextlib.redirect_stdout(io.StringIO()):
                result = qa.main(["--config", str(config), "--dry-run", "--out", str(out)])
            self.assertEqual(result, 0)
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()