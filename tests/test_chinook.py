"""Offline integrity checks for the pinned Chinook learning dataset."""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from scripts.setup_chinook import build_database
from text2sql_agent.schema import SchemaIntrospector
from text2sql_agent.validator import validate_sql


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "chinook"
QUESTIONS = ROOT / "eval" / "chinook_questions.jsonl"

EXPECTED_TABLE_ROWS = {
    "Album": 347,
    "Artist": 275,
    "Customer": 59,
    "Employee": 8,
    "Genre": 25,
    "Invoice": 412,
    "InvoiceLine": 2240,
    "MediaType": 5,
    "Playlist": 18,
    "PlaylistTrack": 8715,
    "Track": 3503,
}

# Hand-derived from the pinned upstream data. These lock semantics, not merely
# executability: a plausible query with a wrong join or filter changes the hash.
EXPECTED_RESULTS = {
    "ch-s01": (1, "77471ebe3613f4714666523fa961eb443f57dc2396a31528afdbbea86fadc8f8"),
    "ch-s02": (1, "018156d360c361b5af863a951df66830495692a148b76b635ff6d94c86793e31"),
    "ch-s03": (5, "add92c3ecee2ff6ed38aef8bf55d730c444ac9e07e0fefb73601f5c68738b8da"),
    "ch-s04": (6, "8bd4c0482d855202cbce7937c41c655ecda37d4b12000294330196ec4b63ad41"),
    "ch-s05": (12, "f209660147a60d743cf35dd453cd56baf4084c83754942cd25ebc90162fa0dbc"),
    "ch-s06": (1, "977fcd5eeec0244935064e75ac0ed382b82b2c3eb4df34f0497181d08e0efdcf"),
    "ch-s07": (1, "d51532ff97617f3986c02b0b1e42382c9a183dc4f099de0765a0993784b4db38"),
    "ch-s08": (5, "b3089a2e06cbcfae2090a44aaa9d50a196d7c2306c728bee707f59c6acca1c35"),
    "ch-s09": (5, "0a306af083aa7a03b71fa683cbd3bdbed587cf3a4a71550ace09e12876fb3a68"),
    "ch-s10": (8, "d97a75ae15380559d532685f958a179c67f175785cb1bf69c2d34d914a094b6d"),
    "ch-s11": (1, "b5c2652aebc2d17c387c1bb732b79cc21ecf76bddd025e2131b4f3b1b9503268"),
    "ch-s12": (1, "8b768f24b3610b80d76401436de3df813ede477a2bbeb35ece8740762b2ad957"),
    "ch-s13": (1, "9a759d842b3884cfcef509921e03bf3a4d916ac9a7adbec52607a820cbccdcfb"),
    "ch-s14": (24, "f9029f9c2fba8745d8eaaa325f75507fc1cf3cbbd58a56ddf14c764ead7c9e61"),
    "ch-s15": (5, "b431b14836b1cef62c357802f9a0c5bcb22b77580c24334e011f7a7d741ac6a9"),
    "ch-s16": (1, "db2b8739cfe9ebb829138c0b6e67f4b69d3d67e5621df7975f8a6ed12616f5e1"),
    "ch-s17": (17, "6a9d09742bdbb0fd65517947443a6eec2643d43ea68880fe8274f6104e8d2d05"),
    "ch-s18": (1, "7ad3ddeeb13ec7e502e19ca483028171dfce051b875ca2fb9deb248ff907d0af"),
    "ch-s19": (5, "c4116851ba55dee82338b7418c35741ecad4acaa44376596ea47bde512725fbc"),
    "ch-s20": (1, "443f49aeed63c53d15c1242d7df4cbee0c09653d8489402ea4837700bb247b61"),
}


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


@pytest.fixture(scope="module")
def chinook_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("chinook") / "chinook.db"
    build_database(output)
    return output


def test_pinned_source_has_verified_upstream_provenance() -> None:
    provenance = json.loads((DATA / "provenance.json").read_text(encoding="utf-8"))
    compressed = (DATA / provenance["compressed_file"]).read_bytes()
    source = gzip.decompress(compressed)

    assert provenance["repository"] == "https://github.com/lerocha/chinook-database"
    assert provenance["commit"] == "7f67772503d71ba90f19283c38e93923addb43fa"
    assert hashlib.sha256(source).hexdigest() == provenance["source_sha256"]
    assert hashlib.sha256(compressed).hexdigest() == provenance["compressed_sha256"]
    assert hashlib.sha256((DATA / provenance["license_file"]).read_bytes()).hexdigest() == provenance["license_sha256"]


def test_setup_builds_complete_database_deterministically(chinook_db: Path, tmp_path: Path) -> None:
    second = tmp_path / "second.db"
    build_database(second)

    assert chinook_db.read_bytes() == second.read_bytes()
    with sqlite3.connect(chinook_db) as connection:
        actual = {
            table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in EXPECTED_TABLE_ROWS
        }
        assert connection.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert actual == EXPECTED_TABLE_ROWS


def test_setup_refuses_to_overwrite_existing_file(tmp_path: Path) -> None:
    output = tmp_path / "keep.db"
    output.write_bytes(b"keep me")

    with pytest.raises(FileExistsError, match="already exists"):
        build_database(output)

    assert output.read_bytes() == b"keep me"


def test_manifest_paths_are_local_and_complete() -> None:
    manifest = json.loads((DATA / "context.json").read_text(encoding="utf-8"))
    assert manifest == {
        "database_id": "chinook",
        "db_path": "chinook.db",
        "catalog_path": "catalog.json",
        "glossary_path": "glossary.md",
        "few_shot_path": "few_shot.jsonl",
        "learnings_path": "learnings.jsonl",
    }
    for key, value in manifest.items():
        if key.endswith("_path") and key not in {"db_path", "learnings_path"}:
            assert Path(value).parent == Path(".")
            assert (DATA / value).is_file()


def test_eval_has_twenty_distinct_bilingual_scenarios() -> None:
    rows = _jsonl(QUESTIONS)
    assert len(rows) == 40
    assert len({row["id"] for row in rows}) == 40
    assert len({row["question"] for row in rows}) == 40
    assert set(EXPECTED_RESULTS) == {row["scenario_id"] for row in rows}

    required = {
        "id", "scenario_id", "lang", "difficulty", "question", "gold_sql",
        "requires_order", "features", "parallel_to",
    }
    for scenario_id in EXPECTED_RESULTS:
        pair = [row for row in rows if row["scenario_id"] == scenario_id]
        assert len(pair) == 2
        zh = next(row for row in pair if row["lang"] == "zh")
        en = next(row for row in pair if row["lang"] == "en")
        assert required <= zh.keys() and required <= en.keys()
        assert en["parallel_to"] == zh["id"]
        assert zh["parallel_to"] is None
        assert en["gold_sql"] == zh["gold_sql"]
        assert en["difficulty"] == zh["difficulty"]
        assert en["features"] == zh["features"]


def test_eval_covers_required_reasoning_and_exploration() -> None:
    features = {feature for row in _jsonl(QUESTIONS) for feature in row["features"]}
    assert {
        "aggregation", "date", "join", "null_check", "schema_linking",
        "subquery", "value_lookup", "window",
    } <= features


def test_few_shots_do_not_leak_eval_scenarios_or_questions() -> None:
    eval_rows = _jsonl(QUESTIONS)
    few_shots = _jsonl(DATA / "few_shot.jsonl")
    assert few_shots
    assert {row["scenario_id"] for row in few_shots}.isdisjoint(
        row["scenario_id"] for row in eval_rows
    )
    assert {row["question"] for row in few_shots}.isdisjoint(
        row["question"] for row in eval_rows
    )


def test_every_gold_sql_validates_and_matches_hand_checked_answer(chinook_db: Path) -> None:
    catalog = SchemaIntrospector(chinook_db, DATA / "catalog.json").introspect()
    rows = _jsonl(QUESTIONS)
    with sqlite3.connect(f"file:{chinook_db}?mode=ro", uri=True) as connection:
        for record in (row for row in rows if row["lang"] == "zh"):
            parsed = validate_sql(record["gold_sql"], catalog, always_limit=False)
            result = connection.execute(parsed.sql).fetchall()
            encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
            expected_count, expected_hash = EXPECTED_RESULTS[record["scenario_id"]]
            assert len(result) == expected_count, record["id"]
            assert hashlib.sha256(encoded).hexdigest() == expected_hash, record["id"]


def test_gold_counts_agree_with_independent_python_filters(chinook_db: Path) -> None:
    """Check filter/NULL semantics without using the gold SQL to derive expectations."""
    questions = {r['scenario_id']:r for r in _jsonl(QUESTIONS) if r['lang']=='en'}
    with sqlite3.connect(chinook_db) as db:
        customers = db.execute('SELECT Country, Company FROM Customer').fetchall()
        brazil = sum(country == 'Brazil' for country, _ in customers)
        no_company = sum(company is None for _, company in customers)
        assert db.execute(questions['ch-s01']['gold_sql']).fetchall() == [(brazil,)]
        assert db.execute(questions['ch-s02']['gold_sql']).fetchall() == [(no_company,)]
        invoices = db.execute('SELECT BillingCountry, Total FROM Invoice').fetchall()
        usa_share = round(100 * sum(total for country, total in invoices if country == 'USA')
                          / sum(total for _, total in invoices), 2)
        assert db.execute(questions['ch-s16']['gold_sql']).fetchall() == [(usa_share,)]
