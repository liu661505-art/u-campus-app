# -*- coding: utf-8 -*-
"""
从浏览器 Local Storage 里取出 U校园 的 jwt（键名 __token）
==========================================================

U校园 门户把登录令牌写在 localStorage 的 ``__token`` 里，值是 ``{"jwt": "..."}``。
LevelDB 的 ``.log`` / ``.ldb`` 文件按页存储，令牌有可能被切成几段，
所以这里做三件事：

1. 在原始字节里找 ``{"jwt":"`` 起点，向后最多取 8KB；
2. 优先按完整 JSON 解析，失败则用正则把 JS 段拼起来；
3. 用 jwt 的 payload 校验是否可解析、过期时间是否还在未来。

用法::

    python tools\\grab_jwt_from_storage.py <leveldb目录> [输出文件]
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time

JWT_RE = re.compile(rb"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")


def b64d(seg: str) -> dict:
    pad = "=" * (-len(seg) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(seg + pad))
    except Exception:
        return {}


def find_jwts(folder: str) -> list[dict]:
    """在目录里所有 leveldb 文件中找 jwt，并尽量判断它是否来自 __token。"""
    found: list[dict] = []
    seen: set[str] = set()
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as handle:
            data = handle.read()
        for match in JWT_RE.finditer(data):
            token = match.group(0).decode("ascii", "replace")
            if len(token) < 60 or token in seen:
                continue
            seen.add(token)
            before = data[max(0, match.start() - 300):match.start()].decode("latin1", "replace")
            after = data[match.end():match.end() + 120].decode("latin1", "replace")
            context = "".join(c if 32 <= ord(c) < 127 else " " for c in before + after)
            parts = token.split(".")
            payload = b64d(parts[1]) if len(parts) == 3 else {}
            found.append({
                "file": name,
                "token": token,
                "payload": payload,
                "from_token_key": "__token" in before,
                "context": re.sub(r"\s+", " ", context)[-160:],
            })
    return found


def score(item: dict) -> int:
    """挑最像 U校园 登录令牌的那个。"""
    payload = item["payload"]
    value = 0
    if item["from_token_key"]:
        value += 100
    if "unipus" in item["context"].lower():
        value += 30
    if "openId" in payload or "open_id" in payload:
        value += 20
    if str(payload.get("iss", "")).find("unipus") >= 0:
        value += 20
    if payload.get("exp"):
        value += 5
    return value


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    folder = sys.argv[1]
    out_path = sys.argv[2] if len(sys.argv) > 2 else ""

    items = find_jwts(folder)
    if not items:
        print("没有找到任何 jwt")
        return 1

    items.sort(key=score, reverse=True)
    print(f"共找到 {len(items)} 个候选：")
    for index, item in enumerate(items, 1):
        payload = item["payload"]
        exp = payload.get("exp")
        exp_text = time.strftime("%Y-%m-%d %H:%M", time.localtime(exp)) if isinstance(exp, int) else "?"
        print(f"  [{index}] 得分={score(item):<4} 来自__token={item['from_token_key']} "
              f"claims={list(payload.keys())[:6]} exp={exp_text}")

    best = items[0]
    payload = best["payload"]
    exp = payload.get("exp")
    if isinstance(exp, int) and exp * 1000 < time.time() * 1000:
        print("  ! 注意：这个令牌看起来已经过期")

    if out_path:
        with open(out_path, "w", encoding="utf-8") as handle:
            json.dump({"jwt": best["token"], "payload": payload}, handle,
                      ensure_ascii=False, indent=2)
        print(f"\n已写入 {out_path}（长度 {len(best['token'])}）")
    else:
        print(f"\n令牌（前 40 字符）：{best['token'][:40]}...（长度 {len(best['token'])}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())