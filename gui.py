# -*- coding: utf-8 -*-
"""
U校园自动刷课 —— 图形界面
=========================

界面骨架照抄 ``xxt-auto/gui.py`` 的观感：左边浅灰蓝参数栏，右边深色终端风日志，
底部一条状态栏。所有耗时动作（登录、查课程、刷课）都在**工作线程**里跑，
主线程只负责画界面和消费队列，绝不阻塞 Tk 事件循环。

    python gui.py

只依赖标准库 + requests；不需要安装任何 GUI 框架。
"""

from __future__ import annotations

import os
import queue
import re
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
from typing import Any, Dict, List, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.api import Course, CourseResource, UnipusAPI, UnipusError  # noqa: E402
from core.config import (  # noqa: E402
    ANSWER_PROVIDERS,
    LOG_DIR,
    SPEED_LABELS,
    Config,
)
from core.engine import EngineStats, Stopped, StudyEngine  # noqa: E402
from core.duration import DurationEngine, DurationStats  # noqa: E402
from core.logbus import BUS  # noqa: E402
from core.http import parse_login_payload  # noqa: E402

# --------------------------------------------------------------------------- #
# 常量（与学习通版保持一致）
# --------------------------------------------------------------------------- #
BG = "#f3f6f9"
TEXT_FG = "#22303c"
TEXT_MUTED = "#607587"
ACCENT = "#2f6fdb"

UI_FONT = ("Microsoft YaHei UI", 9)
UI_BOLD = ("Microsoft YaHei UI", 9, "bold")
UI_SMALL = ("Microsoft YaHei UI", 8)
LOG_FONT = ("Consolas", 9)
LOG_BG = "#12171e"
LOG_FG = "#d9e4ee"

MAX_LOG_LINES = 5000
DRAIN_INTERVAL_MS = 120
QUEUE_BATCH = 600
TICK_INTERVAL_MS = 1000

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*(?:\x07|\x1b\\)")


def _strip_ansi(text: str) -> str:
    try:
        return _ANSI_RE.sub("", text)
    except Exception:
        return text


def _center_window(win: tk.Misc, width: int, height: int) -> None:
    """窗口居中，垂直上移 24px；窗口大于屏幕时自动收缩到 94% 以内。"""
    try:
        win.update_idletasks()
        screen_w, screen_h = win.winfo_screenwidth(), win.winfo_screenheight()
        width = min(width, int(screen_w * 0.94))
        height = min(height, int(screen_h * 0.90))
        x = max(0, int((screen_w - width) / 2))
        y = max(0, int((screen_h - height) / 2) - 24)
        win.geometry(f"{width}x{height}+{x}+{y}")
    except Exception:
        try:
            win.geometry(f"{width}x{height}")
        except Exception:
            pass


def _fmt_elapsed(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _center_over(win: tk.Misc, parent: tk.Misc, width: int, height: int) -> None:
    """把子窗口摆在父窗口中间（略偏上）。"""
    try:
        win.update_idletasks()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        x = max(0, px + (pw - width) // 2)
        y = max(0, py + (ph - height) // 3)
        win.geometry(f"{width}x{height}+{x}+{y}")
    except Exception:
        try:
            win.geometry(f"{width}x{height}")
        except Exception:
            pass


def _mask_account(value: str) -> str:
    value = str(value or "")
    if len(value) <= 4:
        return value[:1] + "***" if value else ""
    return f"{value[:3]}***{value[-4:]}"


# --------------------------------------------------------------------------- #
# 复用组件
# --------------------------------------------------------------------------- #
class ScrollableFrame(ttk.Frame):
    """带竖向滚动条的容器，内容放进 ``.inner``。"""

    def __init__(self, master: tk.Misc, width: int = 356, **kwargs: Any) -> None:
        super().__init__(master, style="Panel.TFrame", **kwargs)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, borderwidth=0, width=width)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vbar.pack(side="right", fill="y")
        self.inner = ttk.Frame(self.canvas, style="Panel.TFrame")
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(
            self._window, width=e.width))


class PlaceholderEntry(ttk.Entry):
    """空值失焦时显示灰色占位文字；取值用 :meth:`get_value`。"""

    def __init__(self, master: tk.Misc, placeholder: str, **kwargs: Any) -> None:
        super().__init__(master, **kwargs)
        self.placeholder = placeholder
        self._shown = False
        self.bind("<FocusIn>", self._hide, add="+")
        self.bind("<FocusOut>", self._show, add="+")
        self._show()

    def _show(self, *_args: Any) -> None:
        if self._shown or super().get():
            return
        self._shown = True
        self.insert(0, self.placeholder)
        self.configure(foreground=TEXT_MUTED)

    def _hide(self, *_args: Any) -> None:
        if not self._shown:
            return
        self._shown = False
        self.delete(0, "end")
        self.configure(foreground=TEXT_FG)

    def get_value(self) -> str:
        return "" if self._shown else super().get().strip()

    def set_value(self, value: str) -> None:
        self._hide()
        self.delete(0, "end")
        if value:
            self.insert(0, str(value))
        elif self.focus_get() is not self:
            self._show()


# --------------------------------------------------------------------------- #
# 主窗口
# --------------------------------------------------------------------------- #
def _ui_scale(root: tk.Misc) -> float:
    """当前屏幕相对 96 DPI 的缩放倍数（150% 屏 ≈ 1.5，200% 屏 ≈ 2.0）。"""
    try:
        return max(1.0, float(root.winfo_fpixels("1i")) / 96.0)
    except Exception:
        return 1.0


class UcampusApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.scale = _ui_scale(root)
        self.config = Config()
        self.queue: "queue.Queue[tuple]" = queue.Queue()
        self.api: Optional[UnipusAPI] = None
        self.engine: Optional[StudyEngine] = None
        self.duration_engine: Optional[DurationEngine] = None
        self.stop_event = threading.Event()
        self.worker: Optional[threading.Thread] = None
        self.courses: List[Course] = []
        self._list_items: List[CourseResource] = []
        self._running = False
        self._started_at = 0.0
        self._last_stats: Optional[EngineStats] = None

        self._build_ui()
        self._apply_styles()
        self._load_config_to_ui()
        BUS.subscribe(self._on_bus_log)
        BUS.set_log_file(os.path.join(LOG_DIR, time.strftime("%Y-%m-%d") + ".log"))
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(250, self._print_banner)
        self.root.after(DRAIN_INTERVAL_MS, self._drain_queue)
        self.root.after(TICK_INTERVAL_MS, self._tick)
        # 自动化/调试入口：启动后自动用已保存的账号登录并拉课程
        if os.environ.get("UCAMPUS_AUTOLOGIN") == "1":
            self.root.after(1200, self._query_courses)

    # ------------------------------------------------------------------ 样式
    def _apply_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", font=UI_FONT, background=BG, foreground=TEXT_FG)
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=TEXT_FG)
        style.configure("Section.TLabel", background=BG, foreground="#1d4e78", font=UI_BOLD)
        style.configure("Hint.TLabel", background=BG, foreground=TEXT_MUTED, font=UI_SMALL)
        style.configure("Value.TLabel", background=BG, foreground=ACCENT,
                        font=("Consolas", 9, "bold"))
        style.configure("TRadiobutton", background=BG, foreground=TEXT_FG)
        style.configure("TCheckbutton", background=BG, foreground=TEXT_FG)
        style.configure("TEntry", fieldbackground="#ffffff", foreground=TEXT_FG, padding=3)
        style.configure("TCombobox", fieldbackground="#ffffff", foreground=TEXT_FG, padding=2)
        style.configure("TButton", padding=(9, 4))
        style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", padding=(12, 5))
        style.map("Accent.TButton",
                  background=[("active", "#1f5cc4"), ("disabled", "#b7c8e4")],
                  foreground=[("disabled", "#f1f5fb")])
        style.configure("Bar.TFrame", background="#e7edf3")
        style.configure("Bar.TLabel", background="#e7edf3", foreground="#33485c", font=UI_FONT)
        style.configure("BarHint.TLabel", background="#e7edf3", foreground=TEXT_MUTED, font=UI_SMALL)

    # ------------------------------------------------------------------ 布局
    def _build_ui(self) -> None:
        self.root.title("U校园自动刷课")
        self.root.configure(background=BG)
        # 界面按 96 DPI 设计，实际尺寸乘以系统缩放，避免高分屏下"字大框小"被裁切
        self.root.minsize(int(900 * self.scale), int(580 * self.scale))
        _center_window(self.root, int(1120 * self.scale), int(780 * self.scale))
        self.root.grid_columnconfigure(0, weight=0, minsize=int(400 * self.scale))
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)
        self.root.grid_rowconfigure(1, weight=0)

        # 左栏 = 可滚动表单（上） + 固定操作按钮（下，永远可见）
        left_column = ttk.Frame(self.root)
        left_column.grid(row=0, column=0, sticky="nsew", padx=(10, 6), pady=(10, 6))
        left_column.grid_rowconfigure(0, weight=1)
        left_column.grid_columnconfigure(0, weight=1)
        left = ScrollableFrame(left_column, width=int(372 * self.scale))
        left.grid(row=0, column=0, sticky="nsew")
        self.form = left.inner
        self.form.grid_columnconfigure(0, weight=0)
        self.form.grid_columnconfigure(1, weight=1)

        fixed = ttk.Frame(left_column)
        fixed.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        fixed.grid_columnconfigure(0, weight=1)
        fixed.grid_columnconfigure(1, weight=1)
        self.btn_save = ttk.Button(fixed, text="保存配置", command=self._save_config_clicked)
        self.btn_save.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.btn_login = ttk.Button(fixed, text="登录并查课程", command=self._query_courses)
        self.btn_login.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        self.var_env = tk.StringVar(value="")
        ttk.Label(left_column, textvariable=self.var_env, style="Hint.TLabel",
                  wraplength=370, justify="left").grid(row=2, column=0, sticky="w", pady=(6, 0))

        right = ttk.Frame(self.root)
        right.grid(row=0, column=1, sticky="nsew", padx=(0, 10), pady=(10, 6))
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        self._build_form()
        self._build_toolbar(right)
        self._build_log(right)
        self._build_status()
        self._bind_wheel(left)

    def _row(self, label: str, widget: tk.Widget, hint: str = "", pady: int = 3) -> None:
        row = self._next_row()
        ttk.Label(self.form, text=label).grid(row=row, column=0, sticky="w", pady=pady)
        widget.grid(row=row, column=1, sticky="ew", pady=pady)
        if hint:
            # 提示文字单独占一行（跨两列），并占掉一个行号，避免和下一个控件重叠
            ttk.Label(self.form, text=hint, style="Hint.TLabel",
                      wraplength=int(330 * self.scale), justify="left").grid(
                row=row + 1, column=0, columnspan=2, sticky="w", pady=(0, 4))
            self._row_index = row + 1

    def _next_row(self) -> int:
        self._row_index = getattr(self, "_row_index", 0) + 1
        return self._row_index

    def _section(self, text: str) -> None:
        row = self._next_row()
        ttk.Label(self.form, text=text, style="Section.TLabel").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(10, 4))

    def _build_form(self) -> None:
        # ① 账号
        self._section("① 账号")
        self.login_mode = tk.StringVar(value="account")
        modes = ttk.Frame(self.form)
        modes.grid(row=self._next_row(), column=0, columnspan=2, sticky="w")
        ttk.Radiobutton(modes, text="账号 + 密码", value="account",
                        variable=self.login_mode).pack(side="left")
        ttk.Radiobutton(modes, text="复用 Cookie", value="cookie",
                        variable=self.login_mode).pack(side="left", padx=(14, 0))

        self.var_user = tk.StringVar()
        self.var_pass = tk.StringVar()
        ent_user = ttk.Entry(self.form, textvariable=self.var_user)
        ent_pass = ttk.Entry(self.form, textvariable=self.var_pass, show="*")
        self._row("账号", ent_user, hint="U校园的手机号 / 学号 / 邮箱")
        self._row("密码", ent_pass)

        cookie_row = ttk.Frame(self.form)
        cookie_row.grid(row=self._next_row(), column=0, columnspan=2, sticky="ew", pady=(2, 2))
        self.btn_cookie = ttk.Button(cookie_row, text="导入浏览器登录态", command=self._import_cookie_dialog)
        self.btn_cookie.pack(side="left")
        ttk.Label(cookie_row, text="（免密码、免验证码）", style="Hint.TLabel").pack(
            side="left", padx=(8, 0))

        # ② 课程
        self._section("② 课程（可多选）")
        list_frame = ttk.Frame(self.form)
        self.course_list = tk.Listbox(
            list_frame, selectmode="extended", height=7, activestyle="none",
            font=UI_FONT, bg="#ffffff", fg=TEXT_FG, selectbackground="#cfe0fb",
            selectforeground=TEXT_FG, relief="flat", highlightthickness=1,
            highlightbackground="#d5dde7", exportselection=False,
        )
        self._show_course_placeholder()
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.course_list.yview)
        self.course_list.configure(yscrollcommand=scroll.set)
        self.course_list.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        row = self._next_row()
        list_frame.grid(row=row, column=0, columnspan=2, sticky="ew", pady=3)
        ttk.Label(self.form, text="先点右下角「查课程」，再按住 Ctrl 多选", style="Hint.TLabel").grid(
            row=self._next_row(), column=0, columnspan=2, sticky="w", pady=(0, 2))

        # ③ 刷课节奏
        self._section("③ 刷课节奏")
        self.var_speed = tk.StringVar()
        self.cmb_speed = ttk.Combobox(self.form, state="readonly", width=22,
                                      values=[label for label, _ in SPEED_LABELS])
        self._row("速度档位", self.cmb_speed)

        self.var_skip = tk.BooleanVar(value=True)
        self.var_zero = tk.BooleanVar(value=True)
        self.var_multi = tk.BooleanVar(value=False)
        chk1 = ttk.Checkbutton(self.form, text="跳过已完成的任务", variable=self.var_skip)
        chk2 = ttk.Checkbutton(self.form, text="连续 0 分自动暂停（保护成绩）", variable=self.var_zero)
        chk3 = ttk.Checkbutton(self.form, text="尝试多小题任务（实验性）", variable=self.var_multi)
        for widget in (chk1, chk2, chk3):
            widget.grid(row=self._next_row(), column=0, columnspan=2, sticky="w")

        # ④ 答题
        self._section("④ 答题")
        self.var_provider = tk.StringVar()
        self.cmb_provider = ttk.Combobox(self.form, state="readonly", width=30,
                                         values=[label for label, _ in ANSWER_PROVIDERS])
        self._row("答案来源", self.cmb_provider)

        self.var_endpoint = tk.StringVar()
        self.var_key = tk.StringVar()
        self.var_model = tk.StringVar()
        self._row("API 地址", ttk.Entry(self.form, textvariable=self.var_endpoint, width=26))
        self._row("API Key", ttk.Entry(self.form, textvariable=self.var_key, width=26))
        self._row("模型名", ttk.Entry(self.form, textvariable=self.var_model, width=26),
                  hint="兼容 OpenAI 格式；DeepSeek 填 https://api.deepseek.com")

        # ⑤ 学习时长
        self._section("⑤ 刷学习时长（只计时，不交卷）")
        self.var_duration = tk.StringVar()
        self._row("目标时长（分钟）", ttk.Entry(self.form, textvariable=self.var_duration, width=12),
                  hint="只刷平台会计入总时长的必修任务，按每门课的必修任务平均分配；不改任务完成度或成绩")

    def _build_toolbar(self, parent: ttk.Frame) -> None:
        bar = ttk.Frame(parent)
        bar.grid(row=0, column=0, sticky="ew")
        self.btn_start = ttk.Button(bar, text="▶ 开始刷课", style="Accent.TButton",
                                    command=self._start)
        self.btn_duration = ttk.Button(bar, text="⏱ 刷时长", command=self._start_duration)
        self.btn_stop = ttk.Button(bar, text="■ 停止", command=self._stop, state="disabled")
        self.btn_courses = ttk.Button(bar, text="📚 查课程", command=self._query_courses)
        self.btn_openlog = ttk.Button(bar, text="📄 打开日志", command=self._open_logs)
        self.btn_clear = ttk.Button(bar, text="🧹 清空日志", command=self._clear_log)
        self.btn_start.pack(side="left")
        for widget in (self.btn_duration, self.btn_stop, self.btn_courses,
                       self.btn_openlog, self.btn_clear):
            widget.pack(side="left", padx=(8, 0))

    def _build_log(self, parent: ttk.Frame) -> None:
        frame = ttk.Frame(parent)
        frame.grid(row=1, column=0, sticky="nsew", pady=(8, 0))
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)
        self.log_text = scrolledtext.ScrolledText(
            frame, wrap="word", font=LOG_FONT,
            bg=LOG_BG, fg=LOG_FG, insertbackground=LOG_FG,
            selectbackground="#2f5c8a", selectforeground="#ffffff",
            relief="flat", borderwidth=0, padx=8, pady=6, height=20,
            state="disabled",
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")
        for tag, color in (("error", "#ff6b6b"), ("warn", "#f5c542"),
                           ("ok", "#7bd88f"), ("banner", "#4ea1ff"),
                           ("debug", "#7f93a8")):
            self.log_text.tag_configure(tag, foreground=color)

    def _build_status(self) -> None:
        bar = ttk.Frame(self.root, style="Bar.TFrame", padding=(12, 6))
        bar.grid(row=1, column=0, columnspan=2, sticky="ew")
        bar.grid_columnconfigure(0, weight=1)
        self.var_status = tk.StringVar(value="空闲")
        self.var_elapsed = tk.StringVar(value="已运行 00:00")
        self.var_stats = tk.StringVar(value="完成 0 · 跳过 0 · 失败 0")
        ttk.Label(bar, textvariable=self.var_status, style="Bar.TLabel").grid(
            row=0, column=0, sticky="w")
        ttk.Label(bar, textvariable=self.var_stats, style="BarHint.TLabel").grid(
            row=0, column=1, sticky="e", padx=(0, 18))
        ttk.Label(bar, textvariable=self.var_elapsed, style="BarHint.TLabel").grid(
            row=0, column=2, sticky="e")

    def _bind_wheel(self, left: ScrollableFrame) -> None:
        def on_wheel(event: tk.Event) -> None:
            try:
                widget = self.root.winfo_containing(event.x_root, event.y_root)
            except Exception:
                widget = None
            current = widget
            while current is not None:
                if current is left or current is left.canvas:
                    left.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
                    return
                current = getattr(current, "master", None)
        self.root.bind_all("<MouseWheel>", on_wheel, add="+")

    # ------------------------------------------------------------ 配置读写
    def _load_config_to_ui(self) -> None:
        cfg = self.config
        self.login_mode.set("cookie" if cfg.get_bool("account", "use_cookies") else "account")
        self.var_user.set(cfg.get("account", "username", ""))
        self.var_pass.set(cfg.get("account", "password", ""))
        mode = cfg.speed_mode
        label = next((text for text, value in SPEED_LABELS if value == mode), SPEED_LABELS[1][0])
        self.cmb_speed.set(label)
        self.var_skip.set(cfg.get_bool("study", "skip_completed", True))
        self.var_zero.set(cfg.get_bool("study", "stop_on_zero", True))
        self.var_multi.set(cfg.get_bool("study", "multi_question", False))
        provider = cfg.get("answer", "provider", "Platform")
        label = next((text for text, value in ANSWER_PROVIDERS if value == provider),
                     ANSWER_PROVIDERS[1][0])
        self.cmb_provider.set(label)
        self.var_endpoint.set(cfg.get("answer", "endpoint", ""))
        self.var_key.set(cfg.get("answer", "key", ""))
        self.var_model.set(cfg.get("answer", "model", "deepseek-chat"))
        self.var_duration.set(cfg.get("duration", "target_minutes", "30"))
        self.var_env.set(f"工程目录：{BASE_DIR}")

    def _collect_config(self) -> None:
        cfg = self.config
        cfg.set("account", "use_cookies", self.login_mode.get() == "cookie")
        cfg.set("account", "username", self.var_user.get().strip())
        cfg.set("account", "password", self.var_pass.get())
        speed_value = dict(SPEED_LABELS).get(self.cmb_speed.get(), "standard")
        cfg.set("study", "speed_mode", speed_value)
        cfg.set("study", "skip_completed", self.var_skip.get())
        cfg.set("study", "stop_on_zero", self.var_zero.get())
        cfg.set("study", "multi_question", self.var_multi.get())
        cfg.set("answer", "provider", dict(ANSWER_PROVIDERS).get(self.cmb_provider.get(), "Platform"))
        cfg.set("answer", "endpoint", self.var_endpoint.get().strip())
        cfg.set("answer", "key", self.var_key.get().strip())
        cfg.set("answer", "model", self.var_model.get().strip() or "deepseek-chat")
        cfg.set("duration", "target_minutes", self.var_duration.get().strip() or "30")
        selected = [str(resource.id) for resource in self._selected_resources()]
        cfg.set_selected_course_ids(selected)

    def _save_config_clicked(self) -> None:
        try:
            self._collect_config()
            self.config.save()
            self._log("ok", "配置已保存")
        except OSError as exc:
            messagebox.showerror("保存失败", f"写配置失败：{exc}")

    # ---------------------------------------------------------- 登录态导入
    def _import_cookie_dialog(self) -> None:
        """从浏览器复制 Cookie / Authorization 粘贴进来，免密免验证码。"""
        win = tk.Toplevel(self.root)
        win.title("导入浏览器登录态")
        win.configure(background=BG)
        win.transient(self.root)
        win.resizable(True, True)
        _center_over(win, self.root, 680, 500)

        ttk.Label(
            win,
            text=("最省事：在浏览器登录 uai.unipus.cn → F12 → Network → 刷新页面 →\n"
                  "右键任意一条对 uai.unipus.cn 的请求 → Copy → Copy as cURL (bash)，\n"
                  "把整条命令粘到下面，Cookie 和 Authorization 都会被自动认出来。\n\n"
                  "也可以手动粘这两行（能粘几行粘几行）：\n"
                  "    Cookie: ...\n"
                  "    Authorization: Bearer eyJ..."),
            style="Hint.TLabel", justify="left", wraplength=640,
        ).pack(anchor="w", padx=12, pady=(12, 6))

        text = tk.Text(
            win, height=12, wrap="word", font=("Consolas", 9),
            bg="#ffffff", fg=TEXT_FG, insertbackground=TEXT_FG,
            relief="flat", highlightthickness=1, highlightbackground="#d5dde7",
            padx=8, pady=6,
        )
        text.pack(fill="both", expand=True, padx=12, pady=(0, 8))

        row = ttk.Frame(win)
        row.pack(fill="x", padx=12, pady=(0, 12))

        def do_import() -> None:
            parsed = parse_login_payload(text.get("1.0", "end"))
            cookies = parsed.get("cookies") or []
            jwt = parsed.get("jwt") or ""
            if not cookies and not jwt:
                messagebox.showerror(
                    "解析失败",
                    "没认出 Cookie 也没认出 jwt。\n请确认复制的是 Request Headers 里的那一整行。",
                    parent=win,
                )
                return
            api = self._build_api()
            count = api.import_cookies(cookies) if cookies else 0
            if jwt:
                api.set_jwt(jwt)
            from core.config import SESSION_PATH
            try:
                api.save_session(SESSION_PATH)
            except OSError as exc:
                messagebox.showerror("保存失败", f"写 session.json 失败：{exc}", parent=win)
                return
            self.login_mode.set("cookie")
            self._log("ok", f"已导入登录态：Cookie {count} 条"
                            f"{'，jwt 已带' if jwt else '（没有 jwt，可能不够用）'}")
            win.destroy()
            # 立刻验证一次：成功就直接把课程刷出来，失败会弹原因
            self._query_courses()

        ttk.Button(row, text="导入", style="Accent.TButton", command=do_import).pack(side="right")
        ttk.Button(row, text="取消", command=win.destroy).pack(side="right", padx=(0, 8))
        text.focus_set()

    # ------------------------------------------------------------------ 日志
    def _log(self, level: str, message: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {message}"
        self.queue.put(("log", level, line))

    def _on_bus_log(self, level: str, line: str) -> None:
        """BUS 在工作线程里被调用，这里只做搬运。"""
        self.queue.put(("log", level, line))

    def _drain_queue(self) -> None:
        batch: List[tuple] = []
        try:
            for _ in range(QUEUE_BATCH):
                batch.append(self.queue.get_nowait())
        except queue.Empty:
            pass
        if batch:
            # 队列里混着两种消息：
            #   ("log", level, line)            日志
            #   ("state"/"error"/"courses"/"done", payload)  控制消息
            # 必须按长度区分，不能统一解包成三个值（曾经因为这事整个界面卡死）
            logs: List[tuple] = []
            others: List[tuple] = []
            for item in batch:
                if item and item[0] == "log" and len(item) >= 3:
                    logs.append((item[1], item[2]))
                else:
                    others.append(item)
            if logs:
                self._append_log(logs)
            for item in others:
                kind = item[0] if item else ""
                payload = item[1] if len(item) > 1 else None
                if kind == "courses":
                    self._fill_courses(payload or [])
                elif kind == "state":
                    self.var_status.set(str(payload or ""))
                elif kind == "error":
                    messagebox.showerror("出错了", str(payload))
                elif kind == "done":
                    self._set_running(False)
        self.root.after(DRAIN_INTERVAL_MS, self._drain_queue)

    def _append_log(self, entries: List[tuple]) -> None:
        text = self.log_text
        text.configure(state="normal")
        for level, line in entries:
            cleaned = _strip_ansi(str(line)).rstrip()
            if not cleaned:
                continue
            text.insert("end", cleaned + "\n", (level,) if level else ())
        total = int(text.index("end-1c").split(".")[0])
        if total > MAX_LOG_LINES:
            text.delete("1.0", f"{total - MAX_LOG_LINES}.0")
        text.see("end")
        text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self._log("debug", "🧹 日志已清空")

    def _open_logs(self) -> None:
        os.makedirs(LOG_DIR, exist_ok=True)
        try:
            os.startfile(LOG_DIR)  # type: ignore[attr-defined]
        except Exception:
            messagebox.showinfo("日志目录", LOG_DIR)

    def _print_banner(self) -> None:
        banner = [
            ("banner", "=" * 62),
            ("banner", "U校园 自动刷课 · 图形界面"),
            ("banner", f"工程目录：{BASE_DIR}"),
            ("banner", "提示：填好账号 → 点「登录并查课程」→ 勾选课程 → 点「▶ 开始刷课」"),
            ("banner", "=" * 62),
        ]
        self._append_log(banner)
        routes = [
            ("uai.unipus.cn", "业务接口"),
            ("sso.unipus.cn", "登录"),
            ("ucontent.unipus.cn", "学习内容"),
        ]
        self._log("debug", "目标域名：" + "，".join(f"{h}（{n}）" for h, n in routes))

    # ------------------------------------------------------------------ 状态
    def _set_running(self, running: bool) -> None:
        self._running = running
        state_main = "disabled" if running else "normal"
        self.btn_start.configure(state=state_main)
        self.btn_duration.configure(state=state_main)
        self.btn_login.configure(state=state_main)
        self.btn_courses.configure(state=state_main)
        self.btn_stop.configure(state="normal" if running else "disabled")
        if running:
            self._started_at = time.time()
            self.var_status.set("运行中 · 刷课")
        else:
            self.var_status.set("空闲")

    def _tick(self) -> None:
        if self._running:
            self.var_elapsed.set(f"已运行 {_fmt_elapsed(time.time() - self._started_at)}")
        duration_stats = self.duration_engine.stats if self.duration_engine else None
        if duration_stats is not None and (duration_stats.running or duration_stats.started_at):
            self.var_stats.set(
                f"时长 {duration_stats.elapsed_text} / {duration_stats.target_text}"
                f" · 必修 {duration_stats.done_items}/{duration_stats.total_items}")
            if duration_stats.running:
                label = duration_stats.current_label or ""
                self.var_status.set(
                    f"刷时长 · {label}" if label else "刷时长")
        stats = self.engine.stats if self.engine else None
        if stats is not None and (stats.running or stats.started_at):
            self._last_stats = stats
            parts = [f"完成 {stats.tasks_done}", f"跳过 {stats.tasks_skipped}",
                     f"失败 {stats.tasks_failed}"]
            if stats.units_total:
                parts.append(f"单元 {stats.units_done}/{stats.units_total}")
            self.var_stats.set(" · ".join(parts))
            if stats.running:
                label = stats.task_label or stats.unit_label or stats.resource_name
                if label:
                    self.var_status.set(f"运行中 · {label}")
        self.root.after(TICK_INTERVAL_MS, self._tick)

    # ------------------------------------------------------------------ 登录
    def _build_api(self) -> UnipusAPI:
        api = UnipusAPI(
            timeout=float(self.config.get("network", "timeout", "20") or 20),
            retry=int(self.config.get("network", "retry", "2") or 2),
            proxy=self.config.get("network", "proxy", ""),
            max_submit_per_minute=int(self.config.get("study", "max_submit_per_minute", "5") or 5),
        )
        return api

    def _snapshot_login(self) -> Dict[str, str]:
        """在主线程把界面上的登录信息取成普通字符串。

        Tk 的 StringVar 只能在主线程读；工作线程里调用会抛
        ``RuntimeError: main thread is not in main loop``。所以所有控件取值
        都必须先快照，再把快照交给线程。
        """
        return {
            "mode": self.login_mode.get(),
            "username": self.var_user.get().strip(),
            "password": self.var_pass.get(),
        }

    def _ensure_login(self, login: Optional[Dict[str, str]] = None) -> UnipusAPI:
        """完成登录；失败抛 UnipusError。

        :param login: 由 :meth:`_snapshot_login` 在主线程取好的快照。
                      不传则当场从界面读（只允许主线程调用）。
        """
        api = self._build_api()
        login = login or self._snapshot_login()
        mode = login["mode"]
        if mode == "cookie":
            from core.config import SESSION_PATH
            if not api.load_session(SESSION_PATH):
                raise UnipusError(
                    "还没有可用的登录态。请点「导入浏览器登录态」粘贴 Cookie，"
                    "或用账号密码登录一次。"
                )
        username = login["username"]
        password = login["password"]
        if mode == "account" and (not username or not password):
            raise UnipusError("请先填写账号和密码")
        if mode == "account":
            api.login(username, password)
        # cookie 模式：user 信息必须重新拉一次，用来校验登录态是否还有效
        try:
            api.refresh_user_info()
        except UnipusError as exc:
            if mode == "cookie":
                raise UnipusError(
                    f"{exc}\n提示：Cookie 只代表浏览器会话，U校园 的业务接口还认 "
                    "Authorization 里的 jwt。请在 Network 里把 "
                    "`Authorization: Bearer eyJ...` 那一行也一起复制进来。"
                ) from exc
            raise
        try:
            from core.config import SESSION_PATH as session_path
            api.save_session(session_path)
        except OSError:
            pass
        self.api = api
        return api

    def _query_courses(self) -> None:
        if self._running:
            return
        self._collect_config()
        self.config.save()
        self._set_running(True)
        self.var_status.set("正在登录并查询课程…")
        login = self._snapshot_login()  # 必须在主线程取

        def work() -> None:
            try:
                api = self._ensure_login(login)
                courses = api.course_list()
                self.queue.put(("courses", courses))
                self.queue.put(("state", "空闲"))
            except UnipusError as exc:
                BUS.error(str(exc))          # 同时落盘，方便事后排查
                self.queue.put(("error", str(exc)))
                self.queue.put(("state", "空闲"))
            except Exception as exc:  # noqa: BLE001 - 兜底，界面不炸
                BUS.exception("查询课程异常", exc)
                BUS.debug(traceback.format_exc())
                self.queue.put(("error", f"查询课程异常：{exc}"))
            finally:
                self.queue.put(("done", None))

        threading.Thread(target=work, daemon=True, name="query").start()

    def _show_course_placeholder(self) -> None:
        """课程列表为空时给一行灰字占位，避免用户对着一块白板发愣。"""
        self.course_list.insert("end", "（还没有课程，点右上角「查课程」）")
        self.course_list.itemconfigure(0, foreground=TEXT_MUTED)
        self._placeholder_shown = True

    def _fill_courses(self, courses: List[Course]) -> None:
        self.courses = courses
        self.course_list.delete(0, "end")
        self._list_items = []
        for course in courses:
            for resource in course.resources:
                text = f"{course.name} · {resource.name}  [{resource.progress_text}]"
                self.course_list.insert("end", text)
                self._list_items.append(resource)
        self._log("ok", f"已载入 {len(self._list_items)} 门课程资源")
        if not self._list_items:
            self._show_course_placeholder()
            return
        saved = set(self.config.selected_course_ids())
        for index, resource in enumerate(self._list_items):
            if str(resource.id) in saved:
                self.course_list.selection_set(index)

    def _selected_resources(self) -> List[CourseResource]:
        picked = [self._list_items[i] for i in self.course_list.curselection()
                  if i < len(self._list_items)]
        if picked:
            return picked
        # 没选 = 全部
        return list(self._list_items)

    # ------------------------------------------------------------------ 刷课
    def _start(self) -> None:
        if self._running:
            return
        if not self._list_items:
            messagebox.showinfo("还没课程", "请先点「登录并查课程」，再选择要刷的课程。")
            return
        self._collect_config()
        self.config.save()
        resources = self._selected_resources()
        self._set_running(True)
        self.stop_event = threading.Event()
        self.duration_engine = None
        self.var_status.set("正在准备…")
        self._append_log([("banner", "▶ 开始刷课")])
        login = self._snapshot_login()  # 必须在主线程取

        def work() -> None:
            try:
                api = self.api or self._ensure_login(login)
                engine = StudyEngine(api, self.config, self.stop_event)
                self.engine = engine
                engine.run(resources)
            except Stopped:
                BUS.warn("已停止")
            except UnipusError as exc:
                BUS.error(str(exc))
            except Exception as exc:  # noqa: BLE001
                BUS.exception("刷课异常", exc)
                BUS.debug(traceback.format_exc())
            finally:
                try:
                    if self.api:
                        from core.config import COOKIE_PATH
                        self.api.save_cookies(COOKIE_PATH)
                except Exception:
                    pass
                self.queue.put(("done", None))

        self.worker = threading.Thread(target=work, daemon=True, name="study")
        self.worker.start()

    # ------------------------------------------------------------------ 刷时长
    def _start_duration(self) -> None:
        if self._running:
            return
        if not self._list_items:
            messagebox.showinfo("还没课程", "请先点「登录并查课程」，再选择要刷时长的课程。")
            return
        raw = self.var_duration.get().strip()
        try:
            minutes = float(raw)
        except ValueError:
            messagebox.showwarning("时长不对", "「目标时长（分钟）」请填写数字，例如 30。")
            return
        if minutes <= 0:
            messagebox.showwarning("时长不对", "「目标时长（分钟）」必须大于 0。")
            return

        self._collect_config()
        self.config.save()
        resources = self._selected_resources()
        self._set_running(True)
        self.duration_engine = None
        self.engine = None
        self.stop_event = threading.Event()
        self.var_status.set("正在准备刷时长…")
        self._append_log([("banner", "⏱ 开始刷学习时长（只计时，不交卷）")])
        login = self._snapshot_login()  # 必须在主线程取

        def work() -> None:
            try:
                api = self.api or self._ensure_login(login)
                engine = DurationEngine(api, self.config, self.stop_event)
                self.duration_engine = engine
                engine.run(resources, minutes)
            except (ValueError, UnipusError) as exc:
                BUS.error(str(exc))
            except Exception as exc:  # noqa: BLE001
                BUS.exception("刷时长异常", exc)
                BUS.debug(traceback.format_exc())
            finally:
                self.queue.put(("done", None))

        self.worker = threading.Thread(target=work, daemon=True, name="duration")
        self.worker.start()

    def _stop(self) -> None:
        if not self._running:
            return
        self.var_status.set("正在停止…")
        self.stop_event.set()
        if self.engine:
            self.engine.stop()
        if self.duration_engine:
            self.duration_engine.stop()

    # ------------------------------------------------------------------ 关闭
    def _on_close(self) -> None:
        if self._running:
            if not messagebox.askyesno("确认退出", "任务还在进行，确定要退出吗？"):
                return
            self.stop_event.set()
            if self.engine:
                self.engine.stop()
            if self.duration_engine:
                self.duration_engine.stop()
            # 给时长引擎一点时间把 stop 回执发完，避免最后一段没结算
            try:
                if self.worker and self.worker.is_alive():
                    self.worker.join(timeout=3.0)
            except Exception:
                pass
        try:
            BUS.unsubscribe(self._on_bus_log)
        except Exception:
            pass
        self.root.destroy()


def _enable_dpi_awareness() -> None:
    """告诉 Windows 这是 DPI 感知程序，否则高分屏下 Tk 会把窗口放大到屏幕外。"""
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor v2
    except Exception:
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def main() -> None:
    _enable_dpi_awareness()
    root = tk.Tk()
    UcampusApp(root)

    def report(exc_type, exc_value, exc_tb) -> None:  # Tk 回调异常不弹原生日志
        detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        BUS.error(f"界面异常：{exc_value}")
        BUS.debug(detail)
    root.report_callback_exception = report
    root.mainloop()


if __name__ == "__main__":
    main()
