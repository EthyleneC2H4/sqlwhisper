"""Deterministic e-commerce sample database generator.

Builds a small bilingual (Chinese-dominant) retail dataset that exercises the
Text2SQL agent's full feature surface: filters, joins, aggregation, time
windows, and business-term grounding via catalog comments / glossary.
"""

from __future__ import annotations

import argparse
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    email       TEXT NOT NULL UNIQUE,
    city        TEXT NOT NULL,
    signup_date TEXT NOT NULL,
    segment     TEXT NOT NULL
);
CREATE TABLE categories (
    category_id INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    description TEXT
);
CREATE TABLE products (
    product_id  INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    category_id INTEGER NOT NULL REFERENCES categories(category_id),
    price       REAL NOT NULL,
    stock       INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE TABLE orders (
    order_id     INTEGER PRIMARY KEY,
    customer_id  INTEGER NOT NULL REFERENCES customers(customer_id),
    order_date   TEXT NOT NULL,
    status       TEXT NOT NULL,
    total_amount REAL NOT NULL DEFAULT 0
);
CREATE TABLE order_items (
    order_item_id INTEGER PRIMARY KEY,
    order_id      INTEGER NOT NULL REFERENCES orders(order_id),
    product_id    INTEGER NOT NULL REFERENCES products(product_id),
    quantity      INTEGER NOT NULL,
    unit_price    REAL NOT NULL
);
"""

N_CUSTOMERS = 200
N_CATEGORIES = 8
N_PRODUCTS = 150
N_ORDERS = 800

CITIES_ZH = ["北京", "上海", "广州", "深圳", "杭州", "成都", "武汉", "南京", "西安", "重庆", "苏州", "长沙"]
CITIES_EN = ["Beijing", "Shanghai", "Guangzhou", "Shenzhen", "Hangzhou", "Chengdu", "Wuhan"]
SURNAMES_ZH = ["王", "李", "张", "刘", "陈", "杨", "黄", "赵", "周", "吴", "徐", "孙"]
GIVEN_ZH = ["伟", "芳", "娜", "敏", "静", "磊", "军", "洋", "勇", "艳", "杰", "涛"]
FIRST_EN = ["Emma", "Liam", "Olivia", "Noah", "Ava", "Ethan", "Mia", "Lucas", "Sophia", "Mason"]
LAST_EN = ["Chen", "Wang", "Li", "Zhang", "Liu", "Yang", "Wu", "Zhao", "Kim", "Park"]

SEGMENTS = [("basic", 60), ("plus", 30), ("vip", 10)]
STATUSES = [("delivered", 55), ("shipped", 20), ("pending", 15), ("cancelled", 10)]

CATEGORIES = [
    ("电子产品 Electronics", "手机、电脑与数码配件"),
    ("家用电器 Appliances", "大小家电与厨房电器"),
    ("图书 Books", "文学、科技与教育类图书"),
    ("服装服饰 Apparel", "男女装与出行配件"),
    ("美妆个护 Beauty", "护肤、彩妆与个人护理"),
    ("食品饮料 Food & Beverage", "零食、饮品与生鲜"),
    ("运动户外 Sports & Outdoor", "健身器材与户外装备"),
    ("玩具母婴 Toys & Baby", "益智玩具与母婴用品"),
]

BASE_PRODUCTS = [
    [("无线鼠标", "Wireless Mouse"), ("机械键盘", "Mechanical Keyboard"), ("蓝牙耳机", "Bluetooth Headset"),
     ("移动电源", "Power Bank"), ("显示器", "Monitor"), ("智能手表", "Smartwatch")],
    [("空气净化器", "Air Purifier"), ("电饭煲", "Rice Cooker"), ("吸尘器", "Vacuum Cleaner"),
     ("咖啡机", "Coffee Maker"), ("加湿器", "Humidifier"), ("电吹风", "Hair Dryer")],
    [("Python编程指南", "Python Programming Guide"), ("数据库系统概论", "Database Systems"),
     ("机器学习实战", "Machine Learning in Action"), ("深度学习入门", "Deep Learning Basics"),
     ("SQL必知必会", "SQL Crash Course"), ("数据可视化手册", "Data Visualization Handbook")],
    [("牛仔裤", "Jeans"), ("连帽卫衣", "Hoodie"), ("运动鞋", "Sneakers"),
     ("防晒衣", "UV Jacket"), ("棉质T恤", "Cotton T-Shirt"), ("双肩包", "Backpack")],
    [("保湿面霜", "Moisturizing Cream"), ("防晒霜", "Sunscreen"), ("洗面奶", "Facial Cleanser"),
     ("精华液", "Facial Serum"), ("沐浴露", "Body Wash"), ("洗发水", "Shampoo")],
    [("挂面", "Dried Noodles"), ("咖啡豆", "Coffee Beans"), ("混合坚果", "Mixed Nuts"),
     ("绿茶", "Green Tea"), ("巧克力礼盒", "Chocolate Gift Box"), ("天然蜂蜜", "Natural Honey")],
    [("瑜伽垫", "Yoga Mat"), ("可调哑铃", "Adjustable Dumbbell"), ("跳绳", "Jump Rope"),
     ("骑行头盔", "Bike Helmet"), ("露营帐篷", "Camping Tent"), ("羽毛球拍", "Badminton Racket")],
    [("积木套装", "Building Blocks"), ("遥控汽车", "Remote Control Car"), ("婴儿推车", "Baby Stroller"),
     ("益智拼图", "Educational Puzzle"), ("毛绒玩具", "Plush Toy"), ("儿童绘本", "Children's Picture Book")],
]
PRICE_RANGES = [(99, 8999), (199, 3999), (29, 199), (59, 999), (39, 599), (15, 299), (49, 2999), (39, 1299)]
ADJECTIVES = [("智能", "Smart"), ("便携", "Portable"), ("经典", "Classic"), ("豪华", "Deluxe"),
              ("迷你", "Mini"), ("旗舰", "Flagship")]

SIGNUP_START, SIGNUP_DAYS = date(2023, 1, 1), 900       # through ~mid-2025
ORDER_START, ORDER_DAYS = date(2024, 1, 1), 943          # through 2026-07-31
CREATED_AT_END = date(2023, 12, 31)


def _weighted(rng: random.Random, pairs: list[tuple[str, int]]) -> str:
    total = sum(w for _, w in pairs)
    r = rng.uniform(0, total)
    acc = 0
    for value, w in pairs:
        acc += w
        if r <= acc:
            return value
    return pairs[-1][0]


def _rand_date(rng: random.Random, start: date, span_days: int) -> str:
    return (start + timedelta(days=rng.randint(0, span_days))).isoformat()


def build_db(out_path: str | Path, seed: int = 42) -> Path:
    """Create (or overwrite) the sample database deterministically."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()

    rng = random.Random(seed)
    con = sqlite3.connect(out)
    try:
        con.execute("PRAGMA foreign_keys=ON")
        con.executescript(SCHEMA)

        # -- categories -----------------------------------------------------
        con.executemany(
            "INSERT INTO categories VALUES (?, ?, ?)",
            [(i + 1, name, desc) for i, (name, desc) in enumerate(CATEGORIES)],
        )

        # -- customers ------------------------------------------------------
        for cid in range(1, N_CUSTOMERS + 1):
            if rng.random() < 0.7:
                name = rng.choice(SURNAMES_ZH) + rng.choice(GIVEN_ZH)
                city = rng.choice(CITIES_ZH)
            else:
                name = f"{rng.choice(FIRST_EN)} {rng.choice(LAST_EN)}"
                city = rng.choice(CITIES_EN)
            con.execute(
                "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?)",
                (cid, name, f"user{cid}@example.com", city,
                 _rand_date(rng, SIGNUP_START, SIGNUP_DAYS),
                 _weighted(rng, SEGMENTS)),
            )

        # -- products -------------------------------------------------------
        pid = 0
        for cat_idx in range(N_CATEGORIES):
            lo, hi = PRICE_RANGES[cat_idx]
            bases = BASE_PRODUCTS[cat_idx]
            combos = [(a, b) for a in ADJECTIVES for b in bases]  # adj × noun, stable order
            take = N_PRODUCTS // N_CATEGORIES + (1 if cat_idx < N_PRODUCTS % N_CATEGORIES else 0)
            for j in range(take):
                pid += 1
                adj_zh, adj_en = combos[j % len(combos)][0]
                base_zh, base_en = combos[j % len(combos)][1]
                con.execute(
                    "INSERT INTO products VALUES (?, ?, ?, ?, ?, ?)",
                    (pid, f"{adj_zh}{base_zh} {adj_en} {base_en}", cat_idx + 1,
                     round(lo + (hi - lo) * (j / max(take - 1, 1)) * rng.uniform(0.85, 1.0), 2)
                     if hi > lo else float(lo),
                     rng.randint(0, 500),
                     _rand_date(rng, SIGNUP_START, (CREATED_AT_END - SIGNUP_START).days)),
                )
        prices = {r[0]: r[1] for r in con.execute("SELECT product_id, price FROM products")}

        # -- orders + items --------------------------------------------------
        oid = 0
        iid = 0
        for _ in range(N_ORDERS):
            oid += 1
            con.execute(
                "INSERT INTO orders (order_id, customer_id, order_date, status) VALUES (?, ?, ?, ?)",
                (oid, rng.randint(1, N_CUSTOMERS),
                 _rand_date(rng, ORDER_START, ORDER_DAYS),
                 _weighted(rng, STATUSES)),
            )
            n_items = rng.randint(1, 5)
            chosen = rng.sample(range(1, N_PRODUCTS + 1), n_items)
            for product_id in chosen:
                iid += 1
                con.execute(
                    "INSERT INTO order_items VALUES (?, ?, ?, ?, ?)",
                    (iid, oid, product_id, rng.randint(1, 3),
                     round(prices[product_id] * rng.uniform(0.85, 1.0), 2)),
                )

        # exact totals straight from the line items
        con.execute(
            """
            UPDATE orders SET total_amount =
                COALESCE((SELECT SUM(quantity * unit_price) FROM order_items
                          WHERE order_id = orders.order_id), 0)
            """
        )

        for stmt in (
            "CREATE INDEX idx_orders_customer ON orders(customer_id)",
            "CREATE INDEX idx_orders_date ON orders(order_date)",
            "CREATE INDEX idx_items_order ON order_items(order_id)",
            "CREATE INDEX idx_items_product ON order_items(product_id)",
        ):
            con.execute(stmt)
        con.commit()
    finally:
        con.close()
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the deterministic e-commerce sample DB.")
    parser.add_argument("--out", default="data/ecommerce.db", help="output .db path")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)
    path = build_db(args.out, seed=args.seed)
    con = sqlite3.connect(path)
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("customers", "categories", "products", "orders", "order_items")}
    con.close()
    print(f"built {path}: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
