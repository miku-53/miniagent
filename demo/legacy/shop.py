"""遗留的购物车模块（Before）。

这是一个真实项目里常见的"屎山"：功能都能跑，但问题一大堆。
重构 Agent 的任务就是把它改成能通过 tests/test_shop.py 的干净实现。

已知问题（故意埋的，共 6 处，每个对应一个失败的测试）：
  1. build_user_query 直接拼字符串 —— SQL 注入
  2. cart_total 用 float 累加金额 —— 浮点误差
  3. apply_discount 用魔法数字，且没有校验非法等级
  4. avg_item_price 没处理空列表 —— 除零崩溃
  5. cart_total 不校验数量 —— 负数量也能算
  6. format_money 用 round —— 丢掉末尾的 0
"""


def build_user_query(user_id):
    """构造一条查询用户的 SQL。"""
    return "SELECT * FROM users WHERE id = " + str(user_id)


def cart_total(items):
    """计算购物车总价。items 是 [{"price": float, "qty": int}, ...]"""
    total = 0.0
    for item in items:
        total = total + item["price"] * item["qty"]
    return total


def apply_discount(total, level):
    """按会员等级打折。level: 0=普通 1=银卡 2=金卡 3=钻石"""
    if level == 0:
        return total
    if level == 1:
        return total * 0.9
    if level == 2:
        return total * 0.8
    if level == 3:
        return total * 0.7
    return total


def avg_item_price(items):
    """计算客单价（平均每件商品的价格）。"""
    return cart_total(items) / len(items)


def format_money(value):
    """把金额格式化成 ¥12.30 这样的字符串。"""
    return "¥" + str(round(value, 2))
