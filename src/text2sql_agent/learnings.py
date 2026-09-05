"""Append-only execution records and explicit, schema-scoped human review."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from pathlib import Path

from .retriever import Example

MAX_MEMORY_BYTES = 8 * 1024 * 1024
MAX_MEMORY_RECORDS = 10_000
_REVIEW_DIGEST_FIELDS = (
    'id', 'question', 'sql', 'ok', 'database_id', 'schema_fingerprint', 'source',
)


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError('memory read deadline exceeded')


def _review_digest(record: dict) -> str:
    content = {field: record.get(field) for field in _REVIEW_DIGEST_FIELDS}
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


class LearningStore:
    def __init__(self, path: str | Path, *, database_id: str | None = None,
                 schema_fingerprint: str | None = None,
                 max_bytes: int = MAX_MEMORY_BYTES,
                 max_records: int = MAX_MEMORY_RECORDS):
        self.path = Path(path)
        self.database_id = database_id
        self.schema_fingerprint = schema_fingerprint
        self.max_bytes = max_bytes
        self.max_records = max_records

    def _append(self, record: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a', encoding='utf-8') as f:
            f.write(json.dumps(record, ensure_ascii=False) + '\n')

    def _record(self, question, sql, ok, **extra) -> str:
        record_id = uuid.uuid4().hex
        self._append({'id': record_id, 'ts': time.time(), 'question': question,
                      'sql': sql, 'ok': ok, 'review_status': 'unverified',
                      'database_id': self.database_id,
                      'schema_fingerprint': self.schema_fingerprint,
                      'source': 'learned', **extra})
        return record_id

    def record_success(self, question: str, sql: str) -> str:
        return self._record(question, sql, True)

    def record_failure(self, question: str, sql: str | None, error_category: str) -> str:
        return self._record(question, sql, False, error_category=error_category)

    def all_records(self, *, deadline: float | None = None) -> list[dict]:
        _check_deadline(deadline)
        exists = self.path.is_file()
        _check_deadline(deadline)
        if not exists:
            return []
        file_size = self.path.stat().st_size
        _check_deadline(deadline)
        if file_size > self.max_bytes:
            raise ValueError(
                f'memory byte limit exceeded ({self.max_bytes} bytes): {self.path}')
        records: dict[str, dict] = {}
        byte_count = 0
        entry_count = 0
        with self.path.open('rb') as stream:
            for raw_line in stream:
                _check_deadline(deadline)
                byte_count += len(raw_line)
                if byte_count > self.max_bytes:
                    raise ValueError(
                        f'memory byte limit exceeded ({self.max_bytes} bytes): {self.path}')
                line_bytes = raw_line.rstrip(b'\r\n')
                if not line_bytes.strip():
                    continue
                entry_count += 1
                if entry_count > self.max_records:
                    raise ValueError(
                        f'memory record limit exceeded ({self.max_records}): {self.path}')
                try:
                    line = line_bytes.decode('utf-8')
                    row = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(row, dict):
                    continue
                if row.get('event') == 'review':
                    original = records.get(row.get('record_id'))
                    if (original and row.get('review_status') in {'approved', 'rejected'}
                            and isinstance(row.get('record_digest'), str)
                            and row['record_digest'] == _review_digest(original)):
                        original['review_status'] = row['review_status']
                        original['reviewed_at'] = row.get('ts')
                    continue
                if not isinstance(row.get('question'), str) or not row['question'].strip():
                    continue
                record_id = row.get('id')
                if not isinstance(record_id, str):
                    record_id = 'legacy-' + hashlib.sha256(line.encode()).hexdigest()[:20]
                row = dict(row)
                row['id'] = record_id
                # Review state is derived solely from digest-bound audit events.
                row['review_status'] = 'unverified'
                row.pop('reviewed_at', None)
                records[record_id] = row
        _check_deadline(deadline)
        return list(records.values())

    def success_examples(self, limit: int = 500, *,
                         deadline: float | None = None) -> list[Example]:
        _check_deadline(deadline)
        if limit <= 0 or not self.database_id or not self.schema_fingerprint:
            return []
        eligible = []
        for row in self.all_records(deadline=deadline):
            _check_deadline(deadline)
            if (row.get('ok') is True and row.get('review_status') == 'approved'
                    and row.get('database_id') == self.database_id
                    and row.get('schema_fingerprint') == self.schema_fingerprint
                    and isinstance(row.get('sql'), str) and row['sql'].strip()):
                eligible.append(row)
        _check_deadline(deadline)
        return [Example(question=r['question'], sql=r['sql'], source='learned')
                for r in reversed(eligible[-limit:])]

    def review(self, record_id: str, status: str, catalog, *,
               deadline: float | None = None) -> dict:
        from .validator import ValidationError, validate_sql
        _check_deadline(deadline)
        if status not in {'approved', 'rejected'}:
            raise ValueError('review status must be approved or rejected')
        row = next((r for r in self.all_records(deadline=deadline)
                    if r['id'] == record_id), None)
        if row is None:
            raise ValueError(f'unknown memory record: {record_id}')
        if status == 'approved':
            fingerprint = catalog.schema_fingerprint()
            _check_deadline(deadline)
            if (not self.database_id or row.get('database_id') != self.database_id
                    or row.get('schema_fingerprint') != fingerprint
                    or self.schema_fingerprint != fingerprint):
                raise ValueError('memory database/schema does not match the current context')
            if row.get('ok') is not True or not isinstance(row.get('sql'), str):
                raise ValueError('only successful SQL records may be approved')
            try:
                validate_sql(row['sql'], catalog, always_limit=False)
            except ValidationError as exc:
                raise ValueError(f'memory SQL rejected: {exc}') from exc
            _check_deadline(deadline)
        self._append({'event': 'review', 'record_id': record_id,
                      'record_digest': _review_digest(row),
                      'review_status': status, 'ts': time.time()})
        return {**row, 'review_status': status}
