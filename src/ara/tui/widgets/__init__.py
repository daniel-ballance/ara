"""Textual widget components for Ara's AG-UI TUI."""

from ara.tui.widgets.a2ui import A2UIActionTriggered, A2UISurfaceBlock
from ara.tui.widgets.blocks import (
    AssistantMarkdownBlock,
    McpAppBlock,
    NoticeBlock,
    ReasoningBlock,
    ToolCallBlock,
    UserPromptBlock,
    WelcomeBlock,
)
from ara.tui.widgets.composer import (
    ActivityBar,
    Composer,
    ComposerKeyNavigation,
    PromptSubmitted,
)
from ara.tui.widgets.footer import StatusFooter
from ara.tui.widgets.interrupts import (
    ApprovalCard,
    ApprovalSubmitted,
    AskUserCard,
    AskUserSubmitted,
)
from ara.tui.widgets.pickers import (
    InlinePickerPanel,
    PickerCancelled,
    PickerOption,
    PickerSelected,
    PickerToggleScope,
    SuggestionItem,
    SuggestionPopup,
)

__all__ = [
    "A2UIActionTriggered",
    "A2UISurfaceBlock",
    "ActivityBar",
    "ApprovalCard",
    "ApprovalSubmitted",
    "AskUserCard",
    "AskUserSubmitted",
    "AssistantMarkdownBlock",
    "Composer",
    "ComposerKeyNavigation",
    "InlinePickerPanel",
    "McpAppBlock",
    "NoticeBlock",
    "PickerCancelled",
    "PickerOption",
    "PickerSelected",
    "PickerToggleScope",
    "PromptSubmitted",
    "ReasoningBlock",
    "StatusFooter",
    "SuggestionItem",
    "SuggestionPopup",
    "ToolCallBlock",
    "UserPromptBlock",
    "WelcomeBlock",
]
