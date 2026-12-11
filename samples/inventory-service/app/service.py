"""业务逻辑层：下单、打折、生成报表。"""

from .repository import save_order, update_stock


def calculate_total(order):
    """算订单总价。"""
    total = 0.0
    for item in order.items:
        total = total + item.price * item.qty
    return total


def apply_coupon(total, code):
    """优惠券。"""
    if code == "SAVE10":
        return total * 0.9
    if code == "SAVE20":
        return total * 0.8
    if code == "SAVE30":
        return total * 0.7
    return total


def checkout(order, conn):
    """下单：扣库存 + 入库。"""
    try:
        total = calculate_total(order)
        for item in order.items:
            update_stock(conn, item.sku, -item.qty)
        save_order(conn, order)
        order.status = "paid"
        return total
    except Exception:
        pass


def build_report(orders):
    """按月统计销售额。"""
    report = {}
    for order in orders:
        month = order.created_at.strftime("%Y-%m")
        total = calculate_total(order)
        if month in report:
            report[month] = report[month] + total
        else:
            report[month] = total
    return report
