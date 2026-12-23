# -*- coding: utf-8 -*-
"""
从 Edge / Chrome 的 Cookies 数据库里读出 U校园 的登录态
======================================================

Chromium 系浏览器的 Cookie 用 AES-256-GCM 加密，密钥由 Windows DPAPI 保护，
存在 ``Local State`` 的 ``os_crypt.encrypted_key`` 里。流程：

1. DPAPI 解出主密钥（本脚本，纯 ctypes）
2. SQLite 读出 ``host_key like '%unipus%'`` 的记录
3. AES-GCM 解密（调用本机 Node，避免引入 cryptography 依赖）

用法::

    python tools\\read_browser_cookies.py <用户数据目录> [输出json]

例::

    python tools\\read_browser_cookies.py "%LOCALAPPDATA%\\Microsoft\\Edge\\User Data"

输出只包含 cookie 的 name/value，不打印其它隐私数据。
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HOST_FILTER = "unipus"


# --------------------------------------------------------------------------- #
# DPAPI
# --------------------------------------------------------------------------- #
class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_unprotect(data: bytes) -> bytes:
    """调用 CryptUnprotectData 解密（同一用户、同一台机器）。"""
    blob_in = DATA_BLOB(len(data), ctypes.cast(ctypes.create_string_buffer(data),
                                               ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        raise OSError("DPAPI 解密失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def load_master_key(user_data_dir: str) -> bytes:
    """从 Local State 里取 os_crypt.encrypted_key 并解开。"""
    state_path = os.path.join(user_data_dir, "Local State")
    with open(state_path, "r", encoding="utf-8") as handle:
        state = json.load(handle)
    encrypted = base64.b64decode(state["os_crypt"]["encrypted_key"])
    if encrypted[:5] != b"DPAPI":
        raise ValueError(f"不认识的密钥格式：{encrypted[:5]!r}")
    return dpapi_unprotect(encrypted[5:])


# --------------------------------------------------------------------------- #
# GCM（交给 Node，标准库不带 AES-GCM）
# --------------------------------------------------------------------------- #
NODE_SCRIPT = r"""
const crypto = require('crypto');
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const key = Buffer.from(input.key, 'hex');
const out = {};
for (const item of input.items) {
  const blob = Buffer.from(item.blob, 'base64');
  try {
    if (blob[0] === 0x76 && (blob[1] === 0x31 || blob[1] === 0x30)) {
      // v10 / v11：nonce(12) + ciphertext + tag(16)
      const nonce = blob.subarray(3, 15);
      const tag = blob.subarray(blob.length - 16);
      const data = blob.subarray(15, blob.length - 16);
      const decipher = crypto.createDecipheriv('aes-256-gcm', key, nonce);
      decipher.setAuthTag(tag);
      let plain = Buffer.concat([decipher.update(data), decipher.final()]);
      // Chrome 130+ 会在明文前加 32 字节的域名哈希
      if (plain.length > 32) {
        const tail = plain.subarray(32);
        const printable = tail.toString('utf8');
        if (!/[\u0000-\u0008\u000e-\u001f]/.test(printable)) plain = tail;
      }
      out[item.id] = plain.toString('utf8');
    } else {
      out[item.id] = blob.toString('utf8');   // 未加密
    }
  } catch (e) {
    out[item.id] = null;
  }
}
fs.writeFileSync(process.argv[3], JSON.stringify(out));
"""


def decrypt_via_node(key: bytes, blobs: dict[str, bytes]) -> dict[str, str | None]:
    if not blobs:
        return {}
    with tempfile.TemporaryDirectory(prefix="cookie-dec-") as tmp:
        payload = {
            "key": key.hex(),
            "items": [{"id": k, "blob": base64.b64encode(v).decode()} for k, v in blobs.items()],
        }
        inp = os.path.join(tmp, "in.json")
        outp = os.path.join(tmp, "out.json")
        script = os.path.join(tmp, "dec.js")
        with open(inp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        with open(script, "w", encoding="utf-8") as handle:
            handle.write(NODE_SCRIPT)
        subprocess.run(["node", script, inp, outp], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        with open(outp, "r", encoding="utf-8") as handle:
            return json.load(handle)


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def read_cookies(user_data_dir: str) -> list[dict]:
    db_src = os.path.join(user_data_dir, "Default", "Network", "Cookies")
    if not os.path.exists(db_src):
        raise FileNotFoundError(f"没找到 Cookies 数据库：{db_src}")
    key = load_master_key(user_data_dir)

    with tempfile.TemporaryDirectory(prefix="cookie-db-") as tmp:
        db_copy = os.path.join(tmp, "Cookies")
        shutil.copy2(db_src, db_copy)
        conn = sqlite3.connect(db_copy)
        try:
            rows = conn.execute(
                "SELECT host_key, name, encrypted_value, path, expires_utc, is_secure "
                "FROM cookies WHERE host_key LIKE ?",
                (f"%{HOST_FILTER}%",),
            ).fetchall()
        finally:
            conn.close()

    blobs = {str(i): row[2] for i, row in enumerate(rows) if row[2]}
    plain = decrypt_via_node(key, blobs)

    cookies = []
    for index, (host, name, _enc, path, expires, secure) in enumerate(rows):
        value = plain.get(str(index))
        if value is None:
            continue
        cookies.append({
            "host": host,
            "name": name,
            "value": value,
            "path": path,
            "expires": expires,
            "secure": bool(secure),
        })
    return cookies


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    user_data = sys.argv[1]
    out_path = sys.argv[2] if len(sys.argv) > 2 else ""

    try:
        cookies = read_cookies(user_data)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] {exc}")
        return 1

    print(f"找到 {len(cookies)} 条 unipus 相关 Cookie：")
    for item in cookies:
        shown = item["value"]
        if len(shown) > 24:
            shown = shown[:12] + "..." + shown[-6:]
        print(f"  {item['host']:<24} {item['name']:<24} {shown}")

    if out_path:
        with open(out_path, "w", encoding="utf-8") as handle:
            json.dump(cookies, handle, ensure_ascii=False, indent=2)
        print(f"\n已写入 {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())