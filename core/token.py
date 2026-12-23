# -*- coding: utf-8 -*-
"""
U校园 x-annotator-auth-token 生成器
===================================

U校园内容接口（ucontent.unipus.cn）除了常规的 ``Authorization`` 之外，还要求一个
``x-annotator-auth-token`` 头。它的本质是一枚 HS256 签名的 JWT，claims 里带 open_id。

算法来源：反编译的 UnipusHelperPro ``org.unipus.util.WebUtils#generateAuthToken``
（MIT 许可），此处用纯标准库复刻，不引入 PyJWT 依赖。

字段约定（与源码保持一致，注意 exp 用的是**毫秒**而不是 JWT 规范的秒）::

    open_id       : openId
    name          : ""
    email         : ""
    administrator : false
    exp           : 当前时间 + 365 天的毫秒时间戳
    iss           : "c4f772063dcfa98e9c50"
    aud           : "edx.unipus.cn"

header 固定为 ``{"typ": "JWT", "alg": "HS256"}``。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Dict

#: 从反编译源码中提取的签名密钥（HMAC-SHA256 的 key，UTF-8 字节）
AUTH_SECRET = "a824b379f126b8b7aa5e33dee83fb0a05aa7462c"

#: JWT 签发方 / 受众，与源码一致
ISS = "c4f772063dcfa98e9c50"
AUD = "edx.unipus.cn"

#: token 有效期（毫秒），源码约一年
_TOKEN_TTL_MS = 365 * 24 * 3600 * 1000


def b64url(raw: bytes) -> str:
    """标准库版 base64url（去掉 padding，符合 JWT 规范）。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    """base64url 解码，自动补 padding。"""
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _compact_json(obj: Dict[str, Any]) -> bytes:
    """JWT 段要求紧凑 JSON（无多余空格），键顺序保持插入顺序。"""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sign_jwt(claims: Dict[str, Any], secret: str = AUTH_SECRET) -> str:
    """把 claims 用 HS256 签名成 JWT 字符串。"""
    header = {"typ": "JWT", "alg": "HS256"}
    signing_input = b".".join((b64url(_compact_json(header)).encode("ascii"),
                               b64url(_compact_json(claims)).encode("ascii")))
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return signing_input.decode("ascii") + "." + b64url(signature)


def verify_jwt(token: str, secret: str = AUTH_SECRET) -> bool:
    """校验签名（自测用；不去校验 exp，因为业务上不关心）。"""
    try:
        head, body, sig = token.split(".")
    except ValueError:
        return False
    expected = hmac.new(secret.encode("utf-8"), f"{head}.{body}".encode("ascii"),
                        hashlib.sha256).digest()
    try:
        actual = b64url_decode(sig)
    except Exception:
        return False
    return hmac.compare_digest(expected, actual)


def decode_payload(token: str) -> Dict[str, Any]:
    """不校验签名地取出 payload（自测/排障用）。"""
    return json.loads(b64url_decode(token.split(".")[1]))


def generate_auth_token(open_id: str, now_ms: int | None = None) -> str:
    """生成 x-annotator-auth-token。

    :param open_id: 用户 openId；为空时按源码写入空串
    :param now_ms: 注入当前毫秒时间戳，方便测试
    """
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    claims = {
        "open_id": open_id or "",
        "name": "",
        "email": "",
        "administrator": False,
        "exp": now + _TOKEN_TTL_MS,
        "iss": ISS,
        "aud": AUD,
    }
    return sign_jwt(claims)