"""Read-only queries against the Laminar SQL API."""

from __future__ import annotations

import re
from typing import Any

_SQL_TOKENS = re.compile(
    r"(?P<comment>--[^\r\n]*|\#[^\r\n]*|/\*.*?\*/)|(?P<string>'(?:''|\\.|[^'\\])*')"
    r"|(?P<quoted>\"(?:\"\"|\\.|[^\"\\])*\"|`(?:``|\\.|[^`\\])*`)"
    r"|\w[\w$]*|\s+|/\*|\*/|.",
    re.DOTALL,
)
_FORBIDDEN_WORDS = {
    "ALTER", "ATTACH", "COPY", "CREATE", "DELETE", "DETACH", "DROP", "EXCHANGE", "GRANT",
    "INSERT", "INTO", "KILL", "OPTIMIZE", "RENAME", "REVOKE", "SET", "SETTINGS", "SYSTEM",
    "TRUNCATE", "UPDATE",
}
_EXTERNAL_FUNCTIONS = {
    "FILE", "HDFS", "INPUT", "JDBC", "MYSQL", "ODBC", "POSTGRESQL", "REMOTE", "REMOTESECURE", "S3", "URL",
}


def _validate_select(sql: str) -> None:
    invalid = ValueError("Expected a single read-only SELECT or WITH … SELECT statement.")
    tokens: list[tuple[str, str | None]] = []
    for match in _SQL_TOKENS.finditer(sql):
        token, kind = match[0], match.lastgroup
        if kind == "comment":
            if token.startswith("/*") and "/*" in token[2:]:
                raise invalid
        elif not token.isspace():
            tokens.append((token, kind))

    if tokens and tokens[-1][0] == ";":
        tokens.pop()
    if len(tokens) < 2 or tokens[0][0].upper() not in {"SELECT", "WITH"}:
        raise invalid

    depth = 0
    has_select = False
    for index, (token, kind) in enumerate(tokens):
        next_token = tokens[index + 1][0] if index + 1 < len(tokens) else None
        if kind == "quoted" and next_token == "(":
            identifier = token[1:-1]
            if not re.fullmatch(r"\w+", identifier) or identifier.upper() in _EXTERNAL_FUNCTIONS:
                raise invalid
        if kind is not None:
            continue
        word = token.upper()
        if word in _FORBIDDEN_WORDS or word in {";", "'", '"', "`", "/*", "*/"}:
            raise invalid
        if token.startswith("$") or re.search(r"\$\w*\$", token):
            raise invalid
        if (word == "REPLACE" and next_token != "(") or (word in _EXTERNAL_FUNCTIONS and next_token == "("):
            raise invalid
        if word == "SELECT" and depth == 0:
            has_select = True
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if depth < 0:
                raise invalid
    if depth or not has_select:
        raise invalid


async def query_laminar_sql(
    sql: str, *, base_url: str, api_key: str, client: Any | None = None,
) -> list[dict[str, Any]]:
    """Run one SELECT against Laminar and return the decoded rows."""
    _validate_select(sql)
    if not api_key:
        raise ValueError("Set LMNR_PROJECT_API_KEY or pass --api-key to query Laminar.")

    from ara.providers._http import managed_async_http_client
    from ara.telemetry_urls import http_base_url

    endpoint = f"{http_base_url(base_url.strip())}/v1/sql/query"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    async with managed_async_http_client(client) as http:
        response = await http.post(endpoint, json={"query": sql}, headers=headers, follow_redirects=False)
        if response.status_code == 400 and "missing field `sql`" in response.text:
            response = await http.post(endpoint, json={"sql": sql}, headers=headers, follow_redirects=False)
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
