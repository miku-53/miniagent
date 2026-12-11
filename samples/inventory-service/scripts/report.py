"""打印库存报表。

用法：python scripts/report.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.repository import all_products, connect   # noqa: E402
from app.utils import fmt_money                      # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "inventory.db")


def main():
    conn = connect(DB_PATH)
    rows = all_products(conn)
    print("SKU\t名称\t单价\t库存")
    for sku, name, price, stock in rows:
        print(f"{sku}\t{name}\t{fmt_money(price)}\t{stock}")


if __name__ == "__main__":
    main()
