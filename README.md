# MisT
[![FOSSA Status](https://app.fossa.com/api/projects/git%2Bgithub.com%2F35enidoi%2FMisT.svg?type=shield)](https://app.fossa.com/projects/git%2Bgithub.com%2F35enidoi%2FMisT?ref=badge_shield)

## 説明
> [!IMPORTANT]
> 現在 MVVM + Textual 構成での再構築版を開発中です！
> `uv run mist` で起動できます。

テキストユーザーインターフェース (TUI) の Misskey クライアントです。

### なぜ TUI？
CUI だと操作が難しいけど GUI だとデスクトップ環境（あとマウスも）が必要だからです。
要は**かっこいいから**です。

## 作った理由
- デスクトップ環境のないパソコンで Misskey したい
- TUI がかっこいい
- 学習

## 特徴
- 軽い
- デスクトップ環境がなくても使える
- キーボードだけで操作できる（マウス操作にも対応）
- CUI みたいでかっこいい
- GUI のような操作感（`Textual` ベース・テーマ切替対応）
- UI 非依存の MVVM 構成（将来的な GUI フロントエンド追加を見据えた設計）
- `brominecore` による WebSocket リアルタイムストリーミング（TL・通知・リアクション更新）
- `sqlite3` ハイブリッドキャッシュ（既定 `:memory:`、設定画面からディスク DB 保存へ切替可能）

## 使い方
Python 3.12 以上と [uv](https://docs.astral.sh/uv/) が必要です。

```bash
uv sync
uv run mist
```

### 主なキー操作（タイムライン画面）
- `↑` / `↓` / `←` / `→`: ボタン・入力欄・リスト・詳細パネル間のフォーカス移動（`Tab` も併用可）
- `[` / `]`（または中央セパレーターのマウスドラッグ）: 左右ペインの幅調整
- `j` / `k`（またはリスト上で `↑` / `↓`）: ノート選択（下端付近まで進むと過去ノートを自動で追加読込）
- `r`: タイムライン更新
- `1`〜`4`: タイムライン切替（HTL / LTL / STL / GTL）
- `n`: 新規ノート作成（ドラフト保存・一覧読込・ダイレクト宛先ユーザー検索対応） / `f`: 通知一覧 / `c`: 設定画面
- `b`: リノート / `e`: リアクション / `a`: 返信 / `u`: 引用
- `q`: 終了（確認ダイアログ表示）

テスト実行：
```bash
uv run pytest
```

## 使っている主なライブラリ
- [Textual](https://github.com/Textualize/textual)
- [HTTPX](https://github.com/encode/httpx)
- [brominecore](https://pypi.org/project/brominecore/)
- [platformdirs](https://github.com/tox-dev/platformdirs)
- [Pillow](https://python-pillow.org/)

## License
[![FOSSA Status](https://app.fossa.com/api/projects/git%2Bgithub.com%2F35enidoi%2FMisT.svg?type=large)](https://app.fossa.com/projects/git%2Bgithub.com%2F35enidoi%2FMisT?ref=badge_large)
