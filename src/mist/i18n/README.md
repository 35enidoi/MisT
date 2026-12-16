# `src/mist/i18n/` — 多言語対応（i18n）

JSON 辞書と明示的な `Translator` クラスによる多言語化モジュールです（旧 `gettext.install()` / グローバル `_` は廃止済み）。
**View 層からのみ利用**し、`Model` / `ViewModel` からは import しません。

---

## ファイル構成

| ファイル | 役割 |
| :--- | :--- |
| [`translator.py`](translator.py) | `Translator` クラス。`importlib.resources` で `locales/*.json` を読み込み、`t(key, **params)` および `translate_error(code, params, detail)` を提供 |
| [`locales/ja.json`](locales/ja.json) | 日本語カタログ（既定言語） |
| [`locales/en.json`](locales/en.json) | 英語カタログ（フォールバック言語） |

---

## キー命名規則と不変条件

- ドット区切りの名前空間キーを使用します：
  - `app.*`, `common.*`, `quit.*`, `list.*` — アプリ共通 UI
  - `binding.*` — キーボードショートカット表示名（Footer 用）
  - `timeline.*`, `create_note.*`, `reaction.*`, `notification.*`, `config.*` — 各画面文言
  - `error.<ErrorCode.value>` — 全 `ErrorCode` に対応するエラーメッセージ
- [`tests/test_i18n.py`](../../../tests/test_i18n.py) により以下が自動検証されます：
  1. `ja.json` と `en.json` のキー集合が **100% 一致** していること。
  2. `mist.model.errors.ErrorCode` のすべての値に対応する `error.<value>` キーが両言語に存在すること。

---

## 新しい言語を追加する手順

1. `src/mist/i18n/locales/<lang>.json`（例: `ko.json`）を作成し、`en.json` と同一のキーセットを翻訳する。
2. `Translator` は `locales/*.json` を自動検出するため、Python コードの修正なしで `ConfigScreen` の言語選択肢に自動追加されます。
3. 必要であれば [`tests/test_i18n.py`](../../../tests/test_i18n.py) に新言語のキー整合チェックを追加する。
