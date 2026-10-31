"""口令哈希与登录令牌。

只依赖标准库：PBKDF2-HMAC-SHA256 做口令派生，随机令牌只把摘要落库，
因此数据库泄露也拿不到可直接使用的登录凭据。
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

PBKDF2_ITERATIONS = 240_000
TOKEN_BYTES = 32

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]+$")


class WeakCredentialError(ValueError):
    pass


def normalize_email(email: str) -> str:
    return email.strip().lower()


def validate_email(email: str) -> str:
    normalized = normalize_email(email)
    if not EMAIL_PATTERN.match(normalized) or len(normalized) > 190:
        raise WeakCredentialError("请填写有效的邮箱地址")
    return normalized


def validate_password(password: str) -> str:
    if len(password) < 8:
        raise WeakCredentialError("密码至少 8 位")
    if len(password) > 128:
        raise WeakCredentialError("密码不能超过 128 位")
    if password.isdigit() or password.isalpha():
        raise WeakCredentialError("密码需要同时包含字母和数字")
    return password


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt_hex = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PBKDF2_ITERATIONS
    )
    return salt_hex, digest.hex()


def verify_password(password: str, salt_hex: str, expected_hash: str) -> bool:
    try:
        _, candidate = hash_password(password, salt_hex)
    except ValueError:
        return False
    return hmac.compare_digest(candidate, expected_hash)


def generate_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
