"""登录与会话：AES 登录 passport2、cookie 落盘、掉线自动重登、带重试的请求。

这段是从上游 chaoxing-mcp 的 server.py 里内聚出来的（MIT 协议，见 LICENSE-UPSTREAM）。
关键逆向成果：passport2 的 fanyalogin 接口，手机号与密码都要 AES-CBC 加密，
key = iv = "u2oh6Vu^HWe4_AES"，PKCS7 填充后 Base64。
"""
import base64
import json
import os
import time

import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from . import config

KEY = b"u2oh6Vu^HWe4_AES"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126 Safari/537.36")


def aes_enc(text: str) -> str:
    cipher = AES.new(KEY, AES.MODE_CBC, KEY)
    return base64.b64encode(cipher.encrypt(pad(text.encode(), 16))).decode()


# ---------------------------------------------------------------- session

_session = None


def new_session():
    s = requests.Session()
    s.trust_env = False  # 学习通是国内站，本地代理挂了不该影响
    s.headers.update({"User-Agent": UA})
    cf = config.COOKIE_FILE
    if os.path.exists(cf):
        try:
            jar = json.load(open(cf, encoding="utf-8"))
            for dom, cookies in jar.items():
                for k, v in cookies.items():
                    s.cookies.set(k, v, domain=dom)
        except Exception:
            pass
    return s


def save_cookies(s):
    jar = {}
    for c in s.cookies:
        jar.setdefault(c.domain, {})[c.name] = c.value
    cf = config.COOKIE_FILE
    os.makedirs(os.path.dirname(cf) or ".", exist_ok=True)
    os.umask(0o077)
    with open(cf, "w", encoding="utf-8") as f:
        json.dump(jar, f, ensure_ascii=False, indent=1)


def robust(s, method, url, tries=4, **kw):
    """mooc1-1 首次连接常被 RST，重试几次就稳了。"""
    last = None
    for i in range(tries):
        try:
            return getattr(s, method)(url, timeout=30, **kw)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.2 * (i + 1))
    raise last


def logged_in(s) -> bool:
    try:
        r = robust(s, "get", "https://i.chaoxing.com/base")
        return "passport2.chaoxing.com" not in str(r.url)
    except Exception:
        return False


def ensure_session():
    """返回一个已登录的 requests.Session；掉线自动重登并回写 cookie。"""
    global _session
    if _session is not None and logged_in(_session):
        return _session
    if _session is None:
        _session = new_session()
    if not logged_in(_session):
        phone, pwd = config.load_account()
        _session.get("https://passport2.chaoxing.com/login", timeout=20)
        r = _session.post(
            "https://passport2.chaoxing.com/fanyalogin",
            data={
                "fid": "-1",
                "uname": aes_enc(phone),
                "password": aes_enc(pwd),
                "refer": "http%3A%2F%2Fi.mooc.chaoxing.com",
                "t": "true",
                "forbidotherlogin": "0",
                "validate": "",
                "doubleFactorLogin": "0",
                "independentId": "0",
                "independentNameId": "0",
            },
            timeout=20,
        )
        try:
            ok = r.json().get("status") is True
        except Exception:
            ok = False
        if not ok:
            raise RuntimeError("登录失败：" + r.text[:200])
        save_cookies(_session)
    return _session


# ---------------------------------------------------------------- enc map

def load_enc_map():
    ef = config.ENC_FILE
    if os.path.exists(ef):
        try:
            return json.load(open(ef, encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_enc_map(m):
    ef = config.ENC_FILE
    os.makedirs(os.path.dirname(ef) or ".", exist_ok=True)
    with open(ef, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)