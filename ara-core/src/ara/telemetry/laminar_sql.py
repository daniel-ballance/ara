"""Read-only queries against the Laminar SQL API."""

from __future__ import annotations

import re
from typing import Any

_SQL_LITERALS = re.compile(
    r"(?P<comment>--[^\r\n]*|\#[^\r\n]*|/\*.*?\*/)"
    r"|'(?:''|\\.|[^'\\])*'|\"(?:\"\"|\\.|[^\"\\])*\"|`(?:``|\\.|[^`\\])*`",
    re.DOTALL,
)
_WRITE_VERBS = {"ALTER", "CREATE", "DELETE", "DROP", "INSERT", "REPLACE", "TRUNCATE", "UPDATE"}


def _with_select(sql: str) -> bool:
    depth = 0
    for token in re.findall(r"[()]|[A-Z_][A-Z_0-9]*", sql):
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif depth == 0:
            if token == "SELECT":
                return True
            if token in _WRITE_VERBS:
                return False
    return False


def _validate_select(sql: str) -> None:
    structure = _SQL_LITERALS.sub(lambda match: " " if match["comment"] else " ? ", sql).strip().upper()
    statement = re.fullmatch(r"(SELECT|WITH)\b[^;'\"`]+;?", structure)
    if (
        statement is None
        or re.search(r"\bINTO\s+OUTFILE\b", structure)
        or (statement[1] == "WITH" and not _with_select(structure))
    ):
        raise ValueError("Expected a single read-only SELECT or WITH … SELECT statement.")


async def query_laminar_sql(
    sql: str, *, base_url: str, api_key: str, client: Any | None = None,
) -> list[dict[str, Any]]:
    """Run one SELECT against Laminar and return the decoded rows."""
    _validate_select(sql)
    if not api_key:
        raise ValueError("Set LMNR_PROJECT_API_KEY or pass --api-key to query Laminar.")

    from ara.perf_summary import http_base_url
    from ara.providers._http import managed_async_http_client

    endpoint = f"{http_base_url(base_url.strip())}/v1/sql/query"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    async with managed_async_http_client(client) as http:
        response = await http.post(endpoint, json={"sql": sql}, headers=headers, follow_redirects=False)
        # Laminar's current public API calls the field `query`.
        if response.status_code in (400, 422) and "missing field `query`" in response.text:
            response = await http.post(endpoint, json={"query": sql}, headers=headers, follow_redirects=False)
    if not 200 <= response.status_code < 300:
        raise RuntimeError(f"Laminar SQL query failed (HTTP {response.status_code}).")
    try:
        payload = response.json()
    except ValueError:
        raise RuntimeError("Laminar SQL returned an invalid response.") from None
    rows = payload.get("data", payload.get("rows")) if isinstance(payload, dict) else payload
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RuntimeError("Laminar SQL returned an invalid response.")
    return rows
