"""Tests for the texts of the Fastned integration."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

FOLDER = Path(__file__).parent.parent / "custom_components" / "fastned"


def texts(name: str) -> dict[str, str]:
    """Return each text of a file by its path of keys."""

    def walk(value: Any, path: str) -> dict[str, str]:
        if isinstance(value, str):
            return {path: value}
        return {
            key: text
            for name, item in value.items()
            for key, text in walk(item, f"{path}.{name}").items()
        }

    return walk(json.loads((FOLDER / name).read_text(encoding="utf-8")), "")


def placeholders(text: str) -> list[str]:
    """Return the placeholders of a text."""
    return sorted(re.findall(r"\{[^{}]*\}", text))


@pytest.mark.parametrize("name", ["translations/en.json", "translations/nl.json"])
def test_translations_have_the_same_keys(name):
    assert texts(name).keys() == texts("strings.json").keys()


@pytest.mark.parametrize("name", ["translations/en.json", "translations/nl.json"])
def test_translations_have_the_same_placeholders(name):
    translated = texts(name)

    for key, text in texts("strings.json").items():
        assert placeholders(translated[key]) == placeholders(text), key
        assert translated[key].strip(), key


def test_english_is_the_source_text():
    assert texts("translations/en.json") == texts("strings.json")
