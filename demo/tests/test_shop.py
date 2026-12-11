"""购物车模块的测试 —— 这份文件就是"需求说明书"。

**重要：这些测试是甲方给的验收标准，重构时一行都不能改。**
允许改的只有 legacy/shop.py。

接口契约（重构后必须保持不变）：
  - build_user_query(user_id) 返回拼接好的 SQL 字符串，非整数入参必须抛 ValueError
  - cart_total(items)         返回总价，空列表返回 0，金额不能有浮点误差
  - apply_discount(total, level) 返回打折后金额，非法等级抛 ValueError
  - avg_item_price(items)     返回客单价，空列表抛 ValueError
  - format_money(value)       返回形如 ¥12.30 的字符串
"""

import unittest

from legacy.shop import (
    apply_discount,
    avg_item_price,
    build_user_query,
    cart_total,
    format_money,
)


class TestBuildUserQuery(unittest.TestCase):
    def test_normal_id(self):
        """正常的整数 id 应该照常拼进 SQL。"""
        self.assertEqual(build_user_query(42), "SELECT * FROM users WHERE id = 42")

    def test_rejects_injection(self):
        """非整数入参必须拒绝 —— 否则就是 SQL 注入。"""
        with self.assertRaises(ValueError):
            build_user_query("1 OR 1=1")


class TestCartTotal(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(cart_total([]), 0)

    def test_two_items(self):
        self.assertEqual(cart_total([{"price": 10, "qty": 2}, {"price": 5, "qty": 1}]), 25)

    def test_no_float_error(self):
        """0.1 + 0.2 用 float 会算成 0.30000000000000004，必须精确等于 0.3。

        这里用 float(...) 转一下，是为了让重构后返回 Decimal 或 float 都能通过，
        只要数值是对的就行。
        """
        total = cart_total([{"price": 0.1, "qty": 1}, {"price": 0.2, "qty": 1}])
        self.assertEqual(float(total), 0.3)

    def test_rejects_negative_qty(self):
        """数量为负没有业务意义，必须拒绝而不是照算。"""
        with self.assertRaises(ValueError):
            cart_total([{"price": 10, "qty": -1}])


class TestDiscount(unittest.TestCase):
    def test_level1(self):
        self.assertEqual(apply_discount(200, 1), 180)

    def test_rejects_bad_level(self):
        """等级只允许 0~3，传 9 应该报错，而不是默默不打折。"""
        with self.assertRaises(ValueError):
            apply_discount(100, 9)


class TestAvgPrice(unittest.TestCase):
    def test_empty_raises(self):
        """空购物车算客单价应该报 ValueError，而不是 ZeroDivisionError。"""
        with self.assertRaises(ValueError):
            avg_item_price([])

    def test_format_money(self):
        self.assertEqual(format_money(12.3), "¥12.30")


if __name__ == "__main__":
    unittest.main(verbosity=2)
