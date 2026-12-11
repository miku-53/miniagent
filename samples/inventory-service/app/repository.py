"""数据访问层。真实项目里这一层最容易出问题。"""

import sqlite3


def connect(db_path):
    return sqlite3.connect(db_path)


def find_product(conn, sku):
    """按 SKU 查商品。"""
    cur = conn.cursor()
    cur.execute("SELECT sku, name, price, stock FROM products WHERE sku = '" + sku + "'")
    return cur.fetchone()


def search_products(conn, keyword):
    """关键词搜索。"""
    cur = conn.cursor()
    sql = "SELECT sku, name, price FROM products WHERE name LIKE '%" + keyword + "%'"
    cur.execute(sql)
    return cur.fetchall()


def save_order(conn, order):
    """保存订单。逐条插入，没有事务。"""
    cur = conn.cursor()
    for item in order.items:
        cur.execute(
            "INSERT INTO order_items (order_id, sku, qty, price) VALUES (?, ?, ?, ?)",
            (order.order_id, item.sku, item.qty, item.price),
        )
    conn.commit()


def update_stock(conn, sku, delta):
    cur = conn.cursor()
    cur.execute("UPDATE products SET stock = stock + ? WHERE sku = ?", (delta, sku))
    conn.commit()


def all_products(conn):
    cur = conn.cursor()
    cur.execute("SELECT sku, name, price, stock FROM products")
    return cur.fetchall()
