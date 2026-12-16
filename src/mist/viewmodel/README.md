# `src/mist/viewmodel/` — ViewModel 層

画面の状態管理・表示用整形ロジック・ユーザー操作に対応するコマンドを担う **UI 非依存** の層です。
Textual や将来の GUI ライブラリ、および `mist.i18n` には一切依存しません（[`tests/test_architecture_boundaries.py`](../../../tests/test_architecture_boundaries.py) で強制）。

---

## 目次
- [共通基盤 (`base.py`)](#共通基盤-basepy)
- [1. `TimelineViewModel` (`timeline.py`)](#1-timelineviewmodel-timelinepy)
- [2. `CreateNoteViewModel` (`create_note.py`)](#2-createnoteviewmodel-create_notepy)
- [3. `ReactionSelectViewModel` (`reaction_select.py`)](#3-reactionselectviewmodel-reaction_selectpy)
- [4. `NotificationViewModel` (`notification.py`)](#4-notificationviewmodel-notificationpy)
- [5. `ConfigViewModel` (`config.py`)](#5-configviewmodel-configpy)
- [新しいフロントエンド（GUI 等）からの利用方法](#新しいフロントエンドgui-等からの利用方法)

---

## 共通基盤 (`base.py`)

すべての ViewModel は [`BaseViewModel`](base.py) を継承し、`EventDispatcher[ViewModelEvent]` を通じて View 層へ一方向に通知します。

### 通知イベント型 (`ViewModelEvent`)

| イベント型 | フィールド | 用途 |
| :--- | :--- | :--- |
| `StateChangedEvent` | `scope: str` | 状態変化の通知。View は `scope` に応じて必要な領域だけ差分再描画する |
| `ErrorFeedbackEvent` | `code: ErrorCode`, `params: dict`, `detail: str \| None` | 構造化エラー通知。翻訳は View の `Translator.translate_error()` が担う |
| `InfoFeedbackEvent` | `code: str`, `params: dict` | 成功・案内通知。`code` は i18n の翻訳キー（例: `"timeline.renote_success"`） |
| `ActionCompletedEvent` | `action: str`, `payload: dict` | フロー完了通知（投稿完了・絵文字確定等）。画面遷移やモーダル閉鎖は View が決定する |

### `BaseViewModel` 共通メソッド

| メソッド | 役割 |
| :--- | :--- |
| `subscribe(callback)` | ViewModel イベントを購読し、解除用クロージャ（`unsub`）を返す |
| `unsubscribe(callback)` | 登録済みコールバックを解除する |
| `dispose()` | 購読中の Model イベントと View リスナーをすべて解放する（アプリ終了時に必ず呼ぶ） |

---

## 1. `TimelineViewModel` (`timeline.py`)

タイムラインの一覧表示・選択カーソル・100 件 DB スライディングウィンドウ・最新自動追従・選択ノートへのアクションを管理します。
表示用データとして、にゃー化（`nyaize()`）や `@.` 除去済みリアクションを適用した不変 dataclass **`NoteViewItem`** を公開します。

### 状態（プロパティ）

| プロパティ | 型 | 何を表す状態か |
| :--- | :--- | :--- |
| `current_timeline` | `TimelineType` | 現在表示中のタイムライン種別（`HTL` / `LTL` / `STL` / `GTL`） |
| `available_timelines` | `tuple[TimelineType, ...]` | 選択候補の全タイムライン一覧（`HTL`, `LTL`, `STL`, `GTL`） |
| `current_instance` | `str` | 現在接続中のインスタンスホスト名 |
| `is_logged_in` | `bool` | ログイン済みかどうか（`False` の場合はゲスト閲覧モード） |
| `current_account_label` | `str \| None` | ログイン中アカウントの表示名（`name@instance`）。未ログイン時は `None` |
| `is_loading` | `bool` | タイムラインの API 取得処理を実行中かどうか |
| `stream_status` | `StreamStatus` | WebSocket ストリーミングの接続状態（`DISCONNECTED` / `CONNECTING` / `CONNECTED` / `ERROR`） |
| `notes` | `list[NoteViewItem]` | 現在ウィンドウ内に表示すべきノート一覧（最大 100 件） |
| `selected_note_id` | `str \| None` | 現在選択中ノートの ID（一覧が空のときは `None`） |
| `selected_note` | `NoteViewItem \| None` | 現在選択中ノートの詳細表示用オブジェクト |
| `selected_index` | `int \| None` | 現在選択中ノートの `notes` 内インデックス（0 始まり） |
| `target_note_id` | `str \| None` | アクション対象ノート ID（純リノート選択時は自動でリノート元の ID を返す） |
| `follow_latest` | `bool` | 「最新を自動表示」モードが ON かどうか（ON の間は常に先頭 `notes[0]` を選択） |
| `max_visible_notes` | `int` | 1 ウィンドウで保持・表示する最大ノート件数（既定 `100`） |
| `window_offset` | `int` | DB 上の先頭から現在表示ウィンドウ先頭までのオフセット（`0`＝最新表示、`> 0`＝過去閲覧中） |
| `has_newer_in_store` | `bool` | 現在の表示ウィンドウより新しいノートが DB 内に存在するかどうか（`window_offset > 0`） |
| `has_older_in_store` | `bool` | 現在の表示ウィンドウより古いノートが DB 内にキャッシュ済みかどうか |
| `total_stored_count` | `int` | 現在のタイムラインで DB に保持されている総件数 |
| `has_more` | `bool` | さらに過去のノートを取得できる可能性があるか（DB 未表示分あり、または API 未終端） |
| `auto_load_threshold` | `int` | リスト端から何件以内に入ったら自動読込を発火するか（既定 `5`） |

### コマンド（メソッド）

| コマンド | 非同期 | 何をする操作か |
| :--- | :---: | :--- |
| `refresh(limit=30)` | `async` | `window_offset` を `0` に戻し、現在のタイムラインを最新から再取得する |
| `load_more(limit=30)` | `async` | 過去ノートを下方向へ読み込む（DB に続きがあれば API なしでスライド、末尾到達時は API から取得して 100 件窓を下へ移動） |
| `load_newer(step=30)` | 同期 | 過去閲覧中（`window_offset > 0`）に DB 内の新しい側へ 100 件窓をスライド復帰させる（API 通信なし） |
| `switch_timeline(timeline, auto_refresh=True)` | `async` | 表示タイムラインと WebSocket 購読チャンネルを切り替え、必要なら `refresh()` を実行する |
| `select_note(note_id)` | 同期 | 指定 ID のノートを選択する（`note_id` 指定時は `follow_latest` を自動で OFF に解除） |
| `select_next()` / `select_prev()` | 同期 | 1 つ下／1 つ上のノートへ選択カーソルを移動する（`follow_latest` は自動解除） |
| `set_follow_latest(enabled)` | 同期 | 「最新を自動表示」を ON/OFF する。過去閲覧中に ON にすると即座に `window_offset = 0` の最新先頭へ復帰 |
| `toggle_follow_latest()` | 同期 | `follow_latest` をトグルし、変更後の真偽値を返す |
| `renote_selected()` | `async` | `target_note_id` に対してリノートを実行する |
| `react_selected(reaction)` | `async` | `target_note_id` に対してリアクションを送信する |
| `react_to_note(note_id, reaction)` | `async` | 指定ノート ID に対してリアクションを送信する |
| `can_select_timeline(timeline)` | 同期 | 現在のログイン状態で指定タイムラインが閲覧可能か判定する |
| `ensure_logged_in()` | 同期 | 未ログイン時に `ErrorCode.AUTH_REQUIRED` を通知して `False` を返すガード |
| `should_auto_load_more()` / `can_auto_load_more_from_scroll()` | 同期 | 末尾付近での自動過去読込を発火してよいか判定する（失敗直後の再試行嵐を防止） |
| `should_auto_load_newer()` / `can_auto_load_newer_from_scroll()` | 同期 | 過去閲覧中の上端付近で `load_newer()` を発火してよいか判定する |

### 通知スコープ (`StateChangedEvent.scope`)

| `scope` | 発火タイミング |
| :--- | :--- |
| `"timeline"` | 手動更新・TL 切替・過去/新規ウィンドウ移動など、ユーザー起点の一覧変化 |
| `"timeline_stream"` | WebSocket ストリーミングによる新着到着や削除（View 側でバースト統合可能） |
| `"items"` | リアクション増減など、表示中アイテムのインプレース内容更新（O(1) 反映） |
| `"selection"` | `selected_note_id` が変化したとき |
| `"follow_latest"` | `follow_latest` の ON/OFF が切り替わったとき |
| `"window"` | 選択中ノート保護のため `window_offset` が `0` から過去閲覧へ移行したとき |
| `"loading"` | `is_loading` が変化したとき |
| `"stream"` | WebSocket の `stream_status` が変化したとき |
| `"session"` | インスタンス変更・アカウント切替・ログアウト発生時 |

> **100 件 DB スライディングウィンドウの補足**:
> - DB からは常に `LIMIT 100 OFFSET window_offset` のみ取得します。
> - 過去閲覧中（`window_offset > 0`）は WebSocket 新着を DB から読み込まず、表示位置を固定します。
> - `follow_latest == False` で新着が積み重なり選択中ノートが 100 件目から押し出されそうになった場合、押し出さずに自動で `window_offset > 0` に移行して選択中ノートを保護します。

---

## 2. `CreateNoteViewModel` (`create_note.py`)

新規ノート作成・返信・引用・サーバー保存ドラフト・ダイレクト投稿の宛先ユーザー検索を管理します。

### 状態（プロパティ）

| プロパティ | 型 | 何を表す状態か |
| :--- | :--- | :--- |
| `text` | `str` | 入力中のノート本文 |
| `cw` | `str \| None` | 入力中の CW（閲覧注意見出し）。空欄時は `None` |
| `visibility` | `Visibility` | 公開範囲（`PUBLIC` / `HOME` / `FOLLOWERS` / `SPECIFIED`） |
| `available_visibilities` | `tuple[Visibility, ...]` | 選択可能な公開範囲一覧 |
| `reply_id` / `renote_id` | `str \| None` | 返信先ノート ID / 引用先ノート ID |
| `reply_preview` / `renote_preview` | `NoteViewItem \| None` | 返信先／引用先ノートのプレビュー情報（`NoteStore` から解決） |
| `visible_users` | `list[User]` | ダイレクト投稿（`SPECIFIED`）の宛先として選択済みのユーザー一覧 |
| `visible_user_ids` | `list[str]` | `visible_users` から抽出したユーザー ID リスト（API の `visibleUserIds` 用） |
| `user_search_results` | `list[User]` | ダイレクト宛先検索の最新検索結果 |
| `drafts` | `list[NoteDraft]` | サーバーから取得済みのドラフト一覧 |
| `active_draft_id` | `str \| None` | 既存のサーバー保存ドラフトを編集中の場合、そのドラフト ID |
| `has_unsaved_content` | `bool` | 本文・CW・返信/引用先・宛先・編集中ドラフトのいずれかが入力済みか（画面離脱時の確認判定用） |
| `is_submitting` | `bool` | 投稿またはドラフト保存 API を実行中かどうか |
| `is_loading_drafts` | `bool` | ドラフト一覧を取得中かどうか |
| `is_searching_users` | `bool` | ダイレクト宛先のユーザー検索を実行中かどうか |
| `is_logged_in` | `bool` | ログイン済みかどうか |
| `current_instance` | `str` | 現在接続中のインスタンスホスト名 |
| `reaction_deck` | `list[str]` | 現在のアカウントのリアクションデッキ一覧 |

### コマンド（メソッド）

| コマンド | 非同期 | 何をする操作か |
| :--- | :---: | :--- |
| `set_text(text)` / `set_cw(cw)` | 同期 | 本文・CW を更新する（CW は空白のみなら `None` に正規化） |
| `set_visibility(visibility)` | 同期 | 公開範囲を変更する |
| `set_reply_target(note_id)` / `set_renote_target(note_id)` | 同期 | 返信先・引用先ノート ID を設定または解除（`None`）する |
| `insert_random_kaomoji()` | 同期 | ランダム顔文字（`HUG_PUNCH_KAOMOJIS`）を本文末尾へ挿入し、挿入した文字列を返す |
| `insert_emoji(emoji)` | 同期 | 絵文字・ショートコードを正規化（`:name:` 付与等）して本文末尾へ挿入する |
| `search_users(query)` | `async` | ユーザー名クエリでダイレクト宛先候補を検索し `user_search_results` を更新する |
| `add_visible_user(user)` / `remove_visible_user(user_id)` | 同期 | ダイレクト投稿の宛先ユーザーを追加（重複無視）／削除する |
| `refresh_drafts(limit=30)` | `async` | Misskey API（`notes/drafts/list`）からドラフト一覧を取得する |
| `load_draft(draft_id)` | `async` | 指定ドラフトを編集フォームへ読み込み、ダイレクト宛先 ID もユーザー情報へ解決する |
| `save_as_draft()` | `async` | 現在の編集内容をサーバーへドラフト新規作成または上書き保存し、フォームをリセットする |
| `delete_draft(draft_id)` | `async` | 指定ドラフトをサーバーから削除する |
| `discard_current()` | `async` | 編集内容を破棄する（既存ドラフト編集中だった場合はサーバー側のドラフトも削除） |
| `reset()` | 同期 | フォームの全入力状態・返信/引用先・宛先・編集中ドラフト ID を初期化する |
| `submit()` | `async` | ノートを投稿する（既存ドラフトから投稿した場合は元ドラフトを自動削除し、フォームをリセット） |

### 通知イベント

| 種別 | `scope` / `action` | 発火タイミング |
| :--- | :--- | :--- |
| `StateChangedEvent` | `"draft"`, `"visibility"`, `"target"`, `"visible_users"`, `"user_search"`, `"drafts"`, `"draft_loaded"`, `"submitting"`, `"reset"`, `"session"` | 各入力項目・検索結果・ドラフト一覧・送信状態の変化時 |
| `ActionCompletedEvent` | `"note_submitted"` (`note_id`), `"draft_saved"` (`draft_id`), `"draft_discarded"` | 投稿完了・ドラフト保存完了・破棄完了時（画面を閉じる契機） |

---

## 3. `ReactionSelectViewModel` (`reaction_select.py`)

カスタム絵文字のインクリメンタル検索と、呼び出し元に応じた 3 通りの確定処理（`ReactionSelectMode`）を担います。

### 動作モード (`ReactionSelectMode`)

| モード | `choose(reaction)` 実行時の動作 |
| :--- | :--- |
| `REACT_NOTE` | `target_note_id` のノートへリアクションを送信する |
| `ADD_TO_DECK` | ログイン中アカウントのリアクションデッキへ追加する |
| `INSERT_EMOJI` | 正規化済み絵文字文字列を `ActionCompletedEvent("reaction_chosen")` で呼び出し元へ返す |

### 状態（プロパティ）

| プロパティ | 型 | 何を表す状態か |
| :--- | :--- | :--- |
| `mode` | `ReactionSelectMode` | 現在の動作モード（`REACT_NOTE` / `ADD_TO_DECK` / `INSERT_EMOJI`） |
| `target_note_id` | `str \| None` | `REACT_NOTE` モード時のリアクション対象ノート ID |
| `query` | `str` | 現在の絵文字検索クエリ文字列 |
| `results` | `list[Emoji]` | `EmojiStore.search_emojis()` で絞り込まれた絵文字候補（最大 80 件） |
| `total_emoji_count` | `int` | 現在のインスタンスでキャッシュ済みのカスタム絵文字総数 |
| `deck` | `list[str]` | ログイン中アカウントのリアクションデッキ一覧 |
| `is_loading` | `bool` | `/api/emojis` から絵文字 DB を取得中かどうか |

### コマンド（メソッド）

| コマンド | 非同期 | 何をする操作か |
| :--- | :---: | :--- |
| `configure(mode, target_note_id=None)` | 同期 | 画面を開く前に動作モード・対象ノート ID を設定し、検索クエリをリセットする |
| `set_query(query)` | 同期 | 検索クエリを更新して即座に `EmojiStore` を再検索する |
| `refresh_emojis()` | `async` | サーバーからカスタム絵文字カタログを再取得し `EmojiStore` と検索結果を更新する |
| `choose(reaction)` | `async` | 入力・選択された絵文字を正規化し、現在の `mode` に応じた確定処理を実行する |

### 通知イベント

| 種別 | `scope` / `action` | 発火タイミング |
| :--- | :--- | :--- |
| `StateChangedEvent` | `"mode"`, `"results"`, `"loading"`, `"deck"`, `"session"` | モード切替・検索結果更新・DB 取得状態・デッキ変更・セッション変更時 |
| `ActionCompletedEvent` | `"reaction_chosen"` (`mode`, `value`, `target_note_id`) | `choose()` 成功時（View はモーダルを閉じ、必要に応じて `value` を本文へ挿入） |

---

## 4. `NotificationViewModel` (`notification.py`)

通知一覧の取得・種別フィルタ・100 件 DB スライディングウィンドウ・最新自動追従・対象ノートへのアクションを管理します。
表示用データとして不変 dataclass **`NotificationViewItem`**（アクター表示名・種別・リアクション・対象 `NoteViewItem`）を公開します。

### 状態（プロパティ）

| プロパティ | 型 | 何を表す状態か |
| :--- | :--- | :--- |
| `notifications` | `list[NotificationViewItem]` | フィルタ適用後の現在ウィンドウ内の通知一覧（最大 100 件） |
| `enabled_types` | `frozenset[NotificationType]` | 現在表示対象として有効な通知種別セット |
| `selected_notification_id` | `str \| None` | 現在選択中通知の ID |
| `selected_notification` | `NotificationViewItem \| None` | 現在選択中通知の詳細表示用オブジェクト |
| `selected_index` | `int \| None` | 現在選択中通知の `notifications` 内インデックス |
| `target_note_id` | `str \| None` | 選択中通知に紐づくノート ID（フォロー通知等ノートがない場合は `None`） |
| `follow_latest` | `bool` | 「最新を自動表示」モードが ON かどうか |
| `is_logged_in` / `is_loading` | `bool` | ログイン状態 / 通知 API 取得中フラグ |
| `max_visible_notifications` | `int` | 1 ウィンドウで保持・表示する最大通知件数（既定 `100`） |
| `window_offset` | `int` | フィルタ適用後の DB 先頭からのウィンドウオフセット（`0`＝最新、`> 0`＝過去閲覧中） |
| `has_newer_in_store` / `has_older_in_store` | `bool` | DB 内に現在ウィンドウより新しい／古い通知があるか |
| `total_filtered_count` | `int` | 現在の種別フィルタに一致する DB 内の総通知件数 |
| `has_more` | `bool` | さらに過去の通知を読み込める可能性があるか |
| `auto_load_threshold` | `int` | 端から何件以内で自動読込を発火するか（既定 `5`） |

### コマンド（メソッド）

| コマンド | 非同期 | 何をする操作か |
| :--- | :---: | :--- |
| `refresh(limit=50)` | `async` | `window_offset` を `0` に戻して最新の通知一覧を再取得する |
| `load_more(limit=50)` | `async` | 過去通知を下方向へ読み込む（DB 残分を優先スライドし、末尾到達時は API から追加取得） |
| `load_newer(step=50)` | 同期 | 過去閲覧中に DB 内の新しい側へ 100 件窓をスライド復帰させる（API 通信なし） |
| `toggle_filter(notif_type)` | 同期 | 指定した通知種別（`FOLLOW` / `MENTION` / `REPLY` / `QUOTE` / `RENOTE` / `REACTION`）の表示を ON/OFF する |
| `enable_all_filters()` | 同期 | すべての通知種別フィルタを有効に戻す |
| `select_notification(notif_id)` | 同期 | 指定 ID の通知を選択する（`notif_id` 指定時は `follow_latest` を自動で OFF に解除） |
| `select_next()` / `select_prev()` | 同期 | 1 つ下／1 つ上の通知へ選択カーソルを移動する |
| `set_follow_latest(enabled)` / `toggle_follow_latest()` | 同期 | 「最新を自動表示」を切替（過去閲覧中に ON にすると `window_offset = 0` へ復帰） |
| `renote_selected()` / `react_selected(reaction)` | `async` | 選択中通知の対象ノート（`target_note_id`）へリノート／リアクションを行う |
| `should_auto_load_more()` / `can_auto_load_more_from_scroll()` | 同期 | 末尾付近での自動過去読込の発火可否を判定する |
| `should_auto_load_newer()` / `can_auto_load_newer_from_scroll()` | 同期 | 過去閲覧中の上端付近で `load_newer()` の発火可否を判定する |

### 通知スコープ (`StateChangedEvent.scope`)

| `scope` | 発火タイミング |
| :--- | :--- |
| `"notifications"` | 手動更新・過去/新規ウィンドウ移動など、ユーザー起点の一覧変化 |
| `"notifications_stream"` | `main` チャンネルからのリアルタイム通知到着・関連ノート削除 |
| `"items"` | 通知に紐づく対象ノートのリアクション更新など（O(1) インプレース反映） |
| `"filter"` | 通知種別フィルタが変更されたとき |
| `"selection"` / `"follow_latest"` | 選択通知または `follow_latest` が変化したとき |
| `"loading"` / `"session"` | 通信状態・ログインセッションが変化したとき |

---

## 5. `ConfigViewModel` (`config.py`)

アカウント管理・ゲスト接続・インスタンス情報/アイコン取得・リアクションデッキ・言語・SQLite ストレージモード・フロントエンド固有設定の中継を管理します。

### 状態（プロパティ）

| プロパティ | 型 | 何を表す状態か |
| :--- | :--- | :--- |
| `accounts` | `list[AccountConfig]` | 登録済みの全アカウント一覧 |
| `current_account_id` / `current_account` | `str \| None` / `AccountConfig \| None` | 現在使用中のアカウント ID・設定（ゲスト時は `None`） |
| `default_account_id` | `str \| None` | 次回起動時に自動選択されるデフォルトアカウント ID |
| `current_instance` | `str` | 現在接続中のインスタンスホスト名 |
| `is_logged_in` | `bool` | ログイン済みかどうか |
| `current_meta` | `InstanceMeta \| None` | 取得済みのサーバーメタ情報（名前・バージョン・説明・アイコン URL 等） |
| `current_icon_bytes` | `bytes \| None` | 取得済みのインスタンスアイコン画像バイナリ |
| `lang` | `str` | 現在の表示言語コード（例: `"ja"`, `"en"`） |
| `storage_mode` | `StorageMode` | 設定済みの SQLite モード（`SQLITE_MEMORY` / `SQLITE_FILE`） |
| `available_storage_modes` | `tuple[StorageMode, ...]` | 選択可能な SQLite モード一覧 |
| `reaction_deck` | `list[str]` | 現在使用中アカウントのリアクションデッキ一覧 |
| `pending_miauth` | `MiAuthSession \| None` | 承認待ちの MiAuth セッション（認証 URL・セッション ID を保持） |
| `is_busy` | `bool` | 接続確認・トークン検証・MiAuth 確認などの通信処理を実行中かどうか |

### コマンド（メソッド）

| コマンド | 非同期 | 何をする操作か |
| :--- | :---: | :--- |
| `connect_instance(instance)` | `async` | 指定インスタンスへゲスト（未ログイン閲覧）モードで接続し、メタ情報を取得する |
| `refresh_instance_info(include_icon=True)` | `async` | 現在インスタンスのメタ情報（とアイコン画像）を再取得する |
| `add_account_by_token(instance, token)` | `async` | API トークンを検証してアカウント登録し、そのまま切り替える |
| `start_miauth(instance=None)` | 同期 | MiAuth セッションを生成して `pending_miauth` に保持し、認証 URL 情報を含むセッションを返す |
| `complete_miauth()` | `async` | `pending_miauth` の承認完了をサーバーに照会し、アカウント登録・切替を完了する |
| `cancel_miauth()` | 同期 | 進行中の MiAuth セッション（`pending_miauth`）を破棄する |
| `select_account(account_id)` | `async` | 登録済みアカウントを検証のうえアクティブアカウントへ切り替える |
| `set_default_account(account_id)` | 同期 | 起動時のデフォルトアカウントを設定（または `None` で解除）する |
| `remove_account(account_id)` | 同期 | 登録済みアカウントを削除する（使用中だった場合はログアウトも実行） |
| `logout()` | 同期 | 現在のアカウントからログアウトし、同一インスタンスのゲスト閲覧状態へ戻す |
| `add_reaction_to_deck(reaction)` / `remove_reaction_from_deck(reaction)` | 同期 | 現在アカウントのリアクションデッキへ絵文字を追加／削除する |
| `set_lang(lang)` | 同期 | 共通言語設定（`config.json` の `lang`）を更新・保存する |
| `set_storage_mode(mode)` | 同期 | SQLite ストレージモード（`sqlite_memory` / `sqlite_file`）を保存する（次回起動時から適用） |
| `get_frontend_config(frontend, default=None)` | 同期 | フロントエンド固有 JSON（`tui.json` や将来の `gui.json`）を読み込む |
| `save_frontend_config(frontend, data, notify=True)` | 同期 | フロントエンド固有 JSON を保存する（`notify=False` で保存トーストを抑止可能） |

### 通知スコープ (`StateChangedEvent.scope`)

| `scope` | 発火タイミング |
| :--- | :--- |
| `"busy"` | 非同期 API 処理の開始・終了時 |
| `"miauth"` | MiAuth セッションの開始・キャンセル時 |
| `"accounts_changed"`, `"default_account_changed"`, `"lang_changed"`, `"storage_mode_changed"`, `"frontend_config_changed"` | `ConfigRepository` からの設定変更イベント中継 |
| `"instance_changed"`, `"account_changed"`, `"logged_out"`, `"meta_updated"`, `"icon_updated"` | `AppModel` からのセッション変更イベント中継 |

---

## 新しいフロントエンド（GUI 等）からの利用方法

将来の `src/mist/view/gui/` でも、以下の手順で全 ViewModel をそのまま再利用できます：
1. `AppModel(enable_streaming=True)` を 1 つ生成し、各 ViewModel に渡す。
2. 各画面は `vm.subscribe(callback)` でイベントを購読し、画面クローズ時に返却された `unsub()` を呼ぶ。
3. アプリ終了時に全 ViewModel の `dispose()` と `await model.aclose()` を呼ぶ。
4. `ErrorFeedbackEvent` / `InfoFeedbackEvent` の翻訳は `src/mist/i18n/translator.py` の `Translator` を使用する。
