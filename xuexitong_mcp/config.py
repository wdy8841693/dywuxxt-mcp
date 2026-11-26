"""集中配置：账号来源、cookie 落盘位置、工作区根目录、浏览器路径。

所有路径都能用环境变量覆盖，默认值只做「同居一目录」的兜底，
保证打包出去后在任意机器上都能跑。
"""
import os

# ---------------------------------------------------------------- 目录

HERE = os.path.dirname(os.path.abspath(__file__))
PKG_ROOT = os.path.dirname(HERE)          # 包根目录（与 server.py 同级）


def _env_path(name, default):
    return os.path.abspath(os.environ.get(name) or default)


# 登录态与 enc 映射的落盘位置（默认放在包根目录，已被 .gitignore 排除）
COOKIE_FILE = _env_path("XT_COOKIE_FILE", os.path.join(PKG_ROOT, "cookies.json"))
ENC_FILE = _env_path("XT_ENC_FILE", os.path.join(PKG_ROOT, "enc_map.json"))

# 工作区根目录：上传/下载/导出的路径白名单
WORKSPACE = _env_path("XT_WORKSPACE", os.path.join(PKG_ROOT, "workspace"))

# 教学研究数据导出根目录（导出工具的落点）
STUDY_ROOT = _env_path(
    "XT_STUDY_ROOT", os.path.join(WORKSPACE, "教学研究", "学习通")
)

# Playwright Chromium 可执行文件（留空则用 Playwright 自带解析）
CHROME_PATH = os.environ.get("XT_CHROME_PATH", "")

# 工具调用超时（秒），仅用于 MCP 客户端侧提示，服务端不强制
TOOL_TIMEOUT_S = int(os.environ.get("XT_TOOL_TIMEOUT_S", "120"))


# ---------------------------------------------------------------- 账号

def load_account():
    """返回 (phone, password)。

    优先级：
      1. XT_PHONE + XT_PASSWORD
      2. XT_ACCOUNT_FILE 指向的 markdown（含「账号（手机号） | ...」「密码 | ...」两行）
    """
    import re

    phone = os.environ.get("XT_PHONE")
    pwd = os.environ.get("XT_PASSWORD")
    if phone and pwd:
        return phone, pwd

    path = os.environ.get("XT_ACCOUNT_FILE")
    if not path:
        raise RuntimeError(
            "未配置账号：请设置环境变量 XT_PHONE/XT_PASSWORD，"
            "或设置 XT_ACCOUNT_FILE 指向一个包含『账号（手机号）』与『密码』两行的 markdown 文件。"
        )
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        raise RuntimeError(f"账号文件不存在：{path}")

    txt = open(os.path.normpath(path), encoding="utf-8").read()
    m_phone = re.search(r"账号（手机号）\s*\|\s*(\d+)", txt)
    m_pwd = re.search(r"密码\s*\|\s*(\S+)", txt)
    if not m_phone or not m_pwd:
        raise RuntimeError(
            "账号文件格式不符：需要形如 `| 账号（手机号） | 13800000000 |` 与 `| 密码 | yourpass |` 两行"
        )
    return m_phone.group(1), m_pwd.group(1)


def ensure_dirs():
    """确保目录存在（导出、cookie 落盘等需要）。"""
    for d in (os.path.dirname(COOKIE_FILE), os.path.dirname(ENC_FILE),
              WORKSPACE, STUDY_ROOT):
        if d:
            os.makedirs(d, exist_ok=True)


def path_allowed(path):
    """判断路径是否在工作区白名单内（上传源文件走单独通道）。"""
    try:
        p = os.path.abspath(os.path.expanduser(path))
    except Exception:
        return False
    root = os.path.abspath(WORKSPACE)
    return p == root or p.startswith(root + os.sep)