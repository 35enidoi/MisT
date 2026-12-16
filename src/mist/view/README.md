# `src/mist/view/` — View（フロントエンド）層

UI ライブラリへの依存を隔離する層です。複数のフロントエンドを並列配置できるよう、UI 実装ごとにサブパッケージを分けています。

```text
src/mist/view/
├── __init__.py
├── README.md          # このファイル
└── tui/               # Textual 製 TUI フロントエンド（現行実装）──→ tui/README.md
# 将来（Step 3-3）:
# └── gui/             # GUI フロントエンド（同じ Model / ViewModel / i18n を再利用）
```

---

## View 層の責務

1. **描画・入力受付・レイアウト**: `ViewModel` のプロパティを描画し、ユーザー操作を `ViewModel` のコマンドへ変換する。
2. **翻訳（i18n）**: `Translator` を保持し、UI ラベルおよび `ErrorFeedbackEvent` / `InfoFeedbackEvent` を明示的に翻訳して表示する。
3. **画面遷移・モーダル管理**: `ActionCompletedEvent` 等を受けて画面遷移やダイアログ開閉を行う。
4. **フロントエンド固有設定**: `ConfigViewModel.get_frontend_config(name, default)` / `save_frontend_config(name, data)` を使い、フロント固有の JSON ファイル（TUI は `tui.json`、将来の GUI は `gui.json`）にテーマ・ウィンドウサイズ・分割比等を保存する。
5. **購読ライフサイクル**: 画面破棄時に `ViewModel.subscribe()` の購読を必ず解除し、アプリ終了時に全 `ViewModel.dispose()` と `await AppModel.aclose()` を実行する。

---

## 将来の GUI フロントエンド（`src/mist/view/gui/`）追加指針

- `Model` / `ViewModel` / `i18n` 層へ GUI 固有の import や前提を持ち込まないこと。
- 採用する GUI フレームワークが同期イベントループを持つ場合（例: PySide6/Qt, Tkinter 等）は、`gui/` 側の起動層で `asyncio` ループとブリッジすること（`qasync` 等）。
- UI 固有設定は `ConfigViewModel` 経由で `"gui"`（`gui.json`）に保存し、共通設定（アカウント・`lang`・`storage_mode`）は `config.json` をそのまま共有すること。
- TUI 実装の詳細は [`src/mist/view/tui/README.md`](tui/README.md) を参照してください。
