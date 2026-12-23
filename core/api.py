# -*- coding: utf-8 -*-
"""
U校园 协议客户端
================

把反编译源码里散落的 13 个接口收拢成一个类，只暴露业务语义方法。
所有方法失败都抛 :class:`UnipusError`，由上层决定"重试 / 跳过 / 暂停"。

接口清单（host 已写在方法注释里）：

============================  ================================================
方法                          用途
============================  ================================================
login                         SSO 登录，拿 jwt
user_info                     用户信息（ssoId / appUserId / openId）
course_list                   我的课程与课程资源
course_resource_info          课程资源详情（拿 courseInstanceId / strategyId）
required_part                 必修任务清单（单元 -> taskId 列表）
all_tasks                     课程完整任务树（CourseDetail）
task_time_info                每个任务的开放时间段 / 必修标记
total_and_unit_situation      总进度 + 单元进度
unit_task_situation           单元内任务完成度
task_info                     单个任务的题目信息（交卷后校验得分）
answer                        平台给的答案（密文 + 密钥片段）
submit                        交卷 / 上报学习
============================  ================================================
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from . import cipher
from .http import (
    HOST_CONTENT,
    HOST_MAIN,
    HOST_SSO,
    HttpClient,
    RateLimiter,
    USER_AGENT,
    endpoint,
)
from .logbus import BUS
from .token import generate_auth_token


class UnipusError(RuntimeError):
    """业务异常：带一个给用户看的中文原因。"""

    def __init__(self, message: str, *, code: Optional[int] = None, payload: Any = None):
        super().__init__(message)
        self.code = code
        self.payload = payload


def _norm_code(value: Any) -> Optional[int]:
    """平台的 code 有时是 int、有时是字符串（"2012"），统一成 int 再比较。"""
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# 数据模型
# --------------------------------------------------------------------------- #
@dataclass
class CourseResource:
    """一门具体教材（课程资源）。"""

    id: int
    name: str
    resource_id: str
    instance_id: str
    strategy_id: int
    finish_points: int = 0
    total_points: int = 0

    @property
    def progress_text(self) -> str:
        if not self.total_points:
            return "进度未知"
        pct = round(self.finish_points * 100 / self.total_points, 1)
        return f"{self.finish_points}/{self.total_points}（{pct}%）"


@dataclass
class Course:
    """课程（一个课程下可能有多个教材资源）。"""

    id: int
    name: str
    class_name: str = ""
    term: str = ""
    resources: List[CourseResource] = field(default_factory=list)


@dataclass
class User:
    sso_id: str = ""
    app_user_id: str = ""
    open_id: str = ""
    name: str = ""
    code: str = ""
    school: str = ""
    jwt: str = ""


# --------------------------------------------------------------------------- #
# 客户端
# --------------------------------------------------------------------------- #
class UnipusAPI:
    def __init__(self, timeout: float = 20.0, retry: int = 2, proxy: str = "",
                 max_submit_per_minute: int = 5) -> None:
        self.http = HttpClient(
            timeout=timeout,
            retry=retry,
            proxy=proxy,
            rate_limiter=RateLimiter(max_calls=max_submit_per_minute, window_seconds=60),
        )
        self.user = User()
        self._open_id: str = ""

    # ------------------------------------------------------------------ 工具
    @property
    def open_id(self) -> str:
        return self._open_id or self.user.open_id

    def _check(self, payload: Any, what: str, *, ok_codes=(0, 1)) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise UnipusError(f"{what} 返回格式异常")
        code = _norm_code(payload.get("code"))
        success = payload.get("success")
        if code in ok_codes or success is True:
            return payload
        msg = payload.get("msg") or payload.get("message") or payload.get("error") or f"code={code}"
        raise UnipusError(f"{what} 失败：{msg}", code=code, payload=payload)

    def _auth_headers(self) -> Dict[str, str]:
        """内容接口必须带 x-annotator-auth-token。"""
        return {"x-annotator-auth-token": generate_auth_token(self.open_id)}

    # ------------------------------------------------------------------ 登录
    def login(self, username: str, password: str) -> User:
        """SSO 登录，成功后把 jwt 挂到 session 上。"""
        url = endpoint(HOST_SSO, "sso/0.1/sso/login")
        body = {
            "username": username,
            "password": password,
            "remember": True,
            "agreement": True,
            "service": "https://uai.unipus.cn/home",
        }
        BUS.info(f"正在登录：{_mask(username)}")
        payload = self.http.post_json(url, body)
        if not isinstance(payload, dict):
            raise UnipusError("登录返回格式异常")
        # 成功样本：{"code":1,"msg":"SUCCESS","value":{"jwt":"..."},"success":true}
        value = payload.get("value") or {}
        jwt = value.get("jwt") or payload.get("jwt") or ""
        code = _norm_code(payload.get("code"))
        ok = payload.get("success") is True or code in (0, 1)
        if not ok or not jwt:
            msg = payload.get("msg") or payload.get("message") or payload.get("error") or "账号或密码错误"
            hint = ""
            if code == 1506:
                hint = (
                    "（平台要求图片/短信验证。这通常是短时间内失败次数太多被风控，"
                    "按 IP 计的。建议：① 等 15~30 分钟再试；"
                    "② 或换一个网络（手机热点）后直接登录；"
                    "③ 或在浏览器里登录一次并通过验证，再点「导入浏览器登录态」）"
                )
            elif code in (2012, 1502):
                hint = "（请先在浏览器确认账号密码能登录）"
            raise UnipusError(f"登录失败：{msg}{hint}", code=code, payload=payload)
        self.user.jwt = jwt
        self.http.set_authorization(jwt)
        BUS.info("登录成功，正在读取用户信息")
        self.refresh_user_info()
        return self.user

    def refresh_user_info(self) -> User:
        payload = self._check(self.http.get_json(endpoint(HOST_MAIN, "api/account/user/info")),
                              "获取用户信息")
        info = ((payload.get("value") or {}).get("userInfo")) or {}
        if not info:
            raise UnipusError("获取用户信息失败：返回里没有 userInfo")
        # openId 不一定出现在 userInfo 里：优先取 jwt 的 openId，其次 ssoId。
        # 少了它，x-annotator-auth-token 就是空 open_id，内容域会直接回 No User。
        open_id = str(info.get("openId") or info.get("openid") or "")
        if not open_id:
            open_id = self._open_id_from_jwt()
        if not open_id:
            open_id = str(info.get("ssoId") or "")
        self.user = User(
            sso_id=str(info.get("ssoId") or ""),
            app_user_id=str(info.get("appUserId") or ""),
            open_id=open_id,
            name=str(info.get("name") or ""),
            code=str(info.get("code") or ""),
            school=str(info.get("schName") or ""),
            jwt=self.user.jwt,
        )
        self._open_id = self.user.open_id
        BUS.info(f"用户：{self.user.name}（{self.user.code}）· {self.user.school}")
        if not self.user.open_id:
            BUS.warn("用户信息里没有 openId，学习上报可能失败（可尝试重新登录）")
        return self.user

    def _open_id_from_jwt(self) -> str:
        """从 jwt 的 payload 里取 openId（免登录模式下只有这里能拿到）。"""
        import base64
        import json as _json

        token = self.user.jwt or ""
        parts = token.split(".")
        if len(parts) != 3:
            return ""
        try:
            padded = parts[1] + "=" * (-len(parts[1]) % 4)
            payload = _json.loads(base64.urlsafe_b64decode(padded))
        except (ValueError, TypeError):
            return ""
        for key in ("openId", "open_id"):
            value = payload.get(key)
            if value:
                return str(value)
        return ""

    def load_cookies(self, path: str) -> bool:
        """用已保存的 Cookie 免密登录。"""
        count = self.http.load_cookies(path)
        if not count:
            return False
        BUS.info(f"已载入 {count} 条 Cookie，尝试恢复登录态")
        return True

    def save_cookies(self, path: str) -> None:
        self.http.save_cookies(path)

    # ------------------------------------------------------- 完整登录态（免密）
    def set_jwt(self, jwt: str) -> None:
        """手动塞入从浏览器拿到的一枚 jwt，并挂到后续请求上。"""
        self.user.jwt = (jwt or "").strip()
        self.http.set_authorization(self.user.jwt or None)

    def save_session(self, path: str) -> None:
        """把 jwt 和 Cookie 一起存下来，下次免密。"""
        import json
        import os

        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        payload = {"jwt": self.user.jwt, "cookies": self.http.export_cookies()}
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

    def load_session(self, path: str) -> bool:
        """恢复保存过的 jwt + Cookie；返回是否有可用内容。"""
        import json
        import os

        if not os.path.exists(path):
            return False
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            return False
        if not isinstance(payload, dict):
            return False
        cookies = payload.get("cookies") or []
        count = self.http.import_cookies(cookies) if cookies else 0
        jwt = str(payload.get("jwt") or "").strip()
        if jwt:
            self.set_jwt(jwt)
        if count or jwt:
            BUS.info(f"已恢复登录态（Cookie {count} 条{'，含 jwt' if jwt else '，无 jwt'}）")
            return True
        return False

    # ------------------------------------------------------------------ 课程
    def course_list(self) -> List[Course]:
        payload = self._check(self.http.get_json(
            endpoint(HOST_MAIN, "api/cmgt/course/getCourseListByStudent")), "获取课程列表")
        courses: List[Course] = []
        for raw in ((payload.get("value") or {}).get("courseList") or []):
            course = Course(
                id=int(raw.get("id") or 0),
                name=str(raw.get("name") or ""),
                class_name=str(raw.get("className") or ""),
                term=str(raw.get("gradeName") or ""),
            )
            for res in raw.get("courseResourceList") or []:
                course.resources.append(CourseResource(
                    id=int(res.get("id") or 0),
                    name=str(res.get("name") or ""),
                    resource_id=str(res.get("resourceId") or ""),
                    instance_id=str(res.get("instanceId") or ""),
                    strategy_id=int(res.get("strategyId") or 0),
                    finish_points=int(res.get("finishPointNum") or 0),
                    total_points=int(res.get("totalPointNum") or 0),
                ))
            courses.append(course)
        BUS.info(f"共 {len(courses)} 门课程")
        return courses

    def course_resource_info(self, resource: CourseResource) -> Dict[str, Any]:
        """补全 resource 的 instance_id / strategy_id / resource_id。"""
        payload = self._check(self.http.get_json(endpoint(
            HOST_MAIN, "api/cmgt/course/getCourseResourceInfoById", str(resource.id))), "获取课程资源")
        info = ((payload.get("value") or {}).get("courseResource")) or {}
        if not info:
            raise UnipusError("获取课程资源失败：返回里没有 courseResource")
        resource.resource_id = str(info.get("resourceId") or resource.resource_id)
        resource.instance_id = str(info.get("courseInstanceId") or resource.instance_id)
        resource.strategy_id = int(info.get("strategyId") or resource.strategy_id)
        return info

    def required_part(self, strategy_id: int, resource_id: str) -> Dict[str, Any]:
        """必修部分：返回 unitId -> [taskId...] 的映射，以及单元顺序。

        :param resource_id: 注意是**数字型的 courseResourceId**（课程资源 id），
            不是 ``course-v2:xxx`` 那种字符串。传错服务端会回 ``param error!``。
        """
        payload = self.http.post_json(
            endpoint(HOST_MAIN, "api/tla/courseStudyStrategy/detail"),
            {"id": strategy_id, "courseResourceId": resource_id},
        )
        payload = self._check(payload, "获取必修任务")
        value = payload.get("value") or {}
        mapping: Dict[str, List[str]] = {}
        order: List[str] = []
        for unit in value.get("courseUnitStrategyList") or []:
            unit_id = str(unit.get("unitId") or "")
            tasks = [str(t) for t in (unit.get("requiredTask") or [])]
            if unit_id:
                mapping[unit_id] = tasks
                order.append(unit_id)
        return {"units": order, "required": mapping, "raw": value}

    def all_tasks(self, instance_id: str) -> Dict[str, Any]:
        """课程完整任务树（含题目类型）。

        注意：接口把 ``course`` 字段塞成了一个 **JSON 字符串**，需要二次解析。
        """
        payload = self.http.get_json(
            endpoint(HOST_CONTENT, "course/api/course", instance_id, "default"))
        payload = self._check(payload, "获取课程任务树")
        course = payload.get("course") or payload.get("data") or {}
        if isinstance(course, str):
            import json as _json

            try:
                course = _json.loads(course)
            except ValueError as exc:
                raise UnipusError(f"课程任务树解析失败：{exc}") from exc
        if not isinstance(course, dict) or not course:
            raise UnipusError("获取课程任务树失败：返回里没有 course")
        return course

    # ------------------------------------------------------------ 进度与时间
    def total_and_unit_situation(self, resource_id: int, app_user_id: str) -> Dict[str, Any]:
        query = f"?id={resource_id}&appUserId={app_user_id}"
        payload = self._check(self.http.get_json(
            endpoint(HOST_MAIN, "api/tla/learningDetail/studyRecord/totalAndUnitSituation") + query),
            "获取学习进度")
        return payload.get("value") or {}

    def unit_task_situation(self, node_id: str, resource_id: int,
                            app_user_id: str, sso_id: str) -> Dict[str, Any]:
        query = f"?nodeId={node_id}&id={resource_id}&appUserId={app_user_id}&ssoId={sso_id}"
        payload = self._check(self.http.get_json(
            endpoint(HOST_MAIN, "api/tla/learningDetail/studyRecord/unitTaskSituation") + query),
            "获取单元进度")
        return payload.get("value") or {}

    def task_time_info(self, instance_id: str, unit_node_id: str) -> Dict[str, Any]:
        """任务的开放时间与必修标记。"""
        payload = self.http.get_json(
            endpoint(HOST_CONTENT, "course/api/v2/course_progress",
                     instance_id, unit_node_id, self.open_id, "default"),
            headers=self._auth_headers(),
        )
        payload = self._check(payload, "获取任务时间信息", ok_codes=(0,))
        return payload.get("rt") or {}

    # ------------------------------------------------------------------ 题目
    def task_info(self, instance_id: str, task_id: str, version: str) -> Dict[str, Any]:
        payload = self.http.get_json(
            endpoint(HOST_CONTENT, "api/mobile/user_module", instance_id, f"{task_id}-{version}"),
            headers=self._auth_headers(),
        )
        return self._check(payload, "获取题目信息")

    def answer(self, instance_id: str, task_id: str) -> str:
        """取平台答案并解密成明文 JSON 字符串。"""
        payload = self.http.get_json(
            endpoint(HOST_CONTENT, "course/api/v3/answer", instance_id, task_id, "default"),
            headers=self._auth_headers(),
        )
        payload = self._check(payload, "获取答案", ok_codes=(0,))
        data = payload.get("data") or ""
        k = payload.get("k") or ""
        try:
            return cipher.decrypt(data, k)
        except ValueError as exc:
            raise UnipusError(f"答案解密失败（task {task_id}）：{exc}") from exc

    # ------------------------------------------------------------------ 提交
    def submit(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """交卷 / 上报学习进度。返回里带 version 与得分。

        注意：**这个接口不发 ``Authorization``**（源码里同样是死参数），
        只认 ``x-annotator-auth-token`` 与 Cookie。所以这里显式把 Authorization
        置为 ``None``，让 requests 在合并 session 头时把它删掉——否则带上一个
        错误的 jwt 反而会让整条提交链路失败，而且只表现为业务码。
        """
        headers = self._auth_headers()
        headers["Authorization"] = None  # type: ignore[assignment]
        payload = self.http.post_json(
            endpoint(HOST_CONTENT, "course/api/v3/newExploration/submit"),
            body,
            headers=headers,
        )
        if not isinstance(payload, dict):
            raise UnipusError("提交返回格式异常")
        # 600001 / 600002 表示提交太快，需要休息，交给上层处理
        code = _norm_code(payload.get("code"))
        if code in (600001, 600002):
            raise UnipusError("提交过于频繁，需要休息 2 分钟", code=code, payload=payload)
        return self._check(payload, "提交", ok_codes=(0,))

    # ------------------------------------------------------------------ 诊断
    def diagnose(self) -> List[str]:
        """连通性自检，返回人类可读的结论列表。"""
        lines: List[str] = []
        for host in (HOST_SSO, HOST_MAIN, HOST_CONTENT):
            try:
                response = self.http.get(f"https://{host}/", allow_401_retry=False)
                lines.append(f"{host} 可达（HTTP {response.status_code}）")
            except Exception as exc:
                lines.append(f"{host} 不可达：{exc}")
        return lines


def _mask(text: str) -> str:
    text = str(text or "")
    if len(text) <= 4:
        return text[:1] + "***"
    return f"{text[:3]}***{text[-4:]}"
