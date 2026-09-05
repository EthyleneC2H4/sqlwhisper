import sqlite3

import pytest

from text2sql_agent.config import AgentConfig
from text2sql_agent.context import ContextService
from text2sql_agent.validator import ValidationError


@pytest.fixture
def context(tmp_path):
    path = tmp_path / 'db ?#.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE customers (id INTEGER, city TEXT)')
        db.executemany('INSERT INTO customers VALUES (?, ?)', [(1,'北京'), (2,'Berlin'), (3,'100%')])
    return ContextService(AgentConfig(db_path=path, database_id='test', catalog_path=None,
                          glossary_path=None, few_shot_path=None, max_rows=2,
                          enable_learning=False))


def test_sql_service_keeps_raw_query_and_preview_limits(context):
    from text2sql_agent.sql_service import SQLService
    service = SQLService(context.config, context.catalog)
    result = service.submit('SELECT id FROM customers ORDER BY id')
    assert result.raw_sql == 'SELECT id FROM customers ORDER BY id'
    assert result.limit_applied and result.sql.endswith('LIMIT 2')
    assert result.execution.rows == [(1,), (2,)]
    assert service.submit('SELECT id FROM customers LIMIT 1').limit_applied is False


def test_sql_service_always_validates_even_with_execute_disabled(context):
    from text2sql_agent.sql_service import SQLService
    service = SQLService(context.config, context.catalog)
    for sql in ['DELETE FROM customers', 'SELECT * FROM missing', 'SELECT 1; SELECT 2']:
        with pytest.raises(ValidationError):
            service.submit(sql, execute=False)
    result = service.submit('SELECT id FROM customers', execute=False)
    assert result.execution is None


def test_value_search_parameterizes_literals_and_checks_identifiers(context):
    from text2sql_agent.sql_service import SQLService
    service = SQLService(context.config, context.catalog)
    assert service.search_values('customers', 'city', '北')['values'] == ['北京']
    assert service.search_values('customers', 'city', "' OR 1=1 --")['values'] == []
    assert service.search_values('customers', 'city', '%')['values'] == ['100%']
    with pytest.raises(ValueError):
        service.search_values('customers', 'missing', 'x')


def test_validation_time_is_deducted_before_sql_execution(context, monkeypatch):
    from types import SimpleNamespace
    import text2sql_agent.sql_service as module
    from text2sql_agent.executor import ExecutionFailure

    catalog = context.catalog
    clock = [0.0]
    calls = []
    original = module.validate_sql
    def slow_validation(*args, **kwargs):
        result = original(*args, **kwargs)
        clock[0] += 2.0
        return result
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda:clock[0]), raising=False)
    monkeypatch.setattr(module, 'validate_sql', slow_validation)
    executor = SimpleNamespace(execute=lambda *args, **kwargs: calls.append(kwargs))
    service = module.SQLService(context.config, catalog, executor)
    with pytest.raises(ExecutionFailure) as failure:
        service.submit('SELECT id FROM customers', timeout_s=1)
    assert failure.value.category == 'timeout' and calls == []
    service.submit('SELECT id FROM customers', timeout_s=3)
    assert calls == [{'timeout_s':1.0}]
