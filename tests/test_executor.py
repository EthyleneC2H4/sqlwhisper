"""Read-only executor tests: defense-in-depth must hold even against bad SQL."""

from pathlib import Path

import pytest

from text2sql_agent.sample_db import build_db
from text2sql_agent.executor import ExecResult, ExecutionFailure, ReadOnlyExecutor


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    p = tmp_path_factory.mktemp("execdb") / "ecommerce.db"
    build_db(p)
    return p


def _exec(db, max_rows=200, timeout_s=30.0):
    return ReadOnlyExecutor(db, max_rows=max_rows, timeout_s=timeout_s)


def _make_executor(db, max_rows=200):
    return ReadOnlyExecutor(db, max_rows=max_rows)


def test_plain_select_returns_rows(db):
    r = _exec(db).execute("SELECT customer_id, name FROM customers ORDER BY customer_id LIMIT 3")
    assert isinstance(r, ExecResult)
    assert r.columns == ["customer_id", "name"]
    assert len(r.rows) == 3 and r.rows[0][0] == 1
    assert r.empty is False and r.truncated is False
    assert r.elapsed_ms >= 0


def test_aggregate_and_empty_result(db):
    r = _exec(db).execute("SELECT COUNT(*) FROM customers WHERE segment='vip'")
    assert r.row_count == 1
    r2 = _exec(db).execute("SELECT * FROM customers WHERE segment='nonexistent'")
    assert r2.empty is True and r2.rows == []


def test_row_truncation(db):
    r = _exec(db, max_rows=10).execute("SELECT customer_id FROM customers")
    assert r.truncated is True
    assert r.row_count == 10


@pytest.mark.parametrize("sql", [
    "INSERT INTO customers VALUES (99999,'x','x@x.com','x','2024-01-01','basic')",
    "UPDATE customers SET segment='vip'",
    "DELETE FROM customers",
])
def test_writes_denied_at_authorizer_layer(db, sql):
    with pytest.raises(ExecutionFailure) as e:
        _exec(db).execute(sql)
    msg = str(e.value).lower()
    assert any(tok in msg for tok in ("denied", "not authorized", "readonly", "read-only"))


def test_ddl_denied(db):
    with pytest.raises(ExecutionFailure):
        _exec(db).execute("CREATE TABLE evil (id INTEGER)")


def test_syntax_error_is_execution_failure(db):
    with pytest.raises(ExecutionFailure) as e:
        _exec(db).execute("SELEC nope")
    assert e.value.category == "execution_error"


def test_timeout_classified(db):
    ex = _exec(db, timeout_s=0.05)

    class DeadlineRaiser:
        """Simulates the progress handler firing immediately."""
        pass

    # real heavy query would take longer than budget on huge data; instead force
    # via tiny timeout + recursive CTE that spins
    with pytest.raises(ExecutionFailure) as e:
        ex.execute("""
            WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c)
            SELECT COUNT(*) FROM c
        """)
    assert e.value.category == "timeout"
