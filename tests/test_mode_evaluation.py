"""Exercise the actual three runners through the comparison CLI, without APIs."""
import json
import sqlite3

import pytest

from text2sql_agent.config import AgentConfig
from text2sql_agent.llm import UsageLedger
from text2sql_agent.tool_protocol import ToolCall, ToolResponse


def test_three_real_modes_produce_comparable_sql_results(tmp_path, monkeypatch):
    pytest.importorskip('langgraph')
    import eval.run_eval as evaluation
    from text2sql_agent.cli import main
    sql = 'SELECT COUNT(*) FROM customers'
    db_path = tmp_path / 'database.sqlite'
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE customers (id INTEGER)')
        db.executemany('INSERT INTO customers VALUES (?)', [(1,), (2,), (3,)])
    cfg = AgentConfig(db_path=db_path, database_id='fixture', catalog_path=None,
                      glossary_path=None, few_shot_path=None, learnings_path=tmp_path/'live.jsonl')
    eval_set = tmp_path/'questions.jsonl'
    eval_set.write_text(json.dumps({'id':'en-count','question':'How many customers?',
        'scenario_id':'count','gold_sql':sql,'lang':'en','difficulty':'simple','requires_order':False})+'\n')

    class Client:
        def __init__(self):
            self.usage = UsageLedger()
        def generate_json(self, **kwargs):
            self.usage.record(model='test-model',input_tokens=12,output_tokens=4)
            return {'sql':sql,'confidence':'high','assumptions':[],'tables_used':['customers']}
        def generate_tools(self, **kwargs):
            self.usage.record(model='test-model',input_tokens=12,output_tokens=4)
            observations = [m for m in kwargs['messages'] if m['role']=='tool']
            if not observations:
                name, args = 'search_context', {'question':'How many customers?'}
            elif observations[-1]['name']=='search_context':
                name, args = 'submit_sql', {'sql':sql}
            else:
                name, args = 'finish', {'result_id':json.loads(observations[-1]['content'])['result_id']}
            return ToolResponse([ToolCall(f'call-{len(observations)}',name,args)],
                                {'role':'assistant','content':''})
    monkeypatch.setattr(AgentConfig,'load',classmethod(lambda cls:cfg))
    monkeypatch.setattr('text2sql_agent.pipeline.make_client',lambda cfg:Client())
    monkeypatch.setattr('text2sql_agent.agent.make_client',lambda cfg:Client())
    monkeypatch.setattr(evaluation,'has_provider_key',lambda provider:True)
    output=tmp_path/'report.md'
    assert main(['eval','--eval-set',str(eval_set),'--modes','workflow,agent,langgraph',
                 '--out',str(output)]) == 0
    run_dir=next((tmp_path/'runs').iterdir())
    comparison=json.loads((run_dir/'comparison.json').read_text())
    assert set(comparison['modes'])=={'workflow','agent','langgraph'}
    for metrics in comparison['modes'].values():
        assert metrics['ex_overall']==100.0 and metrics['schema_recall']==100.0
        assert metrics['cost_usd'] is None
    results=[json.loads(line) for line in (run_dir/'results.jsonl').read_text().splitlines()]
    assert len(results)==3 and all(r['raw_sql']==sql for r in results)
    assert not cfg.learnings_path.exists()
