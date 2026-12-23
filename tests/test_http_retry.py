# -*- coding: utf-8 -*-
"""HTTP 5xx 重试回归测试（不联网）。运行：python tests\\test_http_retry.py"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.http as http_mod  # noqa: E402
from core.http import HttpClient  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  [OK]   {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        FAILED.append(name)


class FakeResp:
    def __init__(self, status: int, text: str = "", body=None, headers=None):
        self.status_code = status
        self.text = text
        self._body = body
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


class FakeSession:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        status = self.statuses[min(len(self.calls) - 1, len(self.statuses) - 1)]
        if status == 503:
            return FakeResp(503, "<html><body>503 Service Temporarily Unavailable</body></html>")
        return FakeResp(200, body={"code": 1, "value": {"ok": True}})


def test_retry() -> None:
    print("503 自动重试")
    sleeps: list[float] = []
    original_sleep = http_mod.time.sleep
    http_mod.time.sleep = lambda seconds: sleeps.append(float(seconds))
    try:
        hc = HttpClient(timeout=1, retry=2, rate_limiter=http_mod.RateLimiter(max_calls=1000))
        fake = FakeSession([503, 503, 200])
        hc.session = fake
        result = hc.get_json("https://ucontent.unipus.cn/course/api/v3/answer/x/y/default")
        check("两次 503 后成功拿到 JSON", result.get("code") == 1, str(result))
        check("总共请求 3 次", len(fake.calls) == 3, str(len(fake.calls)))
        check("退避 2s / 4s", sleeps == [2.0, 4.0], str(sleeps))

        print("持续 503 给出可读错误")
        hc2 = HttpClient(timeout=1, retry=1, rate_limiter=http_mod.RateLimiter(max_calls=1000))
        hc2.session = FakeSession([503, 503])
        try:
            hc2.get_json("https://ucontent.unipus.cn/course/api/v3/answer/x/y/default")
            check("持续 503 抛错", False)
        except RuntimeError as exc:
            message = str(exc)
            check("错误含 HTTP 503", "503" in message, message)
            check("错误含接口路径", "/course/api/v3/answer/" in message, message)
            check("HTML 被压成一行", "\n" not in message, message)
    finally:
        http_mod.time.sleep = original_sleep


if __name__ == "__main__":
    test_retry()
    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：{', '.join(FAILED)}")
        sys.exit(1)
    print("全部通过")