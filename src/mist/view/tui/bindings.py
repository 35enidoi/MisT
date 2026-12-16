"""Textual Screen の BINDINGS 表示文言を Translator で動的に多言語化するヘルパー。"""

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
    """画面上のキーバインド説明文を現在の言語へ翻訳し、Footer 表示を更新する。

    Args:
        screen: バインド定義を更新する対象の Textual Screen。
        translator: 翻訳文言の解決に使用する Translator。
        action_to_key: アクション名から翻訳キーへの対応表。
    """
    updated_bindings = screen._bindings.copy()

    # 翻訳対象に指定されたアクションの Binding だけ説明文を差し替える
    for key_name, binding_list in list(updated_bindings.key_to_bindings.items()):
        updated_bindings.key_to_bindings[key_name] = [
            replace(binding, description=translator.t(action_to_key[binding.action]))
            if binding.action in action_to_key
            else binding
            for binding in binding_list
        ]

    screen._bindings = updated_bindings
    screen.refresh_bindings()
