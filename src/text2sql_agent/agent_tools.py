"""Small typed tools. SQL protections are enforced here, not by prompts."""
from __future__ import annotations

import time

from pydantic import BaseModel, ConfigDict, Field

from .context import ContextService
from .executor import ExecutionFailure
from .sql_service import SQLService


class Arguments(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class SchemaArgs(Arguments):
    tables: list[str] = Field(min_length=1, max_length=30)


class SearchArgs(Arguments):
    question: str = Field(min_length=1, max_length=4000)


class ValueArgs(Arguments):
    table: str = Field(min_length=1, max_length=1000)
    column: str = Field(min_length=1, max_length=1000)
    query: str = Field(min_length=1, max_length=1000)


class SQLArgs(Arguments):
    sql: str = Field(min_length=1, max_length=50000)


class FinishArgs(Arguments):
    result_id: str = Field(min_length=1, max_length=100)


TOOL_SPECS = {
    'list_tables': (Arguments, 'List table names and descriptions in the current database.'),
    'get_schema': (SchemaArgs, 'Read columns, descriptions and foreign keys for named tables.'),
    'search_context': (SearchArgs, 'Retrieve relevant schema, business rules and approved SQL examples.'),
    'search_values': (ValueArgs, 'Find real column values containing a literal substring. Use to verify filters.'),
    'submit_sql': (SQLArgs, 'Validate one read-only SQLite query and execute it (or validate only in no-execute mode). Returns a result_id.'),
    'finish': (FinishArgs, 'Select a result_id returned by submit_sql in this run as the answer. Never invent an ID.'),
}


class AgentTools:
    def __init__(self, context: ContextService, *, execute: bool, executor=None):
        self.context = context
        self.execute = execute
        self._executor = executor
        self._sql = None
        self.results = {}
        self.finished_id = None

    @property
    def sql(self):
        """Compatibility accessor for callers without an agent deadline."""
        return self._sql_service(None)

    def _sql_service(self, deadline: float | None) -> SQLService:
        if self._sql is None:
            catalog = self.context.get_catalog(deadline=deadline)
            self._sql = SQLService(self.context.config, catalog, self._executor)
        return self._sql

    @staticmethod
    def _check_deadline(deadline: float | None) -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise ExecutionFailure('tool exceeded time budget', category='timeout')

    @classmethod
    def _remaining(cls, deadline: float | None) -> float | None:
        cls._check_deadline(deadline)
        return None if deadline is None else deadline - time.monotonic()

    def definitions(self) -> list[dict]:
        return [{'name':name, 'description':description, 'parameters':model.model_json_schema()}
                for name, (model, description) in TOOL_SPECS.items()
                if name != 'search_values' or (self.execute and self.context.config.enable_value_search)]

    def call(self, name: str, arguments, *, timeout_s: float | None = None) -> dict:
        if timeout_s is not None and timeout_s <= 0:
            raise ExecutionFailure('tool exceeded time budget', category='timeout')
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        self._check_deadline(deadline)
        try:
            if name not in {t['name'] for t in self.definitions()}:
                raise ValueError(f'tool unavailable: {name}')
            args = TOOL_SPECS[name][0].model_validate(arguments).model_dump()
            self._check_deadline(deadline)
            if name == 'list_tables':
                output = self.context.table_directory(deadline=deadline)
            elif name == 'get_schema':
                output = self.context.get_schema(**args, deadline=deadline)
            elif name == 'search_context':
                output = self.context.search(**args, deadline=deadline)
            elif name == 'search_values':
                output = self._sql_service(deadline).search_values(
                    **args, timeout_s=self._remaining(deadline))
            elif name == 'submit_sql':
                submission = self._sql_service(deadline).submit(
                    args['sql'], execute=self.execute,
                    timeout_s=self._remaining(deadline))
                self._check_deadline(deadline)
                result_id = f'result-{len(self.results) + 1}'
                self.results[result_id] = submission
                result = submission.execution
                output = {
                    'result_id':result_id, 'sql':submission.sql,
                    'tables':submission.tables, 'executed':result is not None,
                    'limit_applied':submission.limit_applied,
                    'columns':result.columns if result else [],
                    'rows':result.rows[:20] if result else [],
                    'row_count':result.row_count if result else 0,
                    'truncated':result.truncated if result else False,
                    'preview_limited':bool(
                        result and (len(result.rows) > 20 or submission.limit_applied)),
                }
            else:
                result_id = args['result_id']
                if result_id not in self.results:
                    raise ValueError(f'unknown result_id in this run: {result_id}')
                if self.execute and self.results[result_id].execution is None:
                    raise ValueError('finish requires an executed result')
                self.finished_id = result_id
                output = {'result_id':result_id, 'finished':True}
            self._check_deadline(deadline)
            return output
        except TimeoutError as exc:
            raise ExecutionFailure(str(exc), category='timeout') from exc
