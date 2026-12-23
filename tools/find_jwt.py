# -*- coding: utf-8 -*-
"""从 Edge/Chrome 的 Local Storage leveldb 副本里找出 U校园 的 jwt。

用法：python tools\\find_jwt.py <leveldb目录>

只读本地副本，不做任何网络请求。输出会**隐藏签名**，只显示 payload 结构与来源键名。
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys

JWT_RE = re.compile(rb"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")


def b64d(seg: str) -> dict:
    pad = "=" * (-len(seg) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(seg + pad))
    except Exception:
        return {}


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python tools\\find_jwt.py <leveldb目录>")
        return 2
    folder = sys.argv[1]
    if not os.path.isdir(folder):
        print(f"目录不存在：{folder}")
        return 2

    results = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as handle:
            data = handle.read()
        for match in JWT_RE.finditer(data):
            token = match.group(0).decode("ascii", "replace")
            parts = token.split(".")
            if len(parts) != 3:
                continue
            header = b64d(parts[0])
            payload = b64d(parts[1])
            # 取匹配位置前后 160 字节，看看它属于哪个 origin / key
            start = max(0, match.start() - 160)
            context = data[start:match.start()].decode("latin1", "replace")
            context = "".join(ch if 32 <= ord(ch) < 127 else " " for ch in context)
            context = re.sub(r"\s+", " ", context).strip()
            results.append({
                "file": name,
                "offset": match.start(),
                "token": token,
                "alg": header.get("alg"),
                "claims": sorted(payload.keys()),
                "context": context[-120:],
            })

    if not results:
        print("没有找到 jwt")
        return 1

    print(f"共找到 {len(results)} 个 jwt\n")
    for index, item in enumerate(results, 1):
        print(f"[{index}] file={item['file']} offset={item['offset']} alg={item['alg']}")
        print(f"    claims: {', '.join(item['claims'])}")
        print(f"    上下文: {item['context']}")
        print(f"    片段  : {item['token'][:28]}...{item['token'][-8:]}")
        print()

    # 简单打分：含 open_id / sso / unipus 等特征的最可能是 U校园 的
    def score(item) -> int:
        keys = set(item["claims"])
        value = 0
        for key in ("open_id", "openId", "appUserId", "ssoId", "unipusCode", "school"):
            if key in keys:
                value += 5
        text = item["context"].lower()
        if "unipus" in text:
            value += 10
        if "jwt" in text or "token" in text:
            value += 2
        return value

    ranked = sorted(results, key=score, reverse=True)
    print("=" * 60)
    print("最可能的 U校园 jwt（按特征打分）：")
    best = ranked[0]
    print(f"  file={best['file']} offset={best['offset']} 得分={score(best)}")
    print(f"  claims: {', '.join(best['claims'])}")
    print(f"  上下文: {best['context']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())