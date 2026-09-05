#!/usr/bin/env python3
"""Author eval/questions.jsonl: 20 scenarios x {zh,en} with verified gold SQL.

Every gold is executed against a freshly built seed-42 DB right here, so the
committed set can never contain an unexecutable query. Prints per-scenario
row counts + samples for semantic eyeballing.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from text2sql_agent.sample_db import build_db  # noqa: E402


def _scenario_definitions():
    """Return scenario definitions used to author the bilingual eval records."""
    return [
        # ---------------------------------------------------------- simple
        ("simple-01", "simple", ["count"], False, None,
         "数据库里一共有多少件商品？",
         "How many products are there in total?",
         "SELECT COUNT(*) FROM products"),

        ("simple-02", "simple", ["equality_filter"], False, None,
         "北京有多少位客户？",
         "How many customers are from Beijing?",
         "SELECT COUNT(*) FROM customers WHERE city IN ('北京', 'Beijing')"),

        ("simple-03", "simple", ["like"], False, None,
         "名称中包含“蓝牙”的商品有多少件？",
         "How many products have Bluetooth in their name?",
         "SELECT COUNT(*) FROM products WHERE name LIKE '%蓝牙%'"),

        ("simple-04", "simple", ["between", "order_limit"], False, None,
         "价格在 100 到 800 之间的商品里，最贵的 5 件是哪些？列出名称和价格。",
         "Among products priced between 100 and 800, which 5 are the most "
         "expensive? List name and price.",
         "SELECT name, price FROM products "
         "WHERE price BETWEEN 100 AND 800 ORDER BY price DESC LIMIT 5"),

        ("simple-05", "simple", ["in_list"], False, None,
         "VIP 或 PLUS 客户一共有多少位？",
         "How many customers are VIP or PLUS members?",
         "SELECT COUNT(*) FROM customers WHERE segment IN ('vip', 'plus')"),

        ("simple-06", "simple", ["distinct"], False, None,
         "客户都分布在哪些城市？",
         "Which cities do customers come from?",
         "SELECT DISTINCT city FROM customers ORDER BY city"),

        # -------------------------------------------------------- moderate
        ("mod-01", "moderate", ["join_two"], False, None,
         "每位客户的下单次数是多少？列出客户姓名和次数。",
         "How many orders has each customer placed? List customer name and count.",
         "SELECT c.name, COUNT(o.order_id) AS order_count "
         "FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id "
         "GROUP BY c.customer_id"),

        ("mod-02", "moderate", ["join_three"], False, None,
         "每个类目总共售出了多少件商品？",
         "How many units in total were sold per category?",
         "SELECT ca.name, SUM(oi.quantity) AS total_units "
         "FROM categories ca "
         "JOIN products p ON p.category_id = ca.category_id "
         "JOIN order_items oi ON oi.product_id = p.product_id "
         "GROUP BY ca.category_id"),

        ("mod-03", "moderate", ["group_having"], False, None,
         "下单次数达到 5 次及以上的客户有哪些？",
         "Which customers have placed at least 5 orders?",
         "SELECT c.name, COUNT(*) AS order_count "
         "FROM customers c JOIN orders o ON o.customer_id = c.customer_id "
         "GROUP BY c.customer_id HAVING COUNT(*) >= 5"),

        ("mod-04", "moderate", ["left_join_anti", "null_check"], False, None,
         "哪些客户从来没有下过单？",
         "Which customers have never placed any order?",
         "SELECT c.customer_id, c.name FROM customers c "
         "LEFT JOIN orders o ON o.customer_id = c.customer_id "
         "WHERE o.order_id IS NULL"),

        # NOTE: originally listed ALL above-average orders (295 of 800 rows),
        # which can never pass under max_rows=200 LIMIT injection -- a
        # top-10 phrasing keeps the scalar-subquery feature deterministic.
        ("mod-05", "moderate", ["scalar_subquery"], True, None,
         "列出金额高于全部订单平均金额的前 10 笔订单（按金额从高到低排序），"
         "显示订单 ID 和金额。",
         "List the top 10 orders whose total amount exceeds the average order "
         "amount, ordered from highest to lowest. Show order ID and amount.",
         "SELECT order_id, ROUND(total_amount, 2) AS total_amount "
         "FROM orders "
         "WHERE total_amount > (SELECT AVG(total_amount) FROM orders) "
         "ORDER BY total_amount DESC, order_id ASC LIMIT 10"),

        ("mod-06", "moderate", ["in_subquery"], False, None,
         "买过图书类目商品的客户共有多少位？",
         "How many customers have bought products from the Books category?",
         "SELECT COUNT(DISTINCT customer_id) AS buyer_count FROM orders "
         "WHERE order_id IN (SELECT order_id FROM order_items "
         "WHERE product_id IN (SELECT product_id FROM products "
         "WHERE category_id = (SELECT category_id FROM categories "
         "WHERE name LIKE '图书%')))"),

        ("mod-07", "moderate", ["time_window", "computed_column"], True, None,
         "2025 年每个月分别售出多少件商品、销售额是多少？按月份先后排列。",
         "For each month of 2025, how many units were sold and what was the "
         "sales amount? Sort by month.",
         "SELECT strftime('%Y-%m', o.order_date) AS month, "
         "SUM(oi.quantity) AS units_sold, "
         "ROUND(SUM(oi.quantity * oi.unit_price), 2) AS sales "
         "FROM orders o JOIN order_items oi ON oi.order_id = o.order_id "
         "WHERE strftime('%Y', o.order_date) = '2025' AND o.status != 'cancelled' "
         "GROUP BY month ORDER BY month"),

        ("mod-08", "moderate", ["case_when"], False, None,
         "将订单按金额分为三档：低于 200 元为 small，200 至 1000 元为 medium，"
         "超过 1000 元为 large。每一档各有多少笔订单？",
         "Bucket orders by amount into three tiers: below 200 as small, "
         "200 up to 1000 as medium, above 1000 as large. How many orders "
         "fall in each tier?",
         "SELECT CASE WHEN total_amount < 200 THEN 'small' "
         "WHEN total_amount <= 1000 THEN 'medium' ELSE 'large' END AS bucket, "
         "COUNT(*) AS order_count FROM orders GROUP BY bucket"),

        # ------------------------------------------------------ challenging
        ("hard-01", "challenging", ["not_exists", "glossary_term"], False,
         ["VIP 客户"],
         "哪些商品从未被 VIP 客户购买过？",
         "Which products have never been bought by any VIP customer?",
         "SELECT p.product_id, p.name FROM products p "
         "WHERE NOT EXISTS (SELECT 1 FROM order_items oi "
         "JOIN orders o ON o.order_id = oi.order_id "
         "JOIN customers c ON c.customer_id = o.customer_id "
         "WHERE oi.product_id = p.product_id AND c.segment = 'vip')"),

        ("hard-02", "challenging", ["window_topn"], False, None,
         "每个类目中价格最高的商品分别是哪一件？",
         "Which single product is the most expensive within each category?",
         "SELECT category_name, product_name, price FROM ("
         "SELECT ca.name AS category_name, p.name AS product_name, p.price, "
         "ROW_NUMBER() OVER (PARTITION BY ca.category_id "
         "ORDER BY p.price DESC) AS rn "
         "FROM categories ca JOIN products p ON p.category_id = ca.category_id"
         ") WHERE rn = 1"),

        ("hard-03", "challenging", ["ratio"], False, None,
         "全部订单的取消率是多少？以百分比表示，保留两位小数。",
         "What is the cancellation rate across all orders? Express it as a "
         "percentage rounded to two decimals.",
         "SELECT ROUND(100.0 * SUM(CASE WHEN status = 'cancelled' "
         "THEN 1 ELSE 0 END) / COUNT(*), 2) AS cancel_rate FROM orders"),

        ("hard-04", "challenging", ["nested_subquery"], False, None,
         "累计消费金额最高的客户是哪一天注册的？",
         "On which date did the customer with the highest total spending "
         "sign up?",
         "SELECT signup_date FROM customers WHERE customer_id = ("
         "SELECT customer_id FROM orders GROUP BY customer_id "
         "ORDER BY SUM(total_amount) DESC LIMIT 1)"),

        ("hard-05", "challenging", ["month_over_month"], True, None,
         "2026 年每个月的订单数是多少？与上个月相比变化了多少？",
         "How many orders were placed in each month of 2026, and how does "
         "each month differ from the previous one?",
         "WITH monthly AS (SELECT strftime('%Y-%m', order_date) AS month, "
         "COUNT(*) AS order_count FROM orders "
         "WHERE strftime('%Y', order_date) = '2026' GROUP BY month) "
         "SELECT month, order_count, "
         "order_count - LAG(order_count) OVER (ORDER BY month) AS mom_change "
         "FROM monthly ORDER BY month"),

        ("hard-06", "challenging", ["glossary_term"], False,
         ["VIP 客户", "复购客户"],
         "VIP 客户当中，复购客户（即下单 2 次及以上）的占比是多少？"
         "以百分比表示，保留两位小数。",
         "Among VIP customers, what percentage are repeat buyers "
         "(i.e. placed 2 or more orders)? Percentage with two decimals.",
         "SELECT ROUND(100.0 * SUM(CASE WHEN order_count >= 2 THEN 1 "
         "ELSE 0 END) / COUNT(*), 2) AS repurchase_rate FROM ("
         "SELECT o.customer_id, COUNT(*) AS order_count "
         "FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
         "WHERE c.segment = 'vip' GROUP BY o.customer_id)"),
    ]


def scenarios():
    """Return the complete records written to eval/questions.jsonl."""
    records = []
    for stem, diff, feats, ordered, terms, zh_q, en_q, gold in _scenario_definitions():
        for lang, question, parallel_to in (
                ("zh", zh_q, None), ("en", en_q, f"zh-{stem}")):
            record = {
                "id": f"{lang}-{stem}", "lang": lang,
                "scenario_id": f"ec-{stem}",
                "difficulty": diff, "features": feats,
                "requires_order": ordered, "question": question,
                "gold_sql": gold, "parallel_to": parallel_to,
            }
            if terms:
                record["terms"] = terms
            records.append(record)
    return records


def main() -> int:
    tmp = Path(tempfile.mkdtemp()) / "verify.db"
    build_db(tmp)
    import sqlite3
    con = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)

    out_path = ROOT / "eval" / "questions.jsonl"
    out_path.parent.mkdir(exist_ok=True)
    n_bad = 0
    with out_path.open("w", encoding="utf-8") as f:
        for rec in scenarios():
            try:
                cur = con.execute(rec["gold_sql"])
                cols = [d[0] for d in cur.description]
                rows = cur.fetchall()
            except Exception as exc:                       # noqa: BLE001
                print(f"[FAIL] {rec['id']}: {exc}")
                n_bad += 1
                continue
            sample = rows[:3]
            flag = "" if rows else "  <-- EMPTY RESULT"
            print(f"[ok] {rec['id']}: {len(rows)} rows cols={cols}{flag}")
            for r in sample:
                print(f"       {r}")
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    con.close()
    if n_bad:
        print(f"\n{n_bad} scenario(s) FAILED verification")
        return 1
    print(f"\nwrote {out_path} ({len(scenarios()) * 2} records)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
