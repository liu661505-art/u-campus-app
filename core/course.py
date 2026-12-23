# -*- coding: utf-8 -*-
"""
课程任务树
==========

U校园的课程结构是 edX 风格的嵌套树：

    course
      └── units[]           角色 unit
            └── children[]  角色 section / node / group / link
                  └── ...

真正能"学"的是**叶子节点**（没有 ``children`` 的节点），它们带 ``question_num``
和 ``base``（题型，逗号分隔）。一套任务可能有多个小题，每个小题一个题型。

本模块负责把这棵树解析成 Python 对象，并提供三件事：

1. ``node(task_id)``        按 id 取节点（O(1)）
2. ``question_types(task_id)`` 取该任务的题型列表
3. ``task_times``           从 ``course_progress`` 接口灌入的开放时间段
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


class UnknownQuestionType(Exception):
    pass


def _camel_to_kebab(text: str) -> str:
    return re.sub(r"([a-z])([A-Z])", r"\1-\2", text or "")


class BaseType:
    """题型常量（与源码 ``CourseDetail.Node.BaseType`` 对齐）。"""

    MATERIAL_BANKED_CLOZE = "material-banked-cloze"
    SINGLE_CHOICE = "single-choice"
    SHORT_ANSWER = "short_answer"
    TRANSLATION = "translation"
    TEXT_LEARN = "text-learn"
    DISCUSSION = "discussion"
    INPUT = "input"
    VIDEO_POINT_READ = "video-point-read"
    RICH_TEXT_READ = "rich-text-read"
    VOCABULARY = "vocabulary"
    SEQUENCE = "sequence"
    BASIC_SCOOP_CONTENT = "basic-scoop-content"
    VIDEO_POPUP = "video-popup"
    WRITING = "writing"
    MULTI_FILE_UPLOAD = "multiFileUpload"
    EXIT_TICKET = "exit-ticket"
    MULTICHOICE = "multichoice"
    UNKNOWN = "__unknown__"

    ALL = (
        MATERIAL_BANKED_CLOZE, SINGLE_CHOICE, SHORT_ANSWER, TRANSLATION, TEXT_LEARN,
        DISCUSSION, INPUT, VIDEO_POINT_READ, RICH_TEXT_READ, VOCABULARY, SEQUENCE,
        BASIC_SCOOP_CONTENT, VIDEO_POPUP, WRITING, MULTI_FILE_UPLOAD, EXIT_TICKET,
        MULTICHOICE,
    )

    #: 纯学习型任务：不需要答案，直接提交即算完成
    PRESET_MODES = (RICH_TEXT_READ, TEXT_LEARN, VOCABULARY, INPUT, VIDEO_POINT_READ)

    #: 学习型任务（含讨论），提交类型用 2
    STUDY_MODES = (RICH_TEXT_READ, TEXT_LEARN, VIDEO_POPUP, VOCABULARY, DISCUSSION,
                   INPUT, VIDEO_POINT_READ)

    #: 暂不支持，直接跳过
    INVALID_TYPES = (DISCUSSION, MULTI_FILE_UPLOAD, EXIT_TICKET, MULTICHOICE, UNKNOWN)

    _LOOKUP: Dict[str, str] = {}

    @classmethod
    def _build(cls) -> None:
        table: Dict[str, str] = {}
        for value in cls.ALL:
            table[value.lower()] = value
            table[value.replace("_", "-").lower()] = value
            table[_camel_to_kebab(value).lower()] = value
        # 兼容几个常见的别名
        table.update({
            "multi-file-upload": cls.MULTI_FILE_UPLOAD,
            "multiple-choice": cls.MULTICHOICE,
            "short-answer": cls.SHORT_ANSWER,
        })
        cls._LOOKUP = table

    @classmethod
    def of(cls, raw: str) -> str:
        """宽松解析题型字符串；认不出来一律 UNKNOWN。"""
        if not cls._LOOKUP:
            cls._build()
        key = (raw or "").strip().lower()
        if not key:
            return cls.UNKNOWN
        return cls._LOOKUP.get(key) or cls._LOOKUP.get(key.replace("_", "-")) or cls.UNKNOWN

    @classmethod
    def is_preset(cls, types: List[str]) -> bool:
        return bool(types) and all(t in cls.PRESET_MODES for t in types)


@dataclass
class TaskNode:
    """树上的一个节点。"""

    id: str = ""
    role: str = ""
    caption: str = ""
    name: str = ""
    url: str = ""
    ref_out: str = ""
    question_num: int = 0
    bases: List[str] = field(default_factory=list)
    tab_type: str = ""
    link_type: str = ""
    children: List["TaskNode"] = field(default_factory=list)

    @property
    def is_leaf(self) -> bool:
        return not self.children

    @property
    def label(self) -> str:
        return self.caption or self.name or self.id


class CourseDetail:
    """课程任务树 + 任务时间窗。"""

    def __init__(self) -> None:
        self.name = ""
        self.type = "unknown"
        self.units: List[TaskNode] = []
        self.index: Dict[str, TaskNode] = {}
        self.start_times: Dict[str, int] = {}
        self.end_times: Dict[str, int] = {}

    # ------------------------------------------------------------------ 解析
    @classmethod
    def parse(cls, course_json: Dict[str, Any]) -> "CourseDetail":
        if not isinstance(course_json, dict):
            raise ValueError("课程任务树不是 JSON 对象")
        detail = cls()
        detail.name = str(course_json.get("name") or "")
        detail.type = str(course_json.get("type") or "unknown")
        for raw_unit in course_json.get("units") or []:
            unit = cls._traverse(raw_unit, detail.index)
            if unit is not None:
                detail.units.append(unit)
        if not detail.units:
            raise ValueError("课程任务树里没有 units")
        return detail

    @classmethod
    def _traverse(cls, raw: Any, index: Dict[str, TaskNode]) -> Optional[TaskNode]:
        if not isinstance(raw, dict):
            return None
        node = TaskNode(
            id=str(raw.get("id") or raw.get("url") or ""),
            role=str(raw.get("role") or ""),
            caption=str(raw.get("caption") or ""),
            name=str(raw.get("name") or "未命名"),
        )
        if node.role != "section":
            node.url = str(raw.get("url") or "")
            node.ref_out = str(raw.get("ref-out") or "")
        if node.id:
            index[node.id] = node
        children = raw.get("children")
        if children:
            for child_raw in children:
                child = cls._traverse(child_raw, index)
                if child is not None:
                    node.children.append(child)
        else:
            node.question_num = int(raw.get("question_num") or 0)
            node.bases = [BaseType.of(part) for part in str(raw.get("base") or "unknown").split(",")]
            node.tab_type = str(raw.get("tab_type") or "unknown")
            if node.role == "link":
                node.link_type = str(raw.get("linkType") or "unknown")
        return node

    # ------------------------------------------------------------------ 查询
    def node(self, task_id: str) -> Optional[TaskNode]:
        return self.index.get(str(task_id))

    def question_types(self, task_id: str) -> List[str]:
        node = self.node(task_id)
        if node is None:
            raise UnknownQuestionType(f"找不到任务节点：{task_id}")
        if BaseType.UNKNOWN in node.bases:
            raise UnknownQuestionType(f"未知题型：{task_id}")
        if node.role not in ("group", "link"):
            raise UnknownQuestionType(f"{task_id} 不是可作答任务（role={node.role}）")
        return node.bases

    def question_type(self, task_id: str, index: int = 0) -> str:
        node = self.node(task_id)
        if node is None or index >= len(node.bases):
            raise UnknownQuestionType(f"找不到题型：{task_id}[{index}]")
        value = node.bases[index]
        if value == BaseType.UNKNOWN:
            raise UnknownQuestionType(f"未知题型：{task_id}[{index}]")
        return value

    # -------------------------------------------------------------- 时间窗
    def load_task_times(self, rt: Dict[str, Any]) -> None:
        """灌入 ``course_progress`` 接口的 ``rt.leafs``。"""
        leafs = (rt or {}).get("leafs") or {}
        for node_id, info in leafs.items():
            if not isinstance(info, dict):
                continue
            # 源码里字段层级有两种写法：leafs[id].start_time 与
            # leafs[id].strategies.start_time，两种都兼容（见 API_SPEC 7.2）
            source = info
            strategies = info.get("strategies")
            if isinstance(strategies, dict) and ("start_time" in strategies or "end_time" in strategies):
                source = strategies
            self.start_times[str(node_id)] = int(source.get("start_time") or 0)
            self.end_times[str(node_id)] = int(source.get("end_time") or 0)

    def task_window(self, task_id: str) -> tuple[int, int]:
        return self.start_times.get(str(task_id), 0), self.end_times.get(str(task_id), 0)


@dataclass
class UnitProgress:
    """单元进度（来自 totalAndUnitSituation）。"""

    node_id: str
    caption: str
    name: str
    finish_progress: float = 0.0
    duration: int = 0
    score: float = 0.0
    required: bool = True


def parse_total_situation(value: Dict[str, Any]) -> Dict[str, Any]:
    """把总进度响应整理成 ``{"detail": {...}, "units": [UnitProgress...]}``。"""
    detail = value.get("totalDetail") or {}
    units = [
        UnitProgress(
            node_id=str(raw.get("nodeId") or ""),
            caption=str(raw.get("caption") or ""),
            name=str(raw.get("name") or ""),
            finish_progress=float(raw.get("finishProgress") or 0),
            duration=int(raw.get("duration") or 0),
            score=float(raw.get("score") or 0),
            required=bool(raw.get("required", True)),
        )
        for raw in (value.get("unitList") or [])
        if raw.get("nodeId")
    ]
    return {"detail": detail, "units": units}


def parse_unit_situation(value: Dict[str, Any]) -> Dict[str, float]:
    """把单元进度响应摊平成 ``{nodeId: finishProgress}``，递归所有层级。"""
    result: Dict[str, float] = {}

    def walk(items: List[Any]) -> None:
        for item in items or []:
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("nodeId") or "")
            if node_id:
                result[node_id] = float(item.get("finishProgress") or 0)
            children = item.get("children")
            if children:
                walk(children)

    walk(value.get("list") or [])
    return result