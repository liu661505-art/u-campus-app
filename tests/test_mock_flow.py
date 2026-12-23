# -*- coding: utf-8 -*-
"""
端到端自测：用本地 mock 服务器模拟 U校园 的 12 个接口，跑通"登录 → 查课 → 刷课"。

不依赖真实账号，也不需要联网。运行：::

    python tests/test_mock_flow.py

覆盖点：登录与 JWT、课程/任务树解析、纯学习任务提交、带答案任务提交、
x-annotator-auth-token 头、限速器、0 分保护暂停。
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 必须在 import core 之前设置，模块里读取的是导入时的环境变量
PORT = 0
SERVER: ThreadingHTTPServer | None = None


def _setup_env(port: int) -> None:
    os.environ["UNIPUS_SCHEME"] = "http"
    os.environ["UNIPUS_HOST_MAIN"] = f"127.0.0.1:{port}"
    os.environ["UNIPUS_HOST_SSO"] = f"127.0.0.1:{port}"
    os.environ["UNIPUS_HOST_CONTENT"] = f"127.0.0.1:{port}"


# --------------------------------------------------------------------------- #
# mock 数据
# --------------------------------------------------------------------------- #
STATE: dict = {
    "submits": [],
    "requests": [],
    "score_avg": 100,
    "counted": True,
}

COURSE_JSON = {
    "code": 0,
    "msg": "",
    "course": {
        "name": "新视野大学英语",
        "type": "uai",
        "units": [
            {
                "id": "u1",
                "role": "unit",
                "caption": "Unit 1",
                "name": "Language in mission",
                "children": [
                    {"id": "t1", "role": "link", "name": "Reading", "base": "rich-text-read",
                     "question_num": 1, "url": "u1/t1", "ref-out": "t1", "tab_type": "text"},
                    {"id": "t2", "role": "link", "name": "Listening", "base": "text-learn",
                     "question_num": 1, "url": "u1/t2", "ref-out": "t2", "tab_type": "text"},
                    {"id": "t3", "role": "group", "name": "Quiz 1", "base": "single-choice",
                     "question_num": 1, "url": "u1/t3", "ref-out": "t3", "tab_type": "quiz"},
                ],
            }
        ],
    },
}

ANSWER_JSON = [
    {
        "id": 90001,
        "quesId": "q1",
        "content": "<p>Choose the best answer.</p>",
        "answer": json.dumps({"children": [{"answers": ["B"]}]}),
        "analysis": json.dumps({"children": [{"analysis": "因为 B 正确"}]}),
    }
]


def _total_situation() -> dict:
    return {
        "code": 1,
        "msg": "SUCCESS",
        "success": True,
        "value": {
            "totalDetail": {"finishProgress": 0, "duration": 0, "score": 0},
            "unitList": [
                {"nodeId": "u1", "caption": "Unit 1", "name": "Language in mission",
                 "finishProgress": 0, "duration": 0, "score": 0, "required": True}
            ],
        },
    }


def _unit_situation() -> dict:
    return {
        "code": 1,
        "msg": "SUCCESS",
        "success": True,
        "value": {
            "list": [
                {
                    "nodeId": "u1", "role": "unit", "name": "Language in mission",
                    "children": [
                        {"nodeId": "t1", "finishProgress": 0, "role": "link"},
                        {"nodeId": "t2", "finishProgress": 0, "role": "link"},
                        {"nodeId": "t3", "finishProgress": 0, "role": "link"},
                    ],
                }
            ]
        },
    }


def _user_info() -> dict:
    """按真实行为校验登录态：既没有 Authorization 也没有会话 Cookie 就拒绝。"""
    headers = {}
    if STATE["requests"]:
        headers = {k.lower(): v for k, v in STATE["requests"][-1]["headers"].items()}
    cookie = headers.get("cookie", "")
    has_auth = bool(headers.get("authorization", "").strip())
    has_session = "JSESSIONID=" in cookie or "jwt=" in cookie
    if not (has_auth or has_session):
        return {"code": 1001, "msg": "未登录或登录已过期", "success": False}
    return {
        "code": 1, "msg": "SUCCESS", "success": True,
        "value": {"userInfo": {
            "ssoId": "sso-1", "appUserId": "app-1", "openId": "open-1",
            "name": "测试同学", "code": "20241526", "schName": "测试大学"}},
    }


ROUTES = [
    ("POST", r"^/sso/0\.1/sso/login$", lambda _m, _b: {
        "code": 1, "msg": "SUCCESS", "success": True,
        "value": {"jwt": "mock-jwt-token"}}),
    ("GET", r"^/api/account/user/info$", lambda _m, _b: _user_info()),
    ("GET", r"^/api/cmgt/course/getCourseListByStudent$", lambda _m, _b: {
        "code": 1, "msg": "SUCCESS", "success": True,
        "value": {"courseList": [{
            "id": 1, "name": "大学英语", "className": "一班", "gradeName": "2026",
            "courseResourceList": [{
                "id": 1001, "name": "新视野大学英语 读写教程1",
                "resourceId": "course-v2:Unipus+rw_1+20260101",
                "instanceId": "course-v2:inst+rw_1+20260101",
                "strategyId": 777, "finishPointNum": 0, "totalPointNum": 3}],
        }]}}),
    ("GET", r"^/api/cmgt/course/getCourseResourceInfoById/(\d+)$", lambda m, _b: {
        "code": 1, "msg": "SUCCESS", "success": True,
        "value": {"courseResource": {
            "courseResourceId": int(m.group(1)),
            "resourceId": "course-v2:Unipus+rw_1+20260101",
            "courseInstanceId": "course-v2:inst+rw_1+20260101",
            "strategyId": 777}}}),
    ("POST", r"^/api/tla/courseStudyStrategy/detail$", lambda _m, _b: {
        "code": 1, "msg": "SUCCESS", "success": True,
        "value": {"courseUnitStrategyList": [{
            "unitId": "u1", "requiredTask": ["t1", "t2", "t3"],
            "unitName": "Language in mission", "caption": "Unit 1", "sort": 1}]}}),
    ("GET", r"^/api/tla/learningDetail/studyRecord/totalAndUnitSituation.*$",
     lambda _m, _b: _total_situation()),
    ("GET", r"^/api/tla/learningDetail/studyRecord/unitTaskSituation.*$",
     lambda _m, _b: _unit_situation()),
    ("GET", r"^/course/api/course/(.+)/default$", lambda _m, _b: COURSE_JSON),
    ("GET", r"^/course/api/v2/course_progress/(.+)$", lambda _m, _b: {
        "code": 0, "msg": "success",
        "rt": {"leafs": {f"t{i}": {"start_time": 0, "end_time": 0} for i in (1, 2, 3)}}}),
    ("GET", r"^/course/api/v3/answer/(.+)$", lambda _m, _b: {
        "code": 0, "message": "success",
        "data": json.dumps(ANSWER_JSON, ensure_ascii=False), "k": ""}),
    ("POST", r"^/course/api/v3/newExploration/submit$", lambda _m, body: {
        "code": 0, "msg": "",
        "data": {"version": "1758707921",
                 "state": {"score_avg": STATE["score_avg"]}}}),
    ("GET", r"^/api/mobile/user_module/(.+)$", lambda _m, _b: {
        "success": True, "code": 0, "msg": "",
        "data": {"state": {"__EXTEND_DATA__": {"__SUMMARY__": {"answerList": {
            "0": {"questionType": 1 if STATE["counted"] else 2, "done": True}}}}}}}),
    ("GET", r"^/$", lambda _m, _b: {"ok": True}),
]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):  # 静音
        pass

    def _handle(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = {}
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
            except ValueError:
                body = {"_raw": raw.decode("utf-8", "replace")}
        STATE["requests"].append({
            "method": method, "path": self.path,
            "headers": dict(self.headers), "body": body,
        })
        if self.path.startswith("/course/api/v3/newExploration/submit"):
            STATE["submits"].append(body)

        for route_method, pattern, handler in ROUTES:
            if route_method != method:
                continue
            match = re.match(pattern, self.path.split("?")[0])
            if not match:
                continue
            payload = handler(match, body)
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        data = b'{"code":-1,"msg":"not found"}'
        self.send_response(404)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


def start_server() -> int:
    global SERVER
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    SERVER = server
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


# --------------------------------------------------------------------------- #
# 测试主体
# --------------------------------------------------------------------------- #
FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  [OK]   {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        FAILED.append(name)


def main() -> int:
    port = start_server()
    _setup_env(port)
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    from core.api import CourseResource, UnipusAPI
    from core.config import Config
    from core.engine import StudyEngine
    from core.logbus import BUS
    from core.token import verify_jwt

    logs: list[str] = []
    BUS.subscribe(lambda level, line: logs.append(line))

    workdir = tempfile.mkdtemp(prefix="ucampus-test-")
    config = Config(os.path.join(workdir, "config.ini"))
    config.set("study", "task_gap_ms", 0)
    config.set("study", "jitter_ms", 0)
    config.set("study", "unit_gap_ms", 0)
    config.set("study", "submit_grace_ms", 0)
    config.set("study", "max_submit_per_minute", 100)
    config.set("answer", "provider", "Platform")
    config.save()

    print("① 登录 + 用户信息")
    api = UnipusAPI(max_submit_per_minute=100)
    user = api.login("13800000000", "secret")
    check("登录拿到 jwt", user.jwt == "mock-jwt-token")
    check("openId 已解析", user.open_id == "open-1")
    check("appUserId 已解析", user.app_user_id == "app-1")

    print("② 课程列表")
    courses = api.course_list()
    check("课程数 = 1", len(courses) == 1)
    resource = courses[0].resources[0]
    check("资源 id 正确", resource.id == 1001)
    api.course_resource_info(resource)
    check("instanceId 已补全", resource.instance_id.startswith("course-v2:inst"))

    print("③ 刷课（3 个任务：2 个纯学习 + 1 个选择题）")
    STATE["submits"].clear()
    engine = StudyEngine(api, config)
    engine.run([resource])

    check("提交次数 = 3", len(STATE["submits"]) == 3, f"实际 {len(STATE['submits'])}")
    preset = [b for b in STATE["submits"] if not b.get("quesDatas")]
    answered = [b for b in STATE["submits"] if b.get("quesDatas")]
    check("纯学习提交 = 2", len(preset) == 2, f"实际 {len(preset)}")
    check("作答提交 = 1", len(answered) == 1, f"实际 {len(answered)}")
    if preset:
        check("纯学习 submitType=2", preset[0].get("submitType") == 2)
        check("纯学习 openId 正确", preset[0].get("openId") == "open-1")
    if answered:
        data = answered[0]["quesDatas"][0]
        check("instanceId 取自答案", data.get("instanceId") == "90001", str(data.get("instanceId")))
        answer_obj = json.loads(data.get("answer") or "{}")
        check("答案内容是 B", answer_obj["children"][0]["value"] == ["B"])
        check("thirdPartyJudges 是字符串",
              isinstance(answered[0].get("thirdPartyJudges"), str))
    check("完成计数 = 3", engine.stats.tasks_done == 3, str(engine.stats.tasks_done))

    print("④ 请求头检查")
    submit_reqs = [r for r in STATE["requests"]
                   if r["path"].startswith("/course/api/v3/newExploration/submit")]
    token_ok = all("x-annotator-auth-token" in {k.lower() for k in r["headers"]}
                   for r in submit_reqs)
    check("提交都带 x-annotator-auth-token", token_ok)
    if submit_reqs:
        header = {k.lower(): v for k, v in submit_reqs[0]["headers"].items()}
        check("token 签名可校验", verify_jwt(header.get("x-annotator-auth-token", "")))
        check("提交请求不带 Authorization", "authorization" not in header,
              str(header.get("authorization")))
    answer_reqs = [r for r in STATE["requests"] if "/course/api/v3/answer/" in r["path"]]
    check("确实请求过答案接口", len(answer_reqs) >= 1)

    print("⑤ 0 分保护：连续 3 个计分题目 0 分应暂停")
    STATE["submits"].clear()
    STATE["score_avg"] = 0
    STATE["counted"] = True
    engine2 = StudyEngine(api, config)
    engine2.run([resource])
    # 第 3 次提交后触发暂停，所以最多 3 次；关键是"没有继续刷下去"
    check("第 3 次后停止提交（≤3 次）", len(STATE["submits"]) <= 3, str(len(STATE["submits"])))
    check("日志里出现暂停提示",
          any("已暂停" in line or "得分为 0" in line or "自动停止" in line for line in logs))

    print("⑥ 限速器")
    from core.http import RateLimiter
    limiter = RateLimiter(max_calls=2, window_seconds=0.3)
    started = __import__("time").monotonic()
    for _ in range(4):
        limiter.acquire()
    elapsed = __import__("time").monotonic() - started
    # 前 2 次瞬时通过；第 3 次必须等满一个窗口；第 4 次可以复用刚释放的配额
    check("滑动窗口生效（4 次/2 配额 ≥0.25s）", elapsed >= 0.25, f"{elapsed:.2f}s")

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：{', '.join(FAILED)}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        if SERVER is not None:
            SERVER.shutdown()
