"""Mode selection without importing optional frameworks in baseline installs."""
from .pipeline import Text2SQLPipeline


def make_runner(config, mode='workflow', **kwargs):
    if mode == 'workflow':
        return Text2SQLPipeline(config, **kwargs)
    from .agent import NativeAgent, LangGraphAgent
    if mode == 'agent':
        return NativeAgent(config, **kwargs)
    if mode == 'langgraph':
        return LangGraphAgent(config, **kwargs)
    raise ValueError(f'unknown mode: {mode}')
