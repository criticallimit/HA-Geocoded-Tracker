"""Ensure all language packages cover the same UI and preserve placeholders."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "geocoded_tracker"
LANGUAGES = {"en", "de", "fr", "es", "it", "nl", "pl", "da", "nb", "sv"}


def leaves(data, prefix=""):
    result = {}
    for key, value in data.items():
        path = f"{prefix}.{key}"
        if isinstance(value, dict):
            result.update(leaves(value, path))
        else:
            result[path] = value
    return result


class TranslationTests(unittest.TestCase):
    def test_companion_and_option_translation_completeness(self):
        for folder in (ROOT / "translations", ROOT / "rootfs/component/geocoded_tracker/translations"):
            self.assertEqual({file.stem for file in folder.glob("*.json")}, LANGUAGES)
            expected = leaves(json.loads((folder / "en.json").read_text(encoding="utf-8")))
            for language in LANGUAGES:
                actual = leaves(json.loads((folder / f"{language}.json").read_text(encoding="utf-8")))
                self.assertEqual(actual.keys(), expected.keys())
                for key, value in actual.items():
                    self.assertTrue(value)
                    self.assertEqual(re.findall(r"\{[^}]+\}", value), re.findall(r"\{[^}]+\}", expected[key]))

    def test_ingress_static_texts_have_translations(self):
        source = (ROOT / "rootfs/app.py").read_text(encoding="utf-8")
        catalog = json.loads((ROOT / "rootfs/ingress_translations.json").read_text(encoding="utf-8"))
        expected = {" ".join(key.split()) for key in catalog["en"]}
        for key in re.findall(r'data-i18n="([^"]+)"', source):
            normalized = " ".join(key.replace("\\n", "\n").split())
            self.assertIn(normalized, expected)
