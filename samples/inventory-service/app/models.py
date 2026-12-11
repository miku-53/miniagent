"""库存服务的数据模型（示例项目，故意写得不规范）。"""

from datetime import datetime


class Product:
    def __init__(self, sku, name, price, stock=0):
        self.sku = sku
        self.name = name
        self.price = price          # 金额用 float 存
        self.stock = stock

    def __repr__(self):
        return f"<Product {self.sku} {self.name} {self.price}>"


class OrderItem:
    def __init__(self, sku, qty, price):
        self.sku = sku
        self.qty = qty
        self.price = price

    def subtotal(self):
        return self.price * self.qty


class Order:
    def __init__(self, order_id, items=[], created_at=None):
        self.order_id = order_id
        self.items = items                              # 可变默认参数
        self.created_at = created_at or datetime.now()  # 没带时区
        self.status = "created"

    def add(self, item):
        self.items.append(item)
        return self

    def __repr__(self):
        return f"<Order {self.order_id} items={len(self.items)}>"
