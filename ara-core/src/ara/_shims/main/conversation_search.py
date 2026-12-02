"""YAML-spec adapter for `pydantic_ai_harness.ConversationSearch`.

SHIM(pydantic-ai-harness): `ConversationSearch` requires a live `HistorySource`
instance (`SnapshotHistorySource(SqliteStepStore(...))`) and does not yet expose
a serializable `from_spec(backend=..., database=...)` like `StepPersistence`.
Remove when: `pydantic_ai_harness.ConversationSearch` adds native `from_spec()`
support for `sqlite` and `file` step stores.
"""

from dataclasses import dataclass
from typing import Any, Literal

lazy import pydantic_ai_harness as harness
from pydantic_ai.capabilities import AbstractCapability


def build_conversation_search_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `ConversationSearch` backed by `StepPersistence` stores."""

    @dataclass(init=False)
    class _SpecConversationSearch(harness.ConversationSearch):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "ConversationSearch"

        @classmethod
        def from_spec(
            cls,
            *,
            backend: Literal["sqlite", "file"] = "sqlite",
            database: str = ".agent-steps.db",
            directory: str = ".step-persistence",
            **kwargs: Any,
        ) -> harness.ConversationSearch:
            from pydantic_ai_harness.conversation_search import SnapshotHistorySource
            from pydantic_ai_harness.step_persistence import FileStepStore, SqliteStepStore

            if backend == "sqlite":
                store = SqliteStepStore(database=database)
            elif backend == "file":
                store = FileStepStore(directory)
            else:
                raise ValueError(
                    f"Unknown ConversationSearch backend {backend!r}; expected 'sqlite' or 'file'."
                )
            return harness.ConversationSearch(source=SnapshotHistorySource(store), **kwargs)

    return _SpecConversationSearch
