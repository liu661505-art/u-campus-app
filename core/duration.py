# -*- coding: utf-8 -*-
"""
刷学习时长引擎
==============

与 :mod:`core.engine`（刷任务点、交卷）完全分开：这里只通过 U校园学习页的实时计时
协议（见 :mod:`core.realtime`）为每个“目录项”累计学习时长，**不提交答案、不会改变
任务完成度或成绩**。

分配策略：把用户设定的“总时长（分钟）”平均分给所选课程里平台**会计入总览的
必修任务**，逐项 kick → 停留 → stop，循环直到目标用完。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .api import CourseResource, UnipusAPI, UnipusError
from .config import Config
from .course import CourseDetail
from .logbus import BUS
from .realtime import RealtimeTimeline, TimelineDisconnected, TimelineError

EXPLORATION_BASE = "https://ucontent.unipus.cn/_explorationpc_default/pc.html"


@dataclass
class DurationTarget:
    """一个可计时的最小学习单元（对应课程树里的叶子 group 节点）。"""

    resource: CourseResource
    unit_id: str
    micro_id: str
    group_id: str
    label: str
    url: str


@dataclass
class DurationStats:
    """GUI 轮询用的只读统计快照。"""

    running: bool = False
    target_seconds: int = 0
    elapsed_seconds: float = 0.0
    total_items: int = 0
    done_items: int = 0
    current_label: str = ""
    current_remaining: int = 0
    before_duration: Optional[int] = None
    after_duration: Optional[int] = None
    started_at: float = 0.0

    @property
    def elapsed(self) -> int:
        return int(self.elapsed_seconds)

    @property
    def elapsed_text(self) -> str:
        return _fmt_duration(self.elapsed_seconds)

    @property
    def target_text(self) -> str:
        return _fmt_duration(self.target_seconds)


def _fmt_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def allocate_seconds(total_seconds: int, count: int) -> List[int]:
    """把总秒数尽量平均分成 ``count`` 份（整数秒，余数分给前几项）。"""
    total = max(0, int(round(total_seconds)))
    if count <= 0:
        return []
    base, extra = divmod(total, count)
    return [base + (1 if i < extra else 0) for i in range(count)]


def build_study_url(resource: CourseResource, path_ids: List[str]) -> str:
    """拼出学习页的 URL（hash 结构必须与官方前端对齐）。"""
    query = f"?source=cloud&courseResourceId={resource.id}"
    hash_path = "/".join(path_ids)
    return f"{EXPLORATION_BASE}{query}#/{resource.instance_id}/courseware/{hash_path}"


def collect_duration_targets(api: UnipusAPI,
                              resources: List[CourseResource],
                              required_only: bool = True) -> List[DurationTarget]:
    """遍历所选课程的任务树，取出可计时的叶子 group 节点。

    **默认只取必修任务**：平台总览里的“学习时长”只累加每单元的必修任务
    （``unit.duration == 该单元 requiredTask 的 duration 之和``）。实测刷选修/
    非必修目录时，单个目录的 duration 会同涨，但总览时长和学校统计不认它们。
    """
    targets: List[DurationTarget] = []
    for resource in resources:
        api.course_resource_info(resource)
        graph = CourseDetail.parse(api.all_tasks(resource.instance_id))
        required: Dict[str, set] = {}
        if required_only:
            part = api.required_part(resource.strategy_id, str(resource.id))
            required = {
                str(unit_id): {str(task_id) for task_id in (task_ids or [])}
                for unit_id, task_ids in (part.get("required") or {}).items()
            }

        def walk(node, path: List[str], unit) -> None:
            current = path + [node.id]
            if not node.children:
                # 只取 group 叶子；link 多为锚点/跳转，不保证是合法计时房间。
                # required_only 时再过滤出平台会统计的必修任务。
                allowed = required.get(str(unit.id), set())
                if node.role == "group" and (not required_only or node.id in allowed):
                    if len(current) < 2:
                        return
                    unit_label = f"{unit.caption or ''} {unit.name or ''}".strip()
                    label = f"{unit_label} / {node.name}".strip(" /")
                    targets.append(DurationTarget(
                        resource=resource,
                        unit_id=unit.id,
                        micro_id=current[1],       # 官方 AlT() 的 microId = 单元下第一层
                        group_id=node.id,
                        label=label,
                        url=build_study_url(resource, current),
                    ))
                return
            for child in node.children:
                walk(child, current, unit)

        for unit in graph.units:
            walk(unit, [], unit)
    return targets


def parse_unit_durations(value: Dict[str, Any]) -> Dict[str, int]:
    """把单元进度树摊平成 ``{nodeId: duration 秒}``。"""
    result: Dict[str, int] = {}

    def walk(items: Any) -> None:
        for item in items or []:
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("nodeId") or "")
            duration = item.get("duration")
            if node_id and duration is not None:
                try:
                    result[node_id] = int(duration)
                except (TypeError, ValueError):
                    pass
            walk(item.get("children"))

    walk(value.get("list"))
    return result


class DurationEngine:
    """只累计学习时长，不提交任务。"""

    def __init__(self, api: UnipusAPI, config: Config,
                 stop_event: Optional[threading.Event] = None) -> None:
        self.api = api
        self.config = config
        self.stop_event = stop_event or threading.Event()
        self.stats = DurationStats()
        self.max_segment = max(30, min(1800, config.get_int(
            "duration", "max_segment_seconds", 900)))
        self.proxy = config.get("network", "proxy", "")
        self._client: Optional[RealtimeTimeline] = None

    # ------------------------------------------------------------------ 对外
    def stop(self) -> None:
        self.stop_event.set()

    def run(self, resources: List[CourseResource],
            target_minutes: Optional[float] = None) -> DurationStats:
        minutes = self._parse_minutes(target_minutes)
        target_seconds = int(round(minutes * 60))
        if target_seconds < 1:
            raise ValueError("学习时长目标必须大于 0 分钟")

        targets = collect_duration_targets(self.api, resources)
        if not targets:
            raise UnipusError("所选课程没有可计时的必修任务（平台只把必修任务计入总学习时长）")

        slots = allocate_seconds(target_seconds, len(targets))
        active = [(target, slot) for target, slot in zip(targets, slots) if slot > 0]
        self.stats = DurationStats(
            running=True,
            target_seconds=target_seconds,
            total_items=len(active),
            started_at=time.time(),
        )
        stats = self.stats
        stats.before_duration = self._measure(active)

        BUS.info("=" * 56)
        BUS.info("开始刷学习时长（只计必修任务；只累加时长，不提交任务、不改变成绩）")
        BUS.info(f"目标 {_fmt_duration(target_seconds)}（{minutes:g} 分钟）"
                 f" · {len(active)} 个必修任务 · 约 "
                 f"{_fmt_duration(target_seconds / max(1, len(active)))} / 项")
        BUS.info(f"开始前平台记录（所选目录合计）：{stats.before_duration} 秒"
                 if stats.before_duration is not None else "开始前平台记录：读取失败，不影响计时")
        BUS.info("=" * 56)

        try:
            for index, (target, slot) in enumerate(active, 1):
                if self.stop_event.is_set():
                    break
                stats.current_label = target.label
                stats.current_remaining = slot
                BUS.info(f"⏱ [{index}/{len(active)}] {target.label} · {slot} 秒")
                completed = self._run_target(target, slot, stats)
                if not completed:
                    break
                stats.done_items += 1
                remaining = target_seconds - int(stats.elapsed_seconds)
                if remaining > 0 and index % 5 == 0:
                    BUS.info(f"进度：已刷 {_fmt_duration(stats.elapsed_seconds)} / "
                             f"{_fmt_duration(target_seconds)}，剩 {_fmt_duration(remaining)}")

            if self.stop_event.is_set():
                BUS.warn(f"已停止。本次已记录约 {_fmt_duration(stats.elapsed_seconds)}")
            else:
                BUS.info(f"本次刷时长完成：{_fmt_duration(stats.elapsed_seconds)} / "
                         f"{_fmt_duration(target_seconds)}")
        finally:
            self._drop_client()
            stats.running = False
            stats.current_remaining = 0
            stats.after_duration = self._measure(active)
            if stats.before_duration is not None and stats.after_duration is not None:
                delta = stats.after_duration - stats.before_duration
                BUS.info(f"平台时长核对：{stats.before_duration} 秒 → "
                         f"{stats.after_duration} 秒（+{delta} 秒）")
        return stats

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _parse_minutes(value: Any) -> float:
        if value is None or value == "":
            value = 30
        try:
            minutes = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("学习时长目标必须是数字（分钟）") from exc
        if minutes <= 0:
            raise ValueError("学习时长目标必须大于 0 分钟")
        return minutes

    def _run_target(self, target: DurationTarget, seconds: int,
                    stats: DurationStats) -> bool:
        remaining = seconds
        attempts = 0
        while remaining > 0 and not self.stop_event.is_set():
            chunk = min(remaining, self.max_segment)
            attempts += 1
            client = None
            progress = {"elapsed": 0.0}
            try:
                client = self._ensure_client()
                timer = client.kick(
                    module=target.group_id,
                    module_group=target.resource.instance_id,
                    unit_id=target.unit_id,
                    micro_id=target.micro_id,
                    url=target.url,
                )

                def on_tick(elapsed: float) -> None:
                    progress["elapsed"] = float(elapsed)
                    stats.current_remaining = max(0, int(round(remaining - elapsed)))

                outcome = client.wait_active(chunk, on_tick=on_tick)
                if outcome == "auto_stopped":
                    BUS.warn("平台自动暂停计时，重新进入房间继续…")
                    try:
                        client.stop(timer)
                    except Exception:
                        pass
                    self._drop_client()
                    self._sleep(1.0)
                    continue
                if outcome == "stopped":
                    stopped_ok = False
                    try:
                        client.stop(timer)
                        stopped_ok = True
                    except Exception as exc:  # noqa: BLE001
                        BUS.warn(f"停止时未收到平台回执：{exc}")
                    if stopped_ok:
                        # 平台在 stop 时结算这一段；把停在半路的时间也算进统计
                        stats.elapsed_seconds += min(progress["elapsed"], chunk)
                    stats.current_remaining = 0
                    return False

                # outcome == done：必须先收到 stop 回执，这一段才算确认
                client.stop(timer)
                stats.elapsed_seconds += chunk
                remaining -= chunk
                stats.current_remaining = remaining
                attempts = 0
            except TimelineError as exc:
                self._drop_client()
                if self.stop_event.is_set():
                    stats.current_remaining = 0
                    return False
                BUS.warn(f"时长连接异常（第 {attempts} 次）：{exc}")
                if attempts >= 3:
                    raise RuntimeError(f"刷时长失败：{exc}") from exc
                self._sleep(2.0)
        return not self.stop_event.is_set()

    def _ensure_client(self) -> RealtimeTimeline:
        if self._client is not None and self._client.connected:
            return self._client
        self._drop_client()
        client = RealtimeTimeline(self.api, stop_event=self.stop_event, proxy=self.proxy)
        client.connect()
        self._client = client
        return client

    def _drop_client(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _sleep(self, seconds: float) -> None:
        if self.stop_event.wait(seconds):
            return

    def _measure(self, active: List[Tuple[DurationTarget, int]]) -> Optional[int]:
        """读取所选目录在平台当前的累计时长（秒）之和；失败返回 None。"""
        try:
            by_resource: Dict[int, Tuple[CourseResource, set, set]] = {}
            for target, _slot in active:
                rid = target.resource.id
                item = by_resource.get(rid)
                if item is None:
                    item = (target.resource, set(), set())
                    by_resource[rid] = item
                item[1].add(target.unit_id)
                item[2].add(target.group_id)

            total = 0
            for _rid, (resource, unit_ids, group_ids) in by_resource.items():
                for unit_id in unit_ids:
                    raw = self.api.unit_task_situation(
                        unit_id, resource.id, self.api.user.app_user_id,
                        self.api.user.sso_id)
                    durations = parse_unit_durations(raw)
                    for group_id in group_ids:
                        total += durations.get(group_id, 0)
            return total
        except Exception as exc:  # noqa: BLE001 - 统计失败不影响刷时长
            BUS.debug(f"读取平台时长汇总失败：{exc}")
            return None
