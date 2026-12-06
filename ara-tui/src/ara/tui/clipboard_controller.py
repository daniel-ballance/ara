"""Context menu and OS clipboard / bracketed-paste staging controller for `AraTuiApp`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from textual.events import MouseDown

from ara.core.attachments import MAX_ATTACHMENTS_PER_MESSAGE
from ara.tui.clipboard import (
    ClipboardAttachment,
    load_attachment_from_path,
    parse_pasted_file_paths,
    read_system_clipboard_async,
)
from ara.tui.widgets import (
    Composer,
    ComposerContextMenu,
    ContextMenuActionSelected,
    FilesPasted,
)

if TYPE_CHECKING:
    from ara.tui.app import AraTuiApp


class ClipboardController:
    """Coordinates right-click context menu actions and clipboard/file attachment staging."""

    def __init__(self, app: AraTuiApp) -> None:
        self._app = app

    def close_context_menu(self) -> bool:
        menus = self._app.query(ComposerContextMenu)
        if menus and menus.first().is_open:
            menus.first().close_menu()
            return True
        return False

    def open_context_menu(self, screen_x: int, screen_y: int) -> None:
        menus = self._app.query(ComposerContextMenu)
        if not menus:
            return
        composer = self._app.query_one(Composer)
        menus.first().open_menu(
            x=screen_x,
            y=screen_y,
            has_selection=bool(composer.editor.selected_text),
            has_attachments=bool(composer.attachments),
        )

    def handle_mouse_down(self, event: MouseDown) -> None:
        menus = self._app.query(ComposerContextMenu)
        menu = menus.first() if menus else None
        if menu is not None and menu.is_open:
            clicked = event.widget
            if clicked is None or (clicked is not menu and menu not in clicked.ancestors):
                menu.close_menu()
                if event.button != 3:
                    return
        if event.button == 3:
            event.prevent_default()
            event.stop()
            self.open_context_menu(event.screen_x, event.screen_y)

    async def handle_context_menu_action(self, message: ContextMenuActionSelected) -> None:
        composer = self._app.query_one(Composer)
        if message.action == "paste":
            composer.editor.focus()
            await self.paste_from_system_clipboard(allow_text_fallback=True)
        elif message.action == "copy":
            if composer.editor.selected_text:
                self._app.copy_to_clipboard(composer.editor.selected_text)
            composer.editor.focus()
        elif message.action == "cut":
            if composer.editor.selected_text:
                self._app.copy_to_clipboard(composer.editor.selected_text)
                composer.editor.replace("", *composer.editor.selection)
            composer.editor.focus()
        elif message.action == "clear_attachments":
            composer.clear_attachments()
            composer.editor.focus()

    async def handle_files_pasted(self, message: FilesPasted) -> None:
        loaded: list[ClipboardAttachment] = []
        errors: list[str] = []
        for path in message.paths:
            try:
                loaded.append(load_attachment_from_path(path))
            except Exception as exc:
                errors.append(str(exc))
        await self.stage_composer_attachments(loaded, error="; ".join(errors) if errors else None)

    async def stage_composer_attachments(
        self,
        items: list[ClipboardAttachment],
        *,
        error: str | None = None,
    ) -> None:
        composer = self._app.query_one(Composer)
        if items:
            added, skipped = composer.add_attachments(items)
            if added > 0:
                names = ", ".join(att.name for att in items[:added])
                self._app.notify(f"Attached {names}", timeout=2.0)
            if skipped > 0:
                self._app.notify(
                    f"Maximum of {MAX_ATTACHMENTS_PER_MESSAGE} attachments per message reached",
                    severity="warning",
                    timeout=3.0,
                )
        if error:
            self._app.notify(error, severity="warning", timeout=3.5)
        composer.editor.focus()

    async def paste_from_system_clipboard(self, *, allow_text_fallback: bool = True) -> None:
        composer = self._app.query_one(Composer)
        payload = await read_system_clipboard_async()
        if payload.attachments:
            await self.stage_composer_attachments(payload.attachments, error=payload.error)
            return
        if payload.text:
            paths = parse_pasted_file_paths(payload.text)
            if paths:
                await self.handle_files_pasted(FilesPasted(paths))
                return
            if allow_text_fallback:
                composer.editor.insert_pasted_text(payload.text)
                composer.editor.focus()
            return
        if allow_text_fallback and self._app.clipboard:
            composer.editor.insert_pasted_text(self._app.clipboard)
            composer.editor.focus()
            return
        if payload.error:
            self._app.notify(payload.error, severity="warning", timeout=4.0)
        elif allow_text_fallback:
            self._app.notify("Clipboard is empty", timeout=1.5)
