from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import terminology as terms


class GlossaryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "terminology.toml"
        self.config = self.file.with_name("settings.toml")

    def test_absent_glossary_does_not_install_or_write(self):
        self.assertEqual(terms.for_config(None), {})
        self.assertEqual(terms.for_config(self.config), {})
        self.assertEqual(list(self.file.parent.iterdir()), [])

    def test_invalid_terms_are_rejected_before_any_expansion(self):
        for value in ("", "[terms]", "[terms.x]\naliases = []",
                      '[terms.x]\ncanonical="a"\naliases="a"',
                      '[terms.x]\ncanonical="a"\nrelated=[1]',
                      '[terms.x]\ncanonical="  "',
                      '[terms.x]\ncanonical="A"\n[terms.y]\ncanonical="Ａ"',
                      '[terms.x]\ncanonical="Fine-tuning"\n[terms.y]\ncanonical="fine tuning"'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.file.write_text(value, encoding="utf-8")
                terms.for_config(self.config)

    def test_longest_phrase_and_non_recursive_related_terms(self):
        self.file.write_text('[terms.a]\ncanonical="Picker"\naliases=["采样"]\n'
                             '[terms.b]\ncanonical="Weight Picker"\naliases=["加权采样"]\n'
                             'related=["Selector"]\n[terms.c]\ncanonical="Selector"\n'
                             'aliases=["选择器"]\nrelated=["Newer"]', encoding="utf-8-sig")
        glossary = terms.for_config(self.config)
        weighted, extra = terms.compile_query("weight-PICKER Epoch 1", glossary)
        self.assertEqual(weighted.find("加权采样")[0], 1)
        self.assertEqual(weighted.find("采样")[0], 3)
        self.assertEqual(extra.find("epoch 10")[0], 3)
        self.assertEqual(weighted.find("selector")[0], 3)
        near, = terms.compile_query("加权采样", glossary, related=True)
        self.assertEqual(near.find("selector")[0], 2)
        for word in ("选择器", "newer"):
            self.assertEqual(near.find(word)[0], 3)
        reverse, = terms.compile_query("selector", glossary, related=True)
        self.assertEqual(reverse.find("加权采样")[0], 3)

    def test_unicode_numeric_boundaries_and_literal_punctuation(self):
        for key, expected, rejected in [
                ("Na₀.₅CoO₂", "Na0.5CoO2", "Na0.55CoO2"),
                ("MD", "计算MD筛选", "AIMD VMD README.md MD5"),
                ("FPS", "Weight-FPS", "FPSSampler"),
                ("DFT+U", "计算DFT+U", "DFTTU"),
                ("0.05", "0.05 eV", "-0.05 10.05 0.051"),
                ("Epoch 2", "Epoch   2", "Epoch 20"),
                ("(10−2)", "(10−2)", "(102)"),
                ("123", "Job 123", "12345 4123"),
                ("a.*", "a.*", "abc")]:
            with self.subTest(key=key):
                token, = terms.compile_query(key, {})
                self.assertEqual(token.find(terms.normalize(expected))[0], 0)
                self.assertEqual(token.find(terms.normalize(rejected))[0], 3)
