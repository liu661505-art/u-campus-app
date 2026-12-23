# -*- coding: utf-8 -*-
"""
连通性诊断
==========

刷不动的时候先跑这个，比在界面里瞎点快：

    python tools\\诊断.py

它只做"只读"检查：DNS、TCP 连接、代理、配置完整性，不会登录、不会提交、
不会改动任何东西。
"""

from __future__ import annotations

import os
import socket
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from core.config import ANSWER_PROVIDERS, CONFIG_PATH, SPEED_PROFILES, Config  # noqa: E402

HOSTS = [
    ("sso.unipus.cn", 443, "登录(SSO)"),
    ("uai.unipus.cn", 443, "业务接口"),
    ("ucontent.unipus.cn", 443, "学习内容"),
    ("api.deepseek.com", 443, "LLM(可选)"),
]


def check_host(host: str, port: int) -> tuple[bool, str]:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        ip = infos[0][4][0]
    except socket.gaierror as exc:
        return False, f"DNS 解析失败：{exc}"
    try:
        with socket.create_connection((host, port), timeout=8):
            return True, f"OK（{ip}:{port}）"
    except OSError as exc:
        return False, f"TCP 连接失败：{exc}"


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    print("=" * 62)
    print("U校园自动刷课 · 连通性诊断")
    print("=" * 62)

    print("\n[1] 网络")
    failures = 0
    for host, port, note in HOSTS:
        ok, detail = check_host(host, port)
        mark = "OK  " if ok else "FAIL"
        print(f"  [{mark}] {host:<22} {note:<10} {detail}")
        if not ok and host != "api.deepseek.com":
            failures += 1

    print("\n[2] 代理")
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
    print(f"  环境变量代理：{proxy or '（未设置）'}")
    cfg_proxy = ""
    if os.path.exists(CONFIG_PATH):
        cfg_proxy = Config(CONFIG_PATH).get("network", "proxy", "")
    print(f"  配置里的代理：{cfg_proxy or '（未设置）'}")
    if cfg_proxy and not proxy:
        print("  提示：程序只读 config.ini 里的 network.proxy，环境变量不会自动生效")

    print("\n[3] 配置")
    if not os.path.exists(CONFIG_PATH):
        print(f"  [note] 还没有配置文件：{CONFIG_PATH}")
        print("         首次运行 gui.py 或点一次「保存配置」后会自动生成")
    else:
        cfg = Config(CONFIG_PATH)
        provider = cfg.get("answer", "provider", "Platform")
        label = next((text for text, value in ANSWER_PROVIDERS if value == provider), provider)
        mode = cfg.speed_mode
        profile = SPEED_PROFILES[mode]
        print(f"  [OK]   配置文件：{CONFIG_PATH}")
        print(f"         账号：{cfg.get('account', 'username') or '（未填）'}")
        print(f"         速度档位：{mode}（任务间隔 {profile['task_gap']}ms，"
              f"每 {profile['rest_every']} 单元休息一次）")
        print(f"         答案来源：{label}")
        if provider in ("LLM", "Platform"):
            has_key = bool(cfg.get("answer", "key", "").strip())
            print(f"         LLM Key：{'已填' if has_key else '未填（LLM 兜底会跳过）'}")
        print(f"         提交限速：{cfg.get_int('study', 'max_submit_per_minute', 5)} 次/分钟")

    print("\n[4] 运行时")
    print(f"  Python：{sys.version.split()[0]}")
    try:
        import requests

        print(f"  requests：{requests.__version__}")
    except ImportError:
        print("  [FAIL] requests 未安装：python -m pip install requests")
        failures += 1
    try:
        import websocket

        print(f"  websocket-client：{getattr(websocket, '__version__', '已安装')}")
    except ImportError:
        print("  [FAIL] websocket-client 未安装：python -m pip install websocket-client")
        failures += 1
    try:
        import tkinter

        print(f"  tkinter：{tkinter.TkVersion}")
    except ImportError:
        print("  [FAIL] tkinter 不可用（图形界面无法启动）")
        failures += 1

    print()
    if failures:
        print(f"发现 {failures} 个问题，按上面的提示处理后再试。")
        return 1
    print("看起来一切正常。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
