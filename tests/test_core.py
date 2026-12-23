# -*- coding: utf-8 -*-
"""核心纯函数自测：AES / JWT / 配置。运行：python tests\\test_core.py"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import aes, token, cipher  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    if cond:
        print(f"  [OK]   {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        FAILED.append(name)


def test_aes():
    print("AES-128 FIPS-197 标准向量")
    key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    ciphertext = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")
    plain = aes.decrypt_ecb(ciphertext, key)
    check("AES-128 解密", plain == bytes.fromhex("00112233445566778899aabbccddeeff"), plain.hex())

    print("AES-192 / AES-256 标准向量")
    key192 = bytes.fromhex("000102030405060708090a0b0c0d0e0f1011121314151617")
    ct192 = bytes.fromhex("dda97ca4864cdfe06eaf70a0ec0d7191")
    check("AES-192 解密", aes.decrypt_ecb(ct192, key192).hex() == "00112233445566778899aabbccddeeff")

    key256 = bytes.fromhex("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f")
    ct256 = bytes.fromhex("8ea2b7ca516745bfeafc49904b496089")
    check("AES-256 解密", aes.decrypt_ecb(ct256, key256).hex() == "00112233445566778899aabbccddeeff")

    print("多分组 + 非法长度")
    two = aes.decrypt_ecb(ciphertext + ct256, key)
    check("多分组", two[:16] == bytes.fromhex("00112233445566778899aabbccddeeff"))
    try:
        aes.decrypt_ecb(b"\x00" * 15, key)
        check("非法长度抛错", False)
    except ValueError:
        check("非法长度抛错", True)


def test_token():
    print("JWT")
    tok = token.generate_auth_token("openid-123")
    check("三段结构", tok.count(".") == 2)
    check("签名可校验", token.verify_jwt(tok))
    payload = token.decode_payload(tok)
    check("open_id 正确", payload.get("open_id") == "openid-123")
    check("iss 正确", payload.get("iss") == token.ISS)
    check("aud 正确", payload.get("aud") == token.AUD)
    check("exp 是毫秒", payload.get("exp", 0) > 10 ** 12)
    bad = tok[:-4] + ("AAAA" if tok[-4:] != "AAAA" else "BBBB")
    check("篡改后校验失败", not token.verify_jwt(bad))


def test_cipher():
    print("答案密文")
    import json
    from core.aes import expand_key, decrypt_block  # 用加密路径反推密文：这里直接用已知明文自造

    k = "20250627"
    plaintext = json.dumps({"a": 1, "b": "答案"}, ensure_ascii=False).encode("utf-8")
    pad = (-len(plaintext)) % 16
    padded = plaintext + b"\x00" * pad
    # AES 没有加密实现，这里用"解密-加密"对称验证不可行，改为验证前缀与错误分支
    check("非前缀原样返回", cipher.decrypt("plain-text", k) == "plain-text")
    try:
        cipher.decrypt("unipus.00", "short")
        check("异常密钥抛错", False)
    except ValueError:
        check("异常密钥抛错", True)
    check("hex 转换", cipher.hex_to_bytes("0011ff").hex() == "0011ff")


def test_cookie_parse():
    print("Cookie 解析")
    from core.http import parse_cookie_header

    raw = "Cookie: JSESSIONID=abc123; token=xyz; _uid=42"
    cookies = parse_cookie_header(raw)
    names = {c["name"]: c["value"] for c in cookies}
    check("去掉 Cookie: 前缀", "JSESSIONID" in names, str(names))
    check("解析出 3 条", len(cookies) == 3, str(len(cookies)))
    check("值正确", names.get("token") == "xyz", str(names.get("token")))
    check("域名带点", all(c["domain"] == ".unipus.cn" for c in cookies))

    multiline = "a=1\nb=2\nc=3"
    check("换行分隔也能解析", len(parse_cookie_header(multiline)) == 3)
    check("空输入返回空", parse_cookie_header("") == [])
    check("垃圾输入不报错", parse_cookie_header("hello world") == [])
    dup = parse_cookie_header("a=1; a=2")
    check("重名只留第一条", len(dup) == 1 and dup[0]["value"] == "1", str(dup))

    print("登录态解析（Cookie + Authorization）")
    from core.http import parse_login_payload

    JWT = "eyJhbGciOiJIUzI1NiJ9.eyJvcGVuX2lkIjoieCJ9.abcdefghijklmnop"
    only_cookie = parse_login_payload("Cookie: a=1; b=2")
    check("Cookie 行只出 Cookie", len(only_cookie["cookies"]) == 2 and not only_cookie["jwt"])
    only_jwt = parse_login_payload(f"Bearer {JWT}")
    check("Bearer 行只出 jwt", only_jwt["jwt"] == JWT and not only_jwt["cookies"])
    both = parse_login_payload(f"Cookie: a=1\nAuthorization: Bearer {JWT}")
    check("两行都能认", len(both["cookies"]) == 1 and both["jwt"] == JWT, str(both))
    bare = parse_login_payload(JWT)
    check("裸 jwt 也能认", bare["jwt"] == JWT and not bare["cookies"])
    as_json = parse_login_payload('{"jwt":"%s","cookies":{"k":"v"}}' % JWT)
    check("JSON 对象两种都有", as_json["jwt"] == JWT and len(as_json["cookies"]) == 1)
    bad = parse_login_payload("hello world")
    check("垃圾输入返回空", not bad["cookies"] and not bad["jwt"])

    print("cURL 解析（DevTools 右键 Copy as cURL）")
    curl_bash = (
        "curl 'https://uai.unipus.cn/api/account/user/info' \\\n"
        "  -H 'accept: application/json' \\\n"
        f"  -H 'authorization: Bearer {JWT}' \\\n"
        "  -H 'cookie: JSESSIONID=abc123; token=xyz' \\\n"
        "  --compressed"
    )
    parsed = parse_login_payload(curl_bash)
    check("bash 版 cURL 取到 jwt", parsed["jwt"] == JWT, str(parsed["jwt"])[:20])
    check("bash 版 cURL 取到 2 条 Cookie", len(parsed["cookies"]) == 2,
          str([c["name"] for c in parsed["cookies"]]))

    curl_win = (
        'curl "https://uai.unipus.cn/api/account/user/info" ^\n'
        '  -H "accept: application/json" ^\n'
        f'  -H "authorization: Bearer {JWT}" ^\n'
        '  -H "cookie: JSESSIONID=abc123"'
    )
    parsed = parse_login_payload(curl_win)
    check("Windows 版 cURL 取到 jwt", parsed["jwt"] == JWT)
    check("Windows 版 cURL 取到 Cookie", len(parsed["cookies"]) == 1)

    parsed = parse_login_payload(
        "curl 'https://uai.unipus.cn/x' -b 'JSESSIONID=abc123; other=1'")
    check("-b 形式的 Cookie 也能认", len(parsed["cookies"]) == 2,
          str([c["name"] for c in parsed["cookies"]]))


if __name__ == "__main__":
    test_aes()
    test_token()
    test_cipher()
    test_cookie_parse()
    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：{', '.join(FAILED)}")
        sys.exit(1)
    print("全部通过")
