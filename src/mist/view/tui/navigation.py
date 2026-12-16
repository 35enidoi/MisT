"""2D spatial arrow-key focus navigation across Textual screens."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from textual.containers import VerticalScroll
from textual.geometry import Region
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Button, Input, ListView, OptionList, Select, TextArea

Direction = Literal["up", "down", "left", "right"]
ARROW_KEYS: frozenset[str] = frozenset({"up", "down", "left", "right"})


def _is_inside_expanded_select(widget: Widget) -> bool:
    """Return True when focus is on or inside an open Select dropdown."""
    node: Widget | None = widget
    while node is not None:
        if isinstance(node, Select) and node.expanded:
            return True
        node = node.parent if isinstance(node.parent, Widget) else None
    return False


def _should_navigate_from(widget: Widget, direction: Direction) -> bool:
    """Decide whether an arrow key should leave `widget` instead of acting inside it."""
    if _is_inside_expanded_select(widget):
        return False

    if isinstance(widget, Button):
        return True

    if isinstance(widget, Select):
        return not widget.expanded

    if isinstance(widget, Input):
        if direction in ("up", "down"):
            return True
        if direction == "left":
            return widget.cursor_position <= 0
        if direction == "right":
            return widget.cursor_position >= len(widget.value)
        return False

    if isinstance(widget, TextArea):
        row, _col = widget.cursor_location
        last_row = max(0, widget.document.line_count - 1)
        if direction == "up":
            return row <= 0
        if direction == "down":
            return row >= last_row
        # Keep left/right strictly for horizontal editing inside multi-line text.
        return False

    if isinstance(widget, ListView):
        if direction in ("left", "right"):
            return True
        item_count = len(widget.children)
        if item_count == 0 or widget.index is None:
            return True
        if direction == "up":
            return widget.index <= 0
        if direction == "down":
            return widget.index >= item_count - 1
        return False

    if isinstance(widget, OptionList):
        if direction in ("left", "right"):
            return True
        item_count = widget.option_count
        if item_count == 0 or widget.highlighted is None:
            return True
        if direction == "up":
            return widget.highlighted <= 0
        if direction == "down":
            return widget.highlighted >= item_count - 1
        return False

    if isinstance(widget, VerticalScroll):
        if direction in ("left", "right"):
            return True
        if direction == "up":
            return widget.scroll_y <= 0
        if direction == "down":
            return widget.scroll_y >= widget.max_scroll_y
        return False

    return True


def _is_ancestor(possible_ancestor: Widget, node: Widget) -> bool:
    parent = node.parent
    while isinstance(parent, Widget):
        if parent is possible_ancestor:
            return True
        parent = parent.parent
    return False


def _has_focusable_descendant(widget: Widget, focus_chain: Sequence[Widget]) -> bool:
    return any(other is not widget and _is_ancestor(widget, other) for other in focus_chain)


def _eligible_candidates(screen: Screen[object]) -> list[Widget]:
    chain = list(screen.focus_chain)
    result: list[Widget] = []
    for widget in chain:
        if widget.disabled or not widget.display or not widget.visible:
            continue
        if widget.region.width <= 0 or widget.region.height <= 0:
            continue
        # Skip wrapper scroll containers that simply host focusable child widgets.
        if isinstance(widget, VerticalScroll) and _has_focusable_descendant(widget, chain):
            continue
        result.append(widget)
    return result


def select_spatial_neighbor(
    current: Region,
    candidates: Sequence[tuple[Widget, Region]],
    direction: Direction,
) -> Widget | None:
    """Pick the most intuitive neighboring widget in `direction` using 2D bounding boxes."""
    cur_cx = current.x + current.width / 2.0
    cur_cy = current.y + current.height / 2.0

    best_aligned: tuple[float, float, Widget] | None = None
    best_fallback: tuple[float, float, Widget] | None = None

    for widget, reg in candidates:
        cx = reg.x + reg.width / 2.0
        cy = reg.y + reg.height / 2.0

        if direction == "right":
            if cx <= cur_cx + 0.01 or reg.right <= current.right:
                continue
            primary = max(0.0, float(reg.x - current.right))
            secondary = abs(cy - cur_cy)
            overlap = min(current.bottom, reg.bottom) - max(current.y, reg.y)
        elif direction == "left":
            if cx >= cur_cx - 0.01 or reg.x >= current.x:
                continue
            primary = max(0.0, float(current.x - reg.right))
            secondary = abs(cy - cur_cy)
            overlap = min(current.bottom, reg.bottom) - max(current.y, reg.y)
        elif direction == "down":
            if cy <= cur_cy + 0.01 or reg.bottom <= current.bottom:
                continue
            primary = max(0.0, float(reg.y - current.bottom))
            secondary = abs(cx - cur_cx)
            overlap = min(current.right, reg.right) - max(current.x, reg.x)
        else:  # "up"
            if cy >= cur_cy - 0.01 or reg.y >= current.y:
                continue
            primary = max(0.0, float(current.y - reg.bottom))
            secondary = abs(cx - cur_cx)
            overlap = min(current.right, reg.right) - max(current.x, reg.x)

        if overlap > 0:
            # Prefer directly aligned targets on the same row/column first.
            score = (primary + secondary * 0.35, secondary, widget)
            if best_aligned is None or (score[0], score[1]) < (best_aligned[0], best_aligned[1]):
                best_aligned = score
        else:
            score = (primary + secondary * 2.5, secondary, widget)
            if best_fallback is None or (score[0], score[1]) < (best_fallback[0], best_fallback[1]):
                best_fallback = score

    chosen = best_aligned if best_aligned is not None else best_fallback
    return chosen[2] if chosen is not None else None


def handle_arrow_navigation(screen: Screen[object], key: str) -> bool:
    """Attempt directional focus transfer on `screen`; returns True if handled."""
    if key not in ARROW_KEYS:
        return False
    direction: Direction = key  # type: ignore[assignment]

    candidates = _eligible_candidates(screen)
    if not candidates:
        return False

    focused = screen.focused
    if focused is None:
        candidates[0].focus()
        candidates[0].scroll_visible()
        return True

    if not _should_navigate_from(focused, direction):
        return False

    target_pairs = [
        (w, w.region)
        for w in candidates
        if w is not focused and not _is_ancestor(w, focused) and not _is_ancestor(focused, w)
    ]
    next_widget = select_spatial_neighbor(focused.region, target_pairs, direction)
    if next_widget is None:
        return False

    next_widget.focus()
    next_widget.scroll_visible()
    return True
