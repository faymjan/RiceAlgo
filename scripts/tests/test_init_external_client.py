"""Tests for scripts/init_external_client.py.

Covers:
- Pure helpers: _generate_api_key, _hash_key, _key_prefix_for_db
- allowed_algorithms=all resolves to empty list + correct JSON param
- SQL uses CAST(:allowed_algorithms AS jsonb), not ::jsonb cast syntax
- New client creation path: INSERT executed, API key issued
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.init_external_client import (  # noqa: E402
    _KEY_PREFIX,
    _KEY_STORED_PREFIX_LEN,
    _generate_api_key,
    _hash_key,
    _key_prefix_for_db,
    _main_async,
)


# ---------------------------------------------------------------------------
# Pure helper tests
# ---------------------------------------------------------------------------

def test_generate_api_key_format():
    key = _generate_api_key()
    assert key.startswith(_KEY_PREFIX)
    suffix = key[len(_KEY_PREFIX):]
    assert len(suffix) == 32
    assert all(c in "0123456789abcdef" for c in suffix)


def test_generate_api_key_unique():
    keys = {_generate_api_key() for _ in range(20)}
    assert len(keys) == 20


def test_hash_key_format():
    key = "ricekey_0123456789abcdef0123456789abcdef"
    result = _hash_key(key)
    expected_hex = hashlib.sha256(key.encode()).hexdigest()
    assert result == f"sha256:{expected_hex}"


def test_key_prefix_for_db_length():
    key = _generate_api_key()
    prefix = _key_prefix_for_db(key)
    assert len(prefix) == _KEY_STORED_PREFIX_LEN
    assert prefix == key[:_KEY_STORED_PREFIX_LEN]


# ---------------------------------------------------------------------------
# Helpers: fake args + fake async DB connection
# ---------------------------------------------------------------------------

def _make_args(**kwargs) -> argparse.Namespace:
    defaults = dict(
        client_name="测试部门",
        allowed_algorithms="all",
        contact_name="",
        contact_phone="",
        notes="",
        key_description="",
        rotate_key=False,
    )
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


def _make_conn(*, client_row=None):
    """Async connection mock that records (sql_string, params) for every execute call."""
    conn = AsyncMock()
    conn._execute_calls: list[tuple[str, dict]] = []

    client_id_val = "aaaaaaaa-0000-0000-0000-000000000001"
    key_id_val = "bbbbbbbb-0000-0000-0000-000000000002"

    async def _execute(stmt, params=None):
        sql = str(stmt)
        conn._execute_calls.append((sql, params or {}))
        result = MagicMock()
        if "SELECT client_id" in sql:
            result.fetchone.return_value = client_row
        elif "INSERT INTO alg.external_clients" in sql:
            result.fetchone.return_value = (client_id_val,)
        elif "INSERT INTO alg.external_api_keys" in sql:
            result.fetchone.return_value = (key_id_val,)
        else:
            result.fetchone.return_value = None
            result.fetchall.return_value = []
        return result

    conn.execute.side_effect = _execute
    return conn


class _FakeConnCtx:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *_):
        pass


def _make_engine(conn):
    engine = MagicMock()
    engine.begin.return_value = _FakeConnCtx(conn)
    engine.dispose = AsyncMock()
    return engine


def _run(args: argparse.Namespace) -> "_FakeConn":
    """Run _main_async with a mock DB engine; return the conn for assertions."""
    conn = _make_conn()
    engine = _make_engine(conn)
    with patch("sqlalchemy.ext.asyncio.create_async_engine", return_value=engine):
        asyncio.run(_main_async(args))
    return conn


# ---------------------------------------------------------------------------
# allowed_algorithms=all → new client creation
# ---------------------------------------------------------------------------

def test_create_client_allowed_all_insert_uses_cast(monkeypatch):
    """INSERT must use CAST(:allowed_algorithms AS jsonb), not ::jsonb."""
    monkeypatch.setenv(
        "RICE_ALGORITHMS_DATABASE_URL",
        "postgresql+asyncpg://rice_alg:test@127.0.0.1:5432/rice_algorithms_runtime",
    )
    conn = _run(_make_args(allowed_algorithms="all"))

    insert_calls = [
        (sql, params)
        for sql, params in conn._execute_calls
        if "INSERT INTO alg.external_clients" in sql
    ]
    assert len(insert_calls) == 1, "Expected exactly one INSERT into external_clients"
    sql, params = insert_calls[0]

    assert "CAST(:allowed_algorithms AS jsonb)" in sql
    assert "::jsonb" not in sql


def test_create_client_allowed_all_param_is_empty_array(monkeypatch):
    """allowed_algorithms=all → JSON param '[]' (empty = unrestricted)."""
    monkeypatch.setenv(
        "RICE_ALGORITHMS_DATABASE_URL",
        "postgresql+asyncpg://rice_alg:test@127.0.0.1:5432/rice_algorithms_runtime",
    )
    conn = _run(_make_args(allowed_algorithms="all"))

    insert_calls = [
        params
        for sql, params in conn._execute_calls
        if "INSERT INTO alg.external_clients" in sql
    ]
    assert insert_calls[0]["allowed_algorithms"] == json.dumps([])


def test_create_client_allowed_all_issues_api_key(monkeypatch):
    """New client creation must also insert a row into alg.external_api_keys."""
    monkeypatch.setenv(
        "RICE_ALGORITHMS_DATABASE_URL",
        "postgresql+asyncpg://rice_alg:test@127.0.0.1:5432/rice_algorithms_runtime",
    )
    conn = _run(_make_args(allowed_algorithms="all"))

    key_calls = [
        params
        for sql, params in conn._execute_calls
        if "INSERT INTO alg.external_api_keys" in sql
    ]
    assert len(key_calls) == 1
    params = key_calls[0]
    assert params["prefix"].startswith(_KEY_PREFIX)
    assert len(params["prefix"]) == _KEY_STORED_PREFIX_LEN
    assert params["hash"].startswith("sha256:")


def test_no_double_colon_jsonb_anywhere(monkeypatch):
    """Regression: no ::jsonb cast allowed in any SQL executed by the script."""
    monkeypatch.setenv(
        "RICE_ALGORITHMS_DATABASE_URL",
        "postgresql+asyncpg://rice_alg:test@127.0.0.1:5432/rice_algorithms_runtime",
    )
    conn = _run(_make_args(allowed_algorithms="all"))

    for sql, _ in conn._execute_calls:
        assert "::jsonb" not in sql, f"Found forbidden ::jsonb cast:\n{sql}"
