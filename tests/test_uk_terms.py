# -*- coding: utf-8 -*-
"""GPU-free тести шима локалізації динамічних значень (game/tl/ukrainian/uk_terms.rpy).

Запуск: python -m unittest -v tests.test_uk_terms
Шим виконується у сталому середовищі з мінімальною заглушкою renpy
(substitutions.parse/convert, config.interpolate_exprs, python.py_eval),
бо справжній рушій Ren'Py у unit-тестах недоступний.
"""
import os
import re
import string
import sys
import textwrap
import types
import unittest
from pathlib import Path

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT
TERMS = Path(os.environ.get("UK_TERMS_PATH") or (ROOT / "assets" / "tl" / "uk_terms.rpy"))
CASES = ("nom", "gen", "dat", "acc", "ins", "loc", "voc")


def _split_spec(body):
    """[expr!conv:fmt] -> (expr, conv, fmt)."""
    fmt = None
    conv = None
    depth = 0
    colon = -1
    for i, ch in enumerate(body):
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        elif ch == ":" and depth == 0:
            colon = i
            break
    if colon >= 0:
        fmt, body = body[colon + 1:], body[:colon]
    bang = -1
    depth = 0
    for i, ch in enumerate(body):
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        elif ch == "!" and depth == 0:
            bang = i
            break
    if bang >= 0:
        conv, body = body[bang + 1:], body[:bang]
    return body, conv, fmt


def _parse(s):
    rv = []
    i = 0
    lit = ""
    while i < len(s):
        if s[i:i + 2] == "[[":
            lit += "["
            i += 2
            continue
        if s[i] == "[":
            j = s.find("]", i + 1)
            if j < 0:
                lit += s[i:]
                break
            if lit:
                rv.append((lit, None, None, None))
                lit = ""
            expr, conv, fmt = _split_spec(s[i + 1:j])
            rv.append(("", expr, conv, fmt))
            i = j + 1
            continue
        lit += s[i]
        i += 1
    if lit:
        rv.append((lit, None, None, None))
    return rv


class _FakePy(object):
    @staticmethod
    def py_eval(code, globals_, scope):
        return eval(code, dict(globals_), dict(scope))


class _FakeConfig(object):
    interpolate_exprs = True
    language = "ukrainian"


def _make_env():
    mod = types.ModuleType("renpy")
    mod.config = _FakeConfig()
    mod.python = _FakePy()
    subst = types.ModuleType("renpy.substitutions")
    subst.SIMPLE_NAME = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
    subst.parse = _parse
    subst.formatter = string.Formatter()

    def convert(value, conv, scope):
        conv = set(conv)
        if "r" in conv:
            return repr(value)
        if "s" in conv:
            return str(value)
        if not isinstance(value, str):
            value = str(value)
        if "u" in conv:
            value = value.upper()
        if "l" in conv:
            value = value.lower()
        if "c" in conv:
            value = value[:1].capitalize() + value[1:]
        return value

    def interpolate(s, scope):
        rv = ""
        for lit, expr, c, fmt in _parse(s):
            if lit:
                rv += lit
            if expr is None:
                continue
            value = scope[expr.strip()]
            if c:
                value = convert(value, c, scope)
            rv += format(value, fmt or "")
        return rv

    subst.convert = convert
    subst.interpolate = interpolate
    mod.substitutions = subst
    sys.modules["renpy"] = mod
    sys.modules["renpy.substitutions"] = subst
    sys.modules["renpy.python"] = mod.python
    return mod, subst


def _load_shim():
    src = TERMS.read_text(encoding="utf-8")
    marker = "init 999 python:"
    idx = src.index(marker)
    code = textwrap.dedent(src[idx + len(marker):])
    ns = {}
    exec(compile(code, str(TERMS), "exec"), ns)
    return ns


class UkTermsTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.mod, cls.subst = _make_env()
        cls.ns = _load_shim()
        cls.word = staticmethod(cls.ns["uk_word"])
        cls.interpolate = staticmethod(cls.ns["_uk_interpolate"])

    def test_no_bare_import_renpy(self):
        src = TERMS.read_text(encoding="utf-8")
        init_block = src.split("init 999 python:", 1)[1]
        self.assertIsNone(re.search(r"^\s*import\s+renpy\s*$", init_block, re.MULTILINE))
        self.assertIn("import renpy as _uk_renpy", init_block)

    def test_tables_loaded(self):
        self.assertGreater(len(self.ns["UK_WORDS"]), 200)
        self.assertGreater(len(self.ns["UK_EXPRS"]), 60)
        self.assertIs(self.subst.interpolate, self.ns["_uk_interpolate"])

    def test_table_values_wellformed(self):
        for key, value in self.ns["UK_WORDS"].items():
            self.assertIsInstance(key, str, key)
            self._check_forms(key, None, value)
        for key, mapping in self.ns["UK_EXPRS"].items():
            self.assertIsInstance(mapping, dict, key)
            for value, forms in mapping.items():
                self._check_forms(key, value, forms)

    def _check_forms(self, expr, value, forms):
        if isinstance(forms, dict):
            for case, form in forms.items():
                self.assertIn(case, CASES, (expr, value))
                self.assertIsInstance(form, str, (expr, value))
                self.assertTrue(form, (expr, value))
        elif isinstance(forms, list):
            self.assertEqual(len(forms), 7, (expr, value))
            for form in forms:
                self.assertIsInstance(form, str, (expr, value))
                self.assertTrue(form, (expr, value))
        else:
            self.assertIsInstance(forms, str, (expr, value))

    def test_no_duplicate_keys_in_source(self):
        src = TERMS.read_text(encoding="utf-8").replace("\r\n", "\n")
        for start, end, minimum in (("UK_WORDS = {", "UK_EXPRS = {", 200),
                                    ("UK_EXPRS = {", "UK_STEMS = (", 60)):
            section = src[src.index(start):src.index(end)]
            keys = re.findall(r'^        "((?:[^"\\]|\\.)*)":', section, re.M)
            self.assertGreater(len(keys), minimum, start)
            self.assertEqual(len(keys), len(set(keys)), "дублікати ключів у " + start)

    def test_forms_and_capitalisation(self):
        mom = self.word("Mom")
        self.assertEqual(mom, "мама")
        self.assertEqual(format(mom, "ins"), "мамою")
        self.assertEqual(format(mom, "Ins"), "Мамою")
        self.assertEqual(format(mom, "nom"), "мама")
        self.assertEqual(format(mom, "no-such-case"), "мама")
        self.assertEqual(format(self.word("Qiu"), "gen"), "Цю")

    def test_flag_lower_keeps_forms(self):
        word = self.word("Mommy")
        self.assertEqual(word.lower(), "матуся")
        self.assertEqual(format(word.lower(), "acc"), "матусю")

    def test_expr_table_has_priority(self):
        self.assertEqual(self.word("that", "prologue.birthmark_those"), "це")
        self.assertEqual(self.word("those", "prologue.birthmark_those"), "них")
        self.assertEqual(self.word("that"), "that")

    def test_value_table_for_names_and_terms(self):
        self.assertEqual(self.word("Qiu"), "Цю")
        self.assertEqual(self.word("Tamarack"), "Тамарак")
        self.assertEqual(self.word("son").lower(), "син")
        self.assertEqual(format(self.word("daughter"), "acc"), "доньку")

    def test_migrated_role_words_have_cases(self):
        # Після міграції persistent.da зберігає українське «дочка»/«пасербиця»;
        # [persistent.da:gen] має відмінювати їх, а не повертати називний.
        dochka = self.word("дочка")
        self.assertEqual(dochka, "дочка")
        self.assertEqual(format(dochka, "gen"), "дочки")
        self.assertEqual(format(dochka, "dat"), "дочці")
        self.assertEqual(format(dochka, "voc"), "дочко")
        paserbytsia = self.word("пасербиця")
        self.assertEqual(paserbytsia, "пасербиця")
        self.assertEqual(format(paserbytsia, "gen"), "пасербиці")

    def test_migrated_parent_words_have_cases(self):
        # Після міграції persistent.mom/tato зберігають українські рольові слова;
        # [persistent.mom:acc], [persistent.da:ins] тощо мають відмінювати їх.
        maty = self.word("мати")
        self.assertEqual(maty, "мати")
        self.assertEqual(format(maty, "acc"), "матір")
        self.assertEqual(format(maty, "ins"), "матір'ю")
        self.assertEqual(format(maty, "loc"), "матері")
        self.assertEqual(format(maty, "voc"), "мамо")
        mama = self.word("мама")
        self.assertEqual(format(mama, "ins"), "мамою")
        tato = self.word("тато")
        self.assertEqual(format(tato, "ins"), "татом")
        batko = self.word("батько")
        self.assertEqual(format(batko, "gen"), "батька")
        vitcym = self.word("вітчим")
        self.assertEqual(format(vitcym, "ins"), "вітчимом")
        nastavnyk = self.word("наставник")
        self.assertEqual(format(nastavnyk, "ins"), "наставником")
        hospodynya = self.word("господиня")
        self.assertEqual(format(hospodynya, "acc"), "господиню")
        # [persistent.da:ins] після міграції -> «дочкою»
        dochka = self.word("дочка")
        self.assertEqual(format(dochka, "ins"), "дочкою")

    def test_joiners_split_list(self):
        self.assertEqual(self.word("boy, girl, kid"), "хлопчик, дівчинка, малюк")
        self.assertEqual(self.word("he/him, they/them"), "він/його, вони/їх")

    def test_passthrough_values(self):
        self.assertEqual(self.word(False), "")
        self.assertEqual(self.word(None), "")
        self.assertEqual(self.word(5), 5)
        self.assertEqual(self.word("Zoe"), "Zoe")

    def test_interpolate_name_with_capitalisation(self):
        scope = {"opal": types.SimpleNamespace(name="Mom")}
        self.assertEqual(self.interpolate("[opal.name!c]", scope), "Мама")
        self.assertEqual(self.interpolate("[opal.name!l]", scope), "мама")
        self.assertEqual(self.interpolate("[opal.name]", scope), "мама")

    def test_interpolate_pronouns(self):
        scope = {"p": types.SimpleNamespace(they="they", are="are", their="their")}
        self.assertEqual(self.interpolate("[p.they] [p.are]", scope), "вони ")
        self.assertEqual(self.interpolate("[p.their]", scope), "їхній")

    def test_interpolate_delegates_outside_ukrainian(self):
        try:
            for language, expected in (("english", "they"), (None, "they"), ("ukrainian", "вони")):
                with self.subTest(language=language):
                    self.mod.config.language = language
                    self.assertEqual(self.interpolate("[x]", {"x": "they"}), expected)
        finally:
            self.mod.config.language = "ukrainian"

    def test_interpolate_expr_table_and_case_spec(self):
        scope = {"prologue": types.SimpleNamespace(ride="scooter", birthmark_those="that")}
        self.assertEqual(self.interpolate("[prologue.ride]", scope), "самокат")
        self.assertEqual(self.interpolate("[prologue.ride:ins]", scope), "самокатом")
        self.assertEqual(self.interpolate("[prologue.birthmark_those]", scope), "це")

    def test_dynamic_case_forms(self):
        scope = {
            "prologue": types.SimpleNamespace(writing_instrument="pencil"),
            "walks": types.SimpleNamespace(snack_title="king"),
            "step2": types.SimpleNamespace(instrument="guitar"),
        }
        checks = {
            "[prologue.writing_instrument]": "олівець",
            "[prologue.writing_instrument:gen]": "олівця",
            "[prologue.writing_instrument:dat]": "олівцю",
            "[prologue.writing_instrument:acc]": "олівець",
            "[prologue.writing_instrument:ins]": "олівцем",
            "[prologue.writing_instrument:loc]": "олівці",
            "[walks.snack_title]": "король",
            "[walks.snack_title:gen]": "короля",
            "[walks.snack_title:dat]": "королеві",
            "[walks.snack_title:acc]": "короля",
            "[walks.snack_title:ins]": "королем",
            "[walks.snack_title:loc]": "королеві",
            "[step2.instrument]": "гітара",
            "[step2.instrument:gen]": "гітари",
            "[step2.instrument:dat]": "гітарі",
            "[step2.instrument:acc]": "гітару",
            "[step2.instrument:ins]": "гітарою",
            "[step2.instrument:loc]": "гітарі",
        }
        for text, expected in checks.items():
            with self.subTest(text=text):
                self.assertEqual(self.interpolate(text, scope), expected)

        scope["walks"].snack_title = "master"
        self.assertEqual(self.interpolate("[walks.snack_title:gen]", scope), "майстра")
        scope["step2"].instrument = "drums"
        self.assertEqual(self.interpolate("[step2.instrument:gen]", scope), "барабанів")
        self.assertEqual(self.interpolate("[step2.instrument:ins]", scope), "барабанами")

    def test_transport_case_forms(self):
        scope = {
            "prologue": types.SimpleNamespace(ride="roller skates"),
            "wheels": types.SimpleNamespace(mc_swap_ride="bike", tam_ride="scooter"),
        }
        checks = {
            "[prologue.ride]": "роликові ковзани",
            "[prologue.ride:gen]": "роликових ковзанів",
            "[prologue.ride:dat]": "роликовим ковзанам",
            "[prologue.ride:acc]": "роликові ковзани",
            "[prologue.ride:ins]": "роликовими ковзанами",
            "[prologue.ride:loc]": "роликових ковзанах",
            "[wheels.mc_swap_ride:ins]": "велосипедом",
            "[wheels.tam_ride:loc]": "самокаті",
        }
        for text, expected in checks.items():
            with self.subTest(text=text):
                self.assertEqual(self.interpolate(text, scope), expected)

    def test_service_verb_contexts(self):
        checks = [
            ("[do:like]", {"do": "do"}, "не люблять"),
            ("[do:like]", {"do": "does"}, "не любить"),
            ("[do:not]", {"do": "do"}, "не мають"),
            ("[do:not]", {"do": "does"}, "не має"),
            ("[s:like]", {"s": ""}, "люблять"),
            ("[s:like]", {"s": "s"}, "любить"),
            ("[s:need]", {"s": ""}, "потребують"),
            ("[s:work]", {"s": "s"}, "працює"),
            ("[es:do]", {"es": ""}, "роблять"),
            ("[es:do]", {"es": "es"}, "робить"),
            ("[have:have]", {"have": "have"}, "мають"),
            ("[have:have]", {"have": "has"}, "має"),
            ("[themself:told]", {"themself": "themself"}, "самі мені про це сказали"),
            ("[themself:told]", {"themself": "herself"}, "сама мені про це сказала"),
            ("[themself:told]", {"themself": "himself"}, "сам мені про це сказав"),
        ]
        for text, scope, expected in checks:
            with self.subTest(text=text, scope=scope):
                self.assertEqual(self.interpolate(text, scope), expected)

    def test_interpolate_number_passthrough(self):
        self.assertEqual(self.interpolate("[n]", {"n": 42}), "42")
        self.assertEqual(self.interpolate("[n:03d]", {"n": 7}), "007")

    def test_asset_paths_keep_english_file_names(self):
        scope = {
            "p": types.SimpleNamespace(
                doll=types.SimpleNamespace(
                    eye=types.SimpleNamespace(color="red")
                )
            ),
            "step2_phone_color": "red",
        }
        self.assertEqual(
            self.interpolate("Doll/Face/Eyes/round/[p.doll.eye.color].webp", scope),
            "Doll/Face/Eyes/round/red.webp",
        )
        self.assertEqual(
            self.interpolate("gui/phone/base/OL_phonebase_[step2_phone_color].webp", scope),
            "gui/phone/base/OL_phonebase_red.webp",
        )
        self.assertEqual(
            self.interpolate("Колір очей: [p.doll.eye.color]", scope),
            "Колір очей: червоний",
        )


    def test_possessive_specs(self):
        son = self.word("son")
        self.assertEqual(format(son, "my"), "мій син")
        self.assertEqual(format(son, "my.gen"), "мого сина")
        self.assertEqual(format(son, "your"), "твій син")
        self.assertEqual(format(son, "your.gen"), "твого сина")
        self.assertEqual(format(son, "My"), "Мій син")
        daughter = self.word("daughter")
        self.assertEqual(format(daughter, "my"), "моя донька")
        self.assertEqual(format(daughter, "my.gen"), "моєї доньки")
        child = self.word("child")
        self.assertEqual(format(child, "my"), "моя дитина")
        self.assertEqual(format(child, "your.gen"), "твоєї дитини")

    def test_possessive_does_not_break_cases(self):
        mom = self.word("Mom")
        self.assertEqual(format(mom, "ins"), "мамою")
        self.assertEqual(format(mom, "my.gen"), "моєї мами")
        self.assertEqual(format(mom, "zzz"), "мама")

    def test_possessive_via_interpolate(self):
        class Term(object):
            def __init__(self, value):
                self.value = value

            def __str__(self):
                return self.value

        scope = {"p": types.SimpleNamespace(child=Term("son"))}
        self.assertEqual(self.interpolate("[p.child:my]", scope), "мій син")
        scope = {"p": types.SimpleNamespace(child=Term("daughter"))}
        self.assertEqual(self.interpolate("[p.child:your.gen]", scope), "твоєї доньки")

    def test_opal_term_possessive_genitive(self):
        for term, expected in (("Mom", "мами"), ("Mommy", "матусі"), ("Mother", "матері")):
            scope = {"opal": types.SimpleNamespace(term=term)}
            with self.subTest(term=term):
                self.assertEqual(
                    self.interpolate("О. Це голос [opal.term:your.gen].", scope),
                    "О. Це голос твоєї " + expected + ".",
                )

        # Custom titles must not make a format spec fail at runtime.
        scope = {"opal": types.SimpleNamespace(term="Custom")}
        self.assertEqual(self.interpolate("[opal.term:gen]", scope), "Custom")


if __name__ == "__main__":
    unittest.main()
