from mist.i18n.translator import Translator
from mist.model.errors import ErrorCode


def test_translator_loads_ja_and_en_with_matching_keys() -> None:
    tr = Translator("ja")
    assert "ja" in tr.available_languages
    assert "en" in tr.available_languages

    ja_keys = set(tr._catalogs["ja"].keys())
    en_keys = set(tr._catalogs["en"].keys())
    assert ja_keys == en_keys


def test_translator_covers_every_error_code() -> None:
    for lang in ("ja", "en"):
        tr = Translator(lang)
        for code in ErrorCode:
            key = f"error.{code.value}"
            assert key in tr._catalogs[lang], f"Missing {key} in {lang}.json"
            translated = tr.translate_error(code, {"instance": "bad", "detail": "x"})
            assert translated != key


def test_translator_fallback_and_formatting() -> None:
    tr = Translator("unknown_lang")
    assert tr.lang == "en"
    assert tr.t("timeline.files_count", count=3) == "Attachments: 3"
    assert tr.t("missing.key") == "missing.key"
