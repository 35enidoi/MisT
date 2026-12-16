# AGENTS.md — MisT 開発・保守ガイド

このファイルは、AI コーディングエージェントおよび開発者が **MisT** のコードベースを安全かつ一貫した設計で保守・拡張するためのリファレンスです。

---

## 1. プロジェクト概要と現在地

- **MisT** は Python 3.12+ / `uv` ベースの Misskey クライアントです。
- 厳格な一方向 **MVVM（Model / ViewModel / View）** と単一 `asyncio` ループで設計されており、現在は **Textual TUI フロントエンド** が稼働しています。
- ロードマップ（[keikaku.md](keikaku.md)）の進捗：
  - **Phase 0〜2**: 完了（MVVM 骨格、REST API、投稿・ドラフト・ダイレクト宛先検索・絵文字/リアクション・デッキ・通知・設定・アイコン表示・旧コード撤去）
  - **Phase 3-1**: 完了（`brominecore` による WebSocket リアルタイムストリーミング）
  - **Phase 3-2**: 完了（`sqlite3` ハイブリッドキャッシュ、既定 `:memory:` / 設定でディスク DB 切替、100 件 DB スライディングウィンドウ＆放置時自動プルーニング）
  - **Phase 3-3（GUI フロントエンド）**: 未着手（将来 `src/mist/view/gui/` に追加予定）

---

## 2. 開発・テストコマンド

パッケージ管理は `uv`（`uv_build`）を使用します。`uv` に PATH が通っていない環境では `export PATH="$HOME/.local/bin:$PATH"` を先頭に付与してください。

```bash
# 依存同期
uv sync

# TUI 起動
uv run mist

# Lint チェック（Ruff / PEP 8・最大 127 文字）
uv run ruff check .

# 全テスト実行（MVVM 境界・i18n キー整合・SQLite・Streaming・Textual Pilot E2E を含む）
uv run pytest -v

# パッケージビルド確認（作業ツリーを汚さない場合）
uv build --out-dir /tmp/mist-dist-check && rm -rf /tmp/mist-dist-check
```

### バージョン管理
- バージョン番号の Single Source of Truth は [`pyproject.toml`](pyproject.toml) の `[project].version` です。
- 実行時は [`src/mist/__init__.py`](src/mist/__init__.py) が `importlib.metadata.version("mist")` から取得し、`MisskeyApiClient` の `User-Agent` や起動ログに利用します。**コード中にバージョン文字列をハードコーディングしないでください。**

---

## 3. アーキテクチャ鉄則（厳守）

```text
View (src/mist/view/, src/mist/i18n/)
  │  購読 (subscribe) / コマンド呼び出し (async / sync)
  ▼
ViewModel (src/mist/viewmodel/)
  │  購読 (subscribe) / ドメイン操作
  ▼
Model (src/mist/model/)
```

依存方向は **`View -> ViewModel -> Model` の一方向のみ** です。このルールは [`tests/test_architecture_boundaries.py`](tests/test_architecture_boundaries.py) の AST 解析テストで強制されています。

1. **`src/mist/model/` の禁止 import**
   - `mist.viewmodel`, `mist.view`, `mist.i18n`, `textual`, `asciimatics`, `rich`（および将来の GUI ライブラリ）を一切 import してはいけません。
   - UI 固有設定（テーマ・ペイン幅等）は解釈せず、`ConfigRepository.load_frontend_config()` / `save_frontend_config()` の JSON パススルーのみ提供します。
2. **`src/mist/viewmodel/` の禁止 import**
   - `mist.view`, `mist.i18n`, `textual`, `asciimatics`, `rich`（および将来の GUI ライブラリ）を一切 import してはいけません。
   - 翻訳済み文言や画面遷移先の知識は持たず、`ErrorFeedbackEvent(ErrorCode, params)` / `InfoFeedbackEvent(key, params)` / `ActionCompletedEvent(action, payload)` を発火し、翻訳と画面遷移は View 層に委ねます。
3. **非同期モデルと Observer パターン**
   - I/O（REST: `httpx.AsyncClient`、WebSocket: `brcore.Bromine`）は単一 `asyncio` ループに統一しています。
   - モジュールグローバルなシングルトンイベントバスは禁止です。各 Store / Service / ViewModel がインスタンス単位の `EventDispatcher` を保持し、破棄時は必ず `unsubscribe()` / `dispose()` します。
4. **多言語対応（i18n）**
   - `gettext` やグローバル `_` は使用しません。View 層が明示的に `Translator.t(key, **params)` を呼び出します。
   - `src/mist/i18n/locales/ja.json` と `en.json` のキー集合は **100% 一致** し、かつ全 `ErrorCode` を網羅している必要があります（[`tests/test_i18n.py`](tests/test_i18n.py) で検証）。

---

## 4. ディレクトリ構成と詳細ドキュメント

```text
src/mist/
├── __init__.py          # __version__ (importlib.metadata)
├── main.py              # CLI エントリポイント（ロガー初期化 + AppModel(enable_streaming=True) + TUI 起動）
├── logging_config.py    # ファイル出力ロガー（mist / Bromine を mist.log へ集約）
├── model/               # コア Model 層 ──→ src/mist/model/README.md
├── viewmodel/           # UI 非依存 ViewModel 層 ──→ src/mist/viewmodel/README.md
├── view/                # フロントエンド層 ──→ src/mist/view/README.md
│   └── tui/             # Textual TUI 実装 ──→ src/mist/view/tui/README.md
└── i18n/                # 多言語辞書・Translator ──→ src/mist/i18n/README.md
```

各層の詳細は以下のドキュメントを参照してください：
- Model 層: [`src/mist/model/README.md`](src/mist/model/README.md)
- ViewModel 層: [`src/mist/viewmodel/README.md`](src/mist/viewmodel/README.md)
- View 層（GUI 追加指針含む）: [`src/mist/view/README.md`](src/mist/view/README.md)
- Textual TUI 実装詳細: [`src/mist/view/tui/README.md`](src/mist/view/tui/README.md)
- i18n 構造と翻訳ルール: [`src/mist/i18n/README.md`](src/mist/i18n/README.md)
- 設計経緯・ロードマップ: [`keikaku.md`](keikaku.md)

---

## 5. 設定・データ・ログパス（OS 標準＋環境変数オーバーライド）

すべて `platformdirs` により OS 標準パスへ保存され、テストやデバッグ用に環境変数で上書きできます。

| 用途 | 既定パス（Linux 例） | 環境変数オーバーライド | 定義箇所 |
| :--- | :--- | :--- | :--- |
| コア設定・フロント設定 | `~/.config/mist/config.json`, `tui.json` | `MIST_CONFIG_DIR` | [`src/mist/model/config.py`](src/mist/model/config.py) |
| SQLite ディスク DB（ファイルモード時） | `~/.local/share/mist/mist.db` | `MIST_DATA_DIR`, `MIST_DB_PATH` | [`src/mist/model/config.py`](src/mist/model/config.py) |
| ローテーションログ | `~/.local/state/mist/log/mist.log` | `MIST_LOG_DIR` | [`src/mist/logging_config.py`](src/mist/logging_config.py) |

- トークンを含む `config.json` とディスク DB `mist.db` は POSIX 環境でパーミッション `0600` に制限されます。
- TUI 画面を壊さないため、標準出力／標準エラーへのロガー伝搬（`propagate`）は `mist` / `Bromine` ともに `False` です。

---

## 6. 保守・変更時の重要な注意点（教訓集）

### Model / Streaming / SQLite
- **テスト分離**: `AppModel(..., enable_streaming: bool = False)` が既定です。本番エントリ（`main.py`）のみ `enable_streaming=True` を渡します。テストでネットワーク接続が勝手に走らないよう維持してください。
- **SQLite ストアのロックとイベント発火**: `SqliteNoteStore` / `SqliteEmojiStore` / `SqliteNotificationStore` では、**必ず `with self._db.transaction():` を抜けた後に `self.events.emit(...)` を呼ぶ**こと（リスナーがコールバック内でストアを再参照してもデッドロックやロック競合しないようにするため）。
- **メモリ上限（100 件ウィンドウ＋`:memory:` プルーニング）**:
  - `TimelineViewModel` / `NotificationViewModel` は DB から最大 100 件（`LIMIT 100 OFFSET ?`）のみ保持・表示します。過去閲覧中（`window_offset > 0`）はストリーミング新着を DB から読み込まず、表示位置も動かしません。
  - `:memory:` モード時は `prepend_timeline_note` / `prepend_notification` で 500 件を超えた古いキャッシュを自動削除し、`WITH RECURSIVE` で参照切れの `notes` 行を GC します（ファイル DB モード時は自動削除しません）。
- **楽観的リアクション重複排除**: `AppModel.react_to_note()` は REST 送信前に `streaming.mark_optimistic_reaction()` を呼び、失敗時は `unmark_optimistic_reaction()` で戻します。これにより REST と WebSocket エコーの順序に依存せず +1 のみ反映されます。

### Textual TUI（8.2.8 固有の注意点）
- **CSS の集約**: すべての TUI CSS は [`src/mist/view/tui/css.py`](src/mist/view/tui/css.py) に集約し、各 Screen / Widget からは定数を import して `DEFAULT_CSS = ...` に代入してください。
- **リッチマークアップ無効化**: ユーザー投稿・ユーザー名・絵文字名・インスタンス情報など外部由来文字列を表示する `Static` は必ず `markup=False` とするか `rich.text.Text` を使用してください（`[tag]` 解釈によるクラッシュ防止）。
- **`run_worker` の引数**: 生成済みコルーチンではなく callable（関数・メソッド・`functools.partial(...)`）を渡してください（`RuntimeWarning: coroutine was never awaited` 防止）。
- **`on_mount` での `is_mounted`**: Textual では `Screen.on_mount()` 実行中はまだ `self.is_mounted == False` です。非同期リスト同期ワーカーでは `self.is_attached` を使い、小規模リスト（設定画面・絵文字検索等）は同期描画の `OptionList` を使ってください。
- **`ListView` の安全な差分更新とスクロール固定**:
  - `ListView.clear()` / `extend()` を `exclusive=True` ワーカーでキャンセルしないでください（クラッシュ・ハングの原因になります）。非キャンセルのコアレスループ＋[`sync_list_view_incremental()`](src/mist/view/tui/widgets/note_widgets.py) を使います。
  - プログラム的な `list_view.index` 更新は `with list_view.prevent(ListView.Highlighted):` と `ScrollNotifyListView.set_index_without_scroll()` を併用し、意図しない `follow_latest` 解除や画面外選択アイテムへの強制ジャンプを防ぎます。
- **`Select` の初回 `Select.Changed` ガード**: Textual の `Select` はマウント直後や `set_options()` 後に `Select.Changed` を非同期発火します。ハンドラでは必ず現在値との差分チェック（`event.value != current_value`）を行ってください。

### コーディングスタイル（可読性規約）
- **具体的な変数名**: `for item in ...` や `i` / `n` / `row` のような汎用・省略名ではなく、対象ドメインが一目で分かる変数名（`notification`, `note_item`, `account`, `emoji` 等）を使う。
- **処理ごとの空行**: 変数の初期化ブロック直後や処理のまとまり（ガード節・準備・メイン処理・状態更新・`return`）の間に 1 行の空行を挟み、コードが固まらないようにする。
- **日本語の docstring とコメント**: モジュール・クラス・関数/メソッドには日本語の docstring を記述し、長い・複雑な `if` / `elif` / `else` ブロック直下には条件の意図を説明する日本語コメントを添える。
- **型注釈**: `None` を許容する型注釈（特に関数引数）は `T | None` ではなく `typing.Optional[T]` を使用する（`pyproject.toml` で `UP045` を除外済み）。

---

## 7. 変更時のチェックリスト

1. 新しい翻訳キーを追加したら `ja.json` と `en.json` の**両方**に追加する。
2. 新しい `ErrorCode` を追加したら `ja.json` / `en.json` に `error.<code.value>` を追加する。
3. Model / ViewModel 変更時は UI 非依存を維持し、ユニットテストを追加する。
4. 完了前に必ず `uv run ruff check .` と `uv run pytest -v` を実行し、Lint エラー 0 件・全テスト通過（警告 0 件）を確認する。
