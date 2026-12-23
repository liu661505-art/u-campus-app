# -*- coding: utf-8 -*-
"""
学习时长实时计时（U校园 realtime timeline）
==========================================

U校园 的“教程学习时长”不是靠 ``newExploration/submit`` 累加的，而是由学习页里的
**实时计时 SDK** 通过 Socket.IO 向 ``ucontent.unipus.cn`` 上报：

* 连接：``wss://ucontent.unipus.cn/unipusio/``，命名空间 ``/userActivities``
* 握手：socket.io v2 / Engine.IO v3，query 带 ``uuid=<openId>`` 与 ``token=<x-annotator JWT>``
* 开始：发 ``kick-v2`` 事件，载荷里带 module(小组 id)、moduleGroup(课程实例 id)、
  tag1(单元 id)、tag2(第一层小节 id)、tag3(版本/source)、sendTimestamp、openId
* 结束：发 ``stop`` 事件，载荷 ``{module, moduleGroup, timer: kick 时的 sendTimestamp}``
* 保活：Engine.IO v3 由**客户端**按 handshake 里的 ``pingInterval``（25 秒）
  主动发 ping（``2``），服务器回 pong（``3``）；超过 ``pingTimeout``（20 秒）
  没收到 pong 就说明连接已经死了

本模块用纯 Python 的 ``websocket-client`` 实现上面这套最小协议，不需要浏览器，
也不依赖官方 SDK。它只上报“正在学习某个目录项多久”，**不提交答案、不改任务完成度**。
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, Optional

import websocket

from .http import USER_AGENT
from .logbus import BUS
from .token import generate_auth_token

WS_HOST = "ucontent.unipus.cn"
WS_PATH = "/unipusio/"
NAMESPACE = "/userActivities"


class TimelineError(RuntimeError):
    """实时计时协议出错（服务器拒绝 / 回执超时等）。"""


class TimelineDisconnected(TimelineError):
    """WebSocket 连接断开。"""


class RealtimeTimeline:
    """一条可复用的时长计时 WebSocket 连接。

    典型用法::

        rt = RealtimeTimeline(api)
        rt.connect()
        timer = rt.kick(module, module_group, unit_id, micro_id, url)
        rt.wait_active(600)
        rt.stop(timer)
        rt.close()
    """

    def __init__(self, api, *, stop_event: Optional[threading.Event] = None,
                 proxy: str = "", client: str = "pc", source: str = "ucontent") -> None:
        self.api = api
        self.stop_event = stop_event or threading.Event()
        self.proxy = proxy or ""
        self.client = client
        self.source = source
        self.ws: Optional[websocket.WebSocket] = None
        self._ack_seq = 0
        self._connected = False
        self._auto_stopped = False
        self._active: Optional[Dict[str, Any]] = None
        self.ping_interval = 25.0
        self.ping_timeout = 20.0
        self._next_ping: Optional[float] = None
        self._awaiting_pong_until: Optional[float] = None

    # ------------------------------------------------------------------ 连接
    def _url(self) -> str:
        open_id = getattr(self.api.user, "open_id", "") or ""
        if not open_id:
            raise TimelineError("缺少 openId，无法连接学习时长服务（请重新登录）")
        token = generate_auth_token(open_id)
        query = urllib.parse.urlencode({
            "EIO": "3",
            "transport": "websocket",
            "uuid": open_id,
            "token": token,
            "t": str(int(time.time() * 1000)),
        })
        return f"wss://{WS_HOST}{WS_PATH}?{query}"

    def _cookie_header(self) -> str:
        parts = []
        for cookie in self.api.http.session.cookies:
            try:
                parts.append(f"{cookie.name}={cookie.value}")
            except Exception:
                continue
        return "; ".join(parts)

    def _proxy_kwargs(self) -> Dict[str, Any]:
        if not self.proxy:
            return {}
        text = self.proxy if "://" in self.proxy else "http://" + self.proxy
        parsed = urllib.parse.urlparse(text)
        kwargs: Dict[str, Any] = {
            "http_proxy_host": parsed.hostname,
            "http_proxy_port": parsed.port or (443 if parsed.scheme == "https" else 80),
        }
        if parsed.scheme.startswith("socks"):
            kwargs["proxy_type"] = parsed.scheme
        if parsed.username:
            kwargs["http_proxy_auth"] = (
                urllib.parse.unquote(parsed.username),
                urllib.parse.unquote(parsed.password or ""),
            )
        return {k: v for k, v in kwargs.items() if v is not None}

    def connect(self) -> None:
        if self._connected and self.ws is not None:
            return
        self.close()
        headers = [f"Cookie: {self._cookie_header()}", f"User-Agent: {USER_AGENT}"]
        try:
            self.ws = websocket.create_connection(
                self._url(),
                timeout=15,
                origin=f"https://{WS_HOST}",
                header=headers,
                **self._proxy_kwargs(),
            )
        except Exception as exc:  # noqa: BLE001 - 统一成业务异常
            raise TimelineError(f"连接时长服务失败：{exc}") from exc
        self.ws.settimeout(1.0)

        # Engine.IO 首帧：0{"sid":...}
        first = self._recv_raw(12.0)
        if not first or not first.startswith("0"):
            self.close()
            raise TimelineError(f"时长服务握手异常：{(first or '')[:120]}")
        try:
            self._eng = json.loads(first[1:])
        except ValueError:
            self._eng = {}
        try:
            self.ping_interval = max(1.0, float(self._eng.get("pingInterval", 25000)) / 1000.0)
            self.ping_timeout = max(1.0, float(self._eng.get("pingTimeout", 20000)) / 1000.0)
        except (TypeError, ValueError):
            self.ping_interval, self.ping_timeout = 25.0, 20.0

        # Socket.IO 握手：连接 /userActivities 命名空间
        try:
            self.ws.send("40" + NAMESPACE)
        except Exception as exc:  # noqa: BLE001
            self.close()
            raise TimelineDisconnected(f"发送命名空间连接失败：{exc}") from exc

        deadline = time.monotonic() + 12.0
        connected = False
        while time.monotonic() < deadline:
            text = self._recv_raw(min(1.0, max(0.05, deadline - time.monotonic())))
            if text is None:
                continue
            if text.startswith("40" + NAMESPACE):
                connected = True
                break
            if text == "2":
                self._send_pong()
                continue
            if text == "1":
                break
        if not connected:
            self.close()
            raise TimelineError("时长服务未确认 /userActivities 命名空间连接")
        self._connected = True
        self._auto_stopped = False
        self._active = None
        self._next_ping = time.monotonic() + self.ping_interval
        self._awaiting_pong_until = None
        BUS.debug("学习时长通道已连接（/userActivities）")

    # ------------------------------------------------------------------ 收发
    def _send_pong(self) -> None:
        try:
            if self.ws is not None:
                self.ws.send("3")
        except Exception:
            pass

    def _send_ping(self, now: Optional[float] = None) -> None:
        """Engine.IO v3 客户端主动 ping（服务器回 pong）。"""
        now = time.monotonic() if now is None else now
        if self.ws is None:
            raise TimelineDisconnected("WebSocket 未连接")
        try:
            self.ws.send("2")
        except Exception as exc:  # noqa: BLE001
            raise TimelineDisconnected(f"发送心跳失败：{exc}") from exc
        self._next_ping = now + self.ping_interval
        self._awaiting_pong_until = now + self.ping_timeout
        BUS.debug(f"发送心跳 ping（下次 {self.ping_interval:.1f}s 后）")

    def _maintain_heartbeat(self, now: Optional[float] = None) -> None:
        """到点发 ping；若 pong 超时则判定断线。"""
        now = time.monotonic() if now is None else now
        if (self._awaiting_pong_until is not None
                and now > self._awaiting_pong_until):
            raise TimelineDisconnected("心跳超时：服务器没有回应 ping")
        if self._next_ping is not None and now >= self._next_ping:
            self._send_ping(now)

    def _seconds_until_heartbeat(self, now: Optional[float] = None) -> float:
        now = time.monotonic() if now is None else now
        waits = []
        if self._next_ping is not None:
            waits.append(self._next_ping - now)
        if self._awaiting_pong_until is not None:
            waits.append(self._awaiting_pong_until - now)
        if not waits:
            return 1.0
        return max(0.05, min(1.0, min(waits)))

    def _recv_raw(self, timeout: Optional[float] = None) -> Optional[str]:
        """读一帧文本；超时返回 None，连接关闭抛 TimelineDisconnected。"""
        if self.ws is None:
            raise TimelineDisconnected("WebSocket 未连接")
        try:
            self.ws.settimeout(timeout if timeout is not None else 1.0)
            frame = self.ws.recv()
        except TypeError:
            # websocket-client 在极少数版本会抛 TypeError，按超时处理
            return None
        except websocket.WebSocketTimeoutException:
            return None
        except Exception as exc:  # noqa: BLE001
            name = exc.__class__.__name__
            if "Timeout" in name:
                return None
            raise TimelineDisconnected(f"时长连接中断：{name}: {exc}") from exc
        if frame is None or frame == "":
            raise TimelineDisconnected("时长连接已被服务器关闭")
        if isinstance(frame, bytes):
            return frame.decode("utf-8", "replace")
        return frame

    def _handle_unsolicited(self, text: str) -> None:
        """处理 ping、服务端主动事件（stop_auto 等）。"""
        if text == "2":
            self._send_pong()
            return
        if text == "3":
            # 服务器对我们主动 ping 的 pong
            self._awaiting_pong_until = None
            return
        if text == "1":
            raise TimelineDisconnected("服务器关闭了 Engine.IO 连接")
        if text.startswith("42"):
            body = text[2:]
            if body.startswith(NAMESPACE + ","):
                body = body[len(NAMESPACE) + 1:]
            # 可能带 ack id，找 JSON 数组开始位置
            idx = body.find("[")
            if idx < 0:
                return
            try:
                packet = json.loads(body[idx:])
            except ValueError:
                return
            if isinstance(packet, list) and packet:
                event = packet[0]
                if event == "stop_auto":
                    self._auto_stopped = True
                    BUS.warn("平台发来暂停计时提示（stop_auto）")
                elif event == "disconnect":
                    raise TimelineDisconnected("服务器要求断开时长连接")

    def _emit(self, event: str, payload: Dict[str, Any], timeout: float = 15.0) -> Dict[str, Any]:
        """发送带 ack 的 Socket.IO 事件，等待服务器回执。"""
        if self.ws is None or not self._connected:
            raise TimelineDisconnected("时长通道未连接")
        self._ack_seq += 1
        ack_id = self._ack_seq
        packet = (
            f"42{NAMESPACE},{ack_id}"
            + json.dumps([event, payload], ensure_ascii=False, separators=(",", ":"))
        )
        try:
            self.ws.send(packet)
        except Exception as exc:  # noqa: BLE001
            raise TimelineDisconnected(f"发送 {event} 失败：{exc}") from exc

        deadline = time.monotonic() + timeout
        pattern = re.compile(r"^43" + re.escape(NAMESPACE) + r",(\d+)(.*)$", re.S)
        while time.monotonic() < deadline:
            now = time.monotonic()
            self._maintain_heartbeat(now)
            wait = min(deadline - now, self._seconds_until_heartbeat(now))
            text = self._recv_raw(max(0.05, wait))
            if text is None:
                continue
            if text.startswith("43"):
                match = pattern.match(text)
                if match and int(match.group(1)) == ack_id:
                    try:
                        data = json.loads(match.group(2))
                    except ValueError:
                        data = []
                    if isinstance(data, list) and data and isinstance(data[0], dict):
                        return data[0]
                    if isinstance(data, dict):
                        return data
                    return {}
                # 旧的 ack，忽略
                continue
            self._handle_unsolicited(text)
        raise TimelineError(f"等待服务器对 {event} 的回执超时")

    # ------------------------------------------------------------------ 业务
    def kick(self, *, module: str, module_group: str, unit_id: str,
             micro_id: str, url: str) -> int:
        """进入一个学习模块的计时房间；返回本次 kick 的 sendTimestamp。"""
        send_ms = int(time.time() * 1000)
        tag3 = json.dumps({
            "microBlock": f"{unit_id}/{micro_id}",
            "version": "1",
            "source": self.source,
        }, ensure_ascii=False, separators=(",", ":"))
        payload = {
            "module": module,
            "moduleGroup": module_group,
            "client": self.client,
            "url": url,
            "tag1": unit_id,
            "tag2": micro_id,
            "tag3": tag3,
            "sendTimestamp": send_ms,
            "openId": self.api.user.open_id,
        }
        ack = self._emit("kick-v2", payload)
        if str(ack.get("code")) != "0":
            raise TimelineError(f"开始计时被拒绝：{ack.get('msg') or ack}")
        self._active = {"module": module, "moduleGroup": module_group, "timer": send_ms}
        self._auto_stopped = False
        BUS.debug(f"开始计时回执：{ack.get('msg', 'ok')}")
        return send_ms

    def wait_active(self, seconds: float, *,
                    on_tick: Optional[Callable[[float], None]] = None) -> str:
        """等待一段计时。

        返回值：``"done"`` 等满；``"stopped"`` 用户要求停止；``"auto_stopped"``
        服务端主动暂停计时。期间会自动回复 Engine.IO ping。
        """
        started = time.monotonic()
        deadline = started + max(0.0, float(seconds))
        while True:
            if self._auto_stopped:
                return "auto_stopped"
            if self.stop_event.is_set():
                return "stopped"
            now = time.monotonic()
            self._maintain_heartbeat(now)
            remaining = deadline - now
            if remaining <= 0:
                return "done"
            wait = min(remaining, self._seconds_until_heartbeat(now))
            text = self._recv_raw(max(0.05, wait))
            if text is not None:
                self._handle_unsolicited(text)
                if self._auto_stopped:
                    return "auto_stopped"
            if on_tick is not None:
                try:
                    on_tick(min(seconds, time.monotonic() - started))
                except Exception:
                    pass

    def stop(self, timer: Optional[int] = None) -> Dict[str, Any]:
        """结束当前计时并等待平台确认（结束时会结算写入时长）。"""
        if self._active is None:
            return {"code": 0, "msg": "nothing active"}
        active = self._active
        timer_value = active["timer"] if timer is None else timer
        payload = {
            "module": active["module"],
            "moduleGroup": active["moduleGroup"],
            "timer": timer_value,
        }
        ack = self._emit("stop", payload, timeout=15.0)
        if str(ack.get("code")) != "0":
            raise TimelineError(f"结束计时被拒绝：{ack.get('msg') or ack}")
        self._active = None
        BUS.debug(f"结束计时回执：{ack.get('msg', 'ok')}")
        return ack

    def close(self) -> None:
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass
        self.ws = None
        self._connected = False
        self._next_ping = None
        self._awaiting_pong_until = None

    @property
    def connected(self) -> bool:
        return self._connected and self.ws is not None
