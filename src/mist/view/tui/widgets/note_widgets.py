"""Reusable Textual widgets for rendering timeline note rows and note details."""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import ListItem, Static

from mist.i18n.translator import Translator
from mist.viewmodel.timeline import NoteViewItem


class NoteListItem(ListItem):
    """Single compact row representing a note in the timeline ListView."""

    def __init__(self, item: NoteViewItem, translator: Translator) -> None:
        super().__init__()
        self.note_id = item.note_id
        self._item = item
        self._translator = translator

    def compose(self) -> ComposeResult:
        yield Static(self._build_preview_text(), markup=False)

    def _build_preview_text(self) -> Text:
        item = self._item
        target = item.renote if (item.is_pure_renote and item.renote is not None) else item
        text = Text()

        if item.is_pure_renote:
            text.append(
                self._translator.t("timeline.renote_by", author=item.author_display_name) + "\n",
                style="bold cyan",
            )
        elif item.is_quote:
            text.append(
                self._translator.t("timeline.quote_by", author=item.author_display_name) + " ",
                style="bold magenta",
            )
        elif item.is_reply:
            text.append(self._translator.t("timeline.reply_tag") + " ", style="bold blue")

        text.append(target.author_display_name, style="bold")
        text.append(f" {target.author_acct}", style="dim")
        if target.is_cat:
            text.append(" [CAT]", style="yellow")
        if target.is_bot:
            text.append(" [BOT]", style="green")
        text.append("\n")

        if target.cw:
            text.append(
                self._translator.t("timeline.cw_banner", cw=_one_line(target.cw, 70)),
                style="bold yellow",
            )
        elif target.text:
            text.append(_one_line(target.text, 90))
        elif target.file_count:
            text.append(
                self._translator.t("timeline.files_count", count=target.file_count),
                style="italic dim",
            )
        else:
            text.append("(empty)", style="dim")

        total_reactions = sum(count for _, count in target.reactions)
        text.append(
            f"\nRN:{target.renote_count}  Re:{target.replies_count}  ★:{total_reactions}",
            style="dim",
        )
        return text


class NoteDetailPanel(VerticalScroll):
    """Right-hand detail pane displaying the currently selected NoteViewItem."""

    def __init__(self, translator: Translator, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._translator = translator
        self._current_item: NoteViewItem | None = None

    def compose(self) -> ComposeResult:
        yield Static(
            self._translator.t("timeline.select_prompt"),
            id="note-detail-body",
            markup=False,
        )

    def show_note(self, item: NoteViewItem | None) -> None:
        self._current_item = item
        body_widget = self.query_one("#note-detail-body", Static)
        if item is None:
            body_widget.update(self._translator.t("timeline.select_prompt"))
            return
        body_widget.update(self._format_note_tree(item))

    def refresh_translations(self) -> None:
        self.show_note(self._current_item)

    def _format_note_tree(self, item: NoteViewItem, *, header_prefix: str = "") -> Text:
        out = Text()
        if header_prefix:
            out.append(header_prefix + "\n", style="bold cyan")

        out.append(item.author_display_name, style="bold")
        out.append(f"  {item.author_acct}\n", style="dim")

        meta_badges: list[str] = [f"id:{item.note_id}", f"vis:{item.visibility.value}"]
        if item.created_at:
            meta_badges.append(item.created_at)
        if item.is_cat:
            meta_badges.append("isCat")
        if item.is_bot:
            meta_badges.append("isBot")
        if item.badge_roles:
            meta_badges.append("roles:[" + ", ".join(item.badge_roles) + "]")
        out.append(" | ".join(meta_badges) + "\n", style="dim")
        out.append("─" * 40 + "\n", style="dim")

        if item.cw:
            out.append(self._translator.t("timeline.cw_banner", cw=item.cw) + "\n", style="bold yellow")
            out.append("~" * 40 + "\n", style="yellow")

        if item.text:
            out.append(item.text + "\n\n")
        elif not item.is_pure_renote:
            out.append("\n")

        if item.file_count:
            out.append(
                self._translator.t("timeline.files_count", count=item.file_count) + "\n",
                style="italic",
            )

        total_reactions = sum(count for _, count in item.reactions)
        out.append(
            self._translator.t(
                "timeline.stats",
                renotes=item.renote_count,
                replies=item.replies_count,
                reactions=total_reactions,
            )
            + "\n",
            style="dim",
        )
        if item.reactions:
            reaction_line = "  ".join(f"{name}[{count}]" for name, count in item.reactions)
            out.append(reaction_line + "\n", style="cyan")

        if item.renote is not None:
            out.append("\n")
            out.append(
                self._format_note_tree(
                    item.renote,
                    header_prefix=self._translator.t(
                        "timeline.renote_by", author=item.author_display_name
                    ),
                )
            )

        if item.reply is not None:
            out.append("\n")
            out.append(
                self._format_note_tree(
                    item.reply,
                    header_prefix=self._translator.t("timeline.reply_tag"),
                )
            )

        return out


def _one_line(raw: str, max_len: int) -> str:
    compact = " ".join(raw.splitlines()).strip()
    if len(compact) <= max_len:
        return compact
    return compact[: max_len - 1] + "…"
