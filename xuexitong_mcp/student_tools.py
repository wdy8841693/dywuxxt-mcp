"""上游学生侧只读能力（保留兼容）：登录、课程、作业列表、enc 录入、取页面文本。

来源：Han-maker-wp/chaoxing-mcp（MIT），已内聚进本包，不再依赖外部 server.py。
"""
import json
import re
import time

from .session import (
    aes_enc,
    ensure_session,
    load_enc_map,
    new_session,
    robust,
    save_enc_map,
    save_cookies,
)
from .config import load_account
from .tools_impl import list_courses


def parse_work_list(html):
    items = []
    for m in re.finditer(
        r'<li[^>]*data="([^"]*work/task[^"]*)"[^>]*aria-label="([^"]*)"(.*?)</li>',
        html, re.S,
    ):
        url, label, body = m.group(1), m.group(2), m.group(3)
        title, _, status = label.partition(";")
        title = title.strip()
        status = status.strip() or "?"
        rem = re.search(r"(剩余[\d小时天分钟]+)", re.sub(r"<[^>]+>", "", body))
        wid = re.search(r"workId=(\d+)", url)
        aid = re.search(r"answerId=(\d+)", url)
        items.append({
            "title": title,
            "status": status,
            "remaining": rem.group(1) if rem else "",
            "workId": wid.group(1) if wid else "",
            "answerId": aid.group(1) if aid else "",
            "detail_url": url,
        })
    return items


def tool_login(_args):
    s = new_session()
    phone, pwd = load_account()
    s.get("https://passport2.chaoxing.com/login", timeout=20)
    r = s.post(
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
    if r.json().get("status") is True:
        save_cookies(s)
        return [{"type": "text", "text": f"登录成功，cookie 已保存（{len(s.cookies)} 条）"}]
    return [{"type": "text", "text": "登录失败：" + r.text[:150]}]


def tool_courses(_args):
    s = ensure_session()
    courses = list_courses(s)
    enc = load_enc_map()
    lines = [f"共 {len(courses)} 门课程："]
    for c in courses:
        mark = " [已录enc]" if c["courseId"] in enc else ""
        lines.append(f"  {c['name']}  (courseId={c['courseId']}, classId={c['clazzId']}){mark}")
    return [{"type": "text", "text": "\n".join(lines)}]


def _work_list_url(c, e):
    return (
        "https://mooc1.chaoxing.com/mooc2/work/list"
        f"?courseId={c['courseId']}&classId={c['clazzId']}&cpi={c['cpi']}&ut=s"
        f"&stuenc={e['stuenc']}&enc={e['work_enc']}"
    )


def tool_homework(args):
    s = ensure_session()
    query = str(args.get("course", "")).strip()
    enc = load_enc_map()
    target = None
    for c in list_courses(s):
        if query and (query == c["courseId"] or query in c["name"]):
            target = c
            break
    if target is None:
        return [{"type": "text", "text": f"未找到课程「{query}」，可先用 xt_courses 查看课程列表"}]
    e = enc.get(target["courseId"])
    if not e:
        return [{"type": "text", "text":
                 f"课程 {target['name']}（courseId={target['courseId']}）尚未录入 enc。"
                 "一次性设置：浏览器打开该课「作业」页，从 work/list 的 URL 里复制 "
                 "stuenc 与 enc 两个参数，然后调用 xt_seed_enc。"}]
    r = robust(s, "get", _work_list_url(target, e))
    items = parse_work_list(r.text)
    lines = [f"{target['name']} — {len(items)} 条作业："]
    for it in items:
        rem = f"（{it['remaining']}）" if it["remaining"] else ""
        lines.append(f"  [{it['status']}] {it['title']}{rem}")
        lines.append(f"      {it['detail_url']}")
    return [{"type": "text", "text": "\n".join(lines) or "没有作业条目"}]


def tool_homework_all(_args):
    s = ensure_session()
    enc = load_enc_map()
    lines = ["全课程作业扫描（仅限已缓存 enc 的课程）："]
    found = 0
    for c in list_courses(s):
        e = enc.get(c["courseId"])
        if not e:
            continue
        try:
            r = robust(s, "get", _work_list_url(c, e))
            for it in parse_work_list(r.text):
                if it["status"] == "未交":
                    lines.append(f"  [未交] {c['name']}: {it['title']}")
                    found += 1
                else:
                    lines.append(f"  [{it['status']}] {c['name']}: {it['title']}")
        except Exception as ex:  # noqa: BLE001
            lines.append(f"  [错误] {c['name']}: {str(ex)[:60]}")
    lines.append(f"—— 未交合计：{found}")
    return [{"type": "text", "text": "\n".join(lines)}]


def tool_seed_enc(args):
    enc = load_enc_map()
    cid = str(args.get("course_id", ""))
    enc[cid] = {
        "stuenc": args.get("stuenc", ""),
        "work_enc": args.get("work_enc", ""),
        "added": time.strftime("%Y-%m-%d"),
    }
    save_enc_map(enc)
    return [{"type": "text", "text": f"已为 courseId {cid} 缓存 enc"}]


def tool_page_text(args):
    s = ensure_session()
    url = args.get("url", "")
    r = robust(s, "get", url)
    txt = re.sub(r"<script.*?</script>|<style.*?</style>", " ", r.text, flags=re.S)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"[ \t\r]+", " ", txt)
    txt = re.sub(r"\n\s*\n+", "\n", txt)
    return [{"type": "text", "text": txt.strip()[:6000]}]


TOOLS = {
    "xt_login": {
        "description": "登录学习通并落盘 cookie。账号取 XT_PHONE/XT_PASSWORD 或 XT_ACCOUNT_FILE。"
                       "其他工具会自动登录，通常无需单独调用。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    "xt_courses": {
        "description": "列出所有课程（courseId/classId），并标记哪些已缓存 enc（查作业需要）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    "xt_homework": {
        "description": "列出某门课的作业清单（标题/状态/剩余时间/详情链接）。"
                       "course 传课程名片段或 courseId；该课需先 xt_seed_enc。",
        "inputSchema": {"type": "object",
                        "properties": {"course": {"type": "string"}},
                        "required": ["course"]},
    },
    "xt_homework_all": {
        "description": "扫描所有已缓存 enc 课程的作业，高亮「未交」项。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    "xt_seed_enc": {
        "description": "缓存某门课的 stuenc/work_enc（每课一次，长期有效）。"
                       "取值方式：浏览器打开该课作业页，从 work/list 的 URL 里复制这两个参数。",
        "inputSchema": {"type": "object", "properties": {
            "course_id": {"type": "string"}, "stuenc": {"type": "string"},
            "work_enc": {"type": "string"}},
            "required": ["course_id", "stuenc", "work_enc"]},
    },
    "xt_page_text": {
        "description": "用已登录会话抓取任意学习通页面并返回清洗后的文本。",
        "inputSchema": {"type": "object",
                        "properties": {"url": {"type": "string"}},
                        "required": ["url"]},
    },
}

HANDLERS = {
    "xt_login": tool_login,
    "xt_courses": tool_courses,
    "xt_homework": tool_homework,
    "xt_homework_all": tool_homework_all,
    "xt_seed_enc": tool_seed_enc,
    "xt_page_text": tool_page_text,
}