"""View 層から明示的に利用される JSON ベースの多言語翻訳クラス（グローバル `_` は不使用）。"""

from __future__ import annotations

import json
import logging
from importlib import resources
from typing import Any, Optional

from mist.model.errors import ErrorCode

logger = logging.getLogger(__name__)


class Translator:
    """同梱された JSON 翻訳カタログを読み込み、メッセージキーを解決するクラス。"""

    def __init__(self, lang: str = "ja", *, fallback_lang: str = "en") -> None:
        """翻訳カタログを読み込み、表示言語とフォールバック言語を初期化する。

        Args:
            lang: 初期表示言語コード（カタログに存在しない場合は `fallback_lang` へフォールバック）。
            fallback_lang: キー未定義時に参照するフォールバック言語コード。
        """
        self._fallback_lang = fallback_lang
        self._catalogs: dict[str, dict[str, str]] = {}

        self._load_all_catalogs()
        self._lang = lang if lang in self._catalogs else fallback_lang

    @property
    def lang(self) -> str:
        """現在選択されている言語コードを返す。"""
        return self._lang

    @property
    def available_languages(self) -> tuple[str, ...]:
        """利用可能な言語コードの一覧を昇順タプルで返す。"""
        return tuple(sorted(self._catalogs.keys()))

    def set_language(self, lang: str) -> None:
        """表示言語を切り替える。未登録の言語コードが指定された場合は現在の言語を維持する。"""
        if lang in self._catalogs:
            self._lang = lang
        else:
            logger.warning("Unknown language %r; keeping %r", lang, self._lang)

    def t(self, key: str, **params: Any) -> str:
        """メッセージキーを現在の言語で翻訳し、必要に応じてフォーマット引数を埋め込む。"""
        template = self._catalogs.get(self._lang, {}).get(key)

        if template is None:
            # 現在の言語にキーが存在しない場合はフォールバック言語を参照し、それも無ければキー名をそのまま返す
            template = self._catalogs.get(self._fallback_lang, {}).get(key, key)

        if not params:
            return template

        try:
            return template.format(**params)
        except (KeyError, ValueError, IndexError):
            logger.warning("Failed formatting translation key %r with %r", key, params)
            return template

    def translate_error(
        self,
        code: ErrorCode,
        params: Optional[dict[str, Any]] = None,
        detail: Optional[str] = None,
    ) -> str:
        """構造化エラーコード `ErrorCode` を対応する翻訳メッセージへ変換する。"""
        merged_params = dict(params) if params else {}

        if detail and "detail" not in merged_params:
            # 呼び出し元から明示的な detail パラメータが渡されていない場合のみ補足詳細を補完する
            merged_params["detail"] = detail

        return self.t(f"error.{code.value}", **merged_params)

    def _load_all_catalogs(self) -> None:
        """`mist.i18n.locales` 配下のすべての JSON 翻訳カタログを読み込む。"""
        locales_package = resources.files("mist.i18n.locales")

        for locale_file in locales_package.iterdir():
            if not locale_file.name.endswith(".json"):
                continue

            lang_code = locale_file.name[:-5]

            try:
                raw_catalog = json.loads(locale_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                logger.exception("Failed to load locale catalog %s", locale_file.name)
                continue

            if isinstance(raw_catalog, dict):
                self._catalogs[lang_code] = {
                    str(message_key): str(message_text)
                    for message_key, message_text in raw_catalog.items()
                }
