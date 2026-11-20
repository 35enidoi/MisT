"""Root Textual Application wiring ViewModels, Translator, and TUI Screens."""

from __future__ import annotations

from collections.abc import Callable

from textual.app import App

from mist.i18n.translator import Translator
from mist.model.app_model import AppModel
from mist.view.tui.screens.config import ConfigScreen, _try_open_browser
from mist.view.tui.screens.timeline import TimelineScreen
from mist.viewmodel.config import ConfigViewModel
from mist.viewmodel.timeline import TimelineViewModel

TUI_FRONTEND_NAME = "tui"
DEFAULT_TUI_CONFIG = {"theme": "textual-dark"}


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
        self.translator = Translator(lang=self.model.config.lang)
        self._auto_load_timeline = auto_load_timeline
        self._open_browser = open_browser
        self._timeline_screen: TimelineScreen | None = None

    async def on_mount(self) -> None:
        tui_cfg = self.config_vm.get_frontend_config(
            TUI_FRONTEND_NAME,
            DEFAULT_TUI_CONFIG,
        )
        saved_theme = tui_cfg.get("theme")
        if isinstance(saved_theme, str) and saved_theme in self.available_themes:
            self.theme = saved_theme

        self._timeline_screen = TimelineScreen(
            self.timeline_vm,
            self.translator,
            on_open_config=self.open_config_screen,
            auto_load=self._auto_load_timeline,
        )
        await self.push_screen(self._timeline_screen)
        self.run_worker(self._startup_initialize, exclusive=True, group="startup")

    async def on_unmount(self) -> None:
        self.timeline_vm.dispose()
        self.config_vm.dispose()
        await self.model.aclose()

    def open_config_screen(self) -> None:
        screen = ConfigScreen(
            self.config_vm,
            self.translator,
            on_language_changed=self._apply_language,
            on_theme_changed=self._apply_theme,
            open_browser=self._open_browser,
        )
        self.push_screen(screen)

    def _apply_language(self, lang: str) -> None:
        self.translator.set_language(lang)
        if self._timeline_screen is not None and self._timeline_screen.is_mounted:
            self._timeline_screen.refresh_translations()

    def _apply_theme(self, theme: str) -> None:
        if theme in self.available_themes:
            self.theme = theme
            current_cfg = self.config_vm.get_frontend_config(
                TUI_FRONTEND_NAME,
                DEFAULT_TUI_CONFIG,
            )
            current_cfg["theme"] = theme
            self.config_vm.save_frontend_config(TUI_FRONTEND_NAME, current_cfg)

    async def _startup_initialize(self) -> None:
        await self.model.initialize()
