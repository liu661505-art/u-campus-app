# -*- coding: utf-8 -*-
"""
界面全流程回归测试
==================

复现真实操作：填账号 → 点「登录并查课程」→ 勾课程 → 点「开始刷课」，
全程走 :class:`gui.UcampusApp` 的真实代码路径（工作线程 + 队列 + 事件循环），
只把网络换成本地 mock 服务器。

这个测试专门防"点登录没反应"那类界面线程 bug。

运行：``python tests\\test_gui_flow.py``
"""

from __future__ import annotations

import os
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "tests"))

import test_mock_flow as mock  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  [OK]   {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        FAILED.append(name)


def pump(root, seconds: float, until=None) -> bool:
    """在保持事件循环运转的前提下等待条件成立。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        root.update()
        if until is not None and until():
            return True
        time.sleep(0.02)
    return until is not None and bool(until())


def main() -> int:
    port = mock.start_server()
    mock._setup_env(port)

    try:
        import tkinter as tk
    except Exception as exc:  # noqa: BLE001
        print(f"跳过：没有 tkinter（{exc}）")
        return 0
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"跳过：没有显示环境（{exc}）")
        return 0

    # 配置、Cookie、日志全部挪到临时目录，绝不能碰用户真实的 config.ini
    import tempfile

    workdir = tempfile.mkdtemp(prefix="ucampus-gui-")
    os.environ["UCAMPUS_HOME"] = workdir

    import gui as gui_module
    from gui import UcampusApp

    # 弹窗在无头测试里会阻塞事件循环，换成收集器
    popups: list[str] = []
    gui_module.messagebox.showerror = lambda title, msg, **k: popups.append(f"[错误] {title}: {msg}")
    gui_module.messagebox.showinfo = lambda title, msg, **k: popups.append(f"[提示] {title}: {msg}")
    gui_module.messagebox.askyesno = lambda *a, **k: True

    app = None
    try:
        app = UcampusApp(root)
        # 快节奏，测试别等太久
        app.config.set("study", "speed_mode", "fast")
        app.config.set("study", "task_gap_ms", 0)
        app.config.set("study", "jitter_ms", 0)
        app.config.set("study", "unit_gap_ms", 0)
        app.config.set("study", "rest_every", 0)
        app.config.set("study", "submit_grace_ms", 0)
        app.config.set("study", "max_submit_per_minute", 100)

        print("① 填账号并点「登录并查课程」")
        app.var_user.set("13800000000")
        app.var_pass.set("secret")
        app.login_mode.set("account")
        app._query_courses()
        ok = pump(root, 12, lambda: bool(app._list_items) or app.var_status.get() == "空闲")
        check("界面没有卡死（状态回到空闲）", app.var_status.get() == "空闲",
              app.var_status.get())
        check("课程列表已填充", len(app._list_items) > 0, str(len(app._list_items)))
        check("按钮恢复可用", str(app.btn_start["state"]) == "normal",
              str(app.btn_start["state"]))
        if not app._list_items:
            print("    -> 界面日志：")
            for line in app.log_text.get("1.0", "end").strip().splitlines()[-8:]:
                print(f"      {line}")
            for popup in popups:
                print(f"      {popup}")
        if app._list_items:
            app.course_list.selection_set(0)

        print("② 点「开始刷课」，等引擎跑完")
        mock.STATE["submits"].clear()
        mock.STATE["score_avg"] = 100
        app._start()
        ok = pump(root, 25, lambda: not app._running and not app.queue.qsize())
        pump(root, 1.5)  # 把收尾消息排干
        check("刷课已结束", not app._running)
        check("确实发生了提交", len(mock.STATE["submits"]) >= 1,
              str(len(mock.STATE["submits"])))
        log_text = app.log_text.get("1.0", "end")
        check("日志里能看到进度", "=====" in log_text or "Unit" in log_text)
        check("日志里没有界面异常", "界面异常" not in log_text)
        check("状态栏有统计", "完成" in app.var_stats.get(), app.var_stats.get())

        print("③ 免密登录态（导入 Cookie + jwt）")
        import json

        from core.config import SESSION_PATH
        from core.http import parse_login_payload

        parsed = parse_login_payload(
            "Cookie: JSESSIONID=abc123; jwt=mock-jwt-token\n"
            "Authorization: Bearer mock-jwt-token.eyJhIjoxfQ.signature"
        )
        check("解析出 jwt", bool(parsed["jwt"]), str(parsed["jwt"]))
        check("解析出 Cookie", len(parsed["cookies"]) >= 1, str(len(parsed["cookies"])))
        with open(SESSION_PATH, "w", encoding="utf-8") as handle:
            json.dump(parsed, handle, ensure_ascii=False)

        app._list_items = []
        app.course_list.delete(0, "end")
        app.login_mode.set("cookie")
        app._query_courses()
        pump(root, 12, lambda: bool(app._list_items))
        check("Cookie 模式能拿到课程", len(app._list_items) > 0, str(len(app._list_items)))
        check("Cookie 模式没有报错弹窗",
              not any("出错了" in p for p in popups), str(popups[-2:]))
    finally:
        try:
            if app is not None:
                app.stop_event.set()
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass
        if mock.SERVER is not None:
            mock.SERVER.shutdown()

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：{', '.join(FAILED)}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
