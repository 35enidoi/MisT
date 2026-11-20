"""JSON-backed Translator used explicitly by the View layer (no global `_`)."""

from __future__ import annotations

import json
import logging
from importlib import resources
from typing import Any

from mist.model.errors import ErrorCode

logger = logging.getLogger(__name__)


class Translator:
    """Loads bundled JSON translation catalogs and resolves message keys."""

    def __init__(self, lang: str = "ja", *, fallback_lang: str = "en") -> None:
        self._fallback_lang = fallback_lang
        self._catalogs: dict[str, dict[str, str]] = {}
        self._load_all_catalogs()
        self._lang = lang if lang in self._catalogs else fallback_lang

    @property
    def lang(self) -> str:
        return self._lang

    @property
    def available_languages(self) -> tuple[str, ...]:
        return tuple(sorted(self._catalogs.keys()))

    def set_language(self, lang: str) -> None:
        if lang in self._catalogs:
            self._lang = lang
        else:
            logger.warning("Unknown language %r; keeping %r", lang, self._lang)

    def t(self, key: str, **params: Any) -> str:
        template = self._catalogs.get(self._lang, {}).get(key)
        if template is None:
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
        params: dict[str, Any] | None = None,
        detail: str | None = None,
    ) -> str:
        merged = dict(params) if params else {}
        if detail and "detail" not in merged:
            merged["detail"] = detail
        return self.t(f"error.{code.value}", **merged)

    def _load_all_catalogs(self) -> None:
        package = resources.files("mist.i18n.locales")
        for entry in package.iterdir():
            if not entry.name.endswith(".json"):
                continue
            lang_code = entry.name[:-5]
            try:
                raw = json.loads(entry.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                logger.exception("Failed to load locale catalog %s", entry.name)
                continue
            if isinstance(raw, dict):
                self._catalogs[lang_code] = {
                    str(k): str(v) for k, v in raw.items()
                }
