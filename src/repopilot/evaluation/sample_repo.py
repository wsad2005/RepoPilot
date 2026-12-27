"""示例仓库：一个内容固定的小型商城后端。

检索评测、Agent 工具调用评测、演示数据与自动化测试都基于它，因此这里的内容一旦改动，
依赖它的测试预期与评测基线也要同步调整。
"""

from __future__ import annotations

from pathlib import Path

SAMPLE_FILES: dict[str, str] = {
    "shop/__init__.py": "",
    "shop/auth.py": '''"""用户认证：登录、登出与密码哈希。"""

import hashlib
import hmac

from shop.users import get_user_by_name

SESSION_COOKIE = "shop_session"


def hash_password(password: str, salt: str) -> str:
    """用 SHA-256 加盐哈希密码。"""
    return hashlib.sha256((password + salt).encode()).hexdigest()


def login(username: str, password: str) -> str | None:
    """校验用户名与密码，成功则返回会话令牌。"""
    user = get_user_by_name(username)
    if user is None:
        return None
    if hmac.compare_digest(hash_password(password, user.salt), user.password_hash):
        return create_session_token(user.id)
    return None


def logout(token: str) -> bool:
    """使会话令牌失效。"""
    return revoke_session_token(token)


def create_session_token(user_id: int) -> str:
    return f"token-{user_id}"
''',
    "shop/users.py": """from dataclasses import dataclass


@dataclass
class User:
    id: int
    username: str
    password_hash: str
    salt: str


_USERS = {}


def get_user_by_name(username: str):
    return _USERS.get(username)


def register_user(username: str, password_hash: str, salt: str) -> User:
    user = User(id=len(_USERS) + 1, username=username, password_hash=password_hash, salt=salt)
    _USERS[username] = user
    return user
""",
    "shop/cart.py": """class CartItem:
    def __init__(self, product_id: int, quantity: int):
        self.product_id = product_id
        self.quantity = quantity


class Cart:
    def __init__(self):
        self.items = []

    def add_item(self, product_id: int, quantity: int = 1):
        self.items.append(CartItem(product_id, quantity))

    def remove_item(self, product_id: int):
        self.items = [i for i in self.items if i.product_id != product_id]

    def total(self, prices):
        return sum(prices[i.product_id] * i.quantity for i in self.items)
""",
    "shop/orders.py": """from enum import Enum


class OrderStatus(Enum):
    PENDING = "pending"
    PAID = "paid"
    CANCELLED = "cancelled"


class Order:
    def __init__(self, order_id: int, amount: int):
        self.order_id = order_id
        self.amount = amount
        self.status = OrderStatus.PENDING

    def create_order(self, cart):
        self.amount = cart.total({})
        return self

    def cancel_order(self):
        self.status = OrderStatus.CANCELLED
""",
    "shop/payments.py": """import httpx

PAYMENT_API_URL = "https://pay.example.com"


class PaymentGateway:
    def charge(self, order_id: int, amount: int) -> bool:
        return self._send_request("charge", order_id, amount)

    def refund(self, order_id: int, amount: int) -> bool:
        return self._send_request("refund", order_id, amount)

    def _send_request(self, action: str, order_id: int, amount: int) -> bool:
        response = httpx.post(PAYMENT_API_URL, json={"action": action, "order_id": order_id})
        return response.status_code == 200
""",
    "shop/uploads.py": """import os
import pathlib

ALLOWED_EXTENSIONS = {".png", ".jpg", ".pdf"}
UPLOAD_DIR = pathlib.Path("uploads")


def _allowed_file(filename: str) -> bool:
    return pathlib.Path(filename).suffix.lower() in ALLOWED_EXTENSIONS


def save_upload(filename: str, data: bytes) -> str:
    if not _allowed_file(filename):
        raise ValueError(f"不支持的文件类型: {filename}")
    target = UPLOAD_DIR / os.path.basename(filename)
    target.write_bytes(data)
    return str(target)
""",
    "shop/utils.py": """import datetime
import re


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def parse_date(value: str) -> datetime.date:
    return datetime.date.fromisoformat(value)
""",
    "README.md": """# 商城示例

一个用于测试的小型商城后端。

## 功能

- 用户登录与登出：见 shop/auth.py
- 购物车与下单
- 支付与退款
- 文件上传
""",
    "config.yaml": "debug: true\nmax_upload_mb: 10\n",
}


# 仓库里附带的 pytest 用例：让 Agent 的 run_pytest 在演示仓库中有东西可跑
SAMPLE_TEST_FILES: dict[str, str] = {
    "tests/test_utils.py": """from shop.utils import parse_date


def test_parse_date():
    assert parse_date("2026-01-02").isoformat() == "2026-01-02"
""",
}


def write_sample_repo(root: Path, *, with_tests: bool = False) -> Path:
    """把示例文件写入 ``root``（已存在的文件会被覆盖），返回仓库根目录。

    统一用 LF 换行写入，保证不同平台上的内容哈希一致。
    """
    files = dict(SAMPLE_FILES)
    if with_tests:
        files.update(SAMPLE_TEST_FILES)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    return root
