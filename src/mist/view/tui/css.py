"""TUI の全画面・全ウィジェット向けの Textual CSS 定義を集約するモジュール。"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# 共通ウィジェット用 CSS
# ---------------------------------------------------------------------------

# タイムライン一覧のノート行ウィジェット
NOTE_LIST_ITEM_CSS = """
NoteListItem {
    padding: 0 1;
    border-bottom: solid $primary 45%;
}
"""

# 通知一覧の通知行ウィジェット
NOTIFICATION_LIST_ITEM_CSS = """
_NotificationListItem {
    padding: 0 1;
    border-bottom: solid $primary 45%;
}
"""

# ペイン境界のドラッグ対応スプリッター
PANE_SPLITTER_CSS = """
PaneSplitter {
    width: 1;
    height: 1fr;
    color: $primary;
    background: $surface;
}
PaneSplitter:hover {
    color: $accent;
    background: $panel;
}
PaneSplitter.-dragging {
    color: $accent;
    background: $primary 30%;
}
"""

# ---------------------------------------------------------------------------
# 各画面用 CSS
# ---------------------------------------------------------------------------

# タイムライン画面（左: ノート一覧ペイン / 右: ノート詳細ペイン）
TIMELINE_SCREEN_CSS = """
TimelineScreen {
    layout: vertical;
}
#tl-toolbar {
    height: auto;
    padding: 0 1;
    background: $surface;
    border-bottom: solid $primary;
}
#tl-toolbar Button {
    margin-right: 1;
    min-width: 6;
}
#tl-status {
    height: 1;
    padding: 0 1;
    background: $panel;
    color: $text-muted;
}
#tl-body {
    height: 1fr;
}
#note-list-pane {
    width: 45%;
}
#note-list-header {
    height: auto;
    padding: 0 1;
    background: $surface;
    border-bottom: solid $panel;
}
#btn-tl-follow-latest {
    width: 1fr;
}
#note-list {
    height: 1fr;
}
#note-list-empty {
    padding: 2;
    color: $text-muted;
}
#note-detail-column {
    width: 1fr;
    height: 1fr;
}
#note-actions-bar {
    height: auto;
    padding: 0 1;
    background: $surface;
    border-bottom: solid $panel;
}
#note-actions-bar Button {
    margin-right: 1;
    min-width: 7;
}
#note-detail-pane {
    height: 1fr;
    padding: 1 2;
    border: tall transparent;
}
#note-detail-pane:focus {
    border: tall $accent;
}
"""

# 設定・アカウント管理画面
CONFIG_SCREEN_CSS = """
ConfigScreen {
    layout: vertical;
}
#config-scroll {
    height: 1fr;
    padding: 1 2;
}
.config-section {
    border: solid $primary;
    padding: 1;
    margin-bottom: 1;
    height: auto;
}
.section-title {
    text-style: bold;
    margin-bottom: 1;
}
#session-row {
    height: auto;
}
#instance-icon {
    width: 18;
    height: auto;
    margin-right: 2;
}
#session-summary {
    width: 1fr;
}
.form-row {
    height: auto;
    margin-top: 1;
}
.form-row Input {
    width: 1fr;
    margin-right: 1;
}
.form-row Button {
    margin-right: 1;
}
#account-list, #deck-list {
    height: 6;
    border: tall $panel;
    margin-bottom: 1;
}
#miauth-url {
    margin-top: 1;
    color: $warning;
}
"""

# ノート作成・編集画面
CREATE_NOTE_SCREEN_CSS = """
CreateNoteScreen {
    layout: vertical;
}
#create-scroll {
    height: 1fr;
    padding: 1 2;
}
.field-label {
    text-style: bold;
    margin-top: 1;
}
#draft-badge {
    color: $warning;
    text-style: bold;
    margin-top: 1;
}
#ta-note-text {
    height: 10;
    margin-bottom: 1;
}
.preview-box {
    padding: 0 1;
    margin-bottom: 1;
    border-left: thick $accent;
    color: $text-muted;
}
#direct-users-box {
    border: solid $accent;
    padding: 1;
    margin-top: 1;
    height: auto;
}
#direct-selected-list, #direct-search-results {
    height: 5;
    margin-top: 1;
}
#direct-search-row {
    height: auto;
    margin-top: 1;
}
#direct-search-row Input {
    width: 1fr;
    margin-right: 1;
}
.action-row {
    height: auto;
    margin-top: 1;
}
.action-row Button {
    margin-right: 1;
}
"""

# リアクション・絵文字選択画面
REACTION_SELECT_SCREEN_CSS = """
ReactionSelectScreen {
    layout: vertical;
}
#rx-header-row {
    height: auto;
    padding: 1 2 0 2;
}
#rx-mode-title {
    text-style: bold;
    padding: 0 1;
}
#rx-search-row {
    height: auto;
    padding: 1 2;
}
#rx-search-row Input {
    width: 1fr;
    margin-right: 1;
}
#rx-search-row Button {
    margin-right: 1;
}
#rx-body {
    height: 1fr;
    padding: 0 2 1 2;
}
#rx-deck-pane {
    width: 35%;
    border-right: solid $primary;
    padding-right: 1;
}
#rx-results-pane {
    width: 65%;
    padding-left: 1;
}
.pane-title {
    text-style: bold;
    margin-bottom: 1;
}
#rx-deck-list, #rx-results-list {
    height: 1fr;
}
"""

# 通知一覧・詳細画面
NOTIFICATION_SCREEN_CSS = """
NotificationScreen {
    layout: vertical;
}
#ntf-toolbar, #ntf-filters {
    height: auto;
    padding: 0 1;
    background: $surface;
}
#ntf-filters {
    border-bottom: solid $primary;
}
#ntf-toolbar Button, #ntf-filters Button {
    margin-right: 1;
    min-width: 8;
}
#ntf-body {
    height: 1fr;
}
#ntf-list-pane {
    width: 45%;
}
#ntf-list-header {
    height: auto;
    padding: 0 1;
    background: $surface;
    border-bottom: solid $panel;
}
#btn-ntf-follow-latest {
    width: 1fr;
}
#ntf-list {
    height: 1fr;
}
#ntf-empty {
    padding: 2;
    color: $text-muted;
}
#ntf-detail-pane {
    width: 1fr;
    padding: 1 2;
}
#ntf-note-actions {
    height: auto;
    margin-bottom: 1;
}
#ntf-note-actions Button {
    margin-right: 1;
}
#ntf-note-detail {
    height: 1fr;
    border: tall transparent;
}
#ntf-note-detail:focus {
    border: tall $accent;
}
"""

# ---------------------------------------------------------------------------
# モーダル画面用 CSS
# ---------------------------------------------------------------------------

# 確認ダイアログモーダル
CONFIRM_MODAL_CSS = """
ConfirmModal {
    align: center middle;
    background: $background 60%;
}
#confirm-dialog {
    width: auto;
    min-width: 44;
    max-width: 76;
    height: auto;
    padding: 1 2;
    border: thick $primary;
    background: $surface;
}
#confirm-title {
    text-style: bold;
    margin-bottom: 1;
}
#confirm-message {
    margin-bottom: 1;
}
#confirm-buttons {
    height: auto;
    align: right middle;
}
#confirm-buttons Button {
    margin-left: 1;
}
"""

# 下書き一覧・選択モーダル
DRAFTS_MODAL_CSS = """
DraftsModal {
    align: center middle;
    background: $background 60%;
}
#drafts-dialog {
    width: 80%;
    max-width: 96;
    height: 75%;
    padding: 1 2;
    border: thick $primary;
    background: $surface;
}
#drafts-title {
    text-style: bold;
    margin-bottom: 1;
}
#drafts-list {
    height: 1fr;
    margin-bottom: 1;
}
#drafts-empty {
    padding: 2;
    color: $text-muted;
}
#drafts-actions {
    height: auto;
    align: right middle;
}
#drafts-actions Button {
    margin-left: 1;
}
"""
