# -*- coding: utf-8 -*-
"""真实接口连通性探针（用假账号，只验证请求格式与响应解析，不会登录成功）。"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.api import UnipusAPI, UnipusError  # noqa: E402
from core.http import HOST_SSO, endpoint  # noqa: E402


def main() -> int:
    api = UnipusAPI(timeout=20, retry=0, max_submit_per_minute=100)
    url = endpoint(HOST_SSO, "sso/0.1/sso/login")
    print(f"POST {url}")
    body = {
        "username": "13800000000",
        "password": "definitely-wrong-password",
        "remember": True,
        "agreement": True,
        "service": "https://uai.unipus.cn/home",
    }
    try:
        response = api.http.post(url, json_body=body)
    except Exception as exc:  # noqa: BLE001
        print(f"网络层失败：{exc}")
        return 1

    print(f"HTTP {response.status_code}")
    print(f"Content-Type: {response.headers.get('Content-Type')}")
    text = response.text or ""
    print("响应前 400 字符：")
    print(text[:400])

    try:
        payload = json.loads(text)
    except ValueError:
        print("\n⚠ 返回的不是 JSON —— 可能被 WAF/网关拦截")
        return 1

    print("\n解析结果：")
    print(f"  code    = {payload.get('code')!r}")
    print(f"  msg     = {payload.get('msg')!r}")
    print(f"  success = {payload.get('success')!r}")
    value = payload.get("value")
    if isinstance(value, dict):
        print(f"  value 键 = {list(value.keys())}")

    # 用我们的解析逻辑走一遍，确认报错信息是否友好
    try:
        api.login("13800000000", "definitely-wrong-password")
        print("\n⚠ 假账号竟然登录成功？这不可能。")
        return 1
    except UnipusError as exc:
        print(f"\n解析出的错误提示：{exc}")
        ok = "登录失败" in str(exc)
        print("提示信息可读" if ok else "⚠ 提示信息不够友好，需要调整解析")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
