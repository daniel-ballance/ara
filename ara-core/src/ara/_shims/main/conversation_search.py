"""YAML-spec adapter for `pydantic_ai_harness.ConversationSearch`.

SHIM(pydantic-ai-harness): `ConversationSearch` requires a live `HistorySource`
or `SearchableHistorySource` and does not yet expose
a serializable `from_spec(backend=..., database=...)` like `StepPersistence`.
Remove when: `pydantic_ai_harness.ConversationSearch` adds native `from_spec()`
support for `sqlite` and `file` step stores.
"""

from contextlib import closing
from dataclasses import dataclass
from functools import cache
from typing import Any, Literal

lazy import pydantic_ai_harness as harness
from pydantic_ai.capabilities import AbstractCapability


@cache
def _supports_fts5() -> bool:
    import sqlite3

    with closing(sqlite3.connect(":memory:")) as conn:
        return bool(conn.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0])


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
            indexed: bool = True,
            **kwargs: Any,
        ) -> harness.ConversationSearch:
            from pydantic_ai_harness.conversation_search import (
                SnapshotHistorySource,
                SqliteIndexedHistorySource,
            )
            from pydantic_ai_harness.step_persistence import FileStepStore, SqliteStepStore

            if not isinstance(indexed, bool):
                raise ValueError("ConversationSearch indexed must be a boolean.")
            if backend == "sqlite":
                store = SqliteStepStore(database=database)
                # These settings change scan semantics and Harness rejects them on indexed sources.
                scan_options = {"max_scanned_messages", "bm25_k1", "bm25_b"}
                if indexed and scan_options.isdisjoint(kwargs) and _supports_fts5():
                    return harness.ConversationSearch(source=SqliteIndexedHistorySource(store), **kwargs)
            elif backend == "file":
                store = FileStepStore(directory)
            else:
                raise ValueError(
                    f"Unknown ConversationSearch backend {backend!r}; expected 'sqlite' or 'file'."
                )
            return harness.ConversationSearch(source=SnapshotHistorySource(store), **kwargs)

    return _SpecConversationSearch
