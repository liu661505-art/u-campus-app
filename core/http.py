# -*- coding: utf-8 -*-
"""
HTTP 传输层
===========

把"发请求"这件事收拢到一处，统一处理：

* 三个 host 的基地址（``uai`` / ``sso`` / ``ucontent``）
* 统一的 User-Agent、超时、重试、可选代理
* **滑动窗口限速**：U校园对提交频率敏感，超过 5 次/分钟会被要求休息两分钟
* Cookie 持久化：登录态可以存盘，下次免密码
* 401 自动补 ``Bearer `` 前缀重试（源码里踩过的坑，这里直接内置）
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, Dict, Iterable, Optional
from urllib.parse import urljoin, urlsplit

import requests

from .logbus import BUS

SCHEME = os.environ.get("UNIPUS_SCHEME", "https")
#: 三个域名都可以用环境变量覆盖，方便本地 mock 服务器跑端到端测试
HOST_MAIN = os.environ.get("UNIPUS_HOST_MAIN", "uai.unipus.cn")          # 业务 API
HOST_SSO = os.environ.get("UNIPUS_HOST_SSO", "sso.unipus.cn")            # 单点登录
HOST_CONTENT = os.environ.get("UNIPUS_HOST_CONTENT", "ucontent.unipus.cn")  # 课程内容

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)


def build_url(host: str, path: str) -> str:
    """拼出完整 URL，容忍 path 前后的多余斜杠。"""
    return f"{SCHEME}://{host}/{path.lstrip('/')}"


def _short_path(url: str) -> str:
    try:
        return urlsplit(url).path
    except Exception:
        return str(url)[:100]


def _compact(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


class RateLimiter:
    """滑动窗口限速器：窗口内最多 n 次。"""

    def __init__(self, max_calls: int = 5, window_seconds: float = 60.0):
        self.max_calls = max(1, int(max_calls))
        self.window = float(window_seconds)
        self._stamps: list[float] = []
        self._lock = threading.Lock()

    def acquire(self, stop_event: Optional[threading.Event] = None) -> bool:
        """阻塞直到拿到配额；返回 False 表示期间被要求停止。"""
        while True:
            with self._lock:
                now = time.monotonic()
                self._stamps = [t for t in self._stamps if now - t < self.window]
                if len(self._stamps) < self.max_calls:
                    self._stamps.append(now)
                    return True
                wait = self.window - (now - self._stamps[0]) + 0.05
            if stop_event is not None:
                if stop_event.wait(wait):
                    return False
            else:
                time.sleep(wait)


class HttpClient:
    """对 ``requests.Session`` 的封装。"""

    def __init__(
        self,
        timeout: float = 20.0,
        retry: int = 2,
        proxy: str = "",
        rate_limiter: Optional[RateLimiter] = None,
    ) -> None:
        self.session = requests.Session()
        self.timeout = float(timeout)
        self.retry = max(0, int(retry))
        self.rate_limiter = rate_limiter or RateLimiter()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Connection": "keep-alive",
        })
        if proxy:
            self.session.proxies.update({"http": proxy, "https": proxy})
            BUS.info(f"已启用代理：{proxy}")

    # ------------------------------------------------------------------ 基础
    @property
    def cookies(self) -> requests.cookies.RequestsCookieJar:
        return self.session.cookies

    def set_authorization(self, jwt: Optional[str]) -> None:
        """业务接口都带 Authorization；内容接口另需 x-annotator-auth-token。"""
        if jwt:
            self.session.headers["Authorization"] = jwt
        else:
            self.session.headers.pop("Authorization", None)

    def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: Optional[Any] = None,
        headers: Optional[Dict[str, str]] = None,
        stop_event: Optional[threading.Event] = None,
        allow_401_retry: bool = True,
    ) -> requests.Response:
        last_error: Optional[Exception] = None
        transient_status = {429, 500, 502, 503, 504}
        for attempt in range(self.retry + 1):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("已停止")
            try:
                response = self.session.request(
                    method,
                    url,
                    json=json_body,
                    headers=headers,
                    timeout=self.timeout,
                )
                # 源码里踩过的坑：某些环境下必须先不带前缀，401 之后再加 "Bearer "
                if response.status_code == 401 and allow_401_retry:
                    auth = headers.get("Authorization") if headers else self.session.headers.get("Authorization")
                    if auth and not str(auth).startswith("Bearer "):
                        retry_headers = dict(headers or {})
                        retry_headers["Authorization"] = f"Bearer {auth}"
                        BUS.debug("收到 401，改用 Bearer 前缀重试")
                        return self.session.request(
                            method, url, json=json_body, headers=retry_headers, timeout=self.timeout
                        )
                # 网关/上游短暂故障（openresty 503、502 等）：原实现会直接把
                # HTML 当 JSON 解析然后抛致命错误，导致整轮刷课中止。这里自动重试。
                if response.status_code in transient_status and attempt < self.retry:
                    delay = self._retry_delay(response, attempt)
                    BUS.warn(
                        f"服务器暂时不可用（HTTP {response.status_code}），"
                        f"{delay:.1f}s 后重试（{attempt + 1}/{self.retry}）"
                    )
                    if stop_event is not None:
                        if stop_event.wait(delay):
                            raise RuntimeError("已停止")
                    else:
                        time.sleep(delay)
                    last_error = RuntimeError(f"HTTP {response.status_code}")
                    continue
                return response
            except requests.RequestException as exc:
                last_error = exc
                if attempt < self.retry:
                    delay = 1.5 * (attempt + 1)
                    BUS.warn(f"网络异常（{exc.__class__.__name__}），{delay:.1f}s 后重试")
                    if stop_event is not None:
                        if stop_event.wait(delay):
                            raise RuntimeError("已停止")
                    else:
                        time.sleep(delay)
        raise RuntimeError(f"请求失败：{url}（{last_error}）")

    @staticmethod
    def _retry_delay(response: requests.Response, attempt: int) -> float:
        """优先听 Retry-After，否则 2s / 4s / 8s 指数退避。"""
        header = response.headers.get("Retry-After") if response is not None else None
        if header:
            try:
                return max(0.5, min(30.0, float(header)))
            except (TypeError, ValueError):
                pass
        return 2.0 * (2 ** attempt)

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        return self._request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> requests.Response:
        return self._request("POST", url, **kwargs)

    # ------------------------------------------------------------------ 便捷
    def get_json(self, url: str, **kwargs: Any) -> Any:
        response = self.get(url, **kwargs)
        try:
            return response.json()
        except ValueError:
            raise RuntimeError(
                f"返回的不是 JSON（HTTP {response.status_code}，{_short_path(url)}）："
                f"{_compact(response.text)[:200]}")

    def post_json(self, url: str, json_body: Any, **kwargs: Any) -> Any:
        response = self.post(url, json_body=json_body, **kwargs)
        try:
            return response.json()
        except ValueError:
            raise RuntimeError(
                f"返回的不是 JSON（HTTP {response.status_code}，{_short_path(url)}）："
                f"{_compact(response.text)[:200]}")

    # ----------------------------------------------------------- Cookie 存盘
    def export_cookies(self) -> list:
        return [
            {
                "name": c.name,
                "value": c.value,
                "domain": c.domain,
                "path": c.path,
                "secure": c.secure,
            }
            for c in self.session.cookies
        ]

    def import_cookies(self, cookies: Iterable[Dict[str, Any]]) -> int:
        count = 0
        for item in cookies or []:
            try:
                self.session.cookies.set(
                    item.get("name", ""),
                    item.get("value", ""),
                    domain=item.get("domain") or None,
                    path=item.get("path") or "/",
                )
                count += 1
            except Exception:
                continue
        return count

    def save_cookies(self, path: str) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(self.export_cookies(), handle, ensure_ascii=False, indent=2)

    def load_cookies(self, path: str) -> int:
        if not os.path.exists(path):
            return 0
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return self.import_cookies(json.load(handle))
        except (OSError, ValueError):
            return 0


def endpoint(host: str, *segments: str) -> str:
    """按 host + 路径段拼 URL，自动 URL 编码做不了的就交给 requests。"""
    path = "/".join(str(s).strip("/") for s in segments if str(s) != "")
    return urljoin(f"{SCHEME}://{host}/", path)


def parse_cookie_header(text: str) -> list[Dict[str, str]]:
    """把浏览器里复制的 ``Cookie: a=1; b=2`` 解析成 cookie 列表。

    容忍带 ``Cookie:`` 前缀、换行、以及通过 DevTools"复制为 cURL"时混进来的
    多余字符，尽量把能认出来的 name=value 都捞出来。
    """
    if not text:
        return []
    cleaned = text.strip()
    if cleaned.lower().startswith("cookie:"):
        cleaned = cleaned.split(":", 1)[1]
    # 换行、制表符都当分隔符
    cleaned = cleaned.replace("\r", ";").replace("\n", ";").replace("\t", " ")
    cookies: List[Dict[str, str]] = []
    seen = set()
    for chunk in cleaned.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name, value = name.strip(), value.strip().strip('"')
        if not name or name in seen:
            continue
        seen.add(name)
        cookies.append({
            "name": name,
            "value": value,
            "domain": ".unipus.cn",
            "path": "/",
            "secure": True,
        })
    return cookies


#: 形如 xxx.yyy.zzz 的 JWT
_JWT_RE = re.compile(r"[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")


def parse_login_payload(text: str) -> Dict[str, Any]:
    """解析用户从浏览器复制过来的登录态，尽量把能用的都捞出来。

    支持：

    * ``a=1; b=2`` 形式的 Cookie 整行（可带 ``Cookie:`` 前缀）
    * ``Bearer eyJxxx...`` 或裸 JWT（业务接口要的就是它）
    * ``Authorization: Bearer eyJ...`` 整行
    * EditThisCookie 导出的 JSON 数组
    * ``{"jwt": "...", "cookies": {...}}`` 形式的 JSON 对象

    返回 ``{"cookies": [...], "jwt": "..." | None}``。
    """
    result: Dict[str, Any] = {"cookies": [], "jwt": None}
    raw = (text or "").strip()
    if not raw:
        return result

    # ---- cURL（DevTools 右键 -> Copy as cURL）----
    # 一条 curl 命令里同时带着 Cookie 和 Authorization，粘一次就够
    if raw[:400].lower().lstrip().startswith("curl") or "curl " in raw[:200].lower():
        curl = _parse_curl(raw)
        if curl["cookies"] or curl["jwt"]:
            return curl

    # ---- JSON ----
    if raw[0] in "[{":
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, list):
            result["cookies"] = [
                {
                    "name": str(item.get("name")),
                    "value": str(item.get("value", "")),
                    "domain": item.get("domain") or ".unipus.cn",
                    "path": item.get("path") or "/",
                    "secure": True,
                }
                for item in data
                if isinstance(item, dict) and item.get("name")
            ]
            return result
        if isinstance(data, dict):
            for key in ("jwt", "token", "access_token", "authorization"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    result["jwt"] = _clean_jwt(value)
                    break
            cookies = data.get("cookies")
            if isinstance(cookies, dict):
                result["cookies"] = _cookie_dict_to_list(cookies)
            elif isinstance(cookies, list):
                result["cookies"] = [
                    {
                        "name": str(item.get("name")),
                        "value": str(item.get("value", "")),
                        "domain": item.get("domain") or ".unipus.cn",
                        "path": item.get("path") or "/",
                        "secure": True,
                    }
                    for item in cookies
                    if isinstance(item, dict) and item.get("name")
                ]
            else:
                # 退化成 {"name": "value"} 的普通映射
                result["cookies"] = _cookie_dict_to_list(data)
            return result

    # ---- 纯文本 ----
    # 1) 先把 Authorization 行里的 JWT 抠出来
    bearer = re.search(r"Bearer\s+([A-Za-z0-9_\-\.]+)", raw, re.IGNORECASE)
    if bearer:
        result["jwt"] = _clean_jwt(bearer.group(1))
        raw = raw.replace(bearer.group(0), "")
    else:
        match = _JWT_RE.search(raw)
        if match:
            result["jwt"] = _clean_jwt(match.group(0))
            raw = raw.replace(match.group(0), "")

    # 2) 剩下的按 Cookie 解析
    result["cookies"] = parse_cookie_header(raw)
    return result


def _clean_jwt(value: str) -> str:
    """去掉 ``Bearer`` 前缀与引号。"""
    text = (value or "").strip().strip('"').strip("'")
    if text.lower().startswith("bearer "):
        text = text[7:].strip()
    return text


def _cookie_dict_to_list(mapping: Dict[str, Any]) -> list[Dict[str, str]]:
    return [
        {
            "name": str(name),
            "value": str(value),
            "domain": ".unipus.cn",
            "path": "/",
            "secure": True,
        }
        for name, value in mapping.items()
        if name and not isinstance(value, (dict, list))
    ]


def _parse_curl(text: str) -> Dict[str, Any]:
    """从 DevTools 复制的 cURL 命令里取出 Cookie 与 Authorization。

    兼容 Windows 版本（``^`` 续行、双引号）和 bash 版本（``\\`` 续行、单引号）。
    """
    result: Dict[str, Any] = {"cookies": [], "jwt": None}
    cleaned = text.replace("^\n", " ").replace("^\r\n", " ").replace("\\\n", " ")

    def grab(pattern: str) -> list[str]:
        values = [m.group(1) for m in re.finditer(pattern + r"\s+['\"]([^'\"]*)['\"]", cleaned)]
        return values

    headers: list[str] = []
    for group in (r"(?:-H|--header)", r"(?:-b|--cookie)"):
        headers.extend(grab(group))
    # 也可能是 -H "name: value" 之外的形式，兜底再扫一遍
    headers.extend(re.findall(r"-H\s+([^-\s][^\n]*?)(?=\s+-[A-Za-z]|$)", cleaned))

    for header in headers:
        header = header.strip().strip("'\"")
        if not header:
            continue
        if ":" in header:
            name, value = header.split(":", 1)
        else:
            # -b 的形式直接就是 cookie 串
            name, value = "cookie", header
        name = name.strip().lower()
        value = value.strip()
        if name == "cookie" and value:
            result["cookies"] = parse_cookie_header(value)
        elif name == "authorization" and value:
            result["jwt"] = _clean_jwt(value)
    return result
