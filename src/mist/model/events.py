"""インスタンス単位の Observer / EventDispatcher（グローバルシングルトン不使用）。"""

from __future__ import annotations

import contextlib
import inspect
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

type EventCallback[T] = Callable[[T], Any]


class EventDispatcher[T]:
    """インスタンスごとにイベント購読・配信・安全な解除を行う軽量ディスパッチャ。"""

    def __init__(self) -> None:
        """登録リスナー一覧を空の状態で初期化する。"""
        self._listeners: list[EventCallback[T]] = []

    @property
    def listener_count(self) -> int:
        """現在登録されているイベントリスナー数を返す。"""
        return len(self._listeners)

    def subscribe(self, callback: EventCallback[T]) -> Callable[[], None]:
        """リスナーを登録し、購読解除用のクロージャを返す。"""
        if not callable(callback):
            raise TypeError("Event listener must be callable")

        if callback not in self._listeners:
            self._listeners.append(callback)

        def _unsubscribe() -> None:
            """登録したリスナーの購読を解除する。"""
            self.unsubscribe(callback)

        return _unsubscribe

    def unsubscribe(self, callback: EventCallback[T]) -> None:
        """指定されたリスナーが登録済みであれば解除する。"""
        with contextlib.suppress(ValueError):
            self._listeners.remove(callback)

    def clear(self) -> None:
        """登録されているすべてのリスナーを解除する。"""
        self._listeners.clear()

    def emit(self, event: T) -> None:
        """登録済みのすべてのリスナーへイベントを同期配信する。"""
        # 配信中にリスナーが購読・解除を行っても安全に走査できるようスナップショットを使用する
        for listener in tuple(self._listeners):
            try:
                listener(event)
            except Exception:
                # 1 つのリスナーで発生した例外が後続リスナーへの配信を妨げないようログ出力して継続する
                logger.exception(
                    "Unhandled exception in event listener %r for event %r",
                    listener,
                    event,
                )

    async def emit_async(self, event: T) -> None:
        """同期・非同期いずれのリスナーにも対応してイベントを配信する。"""
        # 配信中にリスナー一覧が変更されても安全に走査できるようスナップショットを使用する
        for listener in tuple(self._listeners):
            try:
                callback_result = listener(event)

                if inspect.isawaitable(callback_result):
                    await callback_result
            except Exception:
                # 1 つのリスナーで発生した例外が後続リスナーへの配信を妨げないようログ出力して継続する
                logger.exception(
                    "Unhandled exception in async event listener %r for event %r",
                    listener,
                    event,
                )
