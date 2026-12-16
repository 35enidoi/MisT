"""Helpers to localize Textual Screen BINDINGS dynamically from Translator."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from textual.screen import Screen

from mist.i18n.translator import Translator


def translate_screen_bindings(
    screen: Screen[object],
    translator: Translator,
    action_to_key: Mapping[str, str],
) -> None:
    """Update binding descriptions on `screen` from `translator` and refresh Footer."""
    updated = screen._bindings.copy()
    for key, bindings in list(updated.key_to_bindings.items()):
        updated.key_to_bindings[key] = [
            replace(binding, description=translator.t(action_to_key[binding.action]))
            if binding.action in action_to_key
            else binding
            for binding in bindings
        ]
    screen._bindings = updated
    screen.refresh_bindings()
