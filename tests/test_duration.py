# -*- coding: utf-8 -*-
"""刷学习时长模块的纯逻辑自测。运行：python tests\\test_duration.py"""

from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import duration as duration_mod  # noqa: E402
from core.course import BaseType  # noqa: E402
from core.duration import allocate_seconds, build_study_url, parse_unit_durations  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  [OK]   {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        FAILED.append(name)


def test_allocation() -> None:
    print("时长分配")
    check("1800 秒 / 257 项总和不变", sum(allocate_seconds(1800, 257)) == 1800)
    check("第一项比最后一项多 1 秒", allocate_seconds(1800, 257)[0] ==
          allocate_seconds(1800, 257)[-1] + 1)
    check("60 秒 / 269 项只有前 60 项非零",
          allocate_seconds(60, 269) == [1] * 60 + [0] * 209)
    check("0 项返回空", allocate_seconds(10, 0) == [])
    check("0 秒全 0", allocate_seconds(0, 3) == [0, 0, 0])


def test_durations() -> None:
    print("单元时长解析")
    raw = {"list": [
        {"nodeId": "u1", "children": [
            {"nodeId": "g1", "duration": 23, "role": "group"},
            {"nodeId": "n2", "children": [{"nodeId": "g2", "duration": "7"}]},
        ]},
        {"nodeId": "g3", "duration": 0},
    ]}
    got = parse_unit_durations(raw)
    check("嵌套节点都能取到", got.get("g1") == 23 and got.get("g2") == 7,
          str(got))
    check("duration=0 也保留", got.get("g3") == 0)


def test_targets() -> None:
    print("目录项收集（模拟课程树）")
    from core.api import CourseResource

    class FakeAPI:
        def course_resource_info(self, resource):
            return {}

        def required_part(self, strategy_id, resource_id):
            return {"required": {"u1": ["g1"], "u2": ["g2"]}}

        def all_tasks(self, instance_id):
            return {
                "name": "测试课",
                "units": [{
                    "id": "u1", "role": "unit", "caption": "Unit 1", "name": "Demo",
                    "children": [{
                        "id": "m1", "role": "node", "name": "Section",
                        "children": [
                            {"id": "g1", "role": "group", "name": "Reading",
                             "base": "rich-text-read", "question_num": 1},
                            {"id": "l1", "role": "link", "name": "Anchor",
                             "base": "input", "question_num": 1},
                        ],
                    }],
                }, {
                    "id": "u2", "role": "unit", "caption": "Unit 2", "name": "Demo",
                    "children": [
                        {"id": "g2", "role": "group", "name": "Video",
                         "base": "video-point-read", "question_num": 1},
                        {"id": "g3", "role": "group", "name": "Optional quiz",
                         "base": "single-choice", "question_num": 1},
                    ],
                }],
            }

    res = CourseResource(id=123, name="测试教材", resource_id="course-v2:X",
                         instance_id="course-v2:inst+X", strategy_id=1)
    targets = duration_mod.collect_duration_targets(FakeAPI(), [res])
    check("只收 group 叶子，不含 link", [t.group_id for t in targets] == ["g1", "g2"],
          str([t.group_id for t in targets]))
    check("默认只取必修任务，选修 g3 被排除", all(t.group_id != "g3" for t in targets))
    check("unit_id correct", targets[0].unit_id == "u1")
    check("micro_id = 单元下第一层", targets[0].micro_id == "m1",
          targets[0].micro_id)
    second = targets[1]
    check("浅层 group 的 micro_id 是它自己", second.micro_id == "g2", second.micro_id)
    check("标签包含单元和任务名", "Unit 1" in targets[0].label and "Reading" in targets[0].label,
          targets[0].label)
    url = targets[0].url
    check("URL hash 路径正确", url.endswith("/courseware/u1/m1/g1"), url)
    check("URL 是真实学习页地址", url.startswith(duration_mod.EXPLORATION_BASE + "?source=cloud"))


def test_protocol_frames() -> None:
    """用假 websocket 验证握手、kick 载荷、ack、ping 回复与 stop。"""
    print("实时计时协议帧（假 websocket）")
    import core.realtime as realtime_mod

    class FakeWS:
        def __init__(self, *a, **k):
            self.inbox = ['0{"sid":"fake","pingInterval":25000,"pingTimeout":20000}']
            self.sent = []
            self.timeout = 1.0
            self.closed = False

        def settimeout(self, t):
            self.timeout = t

        def send(self, s):
            self.sent.append(s)
            if s == "40/userActivities":
                self.inbox += ["40", "40/userActivities,"]
            elif s == "2":
                # 服务器对客户端心跳 ping 的 pong
                self.inbox.append("3")
            elif s.startswith("42/userActivities,1"):
                self.inbox += ["2", '43/userActivities,1[{"code":0,"msg":"ok: 首次进入房间"}]']
            elif s.startswith("42/userActivities,2"):
                self.inbox += ['43/userActivities,2[{"code":0,"msg":"ok"}]']

        def recv(self):
            if self.inbox:
                return self.inbox.pop(0)
            raise realtime_mod.websocket.WebSocketTimeoutException("timeout")

        def close(self):
            self.closed = True

    original = realtime_mod.websocket.create_connection
    created = []

    def fake_connect(*a, **k):
        ws = FakeWS(*a, **k)
        created.append(ws)
        return ws

    realtime_mod.websocket.create_connection = fake_connect
    try:
        api = type("API", (), {
            "user": type("User", (), {"open_id": "openid-test"})(),
            "http": type("HTTP", (), {"session": type("S", (), {"cookies": []})()})(),
        })()
        rt = realtime_mod.RealtimeTimeline(api, stop_event=__import__("threading").Event())
        rt.connect()
        timer = rt.kick(module="g1", module_group="course-v2:inst", unit_id="u1",
                        micro_id="m1", url="https://ucontent.unipus.cn/x#y")
        check("kick 成功并返回时间戳", isinstance(timer, int) and timer > 1_000_000_000_000)
        ws = created[0]
        kick = next(s for s in ws.sent if s.startswith("42/userActivities,1"))
        packet = json.loads(kick[len("42/userActivities,1"):])
        check("事件名 kick-v2", packet[0] == "kick-v2")
        payload = packet[1]
        check("module/moduleGroup", payload["module"] == "g1" and
              payload["moduleGroup"] == "course-v2:inst")
        check("tag1/tag2", payload["tag1"] == "u1" and payload["tag2"] == "m1")
        tag3 = json.loads(payload["tag3"])
        check("tag3 内容", tag3["microBlock"] == "u1/m1" and tag3["source"] == "ucontent")
        check("openId/sendTimestamp", payload["openId"] == "openid-test" and
              payload["sendTimestamp"] == timer)
        check("收到 ping 后回复 pong '3'", "3" in ws.sent)
        check("wss 地址包含 uuid/token", "uuid=openid-test" in rt._url() and
              "token=" in rt._url())
        # 到点（模拟 25 秒已到）必须由客户端主动发 ping "2"，并处理 pong "3"
        rt._next_ping = time.monotonic() - 0.01
        result = rt.wait_active(0.05)
        check("wait_active 正常等满返回 done", result == "done", result)
        check("Engine.IO 客户端按 pingInterval 主动发 ping '2'", "2" in ws.sent,
              str(ws.sent))
        check("收到服务器 pong 后清除等待标记", rt._awaiting_pong_until is None)
        ack = rt.stop(timer)
        check("stop 回执成功", ack.get("code") == 0)
        stop_pkt = next(s for s in ws.sent if s.startswith("42/userActivities,2"))
        stop_payload = json.loads(stop_pkt[len("42/userActivities,2"):])[1]
        check("stop 载荷带 timer", stop_payload["timer"] == timer and
              stop_payload["module"] == "g1")
        rt.close()
        check("close 关闭 websocket", ws.closed)
    finally:
        realtime_mod.websocket.create_connection = original


if __name__ == "__main__":
    test_allocation()
    test_durations()
    test_targets()
    test_protocol_frames()
    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：{', '.join(FAILED)}")
        sys.exit(1)
    print("全部通过")
