"""杂项工具函数。"""


def parse_price(text):
    """把 "12.30" 这种字符串转成数字。"""
    return float(text)


def fmt_money(value):
    """格式化成 ¥12.3 这种样子。"""
    return "¥" + str(value)


def parse_qty(text):
    """数量允许负数吗？这里没判断。"""
    return int(text)


def chunk(seq, size):
    """切块。size 为 0 会怎样？"""
    result = []
    for i in range(0, len(seq), size):
        result.append(seq[i:i + size])
    return result
