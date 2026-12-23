# -*- coding: utf-8 -*-
"""
日志总线
========

界面需要"实时看到程序在干什么"，而核心逻辑又跑在工作线程里。这里用最朴素的办法：
一个进程级的 :class:`LogBus`，核心代码只管 ``bus.info(...)``，界面注册监听器把行塞进
``queue.Queue``，主线程再批量取。

设计要点
--------
* 线程安全：内部持锁，监听器异常不影响业务。
* 可截断：界面只保留最近 N 行，避免日志把内存吃光。
* 可落盘：同时写 ``日志/日期.log``，方便事后甩给作者排查。
"""

from __future__ import annotations

import datetime as _dt
import os
import threading
import traceback
from typing import Callable, List, Optional

LEVELS = {"debug": 10, "info": 20, "warn": 30, "error": 40}

Listener = Callable[[str, str], None]


class LogBus:
    """极简发布/订阅日志总线。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._listeners: List[Listener] = []
        self._file_path: Optional[str] = None
        self._file_lock = threading.Lock()
        self.min_level = LEVELS["info"]

    # ------------------------------------------------------------------ 订阅
    def subscribe(self, listener: Listener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: Listener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    # ------------------------------------------------------------------ 落盘
    def set_log_file(self, path: str) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._file_path = path

    # ------------------------------------------------------------------ 发送
    def emit(self, level: str, message: str) -> None:
        level = level if level in LEVELS else "info"
        if LEVELS[level] < self.min_level:
            return
        stamp = _dt.datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"

        if self._file_path:
            try:
                with self._file_lock:
                    with open(self._file_path, "a", encoding="utf-8") as handle:
                        handle.write(f"{_dt.datetime.now():%Y-%m-%d %H:%M:%S} [{level.upper()}] {message}\n")
            except OSError:
                pass

        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(level, line)
            except Exception:  # 监听器自己的锅，不能影响业务线程
                pass

    # 便捷方法
    def debug(self, message: str) -> None:
        self.emit("debug", message)

    def info(self, message: str) -> None:
        self.emit("info", message)

    def warn(self, message: str) -> None:
        self.emit("warn", message)

    def error(self, message: str) -> None:
        self.emit("error", message)

    def exception(self, message: str, exc: BaseException) -> None:
        detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        self.emit("error", f"{message}：{detail}")


#: 全局单例，核心与界面共用
BUS = LogBus()