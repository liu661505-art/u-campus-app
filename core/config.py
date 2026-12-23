# -*- coding: utf-8 -*-
"""
配置读写
========

配置文件 ``config.ini`` 与界面上的控件一一对应。设计上刻意保持"人类可读、可手改"，
并且**写入是原子的**（先写临时文件再替换），避免程序被杀掉时留下半截文件。

分节（section）
----------------
``[account]``   登录方式与账号
``[study]``     刷课节奏、速度档位、并发
``[answer]``    题库 / LLM 答题
``[network]``   代理、超时、重试
``[ui]``        界面记忆（窗口尺寸、日志行数）
"""

from __future__ import annotations

import configparser
import io
import os
import tempfile
from typing import Any, Dict, List, Optional, Tuple

#: 项目根目录（core/ 的上一层）。可用环境变量 UCAMPUS_HOME 指到别处，
#: 测试或想放便携配置时用得上。
BASE_DIR = os.environ.get("UCAMPUS_HOME") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, "config.ini")
COOKIE_PATH = os.path.join(BASE_DIR, "cookies.json")
#: 保存「jwt + Cookie」的完整登录态，用于免密启动
SESSION_PATH = os.path.join(BASE_DIR, "session.json")
LOG_DIR = os.path.join(BASE_DIR, "日志")

#: 速度档位 -> 各节奏参数（毫秒）
#:   task_gap     : 两个任务之间的停顿基准
#:   jitter       : 停顿的随机抖动上限（±）
#:   unit_gap     : 两个单元之间的停顿
#:   rest_every   : 每学完几个单元休息一次（0 = 不休息）
#:   rest_range   : 休息时长区间（秒）
SPEED_PROFILES: Dict[str, Dict[str, int]] = {
    "conservative": {"task_gap": 9000, "jitter": 4000, "unit_gap": 25000,
                     "rest_every": 2, "rest_min": 120, "rest_max": 300},
    "standard":     {"task_gap": 4500, "jitter": 2500, "unit_gap": 12000,
                     "rest_every": 3, "rest_min": 60, "rest_max": 180},
    "fast":         {"task_gap": 1500, "jitter": 800, "unit_gap": 4000,
                     "rest_every": 0, "rest_min": 0, "rest_max": 0},
}

SPEED_LABELS: List[Tuple[str, str]] = [
    ("保守（最安全，慢）", "conservative"),
    ("标准（推荐）", "standard"),
    ("快速（有风险）", "fast"),
]

ANSWER_PROVIDERS: List[Tuple[str, str]] = [
    ("不使用（只刷任务点，不答题）", "None"),
    ("平台自带答案（优先）+ LLM 兜底", "Platform"),
    ("AI 大模型（DeepSeek / OpenAI 兼容）", "LLM"),
]

DEFAULTS: Dict[str, Dict[str, str]] = {
    "account": {
        "use_cookies": "false",
        "username": "",
        "password": "",
    },
    "study": {
        "speed_mode": "standard",
        "task_gap_ms": "",          # 空 = 用档位默认值
        "jitter_ms": "",
        "unit_gap_ms": "",
        "rest_every": "",
        "rest_min": "",
        "rest_max": "",
        "submit_grace_ms": "600",   # 每次点提交前的固定停顿
        "concurrency": "1",
        "skip_completed": "true",
        "stop_on_zero": "true",
        "multi_question": "false",
        "max_submit_per_minute": "5",
        "last_courses": "",         # 上次勾选的课程资源 id，逗号分隔
    },
    "answer": {
        "provider": "Platform",
        "submit": "true",
        "endpoint": "https://api.deepseek.com",
        "key": "",
        "model": "deepseek-chat",
        "temperature": "0",
        "timeout": "60",
    },
    "duration": {
        "target_minutes": "30",
        "max_segment_seconds": "900",
    },
    "network": {
        "proxy": "",
        "timeout": "20",
        "retry": "2",
    },
    "ui": {
        "window": "1280x860",
        "max_log_lines": "5000",
    },
}


def _as_bool(value: str, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y"}


def _as_int(value: str, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


class Config:
    """config.ini 的薄封装，所有读写都走这里。"""

    def __init__(self, path: Optional[str] = None):
        # 注意：默认值不能在函数签名里写死 CONFIG_PATH，否则一旦想改路径
        # （测试、便携模式）就不生效了
        self.path = path or CONFIG_PATH
        self.parser = configparser.ConfigParser(interpolation=None)
        self.load()

    # ------------------------------------------------------------------ 读写
    def load(self) -> None:
        """读取磁盘配置；缺失的键用 DEFAULTS 补齐（不落盘）。"""
        self.parser = configparser.ConfigParser(interpolation=None)
        if os.path.exists(self.path):
            try:
                self.parser.read(self.path, encoding="utf-8")
            except (configparser.Error, UnicodeDecodeError):
                # 配置损坏时退回默认值，但把坏文件备份下来，不让用户丢数据
                try:
                    os.replace(self.path, self.path + ".broken")
                except OSError:
                    pass
                self.parser = configparser.ConfigParser(interpolation=None)
        for section, values in DEFAULTS.items():
            if not self.parser.has_section(section):
                self.parser.add_section(section)
            for key, value in values.items():
                if not self.parser.has_option(section, key):
                    self.parser.set(section, key, value)

    def save(self) -> None:
        """原子写盘：临时文件 + replace，避免中断留下半截配置。"""
        buf = io.StringIO()
        self.parser.write(buf)
        directory = os.path.dirname(os.path.abspath(self.path)) or "."
        fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(buf.getvalue())
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ------------------------------------------------------------------ getter
    def get(self, section: str, key: str, fallback: str = "") -> str:
        return self.parser.get(section, key, fallback=fallback)

    def get_bool(self, section: str, key: str, fallback: bool = False) -> bool:
        return _as_bool(self.get(section, key, ""), fallback)

    def get_int(self, section: str, key: str, fallback: int = 0) -> int:
        return _as_int(self.get(section, key, ""), fallback)

    def set(self, section: str, key: str, value: Any) -> None:
        if not self.parser.has_section(section):
            self.parser.add_section(section)
        if isinstance(value, bool):
            value = "true" if value else "false"
        self.parser.set(section, key, "" if value is None else str(value))

    # ------------------------------------------------------------ 业务参数
    @property
    def speed_mode(self) -> str:
        mode = self.get("study", "speed_mode", "standard").strip()
        return mode if mode in SPEED_PROFILES else "standard"

    @property
    def profile(self) -> Dict[str, int]:
        """当前档位的节奏参数，并允许 config.ini 里的显式覆盖。"""
        base = dict(SPEED_PROFILES[self.speed_mode])
        overrides = {
            "task_gap": _as_int(self.get("study", "task_gap_ms", ""), -1),
            "jitter": _as_int(self.get("study", "jitter_ms", ""), -1),
            "unit_gap": _as_int(self.get("study", "unit_gap_ms", ""), -1),
            "rest_every": _as_int(self.get("study", "rest_every", ""), -1),
            "rest_min": _as_int(self.get("study", "rest_min", ""), -1),
            "rest_max": _as_int(self.get("study", "rest_max", ""), -1),
        }
        for key, value in overrides.items():
            if value >= 0:
                base[key] = value
        return base

    def selected_course_ids(self) -> List[str]:
        raw = self.get("study", "last_courses", "")
        return [item.strip() for item in raw.split(",") if item.strip()]

    def set_selected_course_ids(self, ids: List[str]) -> None:
        self.set("study", "last_courses", ",".join(str(i) for i in ids))
