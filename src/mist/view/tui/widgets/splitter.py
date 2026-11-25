"""Draggable and keyboard-adjustable vertical pane splitter widget."""

from __future__ import annotations

from collections.abc import Callable

from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.widget import Widget

MIN_SPLIT_RATIO = 0.20
MAX_SPLIT_RATIO = 0.80
DEFAULT_SPLIT_RATIO = 0.45
SPLIT_STEP = 0.05


def clamp_split_ratio(ratio: float) -> float:
    return max(MIN_SPLIT_RATIO, min(MAX_SPLIT_RATIO, float(ratio)))


class PaneSplitter(Widget):
    """Vertical divider that resizes adjacent panes by mouse drag."""

    can_focus = False

    DEFAULT_CSS = """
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

    def __init__(
        self,
        *,
        on_resize: Callable[[float], None],
        on_drag_end: Callable[[], None] | None = None,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self._on_resize = on_resize
        self._on_drag_end = on_drag_end
        self._dragging = False

    def render(self) -> Text:
        height = max(1, self.size.height)
        glyph = "┃" if self._dragging else "│"
        return Text("\n".join(glyph for _ in range(height)))

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button != 1:
            return
        self._dragging = True
        self.add_class("-dragging")
        self.capture_mouse()
        self.refresh()
        event.stop()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if not self._dragging:
            return
        parent = self.parent
        if not isinstance(parent, Widget) or parent.region.width <= 0:
            return
        rel_x = event.screen_x - parent.region.x
        ratio = clamp_split_ratio(rel_x / parent.region.width)
        self._on_resize(ratio)
        event.stop()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if not self._dragging:
            return
        self._dragging = False
        self.remove_class("-dragging")
        self.release_mouse()
        self.refresh()
        if self._on_drag_end is not None:
            self._on_drag_end()
        event.stop()
