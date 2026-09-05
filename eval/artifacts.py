"""Immutable evaluation inputs, provenance hashes, and artifact serialization."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from text2sql_agent.config import AgentConfig
from text2sql_agent.retriever import MAX_FEW_SHOT_BYTES


def jsonable(value: Any):
    if dataclasses.is_dataclass(value):
        return jsonable(dataclasses.asdict(value))
    if hasattr(value, "model_dump"):
        return jsonable(value.model_dump(mode="json"))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _sensitive_query_name(name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    parts = set(normalized.split("_"))
    return bool(
        parts & {"secret", "token", "key", "auth", "password", "credential"}
        or normalized in {
            "apikey", "accesstoken", "refreshtoken", "clientsecret",
            "authorization", "authentication",
        }
    )


def _sanitized_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        netloc = parsed.netloc.rsplit("@", 1)[-1]
        query = urlencode([
            (name, "<redacted>" if _sensitive_query_name(name) else item)
            for name, item in parse_qsl(parsed.query, keep_blank_values=True)
        ])
        return urlunsplit((parsed.scheme, netloc, parsed.path, query, parsed.fragment))
    except ValueError:
        return "<redacted-url>"


def sanitized_config(config: AgentConfig) -> dict:
    raw = jsonable(config)
    sensitive = ("api_key", "secret", "password", "credential", "access_token")
    sanitized = {}
    for key, value in raw.items():
        lowered = key.lower()
        if any(word in lowered for word in sensitive):
            sanitized[key] = "<redacted>"
        elif isinstance(value, str) and lowered.endswith(("url", "uri")):
            sanitized[key] = _sanitized_url(value)
        else:
            sanitized[key] = value
    return sanitized


def new_run_dir(base: Path) -> tuple[str, Path]:
    base.mkdir(parents=True, exist_ok=True)
    while True:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        run_id = f"{stamp}-{uuid.uuid4().hex[:8]}"
        path = base / run_id
        try:
            path.mkdir()
            return run_id, path
        except FileExistsError:
            continue


def write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(jsonable(payload), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _file_input(path: Path | None) -> dict | None:
    if path is None or not path.is_file():
        return None
    data = path.read_bytes()
    return {
        "path": str(path.resolve()),
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
    }


def freeze_memory_snapshot(
    config: AgentConfig, run_dir: Path
) -> tuple[AgentConfig, Path | None]:
    source = config.memory_snapshot
    if source is None:
        return config, None
    data = source.read_bytes()
    suffix = "".join(source.suffixes) or ".jsonl"
    frozen = run_dir / f"memory_snapshot{suffix}"
    frozen.write_bytes(data)
    frozen.chmod(0o444)
    return config.model_copy(update={"memory_snapshot": frozen}), source


def freeze_few_shot(
    config: AgentConfig, run_dir: Path, excluded_scenario_ids: set[str]
) -> tuple[AgentConfig, Path | None, dict]:
    """Copy seed examples into the run after removing eval scenario overlap."""
    source = config.few_shot_path
    metadata = {
        "source_rows": 0,
        "kept_rows": 0,
        "excluded_rows": 0,
        "excluded_scenario_ids": [],
    }
    if source is None or not source.is_file():
        return config, None, metadata

    with source.open("rb") as stream:
        raw = stream.read(MAX_FEW_SHOT_BYTES + 1)
    if len(raw) > MAX_FEW_SHOT_BYTES:
        raise ValueError(
            f"few-shot sidecar exceeds {MAX_FEW_SHOT_BYTES} bytes: {source}"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"invalid UTF-8 in few-shot sidecar: {source}") from exc
    rows = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"invalid few-shot JSON in {source} at line {line_number}: {exc.msg}"
            ) from exc
        if not isinstance(row, dict):
            raise ValueError(
                f"invalid few-shot JSON in {source} at line {line_number}: "
                "expected an object"
            )
        rows.append(row)
    kept = []
    removed_ids: set[str] = set()
    for row in rows:
        scenario_id = row.get("scenario_id")
        if scenario_id in excluded_scenario_ids:
            removed_ids.add(scenario_id)
        else:
            kept.append(row)

    frozen = run_dir / "few_shot.jsonl"
    frozen.write_text(
        "".join(
            json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
            for row in kept
        ),
        encoding="utf-8",
    )
    frozen.chmod(0o444)
    metadata.update({
        "source_rows": len(rows),
        "kept_rows": len(kept),
        "excluded_rows": len(rows) - len(kept),
        "excluded_scenario_ids": sorted(removed_ids),
    })
    return config.model_copy(update={
        "few_shot_path": frozen,
        "few_shot_snapshot": frozen,
    }), source, metadata


def input_hashes(
    config: AgentConfig,
    eval_path: Path,
    snapshot_source: Path | None,
    few_shot_source: Path | None = None,
) -> dict:
    hashes = {
        "eval_set": _file_input(eval_path),
        "database": _file_input(config.db_path),
        "context": _file_input(config.context_path),
        "catalog": _file_input(config.catalog_path),
        "glossary": _file_input(config.glossary_path),
        "few_shot": _file_input(config.few_shot_path),
        "few_shot_source": _file_input(few_shot_source),
        "learnings": (
            _file_input(config.learnings_path) if config.enable_learning else None
        ),
        "memory_snapshot": _file_input(config.memory_snapshot),
    }
    if hashes["memory_snapshot"] is not None and snapshot_source is not None:
        hashes["memory_snapshot"]["source_path"] = str(snapshot_source.resolve())
    return hashes


def git_revision(repository_root: Path) -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repository_root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def prepare_eval_config(
    config: AgentConfig,
    *,
    context: str | None,
    memory_snapshot: str | None,
    no_values: bool,
    summary: str,
) -> AgentConfig:
    from text2sql_agent.context import resolve_context

    config = resolve_context(config, manifest=context)
    snapshot = Path(memory_snapshot).resolve() if memory_snapshot else None
    if snapshot is not None and not snapshot.is_file():
        raise ValueError(f"memory snapshot does not exist: {snapshot}")
    return config.model_copy(update={
        "enable_learning": False,
        "memory_snapshot": snapshot,
        "enable_value_search": not no_values,
        "summary_mode": summary,
    })


def question_hash(question: dict) -> str:
    encoded = json.dumps(
        question,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def record_json(result: Any) -> str:
    return json.dumps(
        jsonable(result), ensure_ascii=False, separators=(",", ":")
    )
