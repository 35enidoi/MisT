# `src/mist/viewmodel/` — ViewModel 層

画面の状態管理・表示用整形ロジック・ユーザーコマンドを担う **UI 非依存** の層です。
Textual や将来の GUI ライブラリ、および `mist.i18n` には一切依存しません（[`tests/test_architecture_boundaries.py`](../../../tests/test_architecture_boundaries.py) で強制）。

---

## 共通基盤（[`base.py`](base.py)）

すべての ViewModel は `BaseViewModel` を継承し、`EventDispatcher[ViewModelEvent]` を通じて View 層へ一方向に通知します。

| イベント型 | 用途 |
| :--- | :--- |
| `StateChangedEvent(scope)` | 状態変化通知。View は `scope` に応じて必要な領域だけ差分再描画する |
| `ErrorFeedbackEvent(code, params, detail)` | `ErrorCode` ベースの構造化エラー通知。翻訳は View の `Translator.translate_error()` が行う |
| `InfoFeedbackEvent(code, params)` | 成功・案内通知。`code` は翻訳キー（例: `"timeline.renote_success"`） |
| `ActionCompletedEvent(action, payload)` | 投稿完了・絵文字選択完了などのフロー完了通知。画面遷移・モーダル閉鎖は View が決定する |

- Model 側の購読は `_track_subscription(unsub)` で登録し、終了時に `vm.dispose()` で一括解除します。

---

## 各 ViewModel の責務

### 1. `TimelineViewModel`（[`timeline.py`](timeline.py)）
- **投影型**: `NoteViewItem`（`isCat` ユーザーへの `nyaize()` 適用、`@.` 除去済みリアクション一覧、ネスト `renote` / `reply` を保持する不変 dataclass）。
- **主要状態**: `current_timeline`, `notes`（最大 100 件）, `selected_note_id`, `selected_note`, `target_note_id`（純リノート時は元ノート ID を自動展開）, `follow_latest`, `window_offset`, `has_newer_in_store`, `has_more`, `stream_status`, `is_loading`。
- **主要コマンド**: `refresh()`, `load_more()`, `load_newer()`, `switch_timeline()`, `select_note()`, `select_next()`, `select_prev()`, `set_follow_latest()`, `toggle_follow_latest()`, `renote_selected()`, `react_selected()`。
- **100 件 DB スライディングウィンドウ**:
  - `DEFAULT_MAX_VISIBLE_NOTES = 100`。DB からは常に `get_timeline_notes(..., limit=100, offset=window_offset)` のみ取得します。
  - 最新表示中（`window_offset == 0`）に新着が来ると O(1) で先頭追加し、101 件目以降をウィンドウから外します。ただし `follow_latest == False` で選択中ノートが 100 件目から押し出されそうな場合は、押し出さずに `window_offset > 0`（過去閲覧モード）へ自動移行して選択中ノートを保護します。
  - 過去閲覧中（`window_offset > 0`）は、WebSocket 新着が来ても DB から最新ノートを読み込まず（オフセット位置のみ更新）、表示内容を固定します。
  - 上端付近への移動・スクロールで `load_newer()` が DB から新しい側へスライド復帰し、`set_follow_latest(True)` または `refresh()` で即座に `window_offset = 0` へ戻ります。
- **`follow_latest`（最新自動表示）**:
  - `True` の間は常に `notes[0]` を選択状態に維持します。ユーザーがリスト内の任意の項目を選択（`select_note` / `select_next` / `select_prev`）すると自動で `False` に解除されます。
- **発火スコープ**: `"timeline"`, `"timeline_stream"`, `"items"`, `"selection"`, `"follow_latest"`, `"window"`, `"loading"`, `"stream"`, `"session"`。

### 2. `CreateNoteViewModel`（[`create_note.py`](create_note.py)）
- **主要状態**: `text`, `cw`, `visibility`, `reply_id`, `renote_id`, `reply_preview`, `renote_preview`, `visible_users`（ダイレクト投稿の `visibleUserIds` 対象）, `user_search_results`, `drafts`, `active_draft_id`, `has_unsaved_content`。
- **主要コマンド**: `set_text()`, `set_cw()`, `set_visibility()`, `set_reply_target()`, `set_renote_target()`, `clear_targets()`, `insert_random_kaomoji()`（旧 `hug_punch` 顔文字セット）, `insert_emoji()`, `submit()`, `reset()`, ドラフト操作（`refresh_drafts`, `save_draft`, `load_draft`, `delete_draft`）, ダイレクト宛先操作（`search_users`, `add_visible_user`, `remove_visible_user`）。
- **完了イベント**: `"note_created"`, `"draft_saved"`, `"draft_loaded"`。

### 3. `ReactionSelectViewModel`（[`reaction_select.py`](reaction_select.py)）
- **3 モード（`ReactionSelectMode`）**:
  - `REACT_NOTE`: 選択中ノートへリアクション送信
  - `ADD_TO_DECK`: 現在のアカウントのリアクションデッキへ追加
  - `INSERT_EMOJI`: 投稿本文へ絵文字を挿入（`ActionCompletedEvent("emoji_selected", value=...)`）
- **主要コマンド**: `configure(mode, target_note_id=...)`, `set_query()`, `refresh_emojis()`, `select_emoji(raw)`。`EmojiStore.search_emojis()` による高速インクリメンタル検索を提供。

### 4. `NotificationViewModel`（[`notification.py`](notification.py)）
- **投影型**: `NotificationViewItem`（アクター表示名・種別・リアクション・対象 `NoteViewItem`）。
- **主要状態・コマンド**: 種別フィルタ（`FILTERABLE_NOTIFICATION_TYPES`, `toggle_filter`, `enable_all_filters`）、`refresh()`, `load_more()`, `load_newer()`, `select_notification()`, `set_follow_latest()`, `toggle_follow_latest()`, 対象ノートへの `renote_selected()` / `react_selected()`。
- **100 件 DB スライディングウィンドウ**: `TimelineViewModel` と同じく `DEFAULT_MAX_VISIBLE_NOTIFICATIONS = 100`。SQL 側で種別フィルタ＋`LIMIT/OFFSET` を適用し、過去閲覧中の新着非取得・選択保護・`follow_latest` を同一仕様で実装しています。

### 5. `ConfigViewModel`（[`config.py`](config.py)）
- **主要状態**: `accounts`, `current_account`, `default_account_id`, `current_instance`, `current_meta`, `current_icon_bytes`, `lang`, `storage_mode`, `available_storage_modes`, `reaction_deck`, `pending_miauth`, `is_busy`。
- **主要コマンド**: `connect_instance()`, `refresh_instance_info()`, `add_account_by_token()`, `start_miauth()` / `complete_miauth()` / `cancel_miauth()`, `select_account()`, `set_default_account()`, `remove_account()`, `logout()`, `add_reaction_to_deck()`, `remove_reaction_from_deck()`, `set_lang()`, `set_storage_mode()`, `get_frontend_config()`, `save_frontend_config()`。

---

## 新しいフロントエンド（GUI 等）からの利用方法

将来の `src/mist/view/gui/` でも、以下の手順で全 ViewModel をそのまま再利用できます：
1. `AppModel(enable_streaming=True)` を 1 つ生成し、各 ViewModel に渡す。
2. 各画面は `vm.subscribe(callback)` でイベントを購読し、画面クローズ時に返却された `unsub()` を呼ぶ。
3. アプリ終了時に全 ViewModel の `dispose()` と `await model.aclose()` を呼ぶ。
4. `ErrorFeedbackEvent` / `InfoFeedbackEvent` の翻訳は `src/mist/i18n/translator.py` の `Translator` を使用する。
