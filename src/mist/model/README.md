# `src/mist/model/` — Model 層

UI に一切依存しないコアデータ・通信・永続化・ストリーミング層です。
Textual（TUI）や将来の GUI フロントエンド、ViewModel、i18n の知識を持ちません（[`tests/test_architecture_boundaries.py`](../../../tests/test_architecture_boundaries.py) で強制）。

---

## モジュール構成

| ファイル | 責務・主要シンボル |
| :--- | :--- |
| [`domain.py`](domain.py) | ドメインモデルと防御的パーサー（`from_dict`）。`Note`, `User`, `Notification`, `NoteDraft`, `Emoji`, `InstanceMeta`, `BadgeRole`, `FileAttachment`, `MiAuthSession`, `AccountConfig`, `CoreConfig`, `TimelineType`, `Visibility`, `NotificationType`, `StorageMode`, `normalize_instance()` |
| [`errors.py`](errors.py) | 構造化ドメイン例外 `MistError(code, detail, params)` と `ErrorCode`（`AUTH_REQUIRED`, `INVALID_INSTANCE`, `NETWORK_ERROR`, `TIMEOUT`, `API_ERROR`, `UNAUTHORIZED`, `MIAUTH_FAILED`, `NOT_FOUND`, `VALIDATION_ERROR`, `UNKNOWN`） |
| [`events.py`](events.py) | インスタンス単位の型付き Observer 基盤 `EventDispatcher[EventT]`（`subscribe` / `unsubscribe` / `emit` / `emit_async` / `clear`）。リスナー例外は握りつぶさずログ記録 |
| [`config.py`](config.py) | OS 標準パス解決（`get_config_dir`, `get_data_dir`, `get_db_path`）と `ConfigRepository`。`config.json`（アカウント CRUD・`lang`・`storage_mode`・`0600` 権限・アトミック書込）とフロント固有設定の JSON パススルー（`tui.json` 等） |
| [`api.py`](api.py) | `httpx.AsyncClient` ベースの非同期 Misskey REST API クライアント `MisskeyApiClient`。`User-Agent` は `mist.__version__` から自動生成。認証/MiAuth・TL・ノート作成/取得・リアクション・ドラフト CRUD・ユーザー検索/ID 解決・絵文字・通知・メタ/アイコン取得に対応 |
| [`store.py`](store.py) | ストア抽象プロトコル（`NoteStore`, `EmojiStore`, `NotificationStore`）、ストアイベント（`NotesUpsertedEvent`, `NotesDeletedEvent`, `TimelineUpdatedEvent`, `EmojisUpdatedEvent`, `NotificationsUpdatedEvent`）、および軽量テスト向け `InMemory*Store` 実装 |
| [`sqlite_store.py`](sqlite_store.py) | 標準 `sqlite3` によるハイブリッドスキーマ実装（`SqliteDatabase`, `SqliteNoteStore`, `SqliteEmojiStore`, `SqliteNotificationStore`）。`AppModel` の既定バックエンド |
| [`streaming.py`](streaming.py) | `brominecore` (`brcore.Bromine`) による WebSocket ストリーミングサービス `StreamingService`、`StreamStatus`、`StreamStatusEvent`、`BromineLike` プロトコル |
| [`app_model.py`](app_model.py) | ルートファサード `AppModel`、`SessionChangedEvent`、`format_reaction_value()`。設定・API・SQLite DB・各ストア・ストリーミングのライフサイクルを統合 |

---

## データフロー

```mermaid
flowchart LR
    API["MisskeyApiClient (REST)"] --> AM["AppModel"]
    WS["StreamingService (brcore WS)"] --> NS["NoteStore (SQLite)"]
    WS --> NFS["NotificationStore (SQLite)"]
    AM --> NS
    AM --> ES["EmojiStore (SQLite)"]
    AM --> NFS
    AM --> CFG["ConfigRepository"]
    NS -- "StoreEvent" --> VM["ViewModel 層"]
    ES -- "StoreEvent" --> VM
    NFS -- "StoreEvent" --> VM
    CFG -- "ConfigChangedEvent" --> VM
    AM -- "SessionChangedEvent" --> VM
    WS -- "StreamStatusEvent" --> VM
```

---

## 主要設計ポイント

### 1. ハイブリッド SQLite スキーマ（[`sqlite_store.py`](sqlite_store.py)）
- **モード**: 既定は `:memory:`（`StorageMode.SQLITE_MEMORY`）。`StorageMode.SQLITE_FILE` 設定時は `get_db_path()`（既定 `~/.local/share/mist/mist.db`）を **WAL モード＋パーミッション `0600`** で開きます。
- **テーブル構成**:
  - `notes`: 検索・更新用カラム（`instance`, `note_id`, `created_at`, `user_id`, `username`, `renote_id`, `reply_id`, `visibility`, `reactions_json`, `my_reaction`）＋柔軟な `payload_json`。ネストされた `renote` / `reply` も再帰的に `notes` へ格納し、リアクション更新時に全画面（TL・純 RN・引用・通知）へ即反映されます。
  - `timeline_entries`: `(instance, timeline, note_id, position REAL)`。先頭追加は `MIN(position) - 1.0`、末尾追加は `MAX(position) + 1.0` で O(1) 順序管理し、`LIMIT ? OFFSET ?` による 100 件ウィンドウ取得を支えます。
  - `emojis`: `(instance, name_lower)` B-tree インデックスの範囲スキャン（`>= prefix AND < upper`）により、大規模カスタム絵文字の前方一致検索をサブミリ秒で実行します。部分一致・エイリアス・カテゴリは `instr()` で `LIKE` ワイルドカード誤爆なく検索します。
  - `notifications`: `(instance, type, position ASC)` インデックスにより、種別フィルタ＋`LIMIT/OFFSET` を SQL 側で直接実行します。
- **放置時のメモリ上限管理**:
  - `:memory:` モード時は `prepend_timeline_note` / `prepend_notification` で 500 件を超えた古いエントリを自動削除し、一定件数ごとに `WITH RECURSIVE` クエリで参照されていない `notes` 行を安全に GC します（RN 元・リプライ元・通知参照先は保護）。
  - ファイル DB モード時は自動削除せず全件キャッシュを保持します。
- **スレッド安全性とロック順序**: `threading.RLock` で保護し、イベント発火（`self.events.emit`）は必ずトランザクション終了後に行います。

### 2. WebSocket ストリーミング（[`streaming.py`](streaming.py)）
- 既存の `asyncio` ループ上で `brcore.Bromine.main()` をバックグラウンドタスクとして実行します。
- タイムラインチャンネル（`homeTimeline` / `localTimeline` / `hybridTimeline` / `globalTimeline`）の動的切替、ログイン時の `main` チャンネル（リアルタイム通知）、および `ws_subnote` / `ws_unsubnote`（上限 50 件のリアクション増減・削除キャプチャ）を管理します。
- 自身の REST リアクション送信直後に返る WS エコーによる二重カウントを防ぐため、5 秒 TTL の楽観的重複排除テーブルを持ちます。
- 接続不可や 4xx 等の致命的エラー時は例外を握って `StreamStatus.ERROR` を通知し、アプリ全体を落としません。
- `BromineLike` プロトコルで抽象化されており、[`tests/test_streaming.py`](../../../tests/test_streaming.py) の `FakeBromine` でオフライン決定論テストが可能です。

### 3. `AppModel` のライフサイクル（[`app_model.py`](app_model.py)）
- 既定の `enable_streaming=False` により、単体テストや Pilot テストではネットワーク接続を発生させません（本番起動 [`src/mist/main.py`](../main.py) のみ `enable_streaming=True`）。
- 終了時は必ず `await model.aclose()` を呼び、ストリーミング停止 → `httpx.AsyncClient` クローズ → 所有している `SqliteDatabase` クローズの順で解放します。
