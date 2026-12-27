"""评测题集：固定的问题与期望结果，供评测脚本与自动化测试共用。

``RETRIEVAL_QUESTIONS`` 用于检索质量评测（Hit@k）。
"""

from __future__ import annotations

# (查询, 期望命中的文件, 期望命中的符号名或 None)
# 查询故意混用“直接给标识符”和“用自然语言描述”两种问法，后者是真实使用中的常态
RETRIEVAL_QUESTIONS: list[tuple[str, str, str | None]] = [
    ("login", "shop/auth.py", "login"),
    ("logout", "shop/auth.py", "logout"),
    ("hash_password", "shop/auth.py", "hash_password"),
    ("password hashing", "shop/auth.py", "hash_password"),
    ("where is the password hashed", "shop/auth.py", "hash_password"),
    ("add_item", "shop/cart.py", "add_item"),
    ("how to add an item to the cart", "shop/cart.py", "add_item"),
    ("remove_item", "shop/cart.py", "remove_item"),
    ("cancel_order", "shop/orders.py", "cancel_order"),
    ("cancel an order", "shop/orders.py", "cancel_order"),
    ("OrderStatus", "shop/orders.py", "OrderStatus"),
    ("refund", "shop/payments.py", "refund"),
    ("how to refund a payment", "shop/payments.py", "refund"),
    ("PaymentGateway charge", "shop/payments.py", "charge"),
    ("allowed upload extensions", "shop/uploads.py", None),
    ("upload file validation", "shop/uploads.py", None),
    ("slugify", "shop/utils.py", "slugify"),
    ("parse_date", "shop/utils.py", "parse_date"),
    ("parse a date string", "shop/utils.py", "parse_date"),
    ("register_user", "shop/users.py", "register_user"),
    ("user registration", "shop/users.py", "register_user"),
]

TOP_K = 5


def hit_rank(results: list[dict], path: str, name: str | None) -> int | None:
    """期望结果在列表中的名次（从 1 开始），没有出现则返回 None。"""
    for rank, result in enumerate(results, start=1):
        if result["rel_path"] == path and (name is None or result["name"] == name):
            return rank
    return None


def hit_counts(ranks: list[int | None]) -> dict[int, int]:
    """Hit@1 / Hit@3 / Hit@5 的命中数。"""
    return {k: sum(1 for r in ranks if r is not None and r <= k) for k in (1, 3, 5)}
