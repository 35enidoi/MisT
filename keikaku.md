# MisT 再構築・実装計画 (`keikaku.md`)

## 1. 方針と設計の全体像

### 現状の課題とアプローチ
1. **`old_misskey_tui.py` の課題**
   - 1ファイルに通信・設定・画面描画（`asciimatics`）が密結合しており、保守・拡張が困難。
2. **旧 `misskey_tui/` の課題**
   - MVVM を目指したものの、`ViewModel` が `self.view` や `asciimatics`（`ResizeScreenError` / `screen.width` / `textbox.value`）を直接操作しており密結合になっていた。
   - `Model` 側にも `THEMES` や `gettext.install()`、タイムラインの `index` など UI 寄りの責務が混在していた。

これらを部分的に直すのではなく、**`src/mist/` 配下にクリーンな MVVM で新しく作り直す**。
また、SQLite や WebSocket ストリーミング、GUI フロントエンドといった**新機軸は「基本機能を完成させた後のフェーズ」に回す**。ただし、後から作り直しにならないための最小限の「継ぎ目（抽象境界・イベント口・ID 基準管理）」だけは最初から組み込んでおく。

---

### アーキテクチャの鉄則

#### 1. 依存の一方向化（MVVM）
依存の方向は **`View` ➔ `ViewModel` ➔ `Model` の一方向のみ** とし、逆方向の参照を一切持たせない。

- **`Model`（データ・通信・設定・ストア）**
  - `ViewModel` も `View`（`Textual` や将来の GUI ライブラリ）も一切知らない。
  - Misskey API 通信、設定ファイルの読み書き、ドメインデータとストア管理に専念する。
- **`ViewModel`（画面の状態管理・表示用ロジック・コマンド）**
  - UI ライブラリを一切インポートせず、View への参照も持たない。
  - 画面が表示すべき「状態（プロパティ）」、ユーザー操作に対応する「コマンド（`async` メソッド等）」、状態変化やエラー種別を知らせる「イベント通知」を提供する。
  - **翻訳済み文言や画面遷移先の知識は持たない**（エラーコードや構造化イベントを返し、翻訳と画面遷移は View 側の責務とする）。
- **`View`（描画・入力受付・画面遷移・文言翻訳）**
  - 唯一 UI ライブラリに依存する層。まずは `Textual` ベースの TUI（`src/mist/view/tui/`）を実装し、将来的に GUI（`src/mist/view/gui/`）を並べて追加できるようにする。
  - `ViewModel` のイベントを購読（`subscribe`）して描画を更新し、画面破棄時には確実に購読解除（`unsubscribe`）する。

#### 2. 実行モデル（`async/await` 統一）
- `Textual` と将来導入する `brominecore`（WebSocket）がともに `asyncio` ネイティブであるため、**`Model` / `ViewModel` の通信・I/O 処理は `async/await` ベースに統一**する。
- REST API も `httpx.AsyncClient` による完全非同期クライアントとし、通信中の UI フリーズやスレッド間ロックの複雑さを避ける。
- 将来、同期イベントループを持つ GUI を載せる場合は、GUI View 側の起動層で `asyncio` ループへブリッジする。

#### 3. 動的更新の伝搬（Observer パターン）
`Model` で発生したデータ更新（Phase 1〜2 は REST 取得結果の反映、Phase 3 では WebSocket ストリーミングの受信イベント）は、**インスタンス単位の EventDispatcher（Observer）** を通して下から上へ通知する。

- 旧 `misskey_tui/model/events.py` のようなモジュールグローバルなシングルトンは廃止し、各サービス／ViewModel インスタンスに保持する（テスト分離のため）。
- コールバック内の例外は握りつぶさず、ファイルロガーへ必ず記録する。

```mermaid
sequenceDiagram
    participant API as Misskey REST / (将来) WebSocket
    participant M as Model (Client / Store)
    participant VM as ViewModel
    participant V as View (Textual / 将来 GUI)

    Note over M,V: 初期化時に購読登録 (subscribe) / 破棄時に解除 (unsubscribe)
    V->>VM: vm.subscribe(view.on_vm_event)
    VM->>M: store.subscribe(vm.on_store_updated)

    Note over API,V: 実行時（TL取得 / リアクション更新 / 将来の新着受信）
    API->>M: ノート取得・更新 (async)
    M->>M: Store を note_id 単位で更新
    M->>VM: 更新イベント発火 (on_store_updated)
    VM->>VM: 表示リスト更新（selected_note_id を維持）
    VM->>V: 状態変更イベント発火 (on_vm_event)
    V->>V: UI を再描画
```

---

## 2. 技術スタック・ディレクトリ構成

### 採用技術
- **Python**: `>= 3.12`（`uv` / `uv_build`）
- **TUI**: `textual`
- **HTTP クライアント**: `httpx`（`httpx.AsyncClient` で Misskey API を薄く自前実装し、`misskey-py` 依存から脱却）
- **設定ディレクトリ解決**: `platformdirs`（OS 標準の設定ディレクトリを使用。環境変数等で上書き可能にする）
- **テスト・ログ**: `pytest`, `pytest-asyncio`、ファイル出力ロガー（TUI 画面を壊さないデバッグ用）
- **Phase 3 以降の追加予定**: `brominecore`（WebSocket ストリーミング）、`sqlite3`（標準ライブラリ）、GUI ライブラリ（未定）

### ディレクトリ構成案（`src/mist/`）
```text
src/mist/
├── __init__.py
├── main.py                  # エントリポイント（DI 組み立て・ロガー初期化・TUI 起動）
├── logging_config.py        # ファイル出力ロガー設定
├── i18n/                    # 多言語対応（JSON 辞書 + Translator クラス）
│   ├── translator.py
│   └── locales/
│       ├── ja.json
│       └── en.json
├── model/                   # UI 非依存のコア層
│   ├── domain.py            # Dataclass / Enum（Note, User, AccountConfig, InstanceMeta 等）
│   ├── events.py            # インスタンス単位の EventDispatcher（subscribe / unsubscribe）
│   ├── errors.py            # ドメイン例外・エラーコード定義
│   ├── config.py            # コア設定 & フロント設定パススルー（platformdirs）
│   ├── api.py               # MisskeyApiClient（httpx.AsyncClient 薄ラッパー）
│   ├── store.py             # NoteStore / EmojiStore / NotificationStore（抽象 + インメモリ実装）
│   └── app_model.py         # Model 統合ファサード（セッション状態・各サービスの協調）
├── viewmodel/               # UI 非依存の画面状態・コマンド層
│   ├── base.py              # BaseViewModel（イベント通知基盤）
│   ├── timeline.py          # TimelineViewModel
│   ├── create_note.py       # CreateNoteViewModel
│   ├── reaction_select.py   # ReactionSelectViewModel
│   ├── notification.py      # NotificationViewModel
│   └── config.py            # ConfigViewModel
└── view/                    # フロントエンド層（UI ライブラリ依存をここに隔離）
    └── tui/                 # Textual 製 TUI フロントエンド
        ├── app.py           # Textual App（画面遷移・テーマ・Translator 保持）
        ├── screens/         # 各画面（Timeline, Config, CreateNote, ReactionSelect, Notification）
        └── widgets/         # 共通ウィジェット（NoteListItem, NoteDetail, StatusBar 等）
    # 将来: view/gui/ をここに追加
```

---

## 3. 各層の責務と設計詳細

### A. `Model` 層（`src/mist/model/`）

1. **ドメイン型とパーサー（`domain.py`）**
   - `AccountConfig`（`account_id: str`, `instance: str`, `token: str`, `name: str | None`, `reaction_deck: list[str]`）
   - `CoreConfig`（`version: int`, `lang: str`, `default_account_id: str | None`, `accounts: list[AccountConfig]`）
   - `Note`, `User`, `Notification`, `InstanceMeta`, `Emoji`, `TimelineType`（`HTL`/`LTL`/`STL`/`GTL`）, `Visibility`（`public`/`home`/`followers`/`specified`）
   - Misskey 本体バージョンやフォーク（Sharkey 等）によるレスポンス差異に耐えられるよう、API 境界に `from_dict()` パーサーを置き、欠損フィールドをデフォルト値で安全に吸収する。

2. **設定管理（`config.py`）**
   - 保存先は `platformdirs.user_config_dir("mist")`（Linux: `~/.config/mist/` 等）。環境変数（例: `MIST_CONFIG_DIR`）で上書き可能にしてテストを容易にする。
   - **完全新規フォーマット**とし、旧 `mistconfig.conf` からの自動マイグレーションは行わない。
   - アカウント識別はリスト添字（`int`）ではなく **`account_id`（UUID 等）** を使用する。
   - トークンを含むコア設定ファイル（`config.json`）は可能ならパーミッションを所有者のみ読み書き（`0600`）に制限する。
   - **フロントエンド固有設定（パススルー方式）**:
     - `load_frontend_config(frontend: str, default: dict)` / `save_frontend_config(frontend: str, data: dict)` により `tui.json`（将来 `gui.json`）を読み書きする土管のみ提供する。
     - `Model` 自身は `theme` などの UI 固有キーを一切解釈しない。
     - 一方、`lang` は TUI / GUI 共通の設定であるため **`CoreConfig` に配置**する。

3. **Misskey REST API クライアント（`api.py`）**
   - `httpx.AsyncClient` を用いた薄い非同期クライアント。必要最小限のエンドポイントから実装する：
     - セッション／認証：`i`, `meta`, アイコンバイナリ取得、MiAuth（セッション URL 生成・`/api/miauth/{session}/check`）
     - タイムライン：`notes/timeline`, `notes/local-timeline`, `notes/hybrid-timeline`, `notes/global-timeline`（`limit`, `sinceId`, `untilId`）
     - ノート操作：`notes/show`, `notes/create`（本文・CW・公開範囲・返信・引用・RN）、`notes/reactions/create`
     - その他：`i/notifications`, `emojis`
   - **未ログイン時の挙動**：アカウント未登録・未選択時は既定インスタンス（デフォルト `misskey.io`、変更可）にトークンなしで接続し、`LTL` / `GTL` の閲覧を可能にする。認証が必要な操作（`HTL` / `STL` / 投稿 / リアクション / 通知等）は明確なエラー種別（例: `AUTH_REQUIRED`）を返す。
   - 通信失敗・タイムアウト・API エラーは UI を触らずドメイン例外または Result 型として返す。

4. **データストア（`store.py`）**
   - `NoteStore` / `EmojiStore` / `NotificationStore` のインターフェース（Protocol または基底クラス）を切り、**Phase 1〜2 はインメモリ（`dict` ベース）実装**とする。
   - ノート本体は `(instance, note_id)` をキーに一元管理し、タイムラインは `note_id` の並びとして管理する。
   - これにより、RN 元・返信先・通知内のノートを含めて 1 箇所の更新で全画面が最新化でき、**Phase 3 で裏側を `sqlite3` に差し替えても上位層を壊さない**。

---

### B. `ViewModel` 層（`src/mist/viewmodel/`）

共通ルール：
- 状態変更はイベントで通知し、エラーやフィードバックは「エラーコード＋パラメータ」の構造化データとして通知する（翻訳は View 側）。
- 画面遷移コマンドは持たず、必要時は「投稿完了」「選択確定」などの完了イベントを発火し、遷移は View（Textual App / Screen）が制御する。

1. **`TimelineViewModel`**
   - 現在のタイムライン種別（`HTL` / `LTL` / `STL` / `GTL`）、ログイン状態（`is_logged_in`）、接続先インスタンス名。
   - **複数ノート一覧（`notes`）＋現在選択中のノート（`selected_note_id` 基準）** を公開する（Textual のスクロール一覧＋詳細／アクション表示にも、将来の GUI にもそのまま使える設計）。
   - `isCat` ユーザーに対する **にゃー化処理（`nyaize`）** を表示用整形ロジックとして提供。
   - アクション：TL 切替、手動更新・過去ノート読み込み、ノート選択、選択中ノートへの RN・リアクション付与。

2. **`CreateNoteViewModel`**
   - 作成中ノートの状態（`text`, `cw`, `visibility`, `reply_id`, `renote_id`、返信先・引用先のプレビュー情報）。
   - アクション：本文・オプション更新、**ランダム顔文字挿入（旧 `hug_punch` 相当）**、絵文字挿入、投稿実行、リセット。

3. **`ReactionSelectViewModel`**
   - 検索クエリ文字列、フィルタ済み絵文字リスト（カスタム絵文字＋リアクションデッキ）。
   - 用途（①対象ノートへリアクション、②リアクションデッキへ追加、③作成中ノートへ絵文字挿入）に応じた確定処理・結果通知。

4. **`NotificationViewModel`**
   - 取得済み通知一覧、種別フィルタフラグ（Follow / Mention / Reply / Quote / Renote / Reaction）、フィルタ適用後の表示リスト。
   - 通知対象ノートへのリアクション・RN・返信の起点データ提供。

5. **`ConfigViewModel`**
   - アカウント一覧・選択中アカウント・デフォルトアカウント設定。
   - アカウント追加（MiAuth フロー / トークン手入力検証）・削除・ログアウト。
   - 未認証時の接続先インスタンス変更、インスタンスのメタ情報（`InstanceMeta`）・アイコンデータ取得。
   - リアクションデッキの追加・削除、言語設定（`lang`）の取得・変更。
   - フロントエンド固有設定（テーマ等）の取得・更新の中継。

---

### C. `View` 層（`src/mist/view/tui/`）と `i18n`（`src/mist/i18n/`）

1. **Textual TUI 設計**
   - **メイン画面（Timeline）**：複数ノートが並ぶスクロールリスト＋選択中ノートの詳細／リアクション表示＋ショートカットキー／アクションバー。
   - **サブ画面／モーダル**：ノート作成、絵文字・リアクション選択、通知一覧、設定画面（アカウント管理・インスタンス情報＆アイコン表示・テーマ・言語・リアクションデッキ）。
   - 画面遷移・モーダル開閉・テーマ適用は Textual App / Screen 側で管理する。
   - 画面のアンマウント時に `ViewModel` からの購読を確実に解除する。

2. **多言語対応（`src/mist/i18n/`）**
   - `gettext` + 独自スクリプト（`textenums` / `polib`）を廃止し、**JSON 辞書（`ja.json`, `en.json` 等）＋ `Translator` クラス**に刷新する。
   - View 層が `translator.t("timeline.refresh_failed", ...)` のように明示的に翻訳を引く（グローバル `_` の注入は行わない）。

---

## 4. 段階的ロードマップ

### Phase 0: 開発土台の整備
- [x] **Step 0-1: 依存関係とパッケージ構成の整備**
  - `pyproject.toml` を更新（`textual`, `httpx`, `platformdirs` を追加、dev 依存に `pytest`, `pytest-asyncio` を追加。旧依存の整理は Phase 2 完了時でも可）。
  - `src/mist/` 配下の基本ディレクトリを作成。
- [x] **Step 0-2: ログ・テスト基盤の作成**
  - ファイル出力ロガー（`logging_config.py`）と、`tests/` ディレクトリ＋最小テストの実行確認（`uv run pytest`）。

### Phase 1: MVP（MVVM の背骨を縦切りで通す）
> **ゴール**: `uv run mist` で Textual TUI が起動し、未ログインでの LTL/GTL 閲覧〜アカウント登録（MiAuth / トークン）〜ログイン後のタイムライン一覧閲覧まで一貫して動く状態。

- [x] **Step 1-1: ドメイン型・エラー型・Observer 基盤の実装**
  - `model/domain.py`, `model/errors.py`, `model/events.py` の実装と単体テスト。
- [x] **Step 1-2: 設定管理とインメモリ Store の実装**
  - `model/config.py`（`platformdirs`、`account_id` ベース、フロント設定パススルー）と単体テスト。
  - `model/store.py`（`NoteStore` 等のインターフェース＋インメモリ実装）と単体テスト。
- [x] **Step 1-3: 非同期 Misskey API クライアント（MVP 範囲）の実装**
  - `model/api.py`（`httpx.AsyncClient`：接続確認、`meta`、アイコン取得、`i`、MiAuth、TL 取得）＋ `httpx.MockTransport` を使った単体テスト。
  - `model/app_model.py` で Model 層を統合。
- [x] **Step 1-4: コア ViewModel（MVP 範囲）の実装**
  - `viewmodel/base.py`, `viewmodel/timeline.py`（一覧・選択・TL切替・更新・にゃー化）, `viewmodel/config.py`（アカウント登録/切替/削除・インスタンス変更・言語/フロント設定中継）。
  - UI なしでの単体テスト。
- [x] **Step 1-5: i18n 基盤と Textual MVP 画面の実装**
  - `i18n/translator.py` + 最小の `ja.json` / `en.json`。
  - `view/tui/` でタイムライン一覧画面＋設定画面を実装し、`main.py` から起動・動作確認。

### Phase 2: 機能パリティ完成（旧 MisT の必須機能をすべて移植）
> **ゴール**: [old_misskey_tui.py](./old_misskey_tui.py) から残したい機能をすべて新構成へ移植し、旧コード群を完全に削除できる状態にする。

- [ ] **Step 2-1: ノート操作・作成機能の実装**
  - `api.py` にノート作成・RN・単体ノート取得を追加。
  - `CreateNoteViewModel`（CW・公開範囲・返信/引用・ランダム顔文字 `hug_punch`）＋ Textual ノート作成画面の実装。
- [ ] **Step 2-2: 絵文字・リアクション・リアクションデッキの実装**
  - `api.py` に `/api/emojis`・`notes/reactions/create`、`store.py` に `EmojiStore`（インメモリ）を追加。
  - `ReactionSelectViewModel`（インクリメンタル検索・3用途の呼び出し元連携）＋ Textual 絵文字選択画面・デッキ管理の実装。
- [ ] **Step 2-3: 通知機能の実装**
  - `api.py` に `i/notifications`、`store.py` に `NotificationStore` を追加。
  - `NotificationViewModel`（種別フィルタ・対象ノートからのアクション）＋ Textual 通知画面の実装。
- [ ] **Step 2-4: 周辺機能の仕上げと多言語辞書の拡充**
  - インスタンスメタ情報・アイコン表示の実装（設定画面等）。
  - `ja.json` / `en.json` の全画面文言を整備。
- [ ] **Step 2-5: 旧ファイル群の削除と整理**
  - 参照用として残していた `old_misskey_tui.py`, `misskey_tui/`, `daemons/`, `locale/`, `run.py`, `requirements.txt` を削除。
  - `pyproject.toml` から旧依存（`asciimatics`, `misskey-py`）を除去し、README 等を更新。

### Phase 3: 新機軸の導入（基本版完成後の拡張）
> **ゴール**: すでに用意した抽象境界（`Store` / `Observer` / `view/` 分離）を活かし、既存層への変更を最小限に抑えて機能拡張する。

- [ ] **Step 3-1: WebSocket ストリーミング導入（`brominecore`）**
  - `model/streaming.py`（`StreamingService`）を追加し、既存の `asyncio` ループ上で `brominecore` を実行。
  - タイムラインチャンネル（HTL/LTL/STL/GTL）の動的購読切替、`MAIN` チャンネル（リアルタイム通知）、`ws_subnote`（リアクション等のリアルタイム更新）を受信し、`Store` 更新 ➔ 既存の Observer 口から上位へ通知。
- [ ] **Step 3-2: ストレージの SQLite 化**
  - `NoteStore` / `EmojiStore` / `NotificationStore` の `sqlite3` 実装を追加（デフォルト `:memory:`、設定によりファイル DB へ切替可能）。
  - ハイブリッドスキーマ（検索・ソート用カラム＋柔軟な JSON ペイロード）により、大規模カスタム絵文字の高速検索や将来のマルチアカウント同時接続に対応。
- [ ] **Step 3-3: GUI フロントエンドの追加**
  - 選定した GUI ライブラリで `src/mist/view/gui/` を新規実装し、既存の `Model` / `ViewModel` / `i18n` をそのまま再利用する。

---

## 5. 今回の刷新で廃止・見送る旧仕様

以下の旧機能・仕組みは意図的に引き継がない：
- **旧 `mistconfig.conf` からの自動移行**：新スキーマ（OS 標準パス・`account_id` ベース・UI 設定分離）で新規作成する。
- **ポーリングによる自動更新（旧 `daemons/anupd.py`）**：Phase 1〜2 は手動更新のみとし、リアルタイム更新は Phase 3 の WebSocket ストリーミングで実現する。
- **バージョン情報の AA 表示（旧 `version_`）**：廃止（通常のバージョンテキスト表記で十分とする）。
- **`gettext.install()` によるグローバル `_` と `textenums` の動的翻訳ハック**：JSON 辞書＋明示的な `Translator` クラスへ置き換える。
