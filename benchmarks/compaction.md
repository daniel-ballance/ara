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

## Live provider sample

Run [agent_effectiveness.py](agent_effectiveness.py) with an authenticated model. These commands use provider quota. The only tool reads a synthetic ledger. The transcripts contain generated inventory data.

```sh
uv run python benchmarks/agent_effectiveness.py chatgpt:gpt-6.2-sol --rounds 2
uv run python benchmarks/agent_effectiveness.py x:grok-4.7 --rounds 2
```

Use `--case effort` or `--case compact` for one comparison. Each pair reverses order on alternate rounds. The [recorded sample](agent_effectiveness.jsonl) contains two rounds from December 12, 2026. Each row below averages two observations. Small samples include network and service variation.

| Model | Policy | Seconds | Output tokens | Reasoning tokens | Exact answers |
|---|---|---:|---:|---:|---:|
| GPT-6.2 Sol | Fixed high | 3.35 | 42 | 0 | 2/2 |
| GPT-6.2 Sol | Adaptive | 2.97 | 42 | 0 | 2/2 |
| Grok 4.7 | Fixed high | 2.34 | 116.5 | 94.5 | 2/2 |
| Grok 4.7 | Adaptive | 1.58 | 101 | 79 | 2/2 |

Each answer required two ordered lookups and a subtraction. Reasoning tokens are included in output. A reported zero does not show how much internal computation a model performed. A coding evaluation with retries and failures is needed before changing the default effort.

| Model | Strategy | Compaction seconds | Input tokens | Cache reads, round 1 / 2 | Recall |
|---|---|---:|---:|---:|---:|
| GPT-6.2 Sol | Summarize | 3.11 | 2,020 | 0 / 0 | 2/2 |
| GPT-6.2 Sol | In-context | 4.61 | 3,642 | 3,200 / 0 | 2/2 |
| Grok 4.7 | Summarize | 6.54 | 3,226 | 1,152 / 1,152 | 2/2 |
| Grok 4.7 | In-context | 5.55 | 4,820 | 4,480 / 4,480 | 2/2 |

The live comparison uses eight blocks with a 1,400-token tail to limit quota use. Each strategy gets a warm-up request followed by compaction and a question about three checkpoints. Timing and input here cover only compaction. The JSONL records warm-up and recall separately. The subscriptions report tokens without dollar charges. Cache reuse varied even for the same model, and this short test cannot establish the cost or recall of long sessions. Keep the existing default.

## Deletion and storage

Ara's CLI and runtime delete the exact conversation's run records, events, snapshots, idempotency keys and tool effects in the managed project steps database. Harness's SQLite triggers remove unreferenced messages and search documents, and Ara merges the FTS index. The session run lock protects deletion against concurrent durable turns on POSIX. If SQLite cleanup fails, the saved session remains available for retry. JSONL and SQLite changes are separate operations.

This applies to new deletions. It does not sweep historical orphans or custom external stores. Forks, retained runs, backups, WAL files and filesystem snapshots can contain copies. Do not treat this as secure erasure.

The JSONL session record is a snapshot of the current, possibly compacted context. Using it alone as a Harness history source would lose the earlier messages users want to recover. Keep step snapshots as the search source and JSONL for resume.
