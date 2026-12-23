# -*- coding: utf-8 -*-
"""临时接收器：接住浏览器页面 POST 过来的令牌，写文件后退出。

只监听 127.0.0.1，收到一条就关，运行时间上限 120 秒。
"""

from __future__ import annotations

import http.server
import json
import sys
import threading
import time

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
OUT = sys.argv[2] if len(sys.argv) > 2 else "token_got.json"


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS, GET")
        # 从 https 页面访问本机端口，Chrome 会先发"私有网络访问"预检
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def do_OPTIONS(self):
        self.send_response(200)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.send_response(200)
        self._cors()
        body = b"ready"
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        text = raw.decode("utf-8", "replace")
        with open(OUT, "w", encoding="utf-8") as handle:
            handle.write(text)
        self.send_response(200)
        self._cors()
        body = b"ok"
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def main() -> int:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.timeout = 120
    print(f"listening on 127.0.0.1:{PORT} -> {OUT}", flush=True)
    server.serve_forever()
    print("done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
