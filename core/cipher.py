# -*- coding: utf-8 -*-
"""
答案密文解密
============

U校园答案接口返回的是::

    {"code": 0, "data": "unipus.<hex密文>", "k": "<8 位密钥片段>"}

密钥规则（来自反编译源码 ``StringProcesser.decrypt``）：``"1a2b3c4d" + k`` 作为
AES 密钥，模式 **AES/ECB/NoPadding**，明文尾部用 0x00 补齐，需要手动去掉。

这里额外做了两件源码没做的事：

1. k 长度异常时给出明确错误（密钥长度不合法的 AES 会直接抛异常，提示很难懂）；
2. 明文可能是 JSON，也可能是被截断的 JSON —— 提供一个"尽量解析"的辅助函数。
"""

from __future__ import annotations

import json
from typing import Any, Optional

from .aes import decrypt_ecb

PREFIX = "unipus."
KEY_PREFIX = "1a2b3c4d"


def hex_to_bytes(text: str) -> bytes:
    if len(text) % 2 != 0:
        text = text[:-1]
    return bytes.fromhex(text)


def decrypt(data_with_prefix: str, k: str) -> str:
    """把 ``unipus.<hex>`` 解成明文；不是该前缀的输入原样返回（与源码一致）。"""
    if not data_with_prefix or not data_with_prefix.startswith(PREFIX):
        return data_with_prefix or ""
    if not k:
        raise ValueError("答案解密失败：服务端没有返回 k")
    key = (KEY_PREFIX + k).encode("utf-8")
    if len(key) not in (16, 24, 32):
        raise ValueError(f"答案解密失败：密钥长度 {len(key)} 不合法（k={k!r}）")
    cipher = hex_to_bytes(data_with_prefix[len(PREFIX):])
    plain = decrypt_ecb(cipher, key)
    return plain.rstrip(b"\x00").decode("utf-8", errors="replace")


def try_parse_json(text: str) -> Optional[Any]:
    """尽力解析（答案串偶尔带尾随脏字符）。"""
    if not text:
        return None
    candidates = [text, text.rstrip(), text[:text.rfind("}") + 1] if "}" in text else text]
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except (ValueError, TypeError):
            continue
    return None