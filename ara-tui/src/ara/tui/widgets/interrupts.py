"""Compact, keyboard-first inline interrupt cards (AG-UI Approvals and Harness AskUser)."""

from __future__ import annotations

import re

from rich.markup import escape
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Input, RadioButton, RadioSet, SelectionList, Static
from textual.widgets.selection_list import Selection

from ara.tui.models import AskUserPrompt, InterruptDecision, InterruptPrompt
from ara.tui.terminal import sanitize_terminal


class ApprovalSubmitted(Message):
    """Posted when the user approves, denies, or cancels pending AG-UI interrupts."""

    def __init__(self, decisions: list[InterruptDecision], *, receipt: str) -> None:
        super().__init__()
        self.decisions = decisions
        self.receipt = receipt


class AskUserSubmitted(Message):
    """Posted when the user answers or cancels an `AskUserPrompt`."""

    def __init__(
        self,
        *,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str],
        cancelled: bool = False,
        receipt: str = "",
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.answers = answers
        self.custom_answers = custom_answers
        self.cancelled = cancelled
        self.receipt = receipt


class ApprovalCard(Vertical):
    """Compact 3-4 row left-rail approval prompt (`y` approve · `n` deny · `r` reason · `esc` cancel)."""

    DEFAULT_CLASSES = "block interrupt-card"
    can_focus = True

    BINDINGS = [
        Binding("y", "approve", "Approve", show=False),
        Binding("n", "deny", "Deny", show=False),
        Binding("r", "show_reason", "Deny with reason", show=False),
        Binding("escape", "cancel_or_back", "Cancel", show=False),
    ]

    def __init__(self, interrupts: list[InterruptPrompt], *, inline: bool = False, can_approve: bool = True) -> None:
        super().__init__()
        self._interrupts = interrupts
        self._can_approve = can_approve
        self._inline = inline
        self._submitted = False
        self._reason_input = Input(
            placeholder="Reason for denying (Enter to deny, Esc to go back)…",
            compact=True,
            classes="interrupt-reason",
        )
        self._reason_input.display = False
        self._parsed_items = [_parse_interrupt_display(intr) for intr in interrupts]

    def compose(self) -> ComposeResult:
        count = len(self._parsed_items)
        title = escape(sanitize_terminal(self._parsed_items[0][0])) if count == 1 else f"{count} tool calls"
        yield Static(f"[$warning]Approve {title}?[/]", classes="interrupt-title")
        with VerticalScroll(classes="approval-details"):
            for tool_name, detail in self._parsed_items:
                text = detail if count == 1 else f"{tool_name}  {detail}"
                yield Static(Text(sanitize_terminal(text)), classes="interrupt-message")

        yield self._reason_input
        with Horizontal(classes="interrupt-actions approval-actions"):
            yield Button("y allow", id="approve-btn", disabled=not self._can_approve, classes="chip-btn chip-approve", compact=True)
            yield Button("n deny", id="deny-btn", classes="chip-btn chip-deny", compact=True)
            yield Button("r reason", id="reason-btn", classes="chip-btn", compact=True)
            yield Button("Esc stop", id="cancel-btn", classes="chip-btn", compact=True)

    def on_mount(self) -> None:
        self.query_one(".approval-details", VerticalScroll).focus()

    def action_approve(self) -> None:
        if self._reason_input.has_focus:
            return
        self._submit(approved=True)

    def action_deny(self) -> None:
        if self._reason_input.has_focus:
            return
        self._submit(approved=False)

    def action_show_reason(self) -> None:
        if self._reason_input.has_focus:
            return
        self._reason_input.display = True
        self._reason_input.focus()

    def action_cancel_or_back(self) -> None:
        if self._reason_input.display and self._reason_input.has_focus:
            self._reason_input.display = False
            self.query_one(".approval-details", VerticalScroll).focus()
            return
        self._submit(approved=False, cancelled=True)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input is self._reason_input:
            event.stop()
            self._submit(approved=False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "approve-btn":
            self._submit(approved=True)
        elif event.button.id == "deny-btn":
            self._submit(approved=False)
        elif event.button.id == "reason-btn":
            self.action_show_reason()
        elif event.button.id == "cancel-btn":
            self._submit(approved=False, cancelled=True)

    def _submit(self, *, approved: bool, cancelled: bool = False) -> None:
        if self._submitted or (approved and not self._can_approve):
            return
        # A live HTTP answer can fail and leave this card available for retry.
        self._submitted = not self._inline
        reason = self._reason_input.value.strip() or None
        decisions = [
            InterruptDecision(
                interrupt_id=intr.id,
                approved=approved,
                reason=None if approved else reason,
                cancelled=cancelled,
            )
            for intr in self._interrupts
        ]
        summary = self._parsed_items[0][0] if len(self._parsed_items) == 1 else f"{len(self._parsed_items)} calls"
        if cancelled:
            receipt = f"cancelled · {summary}"
        elif approved:
            receipt = f"approved · {summary}"
        else:
            receipt = f"denied · {summary}" + (f" ({reason})" if reason else "")
        if self._inline:
            self.post_message(AskUserSubmitted(
                request_id=self._interrupts[0].id,
                answers={"Approval": ["Approve" if approved else "Deny"]},
                custom_answers={"Approval": reason} if reason and not approved else {},
                cancelled=cancelled,
                receipt=receipt,
            ))
        else:
            self.post_message(ApprovalSubmitted(decisions, receipt=receipt))


class AskUserCard(Vertical):
    """Left-rail interactive card for `AskUser` questions with display-order focus and Esc cancel."""

    DEFAULT_CLASSES = "block ask-user-card"

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("enter", "submit", "Submit", show=False, priority=True),
    ]

    def __init__(self, prompt: AskUserPrompt) -> None:
        super().__init__()
        self._prompt = prompt
        self._submitted = False
        self._single_widgets: dict[str, RadioSet] = {}
        self._multi_widgets: dict[str, SelectionList[str]] = {}
        self._custom_inputs: dict[str, Input] = {}
        self._focus_order: list[Widget] = []

    def compose(self) -> ComposeResult:
        for idx, q in enumerate(self._prompt.questions):
            yield Static(
                f"[$accent]{escape(sanitize_terminal(q.header))}[/]  {escape(sanitize_terminal(q.question))}",
                classes="ask-question-label",
            )
            if q.options:
                if q.multi_select:
                    sel_list: SelectionList[str] = SelectionList(
                        *(
                            Selection(
                                Text(sanitize_terminal(
                                    f"{opt.label} — {opt.description}" if opt.description else opt.label
                                )),
                                opt.label,
                            )
                            for opt in q.options
                        ),
                        id=f"ask-multi-{idx}",
                        classes="ask-selection",
                        compact=True,
                    )
                    self._multi_widgets[q.header] = sel_list
                    self._focus_order.append(sel_list)
                    yield sel_list
                    yield Static(
                        "[dim]↑↓ move · space toggle · tab next[/dim]",
                        classes="ask-hint",
                    )
                else:
                    buttons = [
                        RadioButton(
                            Text(sanitize_terminal(
                                f"{opt.label} — {opt.description}" if opt.description else opt.label
                            )),
                            value=(i == 0),
                            compact=True,
                        )
                        for i, opt in enumerate(q.options)
                    ]
                    radio = RadioSet(*buttons, id=f"ask-radio-{idx}", classes="ask-radio")
                    self._single_widgets[q.header] = radio
                    self._focus_order.append(radio)
                    yield radio
            custom = Input(
                placeholder="Custom answer…",
                id=f"ask-custom-{idx}",
                compact=True,
                classes="ask-custom",
            )
            self._custom_inputs[q.header] = custom
            if not q.options:
                self._focus_order.append(custom)
            yield custom

        with Horizontal(classes="interrupt-actions"):
            yield Button("enter submit", id="ask-submit-btn", classes="chip-btn chip-approve", compact=True)
            yield Button("esc cancel", id="ask-cancel-btn", classes="chip-btn", compact=True)

    def on_mount(self) -> None:
        if self._focus_order:
            self._focus_order[0].focus()

    def action_submit(self) -> None:
        focused = self.app.focused
        self._submit(cancelled=getattr(focused, "id", None) == "ask-cancel-btn", use_highlight=True)

    def allow_retry(self) -> None:
        self._submitted = False

    def action_cancel(self) -> None:
        self._submit(cancelled=True)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._submit(cancelled=False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "ask-submit-btn":
            self._submit(cancelled=False)
        elif event.button.id == "ask-cancel-btn":
            self._submit(cancelled=True)

    def _submit(self, *, cancelled: bool, use_highlight: bool = False) -> None:
        if self._submitted:
            return
        self._submitted = True
        answers: dict[str, list[str]] = {}
        custom_answers: dict[str, str] = {}
        receipt_parts: list[str] = []

        if not cancelled:
            for q in self._prompt.questions:
                custom_val = self._custom_inputs[q.header].value.strip()
                if custom_val:
                    custom_answers[q.header] = custom_val
                    receipt_parts.append(f"{q.header}: {custom_val}")
                if q.header in self._multi_widgets:
                    picked = list(self._multi_widgets[q.header].selected)
                    answers[q.header] = picked
                    if picked and not custom_val:
                        receipt_parts.append(f"{q.header}: {', '.join(picked)}")
                elif q.header in self._single_widgets:
                    radio = self._single_widgets[q.header]
                    idx = radio.pressed_index
                    if use_highlight and radio.has_focus:
                        # SHIM(textual): Textual's RadioSet has no public highlighted_index property.
                        # Remove when: Textual exposes a public highlighted_index on RadioSet.
                        highlighted = radio.query(RadioButton).filter(".-selected")
                        if highlighted:
                            idx = list(radio.children).index(highlighted.first())
                    if 0 <= idx < len(q.options):
                        label = q.options[idx].label
                        answers[q.header] = [label]
                        if not custom_val:
                            receipt_parts.append(f"{q.header}: {label}")

        receipt = "question cancelled" if cancelled else ("; ".join(receipt_parts) or "answered")
        self.post_message(
            AskUserSubmitted(
                request_id=self._prompt.request_id,
                answers=answers,
                custom_answers=custom_answers,
                cancelled=cancelled,
                receipt=receipt,
            )
        )


def _parse_interrupt_display(intr: InterruptPrompt) -> tuple[str, str]:
    """Extract clean `(tool_name, human_readable_target)` from Pydantic AI's approval message."""
    msg = intr.message.strip()
    m = re.match(r"^Approve\s+([A-Za-z0-9_.:-]+)\((.*)\)\?$", msg, flags=re.DOTALL)
    if not m:
        return intr.reason or "tool call", msg
    tool_name, raw_args = m.group(1), m.group(2).strip()
    return tool_name, raw_args or msg
