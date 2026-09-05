import json
import sqlite3

from text2sql_agent.cli import main
from text2sql_agent.config import AgentConfig
from text2sql_agent.context import ContextService
from text2sql_agent.learnings import LearningStore
from text2sql_agent.tool_protocol import ToolCall, ToolResponse
from text2sql_agent.llm import UsageLedger


def manifest(tmp_path):
    db_path = tmp_path / 'db.sqlite'
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE customers (id INTEGER)')
        db.execute('INSERT INTO customers VALUES (1)')
    path = tmp_path / 'context.json'
    path.write_text(json.dumps({'database_id':'test','db_path':'db.sqlite',
                                'learnings_path':'memory.jsonl'}))
    return path


def test_cli_agent_runs_and_writes_only_public_trace(tmp_path, monkeypatch, capsys):
    path = manifest(tmp_path)
    class Client:
        def __init__(self):
            self.usage = UsageLedger()
            self.turn = 0
        def generate_tools(self, **kwargs):
            self.turn += 1
            self.usage.record(model='unknown',input_tokens=10,output_tokens=5)
            name,args = ('submit_sql',{'sql':'SELECT COUNT(*) FROM customers'}) if self.turn==1 else ('finish',{'result_id':'result-1'})
            return ToolResponse([ToolCall(str(self.turn),name,args)], {'role':'assistant','content':'INTERNAL PAYLOAD'})
    monkeypatch.setattr('text2sql_agent.agent.make_client',lambda cfg:Client())
    monkeypatch.setattr('text2sql_agent.cli.has_provider_key',lambda provider:True)
    trace = tmp_path/'trace.json'
    assert main(['ask','客户数量','--mode','agent','--context',str(path),'--trace',str(trace),'--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['rows'] == [[1]] and result['mode']=='agent'
    assert result['usage_snapshot']['cost_usd'] is None
    assert 'INTERNAL PAYLOAD' not in trace.read_text()
    assert json.loads(trace.read_text())['run_id'] == result['run_id']


def test_memory_cli_reviews_without_an_api_key(tmp_path, monkeypatch, capsys):
    path = manifest(tmp_path)
    context = ContextService(AgentConfig(context_path=path))
    store = context.memory_store()
    rid = store.record_success('count customers','SELECT COUNT(*) FROM customers')
    monkeypatch.setattr('text2sql_agent.cli.has_provider_key',lambda provider:False)
    assert main(['memory','list','--context',str(path)]) == 0
    assert 'unverified' in capsys.readouterr().out
    assert main(['memory','approve',rid,'--context',str(path)]) == 0
    assert store.success_examples()
    assert main(['memory','reject',rid,'--context',str(path)]) == 0
    assert store.success_examples() == []


def test_cli_formats_unknown_cost_without_crashing(capsys):
    from text2sql_agent.cli import _format_result
    from text2sql_agent.pipeline import PipelineResult
    result = PipelineResult(status='success',question='q',answer='ok',
                            usage_snapshot={'cost_usd':None})
    assert '未知' in _format_result(result)


def test_eval_cli_forwards_comparison_and_experiment_arguments(monkeypatch):
    import eval.run_eval
    seen=[]
    monkeypatch.setattr(eval.run_eval,'main',lambda argv: seen.extend(argv) or 0)
    assert main(['eval','--modes','workflow,agent,langgraph','--context','context.json',
                 '--no-values','--memory-snapshot','snapshot.jsonl','--summary','local']) == 0
    assert '--modes' in seen and 'workflow,agent,langgraph' in seen
    assert '--context' in seen and '--no-values' in seen
    assert 'snapshot.jsonl' in seen and '--summary' in seen
