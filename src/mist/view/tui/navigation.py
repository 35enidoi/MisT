"""Textual 画面全体で矢印キーによる 2 次元空間フォーカス移動を行うモジュール。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, Optional

from textual.containers import VerticalScroll
from textual.geometry import Region
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Button, Input, ListView, OptionList, Select, TextArea

Direction = Literal["up", "down", "left", "right"]
ARROW_KEYS: frozenset[str] = frozenset({"up", "down", "left", "right"})


def _is_inside_expanded_select(widget: Widget) -> bool:
    """フォーカスが展開中の Select ドロップダウン自身またはその子孫にあるか判定する。"""
    current_widget: Optional[Widget] = widget

    while current_widget is not None:
        if isinstance(current_widget, Select) and current_widget.expanded:
            # 展開中のドロップダウン内では選択肢移動を優先するため空間移動を抑止する
            return True

        current_widget = current_widget.parent if isinstance(current_widget.parent, Widget) else None

    return False


def _should_navigate_from(widget: Widget, direction: Direction) -> bool:
    """現在のウィジェット内操作を優先せず、指定方向へフォーカス移動してよいか判定する。"""
    if _is_inside_expanded_select(widget):
        return False

    if isinstance(widget, Button):
        return True

    if isinstance(widget, Select):
        return not widget.expanded

    if isinstance(widget, Input):
        # 1 行入力では上下キーは常に外部移動し、左右キーはカーソルが端にある場合のみ移動する
        if direction in ("up", "down"):
            return True
        if direction == "left":
            return widget.cursor_position <= 0
        if direction == "right":
            return widget.cursor_position >= len(widget.value)
        return False

    if isinstance(widget, TextArea):
        # 複数行入力では左右キーをテキスト編集専用とし、上下キーのみ先頭行・最終行から外へ逃がす
        cursor_row, _cursor_col = widget.cursor_location
        last_line_index = max(0, widget.document.line_count - 1)

        if direction == "up":
            return cursor_row <= 0
        if direction == "down":
            return cursor_row >= last_line_index
        return False

    if isinstance(widget, ListView):
        # 縦リストでは左右キーで隣接ペインへ移動し、上下キーは空または先頭・末尾でのみ移動する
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
        # 選択肢リストでも左右キーで隣接要素へ移動し、上下キーは空または端でのみ抜ける
        if direction in ("left", "right"):
            return True

        option_count = widget.option_count

        if option_count == 0 or widget.highlighted is None:
            return True
        if direction == "up":
            return widget.highlighted <= 0
        if direction == "down":
            return widget.highlighted >= option_count - 1
        return False

    if isinstance(widget, VerticalScroll):
        # スクロール可能ペインでは左右キーは常に移動し、上下キーはスクロール端に到達時のみ移動する
        if direction in ("left", "right"):
            return True
        if direction == "up":
            return widget.scroll_y <= 0
        if direction == "down":
            return widget.scroll_y >= widget.max_scroll_y
        return False

    return True


def _is_ancestor(possible_ancestor: Widget, node: Widget) -> bool:
    """`possible_ancestor` が `node` の祖先ウィジェットであるかを返す。"""
    parent_widget = node.parent

    while isinstance(parent_widget, Widget):
        if parent_widget is possible_ancestor:
            return True
        parent_widget = parent_widget.parent

    return False


def _has_focusable_descendant(widget: Widget, focus_chain: Sequence[Widget]) -> bool:
    """`focus_chain` 内に `widget` の子孫ウィジェットが含まれるかを返す。"""
    return any(
        candidate_widget is not widget and _is_ancestor(widget, candidate_widget)
        for candidate_widget in focus_chain
    )


def _eligible_candidates(screen: Screen[object]) -> list[Widget]:
    """現在画面上で空間フォーカス移動の候補にできる可視・有効ウィジェット一覧を返す。"""
    focus_chain = list(screen.focus_chain)
    eligible_widgets: list[Widget] = []

    for widget in focus_chain:
        if widget.disabled or not widget.display or not widget.visible:
            # 無効・非表示のウィジェットは移動候補から除外する
            continue

        if widget.region.width <= 0 or widget.region.height <= 0:
            # レイアウト面積を持たないウィジェットは空間計算できないため除外する
            continue

        if isinstance(widget, VerticalScroll) and _has_focusable_descendant(widget, focus_chain):
            # フォーカス可能な子要素を内包するスクロールコンテナ自体はラッパー扱いとしてスキップする
            continue

        eligible_widgets.append(widget)

    return eligible_widgets


def select_spatial_neighbor(
    current: Region,
    candidates: Sequence[tuple[Widget, Region]],
    direction: Direction,
) -> Optional[Widget]:
    """2 次元バウンディングボックスをもとに指定方向で最も自然な隣接ウィジェットを選ぶ。

    同一行・同一列に重なり（直交方向の重畳）がある候補を最優先し、
    該当しない場合のみ斜め方向のフォールバック候補から最短スコアの要素を返す。
    """
    current_center_x = current.x + current.width / 2.0
    current_center_y = current.y + current.height / 2.0
    best_aligned: Optional[tuple[float, float, Widget]] = None
    best_fallback: Optional[tuple[float, float, Widget]] = None

    for candidate_widget, candidate_region in candidates:
        candidate_center_x = candidate_region.x + candidate_region.width / 2.0
        candidate_center_y = candidate_region.y + candidate_region.height / 2.0

        if direction == "right":
            # 右方向: 中心・右端ともに現在領域より右側にある候補のみ対象とし、縦方向の重なりを算出する
            if candidate_center_x <= current_center_x + 0.01 or candidate_region.right <= current.right:
                continue
            primary_distance = max(0.0, float(candidate_region.x - current.right))
            secondary_distance = abs(candidate_center_y - current_center_y)
            orthogonal_overlap = min(current.bottom, candidate_region.bottom) - max(current.y, candidate_region.y)
        elif direction == "left":
            # 左方向: 中心・左端ともに現在領域より左側にある候補のみ対象とし、縦方向の重なりを算出する
            if candidate_center_x >= current_center_x - 0.01 or candidate_region.x >= current.x:
                continue
            primary_distance = max(0.0, float(current.x - candidate_region.right))
            secondary_distance = abs(candidate_center_y - current_center_y)
            orthogonal_overlap = min(current.bottom, candidate_region.bottom) - max(current.y, candidate_region.y)
        elif direction == "down":
            # 下方向: 中心・下端ともに現在領域より下側にある候補のみ対象とし、横方向の重なりを算出する
            if candidate_center_y <= current_center_y + 0.01 or candidate_region.bottom <= current.bottom:
                continue
            primary_distance = max(0.0, float(candidate_region.y - current.bottom))
            secondary_distance = abs(candidate_center_x - current_center_x)
            orthogonal_overlap = min(current.right, candidate_region.right) - max(current.x, candidate_region.x)
        else:
            # 上方向: 中心・上端ともに現在領域より上側にある候補のみ対象とし、横方向の重なりを算出する
            if candidate_center_y >= current_center_y - 0.01 or candidate_region.y >= current.y:
                continue
            primary_distance = max(0.0, float(current.y - candidate_region.bottom))
            secondary_distance = abs(candidate_center_x - current_center_x)
            orthogonal_overlap = min(current.right, candidate_region.right) - max(current.x, candidate_region.x)

        if orthogonal_overlap > 0:
            # 同一行または同一列に重なる候補は、軸ずれペナルティを抑えて最優先グループで評価する
            candidate_score = (primary_distance + secondary_distance * 0.35, secondary_distance, candidate_widget)
            if best_aligned is None or (candidate_score[0], candidate_score[1]) < (best_aligned[0], best_aligned[1]):
                best_aligned = candidate_score
        else:
            # 重なりのない斜め方向の候補は、軸ずれペナルティを大きくしてフォールバックとして評価する
            candidate_score = (primary_distance + secondary_distance * 2.5, secondary_distance, candidate_widget)
            if best_fallback is None or (candidate_score[0], candidate_score[1]) < (best_fallback[0], best_fallback[1]):
                best_fallback = candidate_score

    selected_entry = best_aligned if best_aligned is not None else best_fallback

    return selected_entry[2] if selected_entry is not None else None


def handle_arrow_navigation(screen: Screen[object], key: str) -> bool:
    """画面上で矢印キーによる空間フォーカス移動を試み、移動できた場合 True を返す。"""
    if key not in ARROW_KEYS:
        return False

    direction: Direction = key  # type: ignore[assignment]
    candidates = _eligible_candidates(screen)

    if not candidates:
        return False

    focused_widget = screen.focused

    if focused_widget is None:
        # フォーカス未設定の画面では最初の有効候補へフォーカスを当てる
        candidates[0].focus()
        candidates[0].scroll_visible()
        return True

    if not _should_navigate_from(focused_widget, direction):
        return False

    # 自分自身および親子関係にあるコンテナは除外して隣接候補リストを構築する
    target_pairs = [
        (candidate_widget, candidate_widget.region)
        for candidate_widget in candidates
        if candidate_widget is not focused_widget
        and not _is_ancestor(candidate_widget, focused_widget)
        and not _is_ancestor(focused_widget, candidate_widget)
    ]
    next_widget = select_spatial_neighbor(focused_widget.region, target_pairs, direction)

    if next_widget is None:
        return False

    next_widget.focus()
    next_widget.scroll_visible()
    return True
