# -*- coding: utf-8 -*-
"""开发期小工具：打开界面并用假数据填充，方便截图（不联网、不登录）。"""

import os
import sys
import tkinter as tk

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from core.api import Course, CourseResource  # noqa: E402
from gui import UcampusApp  # noqa: E402

DEMO = [
    Course(id=1, name="大学英语（一）", class_name="2026级", resources=[
        CourseResource(id=1001, name="新视野大学英语 读写教程1",
                       resource_id="course-v2:rw_1", instance_id="course-v2:inst_1",
                       strategy_id=777, finish_points=12, total_points=36),
    ]),
    Course(id=2, name="大学英语视听说", class_name="2026级", resources=[
        CourseResource(id=1002, name="新视野大学英语 视听说教程1",
                       resource_id="course-v2:ls_1", instance_id="course-v2:inst_2",
                       strategy_id=778, finish_points=4, total_points=30),
    ]),
]

DEMO_LOG = [
    ("banner", "=" * 62),
    ("banner", "U校园 自动刷课 · 图形界面"),
    ("banner", "工程目录：D:\\file\\u-campus-app"),
    ("banner", "提示：填好账号 → 点「登录并查课程」→ 勾选课程 → 点「▶ 开始刷课」"),
    ("banner", "=" * 62),
    ("debug", "[23:40:12] 目标域名：uai.unipus.cn（业务接口），sso.unipus.cn（登录），ucontent.unipus.cn（学习内容）"),
    ("debug", "[23:40:31] 正在登录：138***0000"),
    ("ok", "[23:40:33] 用户：张三（20241526）· 示例大学"),
    ("ok", "[23:40:34] 共 2 门课程"),
    ("ok", "[23:40:35] 已载入 2 门课程资源"),
    ("banner", "▶ 开始刷课"),
    ("debug", "[23:40:36] 提交前停顿 0.6s"),
    ("info", "[23:40:37] ===== [1/2] 新视野大学英语 读写教程1 ====="),
    ("info", "[23:40:38] 总进度 33.3% · 单元 2/6 · 必修任务 6 个单元"),
    ("info", "[23:40:39] --- Unit 3 Order of operations ---"),
    ("info", "[23:40:40] Unit 3：共 5 个必修任务，待学 3 个"),
    ("ok", "[23:40:43] Reading 1：已提交（服务端未给分）"),
    ("warn", "[23:40:46] Listening 2：不在开放时间内（2026-12-01 08:00 ~ 2026-12-20 23:59），跳过"),
    ("ok", "[23:40:49] Quiz 1：提交成功，得分 100"),
    ("debug", "[23:40:50] 任务之间停顿 4.3s"),
]


def main() -> None:
    root = tk.Tk()
    app = UcampusApp(root)

    def fill() -> None:
        app._clear_log()
        app._fill_courses(DEMO)
        app.course_list.selection_set(0)
        app.var_user.set("13800000000")
        app._append_log(DEMO_LOG)
        app.var_status.set("运行中 · Quiz 1：提交成功，得分 100")
        app.var_elapsed.set("已运行 01:23")
        app.var_stats.set("完成 8 · 跳过 2 · 失败 0 · 单元 2/6")
        app.cmb_provider.set("平台自带答案（优先）+ LLM 兜底")
        app.var_endpoint.set("https://api.deepseek.com")
        app.var_key.set("sk-********************")
        app.var_duration.set("30")
        # 滚到表单底部，让截图能同时看到「刷学习时长」区域
        app.form.master.yview_moveto(1.0)

    root.after(700, fill)
    root.after(9000, root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
