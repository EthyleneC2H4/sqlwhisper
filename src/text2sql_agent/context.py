"""Database-scoped, attributable context shared by every orchestration mode."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .config import AgentConfig
from .learnings import LearningStore
from .linking import SchemaLinker, score_tables
from .retriever import FewShotRetriever
from .schema import SchemaIntrospector, render_m_schema
from .validator import ValidationError, validate_sql

MAX_STATIC_SIDECAR_BYTES = 1024 * 1024


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError('context deadline exceeded')


def _read_bounded_text(path: Path, *, kind: str,
                       deadline: float | None = None,
                       max_bytes: int = MAX_STATIC_SIDECAR_BYTES) -> str:
    _check_deadline(deadline)
    with path.open('rb') as stream:
        raw = stream.read(max_bytes + 1)
    _check_deadline(deadline)
    if len(raw) > max_bytes:
        raise ValueError(f'{kind} sidecar exceeds {max_bytes} bytes: {path}')
    text = raw.decode('utf-8')
    _check_deadline(deadline)
    return text


class ContextManifest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    database_id: str = Field(min_length=1)
    db_path: Path
    catalog_path: Path | None = None
    glossary_path: Path | None = None
    few_shot_path: Path | None = None
    learnings_path: Path | None = None


def resolve_context(config: AgentConfig, manifest: Path | str | None = None) -> AgentConfig:
    path = Path(manifest) if manifest else config.context_path
    if path is None:
        # A bare DB override must not silently inherit demo knowledge.
        if config.db_path != Path('data/ecommerce.db'):
            defaults = AgentConfig()
            changes = {}
            if config.database_id == 'ecommerce':
                changes['database_id'] = 'sqlite-' + hashlib.sha256(
                    str(config.db_path.resolve()).encode()).hexdigest()[:12]
            for key in ('catalog_path', 'glossary_path', 'few_shot_path', 'learnings_path'):
                if getattr(config, key) == getattr(defaults, key):
                    changes[key] = None
            if changes:
                return config.model_copy(update=changes)
        return config
    path = path.resolve()
    parsed = ContextManifest.model_validate_json(
        _read_bounded_text(path, kind='context manifest'))
    data = parsed.model_dump()
    for key, value in list(data.items()):
        if key.endswith('_path') and value is not None:
            data[key] = (path.parent / value).resolve()
    return config.model_copy(update={**data, 'context_path': path})


def read_optional(path: Path | None, *, deadline: float | None = None) -> str:
    _check_deadline(deadline)
    if not path:
        return ''
    exists = path.is_file()
    _check_deadline(deadline)
    return (_read_bounded_text(path, kind='glossary', deadline=deadline)
            if exists else '')


class ContextService:
    def __init__(self, config: AgentConfig, *, catalog=None, linker=None, retriever=None):
        self.config = resolve_context(config)
        self._catalog = catalog
        self.linker = linker or SchemaLinker(self.config.full_schema_column_budget)
        self._retriever = retriever

    @property
    def catalog(self):
        return self.get_catalog()

    def get_catalog(self, *, deadline: float | None = None):
        _check_deadline(deadline)
        if self._catalog is None:
            catalog_path = self.config.catalog_path
            has_catalog = bool(catalog_path and catalog_path.is_file())
            _check_deadline(deadline)
            if catalog_path and has_catalog:
                raw_catalog = _read_bounded_text(
                    catalog_path, kind='catalog', deadline=deadline)
                comments = json.loads(raw_catalog).get('tables', {})
                _check_deadline(deadline)
            else:
                comments = {}
            timeout_s = self.config.query_timeout_s
            if deadline is not None:
                timeout_s = min(timeout_s, max(0.001, deadline - time.monotonic()))
            try:
                catalog = SchemaIntrospector(
                    self.config.db_path, self.config.catalog_path,
                    timeout_s=timeout_s, comments=comments).introspect(
                        deadline=deadline)
            except sqlite3.OperationalError as exc:
                if deadline is not None and ('interrupted' in str(exc).lower()
                                             or time.monotonic() >= deadline):
                    raise TimeoutError('context deadline exceeded') from exc
                raise
            except Exception as exc:
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError('context deadline exceeded') from exc
                raise
            _check_deadline(deadline)
            self._catalog = catalog
        return self._catalog

    def table_directory(self, *, deadline: float | None = None) -> dict:
        catalog = self.get_catalog(deadline=deadline)
        tables = []
        for name, table in sorted(catalog.tables.items()):
            _check_deadline(deadline)
            tables.append({'name': name, 'description': table.comment or '',
                           'column_count': len(table.columns)})
        _check_deadline(deadline)
        return {'database_id': self.config.database_id, 'tables': tables}

    def get_schema(self, tables: list[str], *, deadline: float | None = None) -> dict:
        catalog = self.get_catalog(deadline=deadline)
        unknown = set(tables) - catalog.table_names()
        if unknown:
            raise ValueError(f'unknown tables: {sorted(unknown)}')
        kept: list[str] = []
        omitted: list[str] = []
        budget = self.config.schema_char_budget
        for table in dict.fromkeys(tables):
            _check_deadline(deadline)
            rendered = render_m_schema(catalog, tables=kept + [table])
            _check_deadline(deadline)
            if len(rendered) <= budget:
                kept.append(table)
            else:
                omitted.append(table)
        text = render_m_schema(catalog, tables=kept)
        _check_deadline(deadline)
        fingerprint = catalog.schema_fingerprint()
        _check_deadline(deadline)
        # Keep long database stems from violating the output budget as well.
        return {'schema': text[:budget], 'tables': kept, 'omitted_tables': omitted,
                'sources': [f'schema:{self.config.database_id}:{fingerprint}'],
                'schema_fingerprint': fingerprint}

    def memory_store(self, *, snapshot: bool = False,
                     deadline: float | None = None) -> LearningStore | None:
        _check_deadline(deadline)
        cfg = self.config
        path = cfg.memory_snapshot if snapshot else cfg.learnings_path
        if not path:
            return None
        catalog = self.get_catalog(deadline=deadline)
        fingerprint = catalog.schema_fingerprint()
        _check_deadline(deadline)
        return LearningStore(path, database_id=cfg.database_id,
                             schema_fingerprint=fingerprint)

    def build_retriever(self, *, deadline: float | None = None) -> FewShotRetriever:
        _check_deadline(deadline)
        if self._retriever is not None:
            return self._retriever
        cfg = self.config
        few_shot_path = cfg.few_shot_snapshot or cfg.few_shot_path
        has_few_shot = bool(few_shot_path and few_shot_path.is_file())
        _check_deadline(deadline)
        paths = [few_shot_path] if has_few_shot else []
        store = (self.memory_store(snapshot=True, deadline=deadline) if cfg.memory_snapshot
                 else self.memory_store(deadline=deadline) if cfg.enable_learning else None)
        examples = store.success_examples(deadline=deadline) if store else []
        valid = []
        catalog = self.get_catalog(deadline=deadline)
        for example in examples:
            _check_deadline(deadline)
            try:
                validate_sql(example.sql, catalog, always_limit=False)
            except ValidationError:
                continue
            _check_deadline(deadline)
            valid.append(example)
        return FewShotRetriever(paths, approved_examples=valid, deadline=deadline)

    def search(self, question: str, *, deadline: float | None = None) -> dict:
        catalog = self.get_catalog(deadline=deadline)
        chosen = self.linker.select_tables(question, catalog)
        _check_deadline(deadline)
        scores = score_tables(question, catalog)
        _check_deadline(deadline)
        tables = sorted(chosen, key=lambda t: (-scores.get(t, 0), t))
        result = self.get_schema(tables, deadline=deadline)
        examples = self.build_retriever(deadline=deadline).retrieve(
            question, self.config.few_shot_k, deadline=deadline)
        _check_deadline(deadline)
        result.update({'examples': [asdict(e) for e in examples],
                       'glossary': read_optional(self.config.glossary_path,
                                                 deadline=deadline)})
        if not chosen:
            result['directory'] = self.table_directory(deadline=deadline)
        if self.config.glossary_path and result['glossary']:
            result['sources'].append(str(self.config.glossary_path))
        few_shot_path = self.config.few_shot_snapshot or self.config.few_shot_path
        if examples and few_shot_path:
            result['sources'].append(str(few_shot_path))
        if any(e.source == 'learned' for e in examples):
            result['sources'].append(str(self.config.memory_snapshot or self.config.learnings_path))
        _check_deadline(deadline)
        return result
