"""把 data/products.csv 导入数据库。

用法：python scripts/import_products.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.repository import connect          # noqa: E402
from app.utils import parse_price           # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV_PATH = os.path.join(ROOT, "data", "products.csv")
DB_PATH = os.path.join(ROOT, "inventory.db")


def read_rows(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        header = f.readline().strip().split(",")
        for line in f:
            line = line.strip()
            if not line:
                continue
            values = line.split(",")
            rows.append(dict(zip(header, values)))
    return rows


def main():
    rows = read_rows(CSV_PATH)
    conn = connect(DB_PATH)
    cur = conn.cursor()
    for row in rows:
        price = parse_price(row["price"])
        sql = (
            "INSERT INTO products (sku, name, price, stock) VALUES "
            "('" + row["sku"] + "', '" + row["name"] + "', " + str(price) + ", "
            + str(int(row["stock"])) + ")"
        )
        cur.execute(sql)
    conn.commit()
    print(f"导入完成：{len(rows)} 条")


if __name__ == "__main__":
    main()
