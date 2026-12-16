# `src/mist/view/tui/` — Textual TUI フロントエンド

`textual`（>= 8.2.8）で実装された TUI フロントエンドです。

---

## ディレクトリ・ファイル構成

| パス | 責務 |
| :--- | :--- |
| [`app.py`](app.py) | ルートアプリ `MistTuiApp(App)`。全 ViewModel・`Translator` の生成と破棄、画面遷移、テーマ・言語・分割比の `tui.json` 永続化、グローバル矢印キーナビゲーション、未捕捉例外のファイルログ記録 |
| [`css.py`](css.py) | 全 Screen / Widget の Textual CSS を一元管理（`*_CSS` 定数） |
| [`navigation.py`](navigation.py) | 2D バウンディングボックスを用いた空間的な矢印キーフォーカス移動（`handle_arrow_navigation`, `select_spatial_neighbor`）。`Tab` キーとも併用可能 |
| [`bindings.py`](bindings.py) | 各 Screen の `BINDINGS` 表示文言を `Translator` で動的に翻訳・再構築するヘルパー（`translate_screen_bindings`） |
| [`screens/timeline.py`](screens/timeline.py) | メイン画面 `TimelineScreen`。TL 切替（HTL/LTL/STL/GTL）・ライブ接続表示・過去閲覧表示・`📌 最新を自動表示` トグル・可動分割ペイン・ノート詳細＆アクションバー・終了確認モーダル |
| [`screens/notification.py`](screens/notification.py) | 通知画面 `NotificationScreen`。種別フィルタ・`📌 最新を自動表示` トグル・可動分割ペイン・無限スクロール・対象ノートアクション |
| [`screens/create_note.py`](screens/create_note.py) | 投稿画面 `CreateNoteScreen`。本文・CW・公開範囲・顔文字・絵文字挿入・返信/引用プレビュー・ドラフト保存/一覧・ダイレクト投稿の宛先ユーザー検索・未保存離脱確認 |
| [`screens/reaction_select.py`](screens/reaction_select.py) | 絵文字・リアクション選択画面 `ReactionSelectScreen`。`OptionList`＋80ms デバウンスによる高速検索、リアクションデッキ＋カスタム絵文字候補 |
| [`screens/config.py`](screens/config.py) | 設定画面 `ConfigScreen`。インスタンス情報＆ハーフブロックアイコン、ゲスト接続、アカウント管理（トークン/MiAuth/切替/既定/削除/ログアウト）、リアクションデッキ管理、言語・テーマ・SQLite ストレージモード切替 |
| [`screens/confirm_modal.py`](screens/confirm_modal.py) | 汎用確認モーダル `ConfirmModal`（終了確認・未保存ノート確認等） |
| [`screens/drafts_modal.py`](screens/drafts_modal.py) | サーバー保存ドラフト一覧モーダル `DraftsModal` |
| [`widgets/note_widgets.py`](widgets/note_widgets.py) | `ScrollNotifyListView`、`sync_list_view_incremental()`、`apply_list_selection()`、`NoteListItem`、`NoteDetailPanel` |
| [`widgets/splitter.py`](widgets/splitter.py) | マウスドラッグ・`[` / `]` キーで幅変更できる分割バー `PaneSplitter` |
| [`widgets/icon_widget.py`](widgets/icon_widget.py) | Pillow でインスタンスアイコン画像を 24bit カラーのハーフブロック文字（`▀`）へ変換する `InstanceIconWidget` |

---

## パフォーマンスと描画安定性の仕組み

### 1. ちらつきゼロの差分 DOM パッチ（[`widgets/note_widgets.py`](widgets/note_widgets.py)）
- `sync_list_view_incremental()` は `ListView.clear()` を極力避け、`app.batch_update()`＋`list_view.prevent(ListView.Highlighted)` 内で以下の 7 ケースに振り分けて最小限の DOM 変更のみ行います：
  1. 空リスト化
  2. ID 列一致 → 変更行の `Static` のみインプレース更新（`update_item()`）
  3. 先頭追加 → `insert(0, ...)`
  4. 末尾追加 → `extend(...)`
  5. 部分列削除 → `remove_items(...)`
  6. 上下スライディングウィンドウ（100 件上限での新着／過去読込／上位復帰）→ 反対側削除＋必要分のみ挿入／追加
  7. 完全置換フォールバック（TL 切替・アカウント切替等）
- **スクロールアンカー固定と強制ジャンプ抑止**:
  - `follow_latest == False` のときは、DOM 変更前に現在画面内に見えているアンカー行（選択中ノートが画面内なら選択中ノート、画面外なら表示先頭行）の画面相対 Y 座標を記録し、変更直後に `screen._refresh_layout()` → `scroll_to_silent()` を `batch_update()` 内で同期実行して表示位置を完全固定します。
  - `ScrollNotifyListView.set_index_without_scroll()` が `watch_index()` の自動 `scroll_to_widget()` を抑止するため、選択中ノートが画面外にある状態で新着が来ても強制的に引き戻されません。

### 2. ストリーミングバースト統合と差分クローム更新
- `TimelineScreen` / `NotificationScreen` のリスト同期ワーカー（`_drain_list_sync`）は非キャンセルのコアレスループで動作し、高頻度ストリーミング連打時は初回を即時反映しつつ連続到着分を 80ms 単位で 1 回の更新にまとめます（ユーザー操作は遅延なし）。
- ステータスバー・ツールバー・アクションバー・`NoteDetailPanel` は前回描画値と変化した部分のみ再描画します。

### 3. 絵文字検索・設定画面での同期ウィジェット活用
- `ReactionSelectScreen` の候補一覧と `ConfigScreen` のアカウント／デッキ一覧は、高速タイプ時のレースや `on_mount` 時の `is_mounted=False` 問題を回避するため、同期更新の `OptionList` を採用しています。

---

## TUI テスト指針

- `MistTuiApp(model=..., auto_load_timeline=...)` と Textual の `async with app.run_test(size=(120, 40)) as pilot:` を使い、`httpx.MockTransport` および `FakeBromine` で完全にオフライン実行できます。
- 参考テスト: [`tests/test_tui_mvp.py`](../../../../tests/test_tui_mvp.py), [`tests/test_tui_phase2.py`](../../../../tests/test_tui_phase2.py), [`tests/test_tui_navigation_and_autoload.py`](../../../../tests/test_tui_navigation_and_autoload.py), [`tests/test_tui_ux_enhancements.py`](../../../../tests/test_tui_ux_enhancements.py), [`tests/test_streaming.py`](../../../../tests/test_streaming.py), [`tests/test_windowed_memory_cap.py`](../../../../tests/test_windowed_memory_cap.py)。
