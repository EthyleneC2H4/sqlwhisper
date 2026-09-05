"""Scenario-level isolation between ecommerce evaluation and seed examples."""

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVAL_PATH = ROOT / "eval" / "questions.jsonl"
SEED_PATH = ROOT / "data" / "few_shot.jsonl"


def _rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _projection_hash(rows):
    payload = "\n".join(
        json.dumps(
            {key: value for key, value in row.items() if key != "scenario_id"},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        for row in rows
    ) + "\n"
    return hashlib.sha256(payload.encode()).hexdigest()


def test_eval_has_twenty_bilingual_scenarios_without_content_changes():
    rows = _rows(EVAL_PATH)
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["scenario_id"]].append(row)

    expected = {
        *(f"ec-simple-{number:02d}" for number in range(1, 7)),
        *(f"ec-mod-{number:02d}" for number in range(1, 9)),
        *(f"ec-hard-{number:02d}" for number in range(1, 7)),
    }
    assert set(grouped) == expected
    assert all(len(pair) == 2 for pair in grouped.values())
    assert all({row["lang"] for row in pair} == {"zh", "en"}
               for pair in grouped.values())
    assert _projection_hash(rows) == (
        "f1daefa1e94d8836c48cacef351a25a805bb1a514253c407a682659eea0cdb3a"
    )


def test_seed_scenarios_mark_known_overlap_and_shared_seed_duplicates():
    rows = _rows(SEED_PATH)
    counts = Counter(row["scenario_id"] for row in rows)

    assert rows[3]["scenario_id"] == "ec-mod-04"
    assert rows[5]["scenario_id"] == "ec-hard-03"
    assert rows[2]["scenario_id"] == rows[7]["scenario_id"]
    assert all(
        scenario.startswith("ec-fs")
        for scenario in counts
        if scenario not in {"ec-mod-04", "ec-hard-03"}
    )
    assert _projection_hash(rows) == (
        "891faa119660731fbac4d6b4b3f179388bf17f30bd0c32c06429f369c249e622"
    )
