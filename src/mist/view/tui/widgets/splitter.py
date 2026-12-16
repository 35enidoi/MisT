"""マウスドラッグおよびキーボード操作で左右ペイン比率を調整できる縦方向スプリッターウィジェット。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Optional

from rich.text import Text
from textual import events
from textual.widget import Widget

from mist.view.tui.css import PANE_SPLITTER_CSS

# 左ペイン幅比率の下限・上限・既定値・キーボード調整刻み幅
MIN_SPLIT_RATIO = 0.20
MAX_SPLIT_RATIO = 0.80
DEFAULT_SPLIT_RATIO = 0.45
SPLIT_STEP = 0.05


def clamp_split_ratio(ratio: float) -> float:
    """ペイン分割比率を許容範囲（`MIN_SPLIT_RATIO`〜`MAX_SPLIT_RATIO`）内に収めて返す。"""
    return max(MIN_SPLIT_RATIO, min(MAX_SPLIT_RATIO, float(ratio)))


class PaneSplitter(Widget):
    """隣接ペイン間の幅をマウスドラッグで調整する縦方向ディバイダー。"""

    can_focus = False
    DEFAULT_CSS = PANE_SPLITTER_CSS

    def __init__(
        self,
        *,
        on_resize: Callable[[float], None],
        on_drag_end: Optional[Callable[[], None]] = None,
        id: Optional[str] = None,
    ) -> None:
        """リサイズ中・ドラッグ終了時のコールバックを受け取りスプリッターを初期化する。"""
        super().__init__(id=id)
        self._on_resize = on_resize
        self._on_drag_end = on_drag_end
        self._dragging = False

    def render(self) -> Text:
        """ドラッグ状態に応じた罫線文字をウィジェットの高さぶん縦に並べて描画する。"""
        splitter_height = max(1, self.size.height)
        divider_glyph = "┃" if self._dragging else "│"

        return Text("\n".join(divider_glyph for _ in range(splitter_height)))

    def on_mouse_down(self, event: events.MouseDown) -> None:
        """左クリック押下でドラッグ状態へ入り、マウスキャプチャを開始する。"""
        if event.button != 1:
            return

        self._dragging = True
        self.add_class("-dragging")
        self.capture_mouse()
        self.refresh()
        event.stop()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        """ドラッグ中のマウス X 座標から親コンテナに対する分割比率を算出して通知する。"""
        if not self._dragging:
            return

        parent_widget = self.parent

        if not isinstance(parent_widget, Widget) or parent_widget.region.width <= 0:
            # 親ウィジェットが未確定または幅 0 の間は比率を計算できないため無視する
            return

        relative_x = event.screen_x - parent_widget.region.x
        split_ratio = clamp_split_ratio(relative_x / parent_widget.region.width)

        self._on_resize(split_ratio)
        event.stop()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        """マウスボタン解放でドラッグ状態を終了し、必要に応じて終了コールバックを呼ぶ。"""
        if not self._dragging:
            return

        self._dragging = False
        self.remove_class("-dragging")
        self.release_mouse()
        self.refresh()

        if self._on_drag_end is not None:
            self._on_drag_end()

        event.stop()
