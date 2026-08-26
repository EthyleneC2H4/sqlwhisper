"""Command-line interface: text2sql ask | init-db | eval."""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path

from .config import AgentConfig, has_provider_key
from .pipeline import PipelineResult, Text2SQLPipeline


# ---------------------------------------------------------------------- ask
def _format_result(res: PipelineResult) -> str:
    usage = res.usage_snapshot or {}
    lines = [f"答案: {res.answer}", "", f"SQL: {res.sql or '-'}"]
    stats = (f"耗时 {res.elapsed_s:.1f}s · 尝试 {res.total_attempts} 次"
             f" · tokens {usage.get('total_tokens', 0)}"
             f" · 成本 ≈ ${usage.get('cost_usd', 0):.4f}")
    if res.status != "success":
        stats += f" · 状态 {res.status}"
    lines += ["", stats]
    return "\n".join(lines)


def _cmd_ask(args: argparse.Namespace) -> int:
    config = AgentConfig.load()
    if not has_provider_key(config.provider):
        print("error: 未检测到 API 密钥（ANTHROPIC_API_KEY 或 OPENCODE_API_KEY，"
              "参见 .env.example）", file=sys.stderr)
        return 1

    if args.db:
        config.db_path = Path(args.db)

    try:
        pipeline = Text2SQLPipeline(config)
        result = pipeline.run(args.question, execute=not args.no_execute)
    except Exception as exc:                                   # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        payload = dataclasses.asdict(result)
        print(json.dumps(payload, ensure_ascii=False, default=str))
    else:
        print(_format_result(result))
    return 0 if result.status == "success" else 1


# ------------------------------------------------------------------ init-db
def _cmd_init_db(args: argparse.Namespace) -> int:
    from text2sql_agent.sample_db import build_db   # deferred: heavy import

    out = Path(args.out) if args.out else AgentConfig.load().db_path
    if out.is_file() and not args.force:
        print(f"error: {out} 已存在；使用 --force 覆盖", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    build_db(out, seed=args.seed)
    print(f"已生成示例数据库: {out} (seed={args.seed})")
    return 0


# -------------------------------------------------------------------- eval
def _cmd_eval(args: argparse.Namespace) -> int:
    # eval/ lives at the repo root, outside the installed package; make it
    # importable from the console script (this project runs from a checkout).
    repo_root = Path(__file__).resolve().parents[2]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    try:
        from eval.run_eval import main as eval_main
    except ImportError as exc:
        print(f"error: 评测模块不可用 ({exc})", file=sys.stderr)
        return 2

    argv = []
    if args.eval_set:
        argv += ["--eval-set", args.eval_set]
    if args.out:
        argv += ["--out", args.out]
    if args.tag:
        argv += ["--tag", args.tag]
    if args.limit is not None:
        argv += ["--limit", str(args.limit)]
    if args.dry_run:
        argv += ["--dry-run"]
    if args.pace_s:
        argv += ["--pace-s", str(args.pace_s)]
    return eval_main(argv)


# ------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="text2sql", description="自然语言查询 SQLite 的 Text2SQL Agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ask = sub.add_parser("ask", help="用自然语言提问并执行查询")
    p_ask.add_argument("question", help="自然语言问题（中文或英文）")
    p_ask.add_argument("--db", help="覆盖数据库路径（默认 data/ecommerce.db）")
    p_ask.add_argument("--json", action="store_true",
                       help="以 JSON 输出完整 PipelineResult")
    p_ask.add_argument("--no-execute", action="store_true",
                       help="仅生成并校验 SQL，不执行（调试用）")

    p_init = sub.add_parser("init-db", help="生成确定性示例电商数据库")
    p_init.add_argument("--out", help="输出路径（默认 data/ecommerce.db）")
    p_init.add_argument("--seed", type=int, default=42)
    p_init.add_argument("--force", action="store_true", help="覆盖已存在的文件")

    p_eval = sub.add_parser("eval", help="运行评测集")
    p_eval.add_argument("--eval-set")
    p_eval.add_argument("--out")
    p_eval.add_argument("--tag")
    p_eval.add_argument("--limit", type=int)
    p_eval.add_argument("--dry-run", action="store_true",
                        help="仅自检 gold SQL，不调用 API")
    p_eval.add_argument("--pace-s", type=float,
                        help="题目之间的间隔秒数（免费档 RPM 限速建议 10）")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handlers = {"ask": _cmd_ask, "init-db": _cmd_init_db, "eval": _cmd_eval}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
