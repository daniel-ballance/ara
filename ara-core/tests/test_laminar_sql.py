"""Test Laminar's read-only SQL boundary and CLI credential selection."""

from __future__ import annotations

import json

import httpx2
import pytest
from typer.testing import CliRunner

from ara.cli import app as cli_app
from ara.telemetry.laminar_sql import query_laminar_sql

_WRITE_VERBS = (
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE", "ATTACH",
    "DETACH", "GRANT", "REVOKE", "SYSTEM", "KILL", "OPTIMIZE", "RENAME", "EXCHANGE", "SET", "COPY",
)
_TABLE_FUNCTIONS = ("url", "file", "remote", "remoteSecure", "s3", "hdfs", "mysql", "postgresql", "odbc", "jdbc", "input")


@pytest.mark.anyio
@pytest.mark.parametrize("sql", [
    "", "DROP TABLE spans", "SELECT 1; SELECT 2", "WITH x AS (SELECT 1) DELETE FROM spans",
    "SELECT 1 INTO OUTFILE 'result.txt'",
    "SELECT 1 INTO spans", "SELECT 1 SETTINGS max_threads=1", "SELECT 1 REPLACE INTO spans",
    "SELECT $$hello$$", "SELECT $tag$hello$tag$", "SELECT a$tag$hello$tag$",
    "WITH a$select AS v", "WITH 1select AS v", "WITH (SELECT 1) AS x",
    "SELECT * FROM `url` ('fixture')", 'SELECT * FROM "file"(\'fixture\')',
    *(f"SELECT 1 {verb} fixture" for verb in _WRITE_VERBS),
    *(f"WITH x AS (SELECT (1 {verb} fixture)) SELECT x" for verb in _WRITE_VERBS),
    *(f"SELECT (SELECT * FROM {fn} /* gap */ ('fixture'))" for fn in _TABLE_FUNCTIONS),
    "SELECT 1 /* unclosed", "SELECT 1 /* outer /* inner */ still in comment */",
])
async def test_laminar_sql_rejects_non_select_before_sending(sql: str) -> None:
    def request(_request: httpx2.Request) -> httpx2.Response:
        pytest.fail("Invalid SQL reached the transport")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(request)) as client:
        with pytest.raises(ValueError, match="single read-only SELECT"):
            await query_laminar_sql(sql, base_url="http://laminar.local", api_key="test", client=client)


@pytest.mark.anyio
@pytest.mark.parametrize("uses_legacy_field", [False, True])
@pytest.mark.parametrize("sql", [
    "WITH sample AS (SELECT 'a;b' AS name) SELECT * FROM sample;",
    "WITH replace(name,'a','b') AS n SELECT n FROM spans",
    "SELECT a$select, 1select, `drop`, 'INTO', '$$' FROM spans /* DELETE */",
])
async def test_laminar_sql_queries_read_only_rows(uses_legacy_field: bool, sql: str) -> None:
    payloads = []

    def request(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == "http://laminar.local/v1/sql/query"
        assert request.method == "POST" and request.headers["Authorization"] == "Bearer test"
        body = json.loads(request.content)
        payloads.append(body)
        if uses_legacy_field and "query" in body:
            return httpx2.Response(400, text="Json deserialize error: missing field `sql`")
        return httpx2.Response(200, json={"data": [{"name": "a;b"}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(request)) as client:
        rows = await query_laminar_sql(sql, base_url="http://laminar.local/", api_key="test", client=client)
    assert rows == [{"name": "a;b"}]
    assert payloads == ([{"query": sql}, {"sql": sql}] if uses_legacy_field else [{"query": sql}])


@pytest.mark.anyio
@pytest.mark.parametrize(("status", "message"), [(422, "missing field `sql`"), (400, "invalid query")])
async def test_laminar_sql_does_not_retry_other_errors(status: int, message: str) -> None:
    calls = []

    def request(request: httpx2.Request) -> httpx2.Response:
        calls.append(json.loads(request.content))
        return httpx2.Response(status, text=message)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(request)) as client:
        with pytest.raises(RuntimeError, match=f"HTTP {status}"):
            await query_laminar_sql("SELECT 1", base_url="https://example.test", api_key="test", client=client)
    assert calls == [{"query": "SELECT 1"}]


def test_perf_cli_sql_and_existing_local_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LMNR_PROJECT_API_KEY", "test")
    monkeypatch.setenv("LMNR_BASE_URL", "http://laminar.local/v1/traces")

    async def query(sql: str, *, base_url: str, api_key: str) -> list[dict[str, int]]:
        assert (sql, base_url, api_key) == ("SELECT 1 AS count", "http://laminar.local", "test")
        return [{"count": 1}]

    monkeypatch.setattr("ara.telemetry.laminar_sql.query_laminar_sql", query)
    runner = CliRunner()
    help_result = runner.invoke(cli_app, ["perf", "--help"], env={"NO_COLOR": "1", "TERM": "dumb"})
    assert help_result.exit_code == 0 and "--sql" in help_result.output
    result = runner.invoke(cli_app, ["perf", "--sql", "SELECT 1 AS count", "--json"])
    assert result.exit_code == 0 and json.loads(result.output) == [{"count": 1}]
    local = runner.invoke(cli_app, ["perf", "--since", "24h", "--json"])
    assert local.exit_code == 0 and json.loads(local.output)["source"] == "jsonl"


def test_perf_cli_origin_override_requires_its_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LMNR_PROJECT_API_KEY", "host-key")
    monkeypatch.setenv("LMNR_BASE_URL", "https://laminar.example")
    keys = []

    async def query(sql: str, *, base_url: str, api_key: str) -> list:
        assert base_url == "https://other.example"
        keys.append(api_key)
        if not api_key:
            raise ValueError("Set a project key for this origin")
        return []

    monkeypatch.setattr("ara.telemetry.laminar_sql.query_laminar_sql", query)
    command = ["perf", "--sql", "SELECT 1", "--url", "https://other.example", "--json"]
    runner = CliRunner()
    assert runner.invoke(cli_app, command).exit_code == 1
    assert runner.invoke(cli_app, [*command, "--api-key", "other-key"]).exit_code == 0
    assert keys == ["", "other-key"]
