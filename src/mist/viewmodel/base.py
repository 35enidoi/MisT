"""UI 非依存の ViewModel 基底クラスおよび構造化フィードバックイベント定義。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Optional

from mist.model.errors import ErrorCode, MistError
from mist.model.events import EventCallback, EventDispatcher


@dataclass(frozen=True, slots=True)
class StateChangedEvent:
    """View に ViewModel の状態再読み込みと再描画を促すイベント。"""

    scope: str = "state"


@dataclass(frozen=True, slots=True)
class ErrorFeedbackEvent:
    """構造化されたエラー通知イベント。View 側で `code` と `params` を翻訳して表示する。"""

    code: ErrorCode
    params: dict[str, Any] = field(default_factory=dict)
    detail: Optional[str] = None


@dataclass(frozen=True, slots=True)
class InfoFeedbackEvent:
    """構造化された情報・成功通知イベント。`code` は翻訳キーに対応する。"""

    code: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ActionCompletedEvent:
    """操作フローの完了を通知し、View 側で画面遷移やモーダル終了を判断させるイベント。"""

    action: str
    payload: dict[str, Any] = field(default_factory=dict)


ViewModelEvent = (
    StateChangedEvent
    | ErrorFeedbackEvent
    | InfoFeedbackEvent
    | ActionCompletedEvent
)


class BaseViewModel:
    """Observer パターンの共通配線と購読ライフサイクル管理を提供する基底 ViewModel。"""

    def __init__(self) -> None:
        """イベントディスパッチャと上流 Model の購読解除リストを初期化する。"""
        self.events = EventDispatcher[ViewModelEvent]()
        self._model_unsubscribers: list[Callable[[], None]] = []

    def subscribe(self, callback: EventCallback[ViewModelEvent]) -> Callable[[], None]:
        """ViewModel イベントを購読し、購読解除用のコールバックを返す。"""
        return self.events.subscribe(callback)

    def unsubscribe(self, callback: EventCallback[ViewModelEvent]) -> None:
        """指定したコールバックの ViewModel イベント購読を解除する。"""
        self.events.unsubscribe(callback)

    def dispose(self) -> None:
        """上流 Model への購読と View 側のリスナーをすべて解除して破棄する。"""
        for unsubscribe_callback in self._model_unsubscribers:
            unsubscribe_callback()

        self._model_unsubscribers.clear()
        self.events.clear()

    def _track_subscription(self, unsub: Callable[[], None]) -> None:
        """破棄時に一括解除できるよう、Model の購読解除コールバックを記録する。"""
        self._model_unsubscribers.append(unsub)

    def _notify_state_changed(self, scope: str = "state") -> None:
        """View へ状態変更イベントを発行する。"""
        self.events.emit(StateChangedEvent(scope=scope))

    def _notify_info(self, code: str, **params: Any) -> None:
        """View へ情報・成功フィードバックイベントを発行する。"""
        self.events.emit(InfoFeedbackEvent(code=code, params=params))

    def _notify_action_completed(self, action: str, **payload: Any) -> None:
        """View へ操作完了イベントを発行する。"""
        self.events.emit(ActionCompletedEvent(action=action, payload=payload))

    def _notify_error(
        self,
        code: ErrorCode,
        detail: Optional[str] = None,
        **params: Any,
    ) -> None:
        """エラーコードを指定して View へエラーフィードバックイベントを発行する。"""
        self.events.emit(ErrorFeedbackEvent(code=code, params=params, detail=detail))

    def _notify_exception(self, exc: MistError) -> None:
        """`MistError` の内容からエラーフィードバックイベントを生成して発行する。"""
        self.events.emit(
            ErrorFeedbackEvent(
                code=exc.code,
                params=dict(exc.params),
                detail=exc.detail,
            )
        )
