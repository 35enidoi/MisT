"""Root Textual Application wiring all ViewModels, Translator, and TUI Screens."""

from __future__ import annotations

import logging
from collections.abc import Callable

from textual import events
from textual.app import App
from textual.worker import Worker, WorkerState

from mist.i18n.translator import Translator
from mist.model.app_model import AppModel
from mist.view.tui.navigation import handle_arrow_navigation
from mist.view.tui.screens.config import ConfigScreen, _try_open_browser
from mist.view.tui.screens.create_note import CreateNoteScreen
from mist.view.tui.screens.notification import NotificationScreen
from mist.view.tui.screens.reaction_select import ReactionSelectScreen
from mist.view.tui.screens.timeline import TimelineScreen
from mist.view.tui.widgets.splitter import DEFAULT_SPLIT_RATIO, clamp_split_ratio
from mist.viewmodel.config import ConfigViewModel
from mist.viewmodel.create_note import CreateNoteViewModel
from mist.viewmodel.notification import NotificationViewModel
from mist.viewmodel.reaction_select import ReactionSelectMode, ReactionSelectViewModel
from mist.viewmodel.timeline import TimelineViewModel

logger = logging.getLogger(__name__)

TUI_FRONTEND_NAME = "tui"
DEFAULT_TUI_CONFIG = {
    "theme": "textual-dark",
    "timeline_split_ratio": DEFAULT_SPLIT_RATIO,
    "notification_split_ratio": DEFAULT_SPLIT_RATIO,
}


class MistTuiApp(App[None]):
    """Textual TUI frontend for MisT (all UI navigation & theme logic lives here)."""

    TITLE = "MisT"

    def __init__(
        self,
        *,
        model: AppModel | None = None,
        auto_load_timeline: bool = True,
        open_browser: Callable[[str], None] = _try_open_browser,
    ) -> None:
        super().__init__()
        self.model = model if model is not None else AppModel()
        self.timeline_vm = TimelineViewModel(self.model)
        self.config_vm = ConfigViewModel(self.model)
        self.create_note_vm = CreateNoteViewModel(self.model)
        self.reaction_vm = ReactionSelectViewModel(self.model)
        self.notification_vm = NotificationViewModel(self.model)
        self.translator = Translator(lang=self.model.config.lang)
        self._auto_load_timeline = auto_load_timeline
        self._open_browser = open_browser
        self._timeline_screen: TimelineScreen | None = None

    async def on_mount(self) -> None:
        logger.info(
            "TUI mounted (instance=%s, logged_in=%s, lang=%s)",
            self.model.current_instance,
            self.model.is_logged_in,
            self.translator.lang,
        )
        tui_cfg = self.config_vm.get_frontend_config(
            TUI_FRONTEND_NAME,
            DEFAULT_TUI_CONFIG,
        )
        saved_theme = tui_cfg.get("theme")
        if isinstance(saved_theme, str) and saved_theme in self.available_themes:
            self.theme = saved_theme

        saved_ratio = tui_cfg.get("timeline_split_ratio", DEFAULT_SPLIT_RATIO)
        initial_ratio = (
            clamp_split_ratio(saved_ratio)
            if isinstance(saved_ratio, (int, float)) and not isinstance(saved_ratio, bool)
            else DEFAULT_SPLIT_RATIO
        )

        self._timeline_screen = TimelineScreen(
            self.timeline_vm,
            self.translator,
            on_open_config=self.open_config_screen,
            on_open_create_note=self.open_create_note_screen,
            on_open_reaction_select=self.open_note_reaction_screen,
            on_open_notifications=self.open_notification_screen,
            initial_split_ratio=initial_ratio,
            on_split_ratio_changed=self._save_split_ratio,
            auto_load=self._auto_load_timeline,
        )
        await self.push_screen(self._timeline_screen)
        self.run_worker(self._startup_initialize, exclusive=True, group="startup")

    async def on_unmount(self) -> None:
        self.timeline_vm.dispose()
        self.config_vm.dispose()
        self.create_note_vm.dispose()
        self.reaction_vm.dispose()
        self.notification_vm.dispose()
        await self.model.aclose()

    def on_key(self, event: events.Key) -> None:
        if handle_arrow_navigation(self.screen, event.key):
            event.stop()
            event.prevent_default()

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.state == WorkerState.ERROR and event.worker.error is not None:
            logger.error(
                "Unhandled worker error in %s (group=%s)",
                event.worker.name,
                event.worker.group,
                exc_info=event.worker.error,
            )

    def _handle_exception(self, error: Exception) -> None:
        logger.exception("Unhandled Textual exception", exc_info=error)
        super()._handle_exception(error)

    def open_config_screen(self) -> None:
        screen = ConfigScreen(
            self.config_vm,
            self.translator,
            on_language_changed=self._apply_language,
            on_theme_changed=self._apply_theme,
            on_open_deck_picker=self.open_deck_emoji_picker,
            open_browser=self._open_browser,
        )
        self.push_screen(screen)

    def open_create_note_screen(
        self,
        reply_id: str | None = None,
        renote_id: str | None = None,
    ) -> None:
        if reply_id is not None or renote_id is not None:
            self.create_note_vm.set_reply_target(reply_id)
            self.create_note_vm.set_renote_target(renote_id)
        screen = CreateNoteScreen(
            self.create_note_vm,
            self.translator,
            on_open_emoji_picker=self.open_draft_emoji_picker,
        )
        self.push_screen(screen)

    def open_note_reaction_screen(self, note_id: str) -> None:
        self.reaction_vm.configure(ReactionSelectMode.REACT_NOTE, target_note_id=note_id)
        screen = ReactionSelectScreen(self.reaction_vm, self.translator)
        self.push_screen(screen)

    def open_deck_emoji_picker(self) -> None:
        self.reaction_vm.configure(ReactionSelectMode.ADD_TO_DECK)
        screen = ReactionSelectScreen(self.reaction_vm, self.translator)
        self.push_screen(screen)

    def open_draft_emoji_picker(self) -> None:
        self.reaction_vm.configure(ReactionSelectMode.INSERT_EMOJI)
        screen = ReactionSelectScreen(
            self.reaction_vm,
            self.translator,
            on_completed=self.create_note_vm.insert_emoji,
        )
        self.push_screen(screen)

    def open_notification_screen(self) -> None:
        tui_cfg = self.config_vm.get_frontend_config(
            TUI_FRONTEND_NAME,
            DEFAULT_TUI_CONFIG,
        )
        saved_ratio = tui_cfg.get("notification_split_ratio", DEFAULT_SPLIT_RATIO)
        initial_ratio = (
            clamp_split_ratio(saved_ratio)
            if isinstance(saved_ratio, (int, float)) and not isinstance(saved_ratio, bool)
            else DEFAULT_SPLIT_RATIO
        )
        screen = NotificationScreen(
            self.notification_vm,
            self.translator,
            on_react_note=self.open_note_reaction_screen,
            on_reply_note=lambda nid: self.open_create_note_screen(reply_id=nid),
            on_quote_note=lambda nid: self.open_create_note_screen(renote_id=nid),
            initial_split_ratio=initial_ratio,
            on_split_ratio_changed=self._save_notification_split_ratio,
        )
        self.push_screen(screen)

    def _apply_language(self, lang: str) -> None:
        self.translator.set_language(lang)
        if self._timeline_screen is not None and self._timeline_screen.is_mounted:
            self._timeline_screen.refresh_translations()

    def _apply_theme(self, theme: str) -> None:
        if theme not in self.available_themes or theme == self.theme:
            return
        self.theme = theme
        current_cfg = self.config_vm.get_frontend_config(
            TUI_FRONTEND_NAME,
            DEFAULT_TUI_CONFIG,
        )
        current_cfg["theme"] = theme
        self.config_vm.save_frontend_config(TUI_FRONTEND_NAME, current_cfg)

    def _save_split_ratio(self, ratio: float) -> None:
        self._save_tui_ratio("timeline_split_ratio", ratio)

    def _save_notification_split_ratio(self, ratio: float) -> None:
        self._save_tui_ratio("notification_split_ratio", ratio)

    def _save_tui_ratio(self, key: str, ratio: float) -> None:
        current_cfg = self.config_vm.get_frontend_config(
            TUI_FRONTEND_NAME,
            DEFAULT_TUI_CONFIG,
        )
        current_cfg[key] = round(clamp_split_ratio(ratio), 3)
        self.config_vm.save_frontend_config(
            TUI_FRONTEND_NAME,
            current_cfg,
            notify=False,
        )

    async def _startup_initialize(self) -> None:
        await self.model.initialize()
