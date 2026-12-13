"""Shared conversion boundary for AG-UI attachments, history and prompt withdrawal.

SHIM(pydantic-ai): The AG-UI adapter does not expose its individual conversions.
Remove when: pydantic_ai.ui publicly exports the message ID and media converters.
"""

from pydantic_ai.ui._utils import get_ui_message_id
from pydantic_ai.ui.ag_ui._multimodal import media_url_to_multimodal, multimodal_input_to_content

__all__ = ["get_ui_message_id", "media_url_to_multimodal", "multimodal_input_to_content"]
