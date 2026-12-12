# Compaction and conversation recall

Run `uv run python benchmarks/compaction.py` from the repository root. This [offline benchmark](compaction.py) compares two Harness strategies with the same 40 file reads and a pending question. A scripted model returns the same short summary for both. No provider, real workspace files or credentials are needed.

## Results with Harness 0.81.0

The initial history contains 161 messages and an estimated 132,311 tokens. Harness estimates all token counts. The shared prefix counts consecutive messages with identical parts at the start of the prior model request and the compaction request.

| Strategy | Compaction request tokens | Shared prefix tokens | Resulting history tokens | Resulting messages |
| --- | ---: | ---: | ---: | ---: |
| SummarizingCompaction with a 50,000-token tail | 82,019 | 0 | 51,629 | 61 |
| InContextCompaction | 132,534 | 132,297 | 19 | 2 |

**Keep the current summarizer as the default.** In-context compaction sent 50,515 more tokens to the model in this case. A warm cache could reduce that cost substantially, but provider settings, tool definitions and cache expiry affect reuse. This experiment measures message overlap. It cannot establish actual cache hits, latency, billed cost or summary quality.

The smaller in-context result contains only the scripted summary and the pending question. The existing summarizer preserves recent file content verbatim. Before changing defaults, compare real cache reads and recall of details omitted by the summary. Keep a fallback for context overflow because the in-context request itself needs the full prefix.

## Recovering details after compaction

Ara uses Harness's `SqliteIndexedHistorySource` for SQLite conversation search when SQLite supports FTS5. The first query builds the index for its scope inside the existing steps database. Later queries refresh changed runs. The index contains message words and can retain deleted terms until SQLite merges index segments. Once the index exists, deleting runs requires FTS5.

Set `indexed: false` on `ConversationSearch` to use snapshot scans. This leaves any existing index in place. File stores, SQLite builds without FTS5, and profiles specifying `max_scanned_messages`, `bm25_k1` or `bm25_b` also use scans. Keep `scope: conversation` for isolated recall. Use `scope: all` only when the entire store belongs to one principal.
