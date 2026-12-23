# -*- coding: utf-8 -*-
"""
刷课引擎
========

移植自反编译源码的 ``org.unipus.unipus.Learn``，但把"业务"和"界面"彻底解耦：

* 引擎只依赖 :class:`UnipusAPI` 与 :class:`Config`，不 import 任何 tkinter；
* 进度、日志一律通过 :data:`core.logbus.BUS` 和 :class:`EngineStats` 暴露；
* 所有等待都走 :meth:`StudyEngine._pace`，可以被"停止"按钮立刻打断。

一台机器的执行流程::

    课程资源 → 任务树 → 必修任务 → 总进度 → 逐单元
        单元 → 任务时间窗 → 单元完成度 → 待学任务
            任务 → 题型判断 → [纯学习: 直接交] / [作答: 平台答案→LLM兜底]
                 → 交卷（限速 + 退避）→ 拉题目信息校验得分
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from . import answer as answer_mod
from . import submit as submit_mod
from .api import CourseResource, UnipusAPI, UnipusError
from .config import Config
from .course import BaseType, CourseDetail, UnknownQuestionType, parse_total_situation, parse_unit_situation
from .logbus import BUS


class Stopped(Exception):
    """用户点了"停止"。"""


class NeedPause(Exception):
    """遇到需要人工介入的情况（例如连续 0 分），暂停整轮刷课。"""


@dataclass
class EngineStats:
    """界面轮询用的只读统计快照。"""

    running: bool = False
    resource_name: str = ""
    unit_label: str = ""
    task_label: str = ""
    tasks_done: int = 0
    tasks_skipped: int = 0
    tasks_failed: int = 0
    units_done: int = 0
    units_total: int = 0
    finished_points: int = 0
    total_points: int = 0
    started_at: float = 0.0

    @property
    def elapsed(self) -> int:
        return int(time.time() - self.started_at) if self.started_at else 0

    @property
    def elapsed_text(self) -> str:
        seconds = self.elapsed
        return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


class StudyEngine:
    def __init__(self, api: UnipusAPI, config: Config,
                 stop_event: Optional[threading.Event] = None) -> None:
        self.api = api
        self.config = config
        self.stop_event = stop_event or threading.Event()
        self.stats = EngineStats()
        self.profile = config.profile
        self.submit_grace = config.get_int("study", "submit_grace_ms", 600)
        self.answer_provider = config.get("answer", "provider", "Platform")
        self._llm: Optional[answer_mod.LLMAnswerer] = None
        if self.answer_provider in ("LLM", "Platform"):
            self._llm = answer_mod.LLMAnswerer(
                endpoint=config.get("answer", "endpoint", ""),
                api_key=config.get("answer", "key", ""),
                model=config.get("answer", "model", "deepseek-chat"),
                temperature=float(config.get("answer", "temperature", "0") or 0),
                timeout=float(config.get("answer", "timeout", "60") or 60),
                proxy=config.get("network", "proxy", ""),
            )
        #: 得分连续为 0 的次数，超过阈值就暂停（保护成绩）
        self._zero_score_streak = 0

    # ------------------------------------------------------------------ 公共
    def run(self, resources: List[CourseResource]) -> EngineStats:
        """依次刷完给定课程资源。停止/异常都会安全退出。"""
        self.stats.running = True
        self.stats.started_at = time.time()
        try:
            for index, resource in enumerate(resources, 1):
                self._check_stop()
                if not resource.instance_id:
                    try:
                        self.api.course_resource_info(resource)
                    except (UnipusError, RuntimeError) as exc:
                        BUS.error(str(exc))
                        continue
                BUS.info(f"===== [{index}/{len(resources)}] {resource.name} =====")
                self.stats.resource_name = resource.name
                try:
                    self._learn_resource(resource)
                except NeedPause as exc:
                    BUS.error(f"已暂停：{exc}")
                    break
                except Stopped:
                    BUS.warn("已停止")
                    break
                except (UnipusError, RuntimeError) as exc:
                    BUS.error(f"{resource.name} 出错：{exc}")
                    continue
                self._refresh_points(resource)
            BUS.info(f"本轮结束：完成 {self.stats.tasks_done} 个任务，"
                     f"跳过 {self.stats.tasks_skipped} 个，失败 {self.stats.tasks_failed} 个，"
                     f"用时 {self.stats.elapsed_text}")
            return self.stats
        finally:
            self.stats.running = False

    def stop(self) -> None:
        self.stop_event.set()

    # ------------------------------------------------------------------ 单门课
    def _learn_resource(self, resource: CourseResource) -> None:
        self.api.course_resource_info(resource)
        course_graph = try_or_raise(
            lambda: CourseDetail.parse(self.api.all_tasks(resource.instance_id)),
            "解析课程任务树",
        )
        required = try_or_raise(
            lambda: self.api.required_part(resource.strategy_id, str(resource.id)),
            "读取必修任务",
        )
        total = try_or_raise(
            lambda: self.api.total_and_unit_situation(resource.id, self.api.user.app_user_id),
            "读取学习进度",
        )
        situation = parse_total_situation(total)
        units = situation["units"]
        detail = situation["detail"]

        self.stats.units_total = len(units)
        self.stats.units_done = sum(1 for u in units if u.finish_progress >= 100)
        self.stats.finished_points = int(detail.get("finishProgress") or 0)
        BUS.info(f"总进度 {self.stats.finished_points}% · 单元 {self.stats.units_done}/{self.stats.units_total}"
                 f" · 必修任务 {len(required['required'])} 个单元")

        if detail.get("finishProgress") is not None and float(detail.get("finishProgress") or 0) >= 100:
            BUS.info("这门课已经 100% 完成，跳过")
            return

        units_done_this_run = 0
        for unit in units:
            self._check_stop()
            if unit.finish_progress >= 100:
                BUS.info(f"{unit.caption} {unit.name} 已完成，跳过")
                self.stats.units_done += 1
                continue
            BUS.info(f"--- {unit.caption} {unit.name} ---")
            self.stats.unit_label = f"{unit.caption} {unit.name}"
            self._learn_unit(resource, course_graph, required, unit.node_id, unit.caption, unit.name)
            self._pace(self.profile["unit_gap"], "单元之间停顿")
            units_done_this_run += 1
            if self.profile["rest_every"] and units_done_this_run % self.profile["rest_every"] == 0:
                self._rest()

    def _learn_unit(self, resource: CourseResource, course: CourseDetail,
                    required: Dict[str, Any], unit_node_id: str,
                    caption: str, name: str) -> None:
        task_ids = required["required"].get(unit_node_id) or []
        if not task_ids:
            BUS.info(f"{caption} 没有必修任务，跳过")
            return
        # 任务时间窗（拿不到就算了，不影响刷课）
        try:
            rt = self.api.task_time_info(resource.instance_id, unit_node_id)
            course.load_task_times(rt)
        except (UnipusError, RuntimeError) as exc:
            BUS.warn(f"获取任务时间窗失败（继续）：{exc}")

        try:
            unit_value = self.api.unit_task_situation(
                unit_node_id, resource.id, self.api.user.app_user_id, self.api.user.sso_id)
            progress = parse_unit_situation(unit_value)
        except (UnipusError, RuntimeError) as exc:
            BUS.warn(f"获取单元完成度失败（按未完成处理）：{exc}")
            progress = {}

        pending = [tid for tid in task_ids if progress.get(tid, 0) < 100]
        BUS.info(f"{caption}：共 {len(task_ids)} 个必修任务，待学 {len(pending)} 个")
        for task_id in pending:
            self._check_stop()
            node = course.node(task_id)
            label = node.label if node else task_id
            self.stats.task_label = label
            try:
                ok = self._learn_task(resource, course, task_id, label)
            except Stopped:
                raise
            except (UnipusError, RuntimeError) as exc:
                BUS.error(f"任务 {label} 失败：{exc}")
                self.stats.tasks_failed += 1
                continue
            if ok:
                self.stats.tasks_done += 1
            else:
                self.stats.tasks_skipped += 1
            self._pace_jitter()

    # ------------------------------------------------------------------ 单个任务
    def _learn_task(self, resource: CourseResource, course: CourseDetail,
                    task_id: str, label: str) -> bool:
        start_time, end_time = course.task_window(task_id)
        now = int(time.time())
        if start_time and end_time and not (start_time < now < end_time):
            BUS.info(f"{label}：不在开放时间内（{_fmt_ts(start_time)} ~ {_fmt_ts(end_time)}），跳过")
            return False

        try:
            types = course.question_types(task_id)
        except UnknownQuestionType as exc:
            BUS.warn(f"{label}：{exc}，跳过")
            return False

        node = course.node(task_id)
        question_num = node.question_num if node else 0
        if not types:
            return False
        if any(t in BaseType.INVALID_TYPES for t in types):
            BUS.info(f"{label}：题型 {'/'.join(types)} 暂不支持，跳过")
            return False
        if question_num > 1 and not self.config.get_bool("study", "multi_question", False):
            BUS.info(f"{label}：包含 {question_num} 道小题，默认跳过（可在配置里开启 multi_question）")
            return False

        if BaseType.is_preset(types):
            # 纯学习任务本来就没有答案，直接交"学完了"
            body = submit_mod.build_preset_body(task_id, resource.instance_id, self.api.open_id)
            return self._submit(body, label, task_id, resource.instance_id)

        if self.answer_provider == "None":
            BUS.info(f"{label}：答案来源设为「不使用」，跳过需要作答的任务")
            return False

        # 需要答案
        decrypted = ""
        try:
            decrypted = self.api.answer(resource.instance_id, task_id)
        except UnipusError as exc:
            BUS.warn(f"{label}：取平台答案失败（{exc}），尝试 LLM 兜底")

        answers: List[List[str]] = []
        instance_ids: List[int] = []
        for index in range(max(1, question_num)):
            qtype = types[index] if index < len(types) else types[0]
            values = answer_mod.extract_answers(decrypted, index, qtype) if decrypted else []
            if not values and self.answer_provider in ("LLM", "Platform") and self._llm and self._llm.enabled:
                content = answer_mod.question_content(
                    answer_mod.parse_answer_payload(decrypted)[index]) if decrypted else ""
                if content:
                    values = self._llm.answer(content, qtype, answer_mod.question_options(
                        answer_mod.parse_answer_payload(decrypted)[index]))
            answers.append(values)
            instance_ids.append(answer_mod.answer_instance_id(decrypted, index) if decrypted else 0)

        if not any(answers):
            BUS.warn(f"{label}：既没有平台答案也没有 LLM 答案，跳过（不交空卷）")
            return False

        if len(answers) == 1:
            body = submit_mod.build_answer_body(
                instance_ids[0], answers[0], task_id, resource.instance_id,
                self.api.open_id, types[0])
        else:
            body = submit_mod.build_multi_body(
                instance_ids, answers, task_id, resource.instance_id, self.api.open_id, types)
        return self._submit(body, label, task_id, resource.instance_id)

    # ------------------------------------------------------------------ 提交
    def _submit(self, body: Dict[str, Any], label: str, task_id: str,
                instance_id: str = "") -> bool:
        """交卷并做频率控制；返回 True 表示这次任务拿到分/完成。"""
        for attempt in range(1, 4):
            self._check_stop()
            self.api.http.rate_limiter.acquire(self.stop_event)
            self._pace(self.submit_grace, "提交前停顿")
            try:
                payload = self.api.submit(body)
            except UnipusError as exc:
                if exc.code in (600001, 600002):
                    BUS.warn(f"{label}：提交太频繁，休息 2 分钟后重试（{attempt}/3）")
                    self._sleep_interruptible(120, "等待提交冷却")
                    continue
                raise
            return self._verify(label, task_id, payload, instance_id)
        BUS.warn(f"{label}：连续被限流，跳过")
        return False

    def _verify(self, label: str, task_id: str, payload: Dict[str, Any],
                instance_id: str = "") -> bool:
        """交完卷再看一眼任务信息，防"交上去了但 0 分"。

        源码的判定条件比较细：只有 ``answerList`` 里出现 ``questionType`` 为 1 或 3
        的题目（即真正的客观题）时，0 分才意味着"答错了"；纯学习任务本来就没有分，
        不能算异常。所以这里**只在得分为 0 时**才去拉一次 task_info。
        """
        data = payload.get("data") or {}
        version = str(data.get("version") or "")
        state = data.get("state") or {}
        score_avg: Optional[float] = None
        if isinstance(state, dict):
            score_avg = state.get("score_avg")
        if score_avg is None:
            BUS.info(f"{label}：已提交（服务端未给分）")
            return True
        try:
            score_avg = float(score_avg)
        except (TypeError, ValueError):
            return True

        if score_avg > 0:
            self._zero_score_streak = 0
            BUS.info(f"{label}：提交成功，得分 {score_avg:g}")
            return True

        if not self._counted_questions(instance_id, task_id, version):
            # 纯学习任务没有分数，0 分是正常的
            return True

        self._zero_score_streak += 1
        BUS.warn(f"{label}：得分为 0（连续第 {self._zero_score_streak} 次）")
        if self.config.get_bool("study", "stop_on_zero", True) and self._zero_score_streak >= 3:
            raise NeedPause("连续 3 个任务得分为 0，可能是答案不兼容或接口变了，已自动停止以保护成绩")
        return True

    def _counted_questions(self, instance_id: str, task_id: str, version: str) -> bool:
        """任务里是否有会被计分的客观题（questionType 1 或 3）。查不到就当没有。"""
        if not instance_id or not version:
            return False
        try:
            payload = self.api.task_info(instance_id, task_id, version)
        except (UnipusError, RuntimeError) as exc:
            BUS.warn(f"校验得分失败（按 0 分处理）：{exc}")
            return True
        try:
            extend = (((payload.get("data") or {}).get("state") or {}).get("__EXTEND_DATA__")
                      or {})
            answer_list = ((extend.get("__SUMMARY__") or {}).get("answerList") or {})
            for item in answer_list.values():
                if isinstance(item, dict) and item.get("questionType") in (1, 3):
                    return True
        except (AttributeError, TypeError):
            return True
        return False

    # ------------------------------------------------------------------ 节奏
    def _pace_jitter(self) -> None:
        base = self.profile["task_gap"]
        jitter = self.profile["jitter"]
        if not base and not jitter:
            return
        delay = base + random.randint(-min(jitter, base), jitter) if jitter else base
        self._pace(max(300, delay) if delay else 0, "任务之间停顿")

    def _rest(self) -> None:
        low, high = self.profile["rest_min"], self.profile["rest_max"]
        seconds = random.randint(min(low, high), max(low, high))
        BUS.info(f"随机休息 {seconds} 秒（模拟人离开）")
        self._sleep_interruptible(seconds, "休息中")

    def _pace(self, millis: int, why: str) -> None:
        if millis <= 0:
            return
        BUS.debug(f"{why} {millis / 1000:.1f}s")
        self._sleep_interruptible(millis / 1000.0, why)

    def _sleep_interruptible(self, seconds: float, why: str) -> None:
        """可被"停止"打断的 sleep。"""
        deadline = time.monotonic() + seconds
        while True:
            if self.stop_event.is_set():
                raise Stopped()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            self.stop_event.wait(min(0.5, remaining))

    def _check_stop(self) -> None:
        if self.stop_event.is_set():
            raise Stopped()

    def _refresh_points(self, resource: CourseResource) -> None:
        """刷完一门课回读一次课程列表，刷新"已完成/总任务点"。"""
        try:
            for course in self.api.course_list():
                for res in course.resources:
                    if res.id == resource.id:
                        resource.finish_points = res.finish_points
                        resource.total_points = res.total_points
                        self.stats.finished_points = res.finish_points
                        self.stats.total_points = res.total_points
                        BUS.info(f"{resource.name}：{resource.progress_text}")
                        return
        except (UnipusError, RuntimeError) as exc:
            BUS.warn(f"刷新课程进度失败：{exc}")


def try_or_raise(func: Callable[[], Any], what: str) -> Any:
    try:
        return func()
    except (UnipusError, RuntimeError, ValueError) as exc:
        raise UnipusError(f"{what}失败：{exc}") from exc


def _fmt_ts(ts: int) -> str:
    if not ts:
        return "不限"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
