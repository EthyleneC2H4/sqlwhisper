import json
import sqlite3

import pytest

from text2sql_agent.config import AgentConfig
from text2sql_agent.llm import UsageLedger, QuotaExhaustedError
from text2sql_agent.tool_protocol import ToolCall, ToolResponse


class ScriptedTools:
    def __init__(self, batches):
        self.batches = list(batches)
        self.requests = []
        self.usage = UsageLedger()

    def generate_tools(self, **kwargs):
        self.requests.append(kwargs)
        self.usage.record(model=kwargs['model'], input_tokens=10, output_tokens=5)
        batch = self.batches.pop(0)
        if isinstance(batch, Exception):
            raise batch
        return ToolResponse([ToolCall(f'call-{len(self.requests)}-{i}', name, args)
                             for i, (name, args) in enumerate(batch)],
                            {'role': 'assistant', 'content': 'opaque provider payload'})


@pytest.fixture
def config(tmp_path):
    p = tmp_path / 'db.sqlite'
    with sqlite3.connect(p) as db:
        db.execute('CREATE TABLE customers (id INTEGER PRIMARY KEY, city TEXT)')
        db.executemany('INSERT INTO customers VALUES (?, ?)', [(1,'北京'), (2,'Berlin')])
    return AgentConfig(db_path=p, database_id='test', catalog_path=None, glossary_path=None,
                       few_shot_path=None, learnings_path=tmp_path / 'memory.jsonl')


def run(config, batches, **kwargs):
    from text2sql_agent.agent import NativeAgent
    client = ScriptedTools(batches)
    return NativeAgent(config, client=client).run('北京有多少位客户？', **kwargs), client


def test_agent_explores_values_and_finishes_only_an_executed_result(config):
    result, client = run(config, [
        [('list_tables', {})], [('get_schema', {'tables':['customers']})],
        [('search_values', {'table':'customers','column':'city','query':'北'})],
        [('submit_sql', {'sql':"SELECT COUNT(*) FROM customers WHERE city='北京'"})],
        [('finish', {'result_id':'result-1'})],
    ])
    assert result.status == 'success' and result.rows == [(1,)]
    assert result.raw_sql == "SELECT COUNT(*) FROM customers WHERE city='北京'"
    assert result.mode == 'agent' and result.stop_reason == 'finished'
    assert result.limit_applied and result.sql.endswith('LIMIT 200')
    assert result.total_attempts == 1 and result.usage_snapshot['calls'] == 5
    assert '1' in result.answer and result.trace
    assert [e['tool'] for e in result.trace if e['event']=='tool'] == [
        'list_tables','get_schema','search_values','submit_sql','finish']
    assert 'opaque provider payload' not in json.dumps(result.trace)
    record = json.loads(config.learnings_path.read_text().splitlines()[0])
    assert record['review_status'] == 'unverified'
    assert all(0 < request['timeout_s'] <= 120 for request in client.requests)


def test_agent_repairs_sql_through_same_validation_gateway(config):
    result, _ = run(config, [
        [('submit_sql', {'sql':'DELETE FROM customers'})],
        [('submit_sql', {'sql':'SELECT COUNT(*) FROM customers'})],
        [('finish', {'result_id':'result-1'})],
    ])
    assert result.rows == [(2,)] and result.total_attempts == 2
    assert result.attempts[0].outcome == 'validation_failed'


def test_no_execute_disables_values_and_never_writes_memory(config):
    result, client = run(config, [
        [('search_values', {'table':'customers','column':'city','query':'北'})],
        [('submit_sql', {'sql':'SELECT COUNT(*) FROM customers'})],
        [('finish', {'result_id':'result-1'})],
    ], execute=False)
    assert result.status == 'success' and result.rows == []
    assert '未执行' in result.answer
    assert not config.learnings_path.exists()
    assert 'search_values' not in [t['name'] for t in client.requests[0]['tools']]
    assert next(e for e in result.trace if e.get('tool')=='search_values')['outcome'] == 'error'


@pytest.mark.parametrize('bad_call', [
    ('missing_tool', {}), ('get_schema', {'tables':['unknown']}),
    ('get_schema', '{broken'), ('get_schema', {'tables':['customers'], 'extra':True}),
    ('finish', {'result_id':'made-up'})])
def test_bad_tools_are_structured_errors_and_cannot_invent_success(config, bad_call):
    cfg = config.model_copy(update={'max_model_calls':1})
    result, _ = run(cfg, [[bad_call]])
    assert result.status == 'failed' and result.rows == []
    assert next(e for e in result.trace if e['event']=='tool')['outcome'] == 'error'


def test_repeated_call_stops_without_spending_more_queries(config):
    result, client = run(config, [[('list_tables', {})], [('list_tables', {})]])
    assert result.status == 'failed' and result.stop_reason == 'repeated_call'
    assert len(client.requests) == 2


def test_plain_text_end_without_tool_result_is_failure(config):
    result, _ = run(config, [[]])
    assert result.status == 'failed' and result.stop_reason == 'no_tool_calls'


def test_sql_and_tool_budgets_cannot_be_bypassed_in_one_response(config):
    cfg = config.model_copy(update={'max_sql_submissions':1})
    result, _ = run(cfg, [[('submit_sql', {'sql':'SELECT 1'}),
                          ('submit_sql', {'sql':'SELECT 2'})]])
    assert result.status == 'failed' and result.stop_reason == 'sql_budget'
    assert result.total_attempts == 1
    cfg = config.model_copy(update={'max_tool_calls':1})
    result, _ = run(cfg, [[('list_tables', {}), ('get_schema', {'tables':['customers']})]])
    assert result.stop_reason == 'tool_budget'


def test_quota_failure_is_not_retried(config):
    from text2sql_agent.agent import NativeAgent
    client = ScriptedTools([QuotaExhaustedError('quota')])
    with pytest.raises(QuotaExhaustedError):
        NativeAgent(config, client=client).run('q')
    assert len(client.requests) == 1


def test_late_model_response_cannot_execute_any_tools(config):
    from text2sql_agent.agent import NativeAgent
    class LateClient(ScriptedTools):
        def generate_tools(self, **kwargs):
            clock[0] = 121
            return super().generate_tools(**kwargs)
    clock = [0.0]
    agent = NativeAgent(config, client=LateClient([[('submit_sql',{'sql':'SELECT 1'})]]),
                        clock=lambda: clock[0])
    result = agent.run('q')
    assert result.stop_reason == 'deadline' and result.total_attempts == 0


def test_native_and_langgraph_share_decisions_and_tool_effects(config):
    pytest.importorskip('langgraph')
    from text2sql_agent.agent import NativeAgent, LangGraphAgent
    batches = [[('search_context', {'question':'customers'})],
               [('submit_sql', {'sql':'SELECT COUNT(*) FROM customers'})],
               [('finish', {'result_id':'result-1'})]]
    cfg = config.model_copy(update={'enable_learning':False})
    native = NativeAgent(cfg, client=ScriptedTools(batches)).run('How many customers?')
    graph = LangGraphAgent(cfg, client=ScriptedTools(batches)).run('How many customers?')
    assert native.status == graph.status == 'success'
    assert native.raw_sql == graph.raw_sql and native.rows == graph.rows == [(2,)]
    def actions(result):
        return [(e['tool'],e['arguments'],e['outcome']) for e in result.trace if e['event']=='tool']
    assert actions(native) == actions(graph)


def test_optional_summary_uses_remaining_call_budget_and_observed_result(config):
    cfg = config.model_copy(update={'summary_mode':'llm', 'max_model_calls':3})
    result, client = run(cfg, [[('submit_sql',{'sql':'SELECT COUNT(*) FROM customers'})],
                              [('finish',{'result_id':'result-1'})],
                              [('answer',{'text':'共有 2 位客户。'})]])
    assert result.answer == '共有 2 位客户。'
    assert result.usage_snapshot['calls'] == 3
    assert '2' in client.requests[-1]['messages'][0]['content']
    cfg = cfg.model_copy(update={'max_model_calls':2})
    result, client = run(cfg, [[('submit_sql',{'sql':'SELECT COUNT(*) FROM customers'})],
                              [('finish',{'result_id':'result-1'})]])
    assert result.status == 'success' and '2' in result.answer
    assert len(client.requests) == 2


def test_agent_empty_results_are_final_without_unjustified_filter_repair(config):
    sql = "SELECT id FROM customers WHERE city='not-present'"
    result, _ = run(config, [[('submit_sql',{'sql':sql})], [('finish',{'result_id':'result-1'})]])
    assert result.status == 'success' and result.rows == []
    assert result.raw_sql == sql and result.total_attempts == 1


def test_each_run_refreshes_schema_scope_and_resets_result_ids(config):
    from text2sql_agent.agent import NativeAgent
    client = ScriptedTools([[('submit_sql',{'sql':'SELECT COUNT(*) FROM customers'})],
                            [('finish',{'result_id':'result-1'})],
                            [('get_schema',{'tables':['new_table']})],
                            [('submit_sql',{'sql':'SELECT COUNT(*) FROM new_table'})],
                            [('finish',{'result_id':'result-1'})]])
    agent = NativeAgent(config, client=client)
    first = agent.run('customer count')
    with sqlite3.connect(config.db_path) as db:
        db.execute('CREATE TABLE new_table (id INTEGER)')
    second = agent.run('new count')
    assert first.rows == [(2,)] and second.rows == [(0,)]
    assert first.run_id != second.run_id
    records = [json.loads(l) for l in config.learnings_path.read_text().splitlines()]
    assert records[0]['schema_fingerprint'] != records[1]['schema_fingerprint']
