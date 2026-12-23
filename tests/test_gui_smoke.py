# -*- coding: utf-8 -*-
"""
界面冒烟测试：不弹窗、不联网，只验证"窗口能建起来、能写日志、控件齐全"。

Tk 需要真实图形环境；在没有桌面（CI / SSH）的机器上会被自动跳过。
运行：::

    python tests/test_gui_smoke.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  [OK]   {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        FAILED.append(name)


def main() -> int:
    try:
        import tkinter as tk
    except Exception as exc:  # noqa: BLE001
        print(f"跳过：没有 tkinter（{exc}）")
        return 0
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"跳过：没有可用显示环境（{exc}）")
        return 0

    try:
        import gui as gui_module
        from gui import UcampusApp

        # 弹窗会阻塞事件循环，测试里换成收集器
        popups: list[str] = []
        gui_module.messagebox.showerror = lambda title, msg, **k: popups.append(str(msg))
        gui_module.messagebox.showinfo = lambda title, msg, **k: popups.append(str(msg))
        gui_module.messagebox.askyesno = lambda *a, **k: True

        app = UcampusApp(root)
        root.update_idletasks()
        root.update()

        print("窗口与控件")
        check("标题正确", root.title() == "U校园自动刷课")
        check("左栏表单已建立", app.form.winfo_exists() == 1)
        check("日志控件存在", app.log_text.winfo_exists() == 1)
        check("课程列表存在", app.course_list.winfo_exists() == 1)
        check("开始按钮可用", str(app.btn_start["state"]) == "normal")
        check("刷时长按钮可用", str(app.btn_duration["state"]) == "normal")
        check("停止按钮禁用", str(app.btn_stop["state"]) == "disabled")

        print("日志与状态")
        app._append_log([("ok", "测试完成"), ("error", "测试失败"), ("warn", "测试跳过")])
        content = app.log_text.get("1.0", "end")
        check("三条日志都写进去了", all(text in content for text in ("测试完成", "测试失败", "测试跳过")))
        app.var_status.set("运行中 · 测试")
        check("状态栏可写", app.var_status.get() == "运行中 · 测试")

        print("配置往返")
        app.var_user.set("13800000000")
        app.cmb_speed.set("快速（有风险）")
        app._collect_config()
        check("速度档位落盘为 fast", app.config.speed_mode == "fast", app.config.speed_mode)
        check("账号落盘", app.config.get("account", "username") == "13800000000")

        print("运行状态切换")
        app._set_running(True)
        check("运行时开始按钮禁用", str(app.btn_start["state"]) == "disabled")
        check("运行时刷时长按钮禁用", str(app.btn_duration["state"]) == "disabled")
        check("运行时停止按钮可用", str(app.btn_stop["state"]) == "normal")
        app._set_running(False)
        check("停止后开始按钮恢复", str(app.btn_start["state"]) == "normal")
        check("停止后刷时长按钮恢复", str(app.btn_duration["state"]) == "normal")

        print("队列混发（回归：曾经 2 元组导致界面崩溃）")
        app.queue.put(("log", "info", "普通日志"))
        app.queue.put(("state", "正在登录…"))
        app.queue.put(("log", "ok", "成功日志"))
        app.queue.put(("done", None))
        app.queue.put(("error", "测试用错误消息"))
        crashed = None
        try:
            app._drain_queue()
            root.update()
        except Exception as exc:  # noqa: BLE001
            crashed = exc
        check("混合消息不抛异常", crashed is None, repr(crashed))
        check("state 消息生效", app.var_status.get() == "空闲",
              app.var_status.get())
        content = app.log_text.get("1.0", "end")
        check("混合批次里的日志都写进去了",
              "普通日志" in content and "成功日志" in content)
        check("error 消息被当作弹窗处理", any("测试用错误消息" in p for p in popups), str(popups))

        print("清理")
        app._clear_log()
        check("清空日志后为空或只有提示",
              len(app.log_text.get("1.0", "end").strip()) < 40)
    finally:
        try:
            root.destroy()
        except Exception:
            pass

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：{', '.join(FAILED)}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
