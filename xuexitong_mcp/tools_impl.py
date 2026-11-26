"""chaoxing-mcp 教师侧扩展 MCP 服务器。

在不修改上游 server.py 的前提下，import 它的登录/会话/课程解析能力，
额外提供教师侧工具：下载课程数据、课程建设（章节）、上传资料、导出给教学研究工作台。

启动方式与上游一致：newline-delimited JSON-RPC 2.0 over stdio。

安全约定：
- 只读工具随时可跑；
- 写工具默认 dry_run=true，只有显式 dry_run=false 才真正写学习通；
- 上传/下载只允许涉及工作区（XT_WORKSPACE）下的路径（上传源文件除外）。
"""
import html as htmlmod
import json
import os
import random
import re
import string
import sys
import time
import urllib.parse

from . import config as _cfg
from .session import (
    ensure_session, load_enc_map, robust, save_enc_map,
)


class _BaseCompat:
    """把原上游 server.py 的能力，适配成 server_ext 里 `base.xxx` 的调用形态。"""

    @staticmethod
    def ensure_session():
        return ensure_session()

    @staticmethod
    def robust(*a, **kw):
        return robust(*a, **kw)

    @staticmethod
    def list_courses(s):
        return list_courses(s)

    @staticmethod
    def logged_in(s):
        from .session import logged_in as _li
        return _li(s)


base = _BaseCompat()

BASE = "https://mooc1.chaoxing.com"
WORKSPACE = _cfg.WORKSPACE
STUDY_ROOT = _cfg.STUDY_ROOT



def list_courses(s):
    """拉取课程列表（courseType=0 含教师课，兼容两类）。"""
    seen = set()
    out = []
    for ctype in ("0", "1"):
        try:
            r = robust(s, "post", "https://mooc1-1.chaoxing.com/visit/courselistdata",
                       data={"courseType": ctype, "courseFolderId": "0",
                             "courseFolderSize": "-1", "digest": "_all"})
        except Exception:
            continue
        for chunk in r.text.split('<li class="course ')[1:]:
            cid = re.search(r'courseId="(\d+)"', chunk)
            clz = re.search(r'clazzId="(\d+)"', chunk)
            pid = re.search(r'personId="(\d+)"', chunk)
            name = re.search(r'title="([^"]{2,60})"', chunk)
            if cid and clz and cid.group(1) not in seen:
                seen.add(cid.group(1))
                out.append({"courseId": cid.group(1), "clazzId": clz.group(1),
                            "cpi": pid.group(1) if pid else "",
                            "name": (name.group(1) if name else "?").strip()})
    return out

# ------------------------------------------------------------------ 工具函数


def _abs_url(href):
    href = htmlmod.unescape(href or "")
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return BASE + href
    return href


def _clean_text(s):
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s or "", flags=re.S)
    s = re.sub(r"<[^>]+>", " ", s)
    s = htmlmod.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def _nav_links(html_text):
    out = {}
    for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', html_text, re.S):
        href, txt = m.group(1), _clean_text(m.group(2))
        if not txt or href.startswith("javascript"):
            continue
        out.setdefault(txt, _abs_url(href))
    return out


def _list_all_courses(s):
    """上游 list_courses 只看 courseType=1（培训课），这里把教师课(courseType=0)也合并进来。"""
    merged = {c["courseId"]: c for c in base.list_courses(s)}
    try:
        r = base.robust(s, "post", "https://mooc1-1.chaoxing.com/visit/courselistdata",
                        data={"courseType": "0", "courseFolderId": "0",
                              "courseFolderSize": "-1", "digest": "_all"})
        for chunk in r.text.split('<li class="course ')[1:]:
            cid = re.search(r'courseId="(\d+)"', chunk)
            clz = re.search(r'clazzId="(\d+)"', chunk)
            pid = re.search(r'personId="(\d+)"', chunk)
            name = re.search(r'title="([^"]{2,60})"', chunk)
            if cid and name:
                merged.setdefault(cid.group(1), {
                    "courseId": cid.group(1),
                    "clazzId": clz.group(1) if clz else "",
                    "cpi": pid.group(1) if pid else "",
                    "name": name.group(1).strip()})
    except Exception:  # noqa: BLE001
        pass
    return list(merged.values())


def _find_course(s, query):
    courses = _list_all_courses(s)
    query = str(query or "").strip()
    for c in courses:
        if query and (query == c["courseId"] or query in c["name"]):
            return c
    raise RuntimeError("course '%s' not found; use xt_courses to list" % query)


def _teacher_ctx(course, clazz_id=None):
    """解析课程 + 教师页导航（enc/cpi/openc 等参数都在导航 URL 里）。

    新建课程在 courseType=0 列表里 classId=0，需要用 isNewCourse 跳转拿到真实 clazzId。
    clazz_id 可选：显式指定班级（覆盖课程列表默认班），用于多班级课程取指定班数据。
    """
    s = base.ensure_session()
    c = _find_course(s, course)
    if clazz_id:
        c = dict(c)
        c["clazzId"] = str(clazz_id)
    if not c.get("clazzId") or c["clazzId"] == "0":
        jump = base.robust(s, "get", f"{BASE}/mooc-ans/coursecontroller/isNewCourse"
                           f"?courseId={c['courseId']}&edit=true")
        c = dict(c)
        c["clazzId"] = _hidden_jump(jump.text, jump.url)
    tc = base.robust(s, "get", f"{BASE}/mycourse/teachercourse"
                     f"?moocId={c['courseId']}&clazzid={c['clazzId']}&edit=true")
    if "passport2.chaoxing.com" in tc.url or "用户登录" in tc.text[:3000]:
        raise RuntimeError("course '%s' 不是你的教师课程（或登录态失效）" % c["name"])
    links = _nav_links(tc.text)
    return {"session": s, "course": c, "links": links, "teacher_page": tc.text}


def _hidden_jump(page, final_url=""):
    """从 isNewCourse 跳转后的页面里取 clazzId。"""
    for src in (final_url or "", page or ""):
        m = re.search(r"[?&]clazzId=(\d+)", src)
        if m:
            return m.group(1)
        m = re.search(r"[?&]clazzid=(\d+)", src)
        if m:
            return m.group(1)
    m = re.search(r"clazzid:(\d+)", page or "")
    return m.group(1) if m else ""


def _stat_params(ctx):
    url = ctx["links"].get("统计", "")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    if not q:
        raise RuntimeError("无法从课程页解析统计参数（课程页结构可能变了）")
    return q, url


def _hidden(html_text, ident):
    m = re.search(r'<input[^>]*id="%s"[^>]*>' % re.escape(ident), html_text)
    if not m:
        return ""
    v = re.search(r'value="([^"]*)"', m.group(0))
    return htmlmod.unescape(v.group(1)) if v else ""


# ------------------------------------------------------------------ 只读工具


def tool_teacher_courses(_args):
    s = base.ensure_session()
    courses = _list_all_courses(s)
    rows = []
    for c in courses:
        try:
            ctx = _teacher_ctx(c["courseId"])
            rows.append({"name": c["name"], "courseId": c["courseId"],
                         "classId": c["clazzId"], "isTeacher": True,
                         "hasWork": "作业" in ctx["links"],
                         "hasData": "资料" in ctx["links"]})
        except Exception:  # noqa: BLE001
            rows.append({"name": c["name"], "courseId": c["courseId"],
                         "classId": c["clazzId"], "isTeacher": False})
    teacher = [r for r in rows if r["isTeacher"]]
    return [{"type": "text", "text": json.dumps({
        "teacherCourses": teacher, "allCourses": rows}, ensure_ascii=False, indent=1)}]


WORK_ITEM_RE = re.compile(r'<li class="lookLi"[^>]*>(.*?)</li>', re.S)


def _parse_works(html_text):
    items = []
    for m in WORK_ITEM_RE.finditer(html_text):
        b = m.group(1)
        title_m = re.search(r'<p>\s*<a[^>]*title="([^"]*)"', b, re.S)
        view_m = re.search(r"/work/viewWork\?[^\"']*?id=(\d+)", b)
        relate_m = re.search(r"workRelationId=(\d+)", b)
        sub_m = re.search(r"提交数：</span><i>(\d+)\s*/\s*(\d+)", b)
        pend_m = re.search(r"(\d+)<span>份待批", b)
        start_m = re.search(r"开始时间：</span><i>([^<]*)", b)
        end_m = re.search(r'id="dl\d+"[^>]*>([^<]*)<', b)
        review_m = re.search(r'href="(/mooc-ans/work/reviewTheList\?[^"]*)"', b)
        items.append({
            "title": htmlmod.unescape(title_m.group(1)).strip() if title_m else "",
            "workRelationId": relate_m.group(1) if relate_m else (view_m.group(1) if view_m else ""),
            "submitted": int(sub_m.group(1)) if sub_m else None,
            "total": int(sub_m.group(2)) if sub_m else None,
            "pending": int(pend_m.group(1)) if pend_m else None,
            "startTime": start_m.group(1).strip() if start_m else "",
            "endTime": end_m.group(1).strip() if end_m else "",
            "reviewUrl": _abs_url(review_m.group(1)) if review_m else "",
        })
    return items


def tool_teacher_works(args):
    ctx = _teacher_ctx(args.get("course", ""))
    url = ctx["links"].get("作业")
    if not url:
        raise RuntimeError("该课程没有教师作业页（可能不是你的课）")
    works = _parse_works(base.robust(ctx["session"], "get", url).text)
    return [{"type": "text", "text": json.dumps({
        "course": ctx["course"]["name"], "courseId": ctx["course"]["courseId"],
        "classId": ctx["course"]["clazzId"], "count": len(works), "works": works},
        ensure_ascii=False, indent=1)}]


def _work_target(ctx, key):
    url = ctx["links"].get("作业")
    if not url:
        raise RuntimeError("该课程没有教师作业页")
    works = _parse_works(base.robust(ctx["session"], "get", url).text)
    for w in works:
        if key and (key == w["workRelationId"] or key in w["title"]):
            return w
    raise RuntimeError("作业 '%s' 没找到；可先用 xt_teacher_works 列出" % key)


def tool_teacher_work_detail(args):
    ctx = _teacher_ctx(args.get("course", ""))
    w = _work_target(ctx, str(args.get("work", "")).strip())
    detail = {"work": w}
    if w["reviewUrl"]:
        rv = base.robust(ctx["session"], "get", w["reviewUrl"]).text
        txt = _clean_text(rv)
        for label in ("发送给", "已交", "待批阅", "待重做"):
            m = re.search(label + r"：\s*(\d+)\s*人", txt)
            detail[label] = int(m.group(1)) if m else None
        unsub = re.search(r'/mooc-ans/work/reviewUnSubmitStudentList\?[^"\']+', rv)
        if unsub:
            detail["unsubmitUrl"] = _abs_url(unsub.group(0))
        exp = re.search(r'href="(https://[^"]*import-export-ans/work-unSubmit[^"]*)"[^>]*>\s*导出名单', rv)
        if not exp:
            rv2 = base.robust(ctx["session"], "get", detail["unsubmitUrl"]).text
            exp = re.search(r'href="(https://[^"]*import-export-ans/work-unSubmit[^"]*)"', rv2)
        if exp:
            detail["unsubmitExportUrl"] = htmlmod.unescape(exp.group(1))
    return [{"type": "text", "text": json.dumps(detail, ensure_ascii=False, indent=1)}]


def tool_teacher_students(args):
    ctx = _teacher_ctx(args.get("course", ""), clazz_id=args.get("clazz_id"))
    q, ref = _stat_params(ctx)
    params = {"classId": ctx["course"]["clazzId"], "courseId": ctx["course"]["courseId"],
              "pageNum": "1", "pageSize": str(args.get("page_size", 200)),
              "cpi": q.get("cpi", [""])[0], "openc": q.get("openc", [""])[0], "ut": "t"}
    r = base.robust(ctx["session"], "post",
                    BASE + "/mooc-ans/moocAnalysis/studentStatisticData",
                    data=params, headers={"Referer": ref, "X-Requested-With": "XMLHttpRequest"})
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.S):
        cells = [_clean_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(cells) < 4 or not cells[0] or cells[0] in ("学生姓名", "学号/工号"):
            continue
        rows.append({"name": cells[0],
                     "studentId": cells[1] if len(cells) > 1 else "",
                     "taskDone": cells[2] if len(cells) > 2 else "",
                     "videoMinutes": cells[3] if len(cells) > 3 else "",
                     "discussions": cells[4] if len(cells) > 4 else "",
                     "chapterVisits": cells[5] if len(cells) > 5 else ""})
    return [{"type": "text", "text": json.dumps({
        "course": ctx["course"]["name"], "classId": ctx["course"]["clazzId"],
        "count": len(rows), "students": rows}, ensure_ascii=False, indent=1)}]


def tool_teacher_stats(args):
    ctx = _teacher_ctx(args.get("course", ""), clazz_id=args.get("clazz_id"))
    q, ref = _stat_params(ctx)
    params = {"classId": ctx["course"]["clazzId"], "courseId": ctx["course"]["courseId"],
              "cpi": q.get("cpi", [""])[0], "openc": q.get("openc", [""])[0]}
    r = base.robust(ctx["session"], "post",
                    BASE + "/mooc-ans/moocAnalysis/classMainStatisticData",
                    data=params, headers={"Referer": ref, "X-Requested-With": "XMLHttpRequest"})
    items = []
    for m in re.finditer(r'<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>', r.text, re.S):
        href, inner = htmlmod.unescape(m.group(1)), m.group(2)
        label_m = re.search(r'<span[^>]*title="([^"]*)"', inner) or \
            re.search(r"<span[^>]*>([^<]*)</span>", inner)
        val_m = re.search(r"<b>([^<]*)</b>", inner)
        if label_m or val_m:
            items.append({"label": _clean_text(label_m.group(1)) if label_m else "",
                          "value": _clean_text(val_m.group(1)) if val_m else "",
                          "url": _abs_url(href)})
    m = re.search(r'studentCount"\)\.val\((\d+)\)', r.text)
    return [{"type": "text", "text": json.dumps({
        "course": ctx["course"]["name"], "classId": ctx["course"]["clazzId"],
        "studentCount": int(m.group(1)) if m else None, "items": items,
        "detailLinks": {w: ctx["links"].get(w) for w in ("作业", "资料", "统计", "管理")
                        if w in ctx["links"]}}, ensure_ascii=False, indent=1)}]


MAT_ROW_RE = re.compile(r'<tr([^>]*)dataName="([^"]*)"([^>]*)>(.*?)</tr>', re.S)


def _parse_materials(html_text):
    rows = []
    for m in MAT_ROW_RE.finditer(html_text):
        attrs = m.group(1) + m.group(3)
        def attr(name):
            mm = re.search(r'%s="([^"]*)"' % name, attrs)
            return htmlmod.unescape(mm.group(1)) if mm else ""
        rows.append({"dataId": attr("id"), "name": htmlmod.unescape(m.group(2)),
                     "type": attr("type"), "objectId": attr("objectId"),
                     "source": attr("source"),
                     "size": _clean_text(m.group(4))[:0] or ""})
    return rows


def tool_teacher_materials(args):
    ctx = _teacher_ctx(args.get("course", ""))
    url = ctx["links"].get("资料")
    if not url:
        raise RuntimeError("该课程没有教师资料页")
    page = base.robust(ctx["session"], "get", url).text
    files = _parse_materials(page)
    return [{"type": "text", "text": json.dumps({
        "course": ctx["course"]["name"], "pageUrl": url,
        "count": len(files), "files": files}, ensure_ascii=False, indent=1)}]


def _check_under_workspace(path):
    p = os.path.abspath(path)
    if not (p == WORKSPACE or p.startswith(WORKSPACE + os.sep)):
        raise RuntimeError("目标路径必须在 %s 下面" % WORKSPACE)
    return p


def tool_download(args):
    ctx = _teacher_ctx(args.get("course", ""))
    url = _abs_url(args.get("url", ""))
    dest = _check_under_workspace(args.get("dest", ""))
    r = base.robust(ctx["session"], "get", url)
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    with open(dest, "wb") as f:
        f.write(r.content)
    return [{"type": "text", "text": json.dumps({
        "url": url, "dest": dest, "bytes": len(r.content),
        "contentType": r.headers.get("content-type", "")}, ensure_ascii=False)}]


def tool_download_material(args):
    ctx = _teacher_ctx(args.get("course", ""))
    page_url = ctx["links"].get("资料")
    if not page_url:
        raise RuntimeError("该课程没有教师资料页")
    page = base.robust(ctx["session"], "get", page_url).text
    files = _parse_materials(page)
    want = str(args.get("name") or args.get("data_id") or "").strip()
    targets = [f for f in files if not want or want in f["name"] or want == f["dataId"]]
    if args.get("data_id"):
        targets = [f for f in files if f["dataId"] == str(args["data_id"])]
    elif not want:
        targets = files
    if not targets:
        raise RuntimeError("没找到资料：%s（可先调 xt_teacher_materials）" % want)
    out_dir = _check_under_workspace(args.get("out_dir") or os.path.join(
        STUDY_ROOT, _safe_name(ctx["course"]["name"]),
        time.strftime("%Y-%m-%d"), "资料"))
    os.makedirs(out_dir, exist_ok=True)
    saved = []
    for f in targets:
        u = (BASE + "/mooc-ans/coursedata/downloadData?dataId=%s&classId=%s&courseId=%s&ut=t"
             "&dataType=%s&objectId=%s&flag=1"
             % (f["dataId"], ctx["course"]["clazzId"], ctx["course"]["courseId"],
                f.get("type", ""), f.get("objectId", "")))
        r = base.robust(ctx["session"], "get", u, headers={"Referer": page_url})
        name = re.sub(r'[\\/:*?"<>|]+', "_", f["name"]) or f["dataId"]
        path = os.path.join(out_dir, name)
        with open(path, "wb") as fh:
            fh.write(r.content)
        saved.append({"name": f["name"], "dataId": f["dataId"],
                      "path": path, "bytes": len(r.content)})
    return [{"type": "text", "text": json.dumps({
        "course": ctx["course"]["name"], "count": len(saved), "saved": saved},
        ensure_ascii=False, indent=1)}]


# ------------------------------------------------------------------ 课程建设（章节）


def _edit_ctx(course):
    ctx = _teacher_ctx(course)
    edit_url = ctx["links"].get("编辑")
    if not edit_url:
        raise RuntimeError("该课程没有编辑入口")
    page = base.robust(ctx["session"], "get", edit_url).text
    m = re.search(r"ans_config\s*=\s*\{courseid:(\d+),root:(\{.*?\}),cname:", page, re.S)
    if not m:
        raise RuntimeError("没解析到章节目录树（编辑页结构可能变了）")
    cpi_m = re.search(r"editor_user_setting\s*=\s*\{.*?user:\{.*?cpi:'(\d+)'", page, re.S)
    return {"ctx": ctx, "editUrl": edit_url, "root": json.loads(m.group(2)),
            "cpi": cpi_m.group(1) if cpi_m else ""}


def _walk_nodes(node, layer=0, out=None):
    out = out if out is not None else []
    for ch in node.get("children") or []:
        out.append({"id": ch.get("id"), "name": ch.get("text", ""), "layer": layer + 1})
        _walk_nodes(ch, layer + 1, out)
    return out


def tool_teacher_chapters(args):
    e = _edit_ctx(args.get("course", ""))
    nodes = _walk_nodes(e["root"])
    return [{"type": "text", "text": json.dumps({
        "course": e["ctx"]["course"]["name"], "cpi": e["cpi"],
        "count": len(nodes), "chapters": nodes, "editUrl": e["editUrl"]},
        ensure_ascii=False, indent=1)}]


def _edit_post(e, path, payload):
    return base.robust(e["ctx"]["session"], "post", BASE + "/mooc-ans/edit/" + path,
                       data=payload, headers={"Referer": e["editUrl"],
                                              "X-Requested-With": "XMLHttpRequest"})


def tool_create_chapter(args):
    e = _edit_ctx(args.get("course", ""))
    name = str(args.get("name") or "").strip()
    if not name:
        raise RuntimeError("name 不能为空")
    payload = {"name": name, "courseid": e["ctx"]["course"]["courseId"],
               "parentid": int(args.get("parent_id", 0) or 0),
               "layer": int(args.get("layer", 1) or 1), "cpi": e["cpi"]}
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "url": BASE + "/mooc-ans/edit/createchapter",
             "payload": payload}, ensure_ascii=False, indent=1)}]
    r = _edit_post(e, "createchapter", payload)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:500], "payload": payload},
        ensure_ascii=False, indent=1)}]


def tool_rename_chapter(args):
    e = _edit_ctx(args.get("course", ""))
    payload = {"cpi": e["cpi"], "courseid": e["ctx"]["course"]["courseId"],
               "nodeid": int(args.get("node_id", 0) or 0),
               "name": str(args.get("name") or "").strip()}
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "url": BASE + "/mooc-ans/edit/changename",
             "payload": payload}, ensure_ascii=False, indent=1)}]
    r = _edit_post(e, "changename", payload)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:500], "payload": payload},
        ensure_ascii=False, indent=1)}]


def tool_delete_chapter(args):
    e = _edit_ctx(args.get("course", ""))
    node_id = int(args.get("node_id", 0) or 0)
    nodes = {n["id"]: n["name"] for n in _walk_nodes(e["root"])}
    if node_id not in nodes:
        raise RuntimeError("章节 id %s 不存在；当前章节：%s" % (node_id, nodes))
    if str(args.get("confirm_name") or "").strip() != nodes[node_id]:
        raise RuntimeError("confirm_name 与当前章节名不一致，拒绝删除（当前是 %r）"
                           % nodes[node_id])
    payload = {"courseid": e["ctx"]["course"]["courseId"], "nodeid": node_id}
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "url": BASE + "/mooc-ans/edit/deletechapter",
             "payload": payload, "target": nodes[node_id]}, ensure_ascii=False, indent=1)}]
    r = _edit_post(e, "deletechapter", payload)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:500], "payload": payload},
        ensure_ascii=False, indent=1)}]


# ------------------------------------------------------------------ 章节卡片（任务点）


def _card_iframe(module, data):
    """构造编辑器正文里代表任务点的 iframe。"""
    payload = json.dumps(data, ensure_ascii=False).replace('"', "&quot;")
    return ('<p><iframe frameborder="0" scrolling="no" '
            'class="ans-module ans-attach-online" module="%s" data="%s" '
            'style="width:100%%;"></iframe></p>' % (module, payload))


def _resolve_node(e, key):
    nodes = _walk_nodes(e["root"])
    for n in nodes:
        if str(n["id"]) == str(key) or (key and key in n["name"]):
            return n
    raise RuntimeError("章节没找到：%s；可选：%s"
                       % (key, [n["name"] for n in nodes]))


def tool_create_card(args):
    e = _edit_ctx(args.get("course", ""))
    node = _resolve_node(e, args.get("node") or args.get("node_id") or "")
    payload = {"nodeid": node["id"], "courseId": e["ctx"]["course"]["courseId"],
               "title": str(args.get("title") or "新建卡片"),
               "description": args.get("description") or "<p></p>",
               "attachments": "[]"}
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "url": BASE + "/mooc-ans/edit/savecard",
             "payload": payload, "chapter": node}, ensure_ascii=False, indent=1)}]
    r = _edit_post(e, "savecard", payload)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:400], "chapter": node},
        ensure_ascii=False, indent=1)}]


def tool_delete_card(args):
    e = _edit_ctx(args.get("course", ""))
    card_id = int(args.get("card_id", 0) or 0)
    if not card_id:
        raise RuntimeError("需要 card_id（可先用 xt_teacher_cards 列出来）")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "url": BASE + "/mooc-ans/edit/deletecard",
             "payload": {"id": card_id, "courseId": e["ctx"]["course"]["courseId"]}},
            ensure_ascii=False, indent=1)}]
    r = _edit_post(e, "deletecard",
                   {"id": card_id, "courseId": e["ctx"]["course"]["courseId"]})
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False, indent=1)}]


def tool_teacher_cards(args):
    """列出某章节下的卡片（= 任务点载体）。"""
    e = _edit_ctx(args.get("course", ""))
    node = _resolve_node(e, args.get("node") or args.get("node_id") or "")
    r = _edit_post(e, "getcard?cardid=0&nodeid=%s&courseid=%s&cpi=%s"
                   % (node["id"], e["ctx"]["course"]["courseId"], e["cpi"]), "")
    try:
        d = r.json()
    except Exception:  # noqa: BLE001
        d = {"raw": r.text[:400]}
    cards = d.get("data") or []
    out = []
    for c in cards:
        desc = c.get("description") or ""
        modules = re.findall(r'module="([^"]+)"', desc)
        out.append({"cardId": c.get("id"), "title": c.get("title", ""),
                    "taskPoints": modules, "descLength": len(desc)})
    return [{"type": "text", "text": json.dumps(
        {"chapter": node, "count": len(out), "cards": out}, ensure_ascii=False, indent=1)}]


# ------------------------------------------------------------------ 导出（给教学研究工作台）


def _safe_name(name):
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", name or "").strip("_")
    return name[:60] or "course"


def _work_export(ctx, w, out_dir, kind):
    """kind: score=导出成绩(xlsx) / unsubmit=未交名单(xlsx)"""
    s = ctx["session"]
    rv = base.robust(s, "get", w["reviewUrl"])
    if kind == "score":
        enc = re.search(r'id="workScoreExportEnc" value="([0-9a-f]+)"', rv.text) or \
            re.search(r'value="([0-9a-f]+)" id="workScoreExportEnc"', rv.text)
        if not enc:
            raise RuntimeError("没找到成绩导出 enc")
        u = (BASE + "/import-export-ans/export-workscore?courseId=%s&classId=%s&workId=%s"
             "&mooc=1&isTemplate=&cpi=%s&enc=%s&addLog=true"
             % (ctx["course"]["courseId"], ctx["course"]["clazzId"],
                w["workRelationId"], _stat_params(ctx)[0].get("cpi", [""])[0], enc.group(1)))
        name = "成绩_%s_%s.xlsx" % (_safe_name(w["title"]), w["workRelationId"])
    else:
        unsub = re.search(r'/mooc-ans/work/reviewUnSubmitStudentList\?[^"\']+', rv.text) or \
            re.search(r"/mooc-ans/work/reviewUnSubmitStudentList\?[^\"']+", rv.text)
        if not unsub:
            raise RuntimeError("没找到未交名单入口")
        ru = _abs_url(htmlmod.unescape(unsub.group(0)))
        page = base.robust(s, "get", ru).text
        exp = re.search(r'href="(https://[^"]*import-export-ans/work-unSubmit[^"]*)"', page)
        if not exp:
            raise RuntimeError("没找到未交名单导出链接")
        u = htmlmod.unescape(exp.group(1))
        name = "未交名单_%s_%s.xlsx" % (_safe_name(w["title"]), w["workRelationId"])
    d = base.robust(s, "get", u)
    path = os.path.join(out_dir, name)
    with open(path, "wb") as f:
        f.write(d.content)
    return {"title": w["title"], "workRelationId": w["workRelationId"],
            "path": path, "bytes": len(d.content)}


def tool_export_dataset(args):
    course_q = args.get("course", "")
    ctx = _teacher_ctx(course_q)
    s, c = ctx["session"], ctx["course"]
    out_dir = _check_under_workspace(args.get("out_dir") or os.path.join(
        STUDY_ROOT, _safe_name(c["name"]), time.strftime("%Y-%m-%d")))
    os.makedirs(out_dir, exist_ok=True)

    result = {"course": c, "exportedAt": time.strftime("%Y-%m-%d %H:%M:%S"), "files": {}}

    def save(name, payload):
        path = os.path.join(out_dir, name)
        with open(path, "w", encoding="utf-8") as f:
            if isinstance(payload, str):
                f.write(payload)
            else:
                json.dump(payload, f, ensure_ascii=False, indent=1)
        result["files"][name] = path

    save("course.json", c)

    works = []
    if ctx["links"].get("作业"):
        works = _parse_works(base.robust(s, "get", ctx["links"]["作业"]).text)
        save("works.json", {"course": c["name"], "count": len(works), "works": works})
        lines = [f"# {c['name']} 作业清单", ""]
        for w in works:
            lines.append(f"- [{w['startTime']} ~ {w['endTime']}] {w['title']} "
                         f"（提交 {w['submitted']}/{w['total']}，待批 {w['pending']}）")
        save("works.md", "\n".join(lines) + "\n")

    try:
        stu = json.loads(tool_teacher_students({"course": c["courseId"]})[0]["text"])
        save("students.json", stu)
        lines = ["| 姓名 | 学号 | 任务完成数 | 视频时长 | 讨论 | 章节学习次数 |",
                 "|---|---|---|---|---|---|"]
        for st in stu.get("students", []):
            lines.append("| {name} | {studentId} | {taskDone} | {videoMinutes} | "
                         "{discussions} | {chapterVisits} |".format(**st))
        save("students.md", "\n".join(lines) + "\n")
    except Exception as e:  # noqa: BLE001
        result["studentsError"] = str(e)

    try:
        save("stats.json", json.loads(tool_teacher_stats({"course": c["courseId"]})[0]["text"]))
    except Exception as e:  # noqa: BLE001
        result["statsError"] = str(e)

    try:
        mats = json.loads(tool_teacher_materials({"course": c["courseId"]})[0]["text"])
        save("materials.json", mats)
        if args.get("download_materials") and mats.get("files"):
            dl_dir = os.path.join(out_dir, "资料")
            os.makedirs(dl_dir, exist_ok=True)
            got = []
            for f in mats["files"]:
                try:
                    u = (BASE + "/mooc-ans/coursedata/downloadData?dataId=%s&classId=%s"
                         "&courseId=%s&ut=t&dataType=%s&objectId=%s&flag=1"
                         % (f["dataId"], c["clazzId"], c["courseId"],
                            f.get("type", ""), f.get("objectId", "")))
                    d = base.robust(s, "get", u, headers={"Referer": ctx["links"].get("资料", "")})
                    p = os.path.join(dl_dir, re.sub(r'[\\/:*?"<>|]+', "_", f["name"]) or f["dataId"])
                    with open(p, "wb") as fh:
                        fh.write(d.content)
                    got.append({"name": f["name"], "path": p, "bytes": len(d.content)})
                except Exception as e:  # noqa: BLE001
                    got.append({"name": f["name"], "error": str(e)})
            result["downloadedMaterials"] = got
    except Exception as e:  # noqa: BLE001
        result["materialsError"] = str(e)

    try:
        save("chapters.json", json.loads(tool_teacher_chapters({"course": c["courseId"]})[0]["text"]))
    except Exception as e:  # noqa: BLE001
        result["chaptersError"] = str(e)

    if args.get("export_workbooks") and works:
        xlsx_dir = os.path.join(out_dir, "作业导出")
        os.makedirs(xlsx_dir, exist_ok=True)
        done, failed = [], []
        for w in works:
            for kind in ("score", "unsubmit"):
                try:
                    done.append(_work_export(ctx, w, xlsx_dir, kind))
                except Exception as e:  # noqa: BLE001
                    failed.append({"title": w["title"], "kind": kind, "error": str(e)})
        result["workExports"] = done
        result["workExportErrors"] = failed

    result["outDir"] = out_dir
    return [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=1)}]


# ------------------------------------------------------------------ 上传（默认 dry_run）


def tool_upload_material(args):
    ctx = _teacher_ctx(args.get("course", ""))
    s = ctx["session"]
    page_url = ctx["links"].get("资料")
    if not page_url:
        raise RuntimeError("该课程没有教师资料页")
    page = base.robust(s, "get", page_url).text
    course_hidden = _hidden(page, "courseid")
    m = re.search(r"url:\s*ServerHost\.uploadDomain\s*\+\s*encodeURIComponent\((.*?)\),\s*"
                  r"'maxSize'", page, re.S)
    if not m:
        raise RuntimeError("没找到上传入口（页面结构可能变了）")
    suffix = ""
    for part in [p.strip() for p in m.group(1).split("+")]:
        if part.startswith("'") and part.endswith("'"):
            suffix += part[1:-1]
        elif part == "courseId":
            suffix += course_hidden
        else:
            suffix += part.strip("'")
    upload_target = "https://mooc1.chaoxing.com/upload-ans" + suffix
    params = {"courseId": course_hidden, "cpi": _hidden(page, "cpi"),
              "userId": _hidden(page, "userId"), "courseName": _hidden(page, "courseName"),
              "source": _hidden(page, "source"), "isOpen": _hidden(page, "isOpen"),
              "classId": _hidden(page, "classId")}
    file_path = os.path.abspath(args.get("file_path", ""))
    info = {"uploadTarget": upload_target, "params": params, "file": file_path,
            "parentId": args.get("parent_id", 0)}
    if args.get("dry_run", True) or not file_path:
        info["dryRun"] = True
        return [{"type": "text", "text": json.dumps(info, ensure_ascii=False, indent=1)}]
    if not os.path.exists(file_path):
        raise RuntimeError("file not found: %s" % file_path)
    fname = os.path.basename(file_path)
    unique = "".join(random.choices(string.hexdigits.lower(), k=32)) + os.path.splitext(fname)[1]
    with open(file_path, "rb") as f:
        content = f.read()
    up = base.robust(s, "post", upload_target,
                     data={"name": unique, "source": params.get("source") or "1"},
                     files={"file": (unique, content, "application/octet-stream")})
    info["uploadStatus"] = up.status_code
    info["uploadResponse"] = up.text[:800]
    try:
        rep = up.json()
    except Exception:  # noqa: BLE001
        rep = None
    if not isinstance(rep, dict) or rep.get("state") != "SUCCESS":
        info["error"] = "上传接口未返回 SUCCESS"
        return [{"type": "text", "text": json.dumps(info, ensure_ascii=False, indent=1)}]
    obj = {"courseId": params["courseId"], "rootId": str(args.get("parent_id", 0)),
           "dataName": fname, "source": params.get("source") or "1",
           "dataSize": (rep.get("fileSize") or "").rstrip("B"),
           "dataType": rep.get("fileType", ""), "objectId": rep.get("url", ""),
           "courseName": params.get("courseName", ""), "isOpen": params.get("isOpen") or "0",
           "dataRealType": rep.get("fileRealType", "")}
    add = base.robust(s, "post", BASE + "/mooc-ans/coursedata/adddata",
                      data={"courseId": params["courseId"], "cpi": params["cpi"],
                            "jsonData": json.dumps([obj], ensure_ascii=False)})
    info["adddataStatus"] = add.status_code
    info["adddataResponse"] = add.text[:300]
    info["objectId"] = obj["objectId"]
    return [{"type": "text", "text": json.dumps(info, ensure_ascii=False, indent=1)}]


def tool_delete_material(args):
    ctx = _teacher_ctx(args.get("course", ""))
    url = ctx["links"].get("资料")
    if not url:
        raise RuntimeError("该课程没有教师资料页")
    page = base.robust(ctx["session"], "get", url).text
    files = _parse_materials(page)
    want = str(args.get("data_id") or args.get("name") or "").strip()
    hit = [f for f in files if f["dataId"] == want or (want and want in f["name"])]
    if not hit:
        raise RuntimeError("没找到资料：%s" % want)
    if str(args.get("confirm_name") or "").strip() != hit[0]["name"]:
        raise RuntimeError("confirm_name 与资料名不一致，拒绝删除（当前是 %r）" % hit[0]["name"])
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "target": hit[0]}, ensure_ascii=False, indent=1)}]
    r = base.robust(ctx["session"], "post", BASE + "/mooc-ans/coursedata/batchDelete",
                    data={"dataId": hit[0]["dataId"], "courseId": ctx["course"]["courseId"],
                          "classId": ctx["course"]["clazzId"],
                          "cpi": _hidden(page, "cpi"), "ut": "t"},
                    headers={"Referer": url, "X-Requested-With": "XMLHttpRequest"})
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300], "target": hit[0]},
        ensure_ascii=False, indent=1)}]


def _fill_work_question(s, hdr, c, workid, q, first_q=None):
    """按题型给作业加题并填内容。q: {type, content, answer, options, score, analysis}。"""
    qtype = int(q.get("type", 3))
    if first_q:
        qid, relid = first_q
    else:
        rn = base.robust(s, "post", "https://mooc2-ans.chaoxing.com/mooc2-ans/work/questionInit",
                         data={"courseid": c["courseId"], "clazzid": c["clazzId"],
                               "cpi": c.get("cpi", ""), "workid": workid, "relationid": 0,
                               "title": "", "directoryid": 0, "grading": 0, "questionGroup": 0,
                               "originType": 3, "courseQuestionTypeId": qtype}, headers=hdr)
        try:
            dn = rn.json(); qid, relid = dn["questionid"], dn["relationid"]
        except Exception:
            return {"error": rn.text[:120]}
    content = q.get("content", "")
    if not content.startswith("<"):
        content = "<p>" + content + "</p>"
    tname = {1: "单选题", 2: "多选题", 3: "判断题", 4: "填空题", 5: "简答题"}.get(qtype, "判断题")
    data = {"courseid": c["courseId"], "clazzid": c["clazzId"], "chapterId": "", "fromChapter": "",
            "workid": workid, "directoryid": 0, "cpi": c.get("cpi", ""), "enc": "", "grading": 0,
            "questionGroup": 0, "mooc": 1, "questionid": qid, "workLibraryRelationid": relid,
            "type": qtype, "typeName": tname, "courseQuestionTypeId": qtype,
            "wrapAnswer": "", "answerForTF": "", "title": "", "content": content,
            "answerAnalysis": q.get("analysis", "")}
    if qtype in (1, 2):
        opts = q.get("options") or []
        for i, L in enumerate("ABCDEFG"):
            ov = opts[i] if i < len(opts) else ""
            if ov and not ov.startswith("<"):
                ov = "<p>" + ov + "</p>"
            data[L] = ov
        ans = q.get("answer", "A")
        data["defAnswer"] = ",".join(ans) if isinstance(ans, list) else str(ans)
    elif qtype == 4:
        ans = q.get("answer", "")
        data["wrapAnswer"] = "★".join(ans) if isinstance(ans, list) else str(ans)
    elif qtype == 5:
        data["answer"] = str(q.get("answer", ""))
        data["wrapAnswer"] = str(q.get("answer", ""))
    else:
        data["answerForTF"] = str(q.get("answer", "true")).lower()
    rc = base.robust(s, "post", "https://mooc2-ans.chaoxing.com/mooc2-ans/work/toEditWorkQuestion",
                     data=data, headers=hdr)
    ok = False
    try:
        ok = rc.json().get("success", False)
    except Exception:
        pass
    return {"questionid": qid, "type": qtype, "content": q.get("content", ""), "saved": ok}


def tool_create_work(args):
    """教师视角：在作业库新建作业并添加带内容的题目，返回 workid。写操作默认 dry_run。

    支持题型 type: 1单选 2多选 3判断 4填空 5简答。
    questions=[{type, content, answer, options(选择题), score, analysis}]。
    不传 questions 则默认一道判断题。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    title = str(args.get("title") or ("新建作业" + time.strftime("%Y%m%d%H%M%S")))
    questions = args.get("questions")
    if not questions:
        questions = [{"type": 3, "content": "这是一道判断题示例，请修改题干。", "answer": "true"}]
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "course": c["name"], "title": title, "questions": questions},
            ensure_ascii=False, indent=1)}]
    s = ctx["session"]
    ref = ("https://mooc2-ans.chaoxing.com/mooc2-ans/work/goToWorkEditor?courseid=%s"
           "&clazzid=%s&directoryid=0&mooc=1&workid=&built=1&from=resource"
           % (c["courseId"], c["clazzId"]))
    base.robust(s, "get", ref)
    hdr = {"Referer": ref, "X-Requested-With": "XMLHttpRequest"}
    q0 = questions[0]
    r0 = base.robust(s, "post", "https://mooc2-ans.chaoxing.com/mooc2-ans/work/questionInit",
                     data={"courseid": c["courseId"], "clazzid": c["clazzId"],
                           "cpi": c.get("cpi", ""), "workid": "", "relationid": 0,
                           "title": title, "directoryid": 0, "grading": 0, "questionGroup": 0,
                           "originType": 3, "courseQuestionTypeId": int(q0.get("type", 3))},
                     headers=hdr)
    try:
        d0 = r0.json()
        workid, qid, relid = d0["workid"], d0["questionid"], d0["relationid"]
    except Exception:
        return [{"type": "text", "text": json.dumps(
            {"error": "questionInit 失败", "resp": r0.text[:200]}, ensure_ascii=False)}]
    out = [_fill_work_question(s, hdr, c, workid, q0, first_q=(qid, relid))]
    for q in questions[1:]:
        out.append(_fill_work_question(s, hdr, c, workid, q))
    return [{"type": "text", "text": json.dumps(
        {"workid": workid, "course": c["name"], "title": title,
         "questionCount": len(out), "questions": out}, ensure_ascii=False, indent=1)}]


def tool_create_sign(args):
    """教师视角：发起一个签到活动。写操作，默认 dry_run。

    实测接口 POST mobilelearn /v2/apis/sign/saveOrBegin（无需签名）。
    otherId: 0普通 1签到 2二维码 3手势 4位置 5签到码。now=1 立即开始。
    """
    ctx = _teacher_ctx(args.get("course", ""))
    c = ctx["course"]
    other = int(args.get("other_id", 0))
    title = str(args.get("title") or "签到")
    minutes = int(args.get("minutes", 30))
    import random as _rd
    sign_code = ""
    if other == 5:
        sign_code = str(args.get("sign_code") or "".join(_rd.choices("0123456789", k=6)))
    elif other == 2:
        sign_code = "".join(_rd.choices("ABCDEFGHJKLMNPQRSTUVWXYZ23456789", k=6))
    elif other == 3:
        sign_code = str(args.get("sign_code") or "147258369")
    data = {"now": 1, "courseId": c["courseId"], "otherId": other, "title": title,
            "timeLong": minutes * 60 * 1000, "planId": 0, "activeId": 0,
            "classId": c["clazzId"], "isresult": 0, "isCourseware": 0,
            "ifphoto": int(args.get("ifphoto", 0)), "ifrefreshewm": 1 if other == 2 else 0,
            "ewmRefreshTime": 10, "signCode": sign_code, "classroomDataId": "", "picId": 0,
            "classroomPlanId": "", "pageNum": "", "pageId": "", "timerCron": "", "dateCron": "",
            "isTeachingCalendar": 0, "fromtype": "activeList", "ifopenAddress": 0,
            "locationText": "", "locationLatitude": "", "locationLongitude": "",
            "locationRange": "", "ifSkipWeek": 0, "validity_begintime": "", "validity_endtime": "",
            "disposable_publishtime": "", "ifSendToOtherClass": 0, "sendToOtherClassList": "",
            "onlyAttendForCurrentClass": 0, "fyktBigClassChatId": "", "isTeachingPlanLibrary": 0,
            "ifNeedVCode": 0, "lateMinute": 0, "openSignOutFlag": 0, "signOutRelativeTime": 0,
            "signOutAbsoluteTime": 0, "signOutDuration": 0, "fykbParas": "",
            "openCheckFaceFlag": 0, "openCheckWeChatFlag": 0, "knowledgePoints": ""}
    if other == 5:
        data["numberCode"] = sign_code
    if other == 4:
        data.update({"ifopenAddress": 1, "locationText": args.get("location", "学校"),
                     "locationLatitude": str(args.get("lat", "25.845")),
                     "locationLongitude": str(args.get("lng", "114.933")),
                     "locationRange": str(args.get("range", 500)) + "米"})
    ep = "https://mobilelearn.chaoxing.com/v2/apis/sign/saveOrBegin"
    ref = (f"https://mobilelearn.chaoxing.com/ketangfront/createSign?fid=336860"
           f"&courseId={c['courseId']}&classId={c['clazzId']}&cpi={c.get('cpi','')}"
           f"&fromtype=activeList&activeId=")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "url": ep, "otherId": other, "title": title,
             "signCode": sign_code}, ensure_ascii=False, indent=1)}]
    r = base.robust(ctx["session"], "post", ep, data=data,
                    headers={"Referer": ref, "X-Requested-With": "XMLHttpRequest"})
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300], "title": title,
         "signCode": sign_code}, ensure_ascii=False, indent=1)}]


def _fill_exam_question(s, hdr, c, pid, q):
    """按题型加题并填内容。q: {type, content, answer, options, score, analysis}。"""
    import uuid as _uuid
    qtype = int(q.get("type", 3))
    rq = base.robust(s, "post",
                     "https://mooc2-ans.chaoxing.com/mooc2-ans/exam/add-empty-paperquestion",
                     data={"courseid": c["courseId"], "clazzid": c["clazzId"],
                           "cpi": c.get("cpi", ""), "ut": "t", "paperid": pid,
                           "relationid": str(_uuid.uuid4()), "qtype": qtype,
                           "courseQuestionTypeId": 0, "groupId": 0}, headers=hdr)
    try:
        dq = rq.json()["data"]
    except Exception:
        return {"error": rq.text[:120]}
    pqid, typeid = dq["paperQuestionId"], dq["paperLibraryRelationId"]
    content = q.get("content", "")
    if not content.startswith("<"):
        content = "<p>" + content + "</p>"
    score = float(q.get("score", 5.0))
    base_data = {"paperid": pid, "courseid": c["courseId"], "isOpen": 1, "score": score,
                 "content": content, "easy": 0, "difficulty": 0.8,
                 "answerAnalysis": q.get("analysis", ""), "typeId": typeid,
                 "type": qtype, "questionId": pqid}
    if qtype in (1, 2):  # 单选/多选
        opts = q.get("options") or []
        for i, L in enumerate("ABCDEFG"):
            base_data[L] = opts[i] if i < len(opts) else ""
        ans = q.get("answer", "A")
        base_data["defAnswer"] = ",".join(ans) if isinstance(ans, list) else str(ans)
        ep = ("editPaperSingleChoiceV2" if qtype == 1 else "editPaperMultipleChoiceV2")
    elif qtype == 4:  # 填空
        ans = q.get("answer", "")
        base_data["answer"] = "★".join(ans) if isinstance(ans, list) else str(ans)
        base_data["isMutex"] = 0
        ep = "editPaperBlankFillingV2"
    elif qtype == 5:  # 简答
        base_data["answer"] = str(q.get("answer", ""))
        base_data["topicId"] = 0; base_data["labelIdArr"] = ""; base_data["schoolTopicIds"] = ""
        ep = "editPaperAnswerV2"
    else:  # 判断
        base_data["answer"] = str(q.get("answer", "true")).lower()
        base_data["targetData"] = ""
        ep = "editPaperTrueFalseV2"
    rc = base.robust(s, "post", "https://mooc2-ans.chaoxing.com/mooc2-ans/exam/" + ep,
                     data=base_data, headers=hdr)
    ok = rc.status_code == 200 and "error" not in rc.text[:60].lower()
    return {"paperQuestionId": pqid, "type": qtype, "content": q.get("content", ""),
            "saved": ok}


def tool_create_exam(args):
    """教师视角：在考试库新建试卷并添加带内容的题目，返回 paperId。写操作默认 dry_run。

    支持题型 type: 1单选 2多选 3判断 4填空 5简答。
    questions=[{type, content, answer, options(选择题), score, analysis}]。
    单选/多选 answer 为选项字母(多选可列表)；判断 true/false；填空答案列表；简答文本。
    不传 questions 则按 question_count/question_type 生成默认题。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    questions = args.get("questions")
    if not questions:
        n = max(1, int(args.get("question_count", 1)))
        qt = int(args.get("question_type", 3))
        questions = [{"type": qt, "content": "这是一道示例题，请修改题干。",
                      "answer": "true" if qt == 3 else "A"} for _ in range(n)]
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "course": c["name"], "questions": questions},
            ensure_ascii=False, indent=1)}]
    s = ctx["session"]
    ref = (f"https://mooc2-ans.chaoxing.com/mooc2-ans/exam/paperlist?courseid={c['courseId']}"
           f"&clazzid={c['clazzId']}&cpi={c.get('cpi','')}&ut=t")
    r0 = base.robust(s, "get",
                     "https://mooc2-ans.chaoxing.com/mooc2-ans/exam/createAnEmptyPaper"
                     f"?courseid={c['courseId']}&clazzid={c['clazzId']}&pid=0&parallelpaper=0",
                     headers={"Referer": ref})
    try:
        pid = r0.json()["paperId"]
    except Exception:
        return [{"type": "text", "text": json.dumps(
            {"error": "createAnEmptyPaper 失败", "resp": r0.text[:200]}, ensure_ascii=False)}]
    edref = (f"https://mooc2-ans.chaoxing.com/mooc2-ans/exam/create-exampaper?courseid={c['courseId']}"
             f"&clazzid={c['clazzId']}&paperid={pid}&cpi={c.get('cpi','')}&ut=t")
    hdr = {"Referer": edref, "X-Requested-With": "XMLHttpRequest"}
    out = [_fill_exam_question(s, hdr, c, pid, q) for q in questions]
    return [{"type": "text", "text": json.dumps(
        {"paperId": pid, "course": c["name"], "questionCount": len(out),
         "questions": out, "editorUrl": edref}, ensure_ascii=False, indent=1)}]


# ------------------------------------------------------------------ 课程管理（班级/学生/团队/权重）

TCM = "https://mooc2-ans.chaoxing.com/mooc2-ans/tcm"


def _tcm_ctx(course):
    ctx = _teacher_ctx(course)
    c = ctx["course"]
    ref = (f"https://mooc2-ans.chaoxing.com/mooc2-ans/tcm/course-manage"
           f"?courseId={c['courseId']}&clazzId={c['clazzId']}&cpi={c.get('cpi','')}")
    return ctx, {"Referer": ref, "X-Requested-With": "XMLHttpRequest"}


def tool_classes(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/clzmagclazzlist?courseid={c['courseId']}&cpi={c.get('cpi','')}"
                    f"&clazzid={c['clazzId']}", headers=hdr)
    classes = []
    for cid_, nm in re.findall(r'class-name" clazz-id="(\d+)".*?clazzName">([^<]*)<', r.text, re.S):
        classes.append({"clazzId": cid_, "name": htmlmod.unescape(nm).strip()})
    return [{"type": "text", "text": json.dumps(
        {"course": c["name"], "count": len(classes), "classes": classes},
        ensure_ascii=False, indent=1)}]


def tool_create_class(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    name = str(args.get("name") or "").strip()
    if not name:
        raise RuntimeError("name 不能为空")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "url": f"{TCM}/create-clazz", "name": name}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/create-clazz?courseid={c['courseId']}"
                    f"&newClazzName={urllib.parse.quote(name)}&cpi={c.get('cpi','')}", headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False)}]


def tool_rename_class(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    clazzid = str(args.get("clazz_id") or c["clazzId"])
    name = str(args.get("name") or "").strip()
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "clazzId": clazzid, "name": name}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/update-clazzname?courseid={c['courseId']}"
                    f"&clazzName={urllib.parse.quote(name)}&cpi={c.get('cpi','')}&clazzid={clazzid}",
                    headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False)}]


def tool_delete_class(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    clazzid = str(args.get("clazz_id") or "")
    if not clazzid:
        raise RuntimeError("需要 clazz_id")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "clazzId": clazzid,
             "note": "删除班级会移除该班学生关联，请确认"}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/delete-clazz?courseid={c['courseId']}&clazzid={clazzid}"
                    f"&cpi={c.get('cpi','')}", headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False)}]


def tool_add_student(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    clazzid = str(args.get("clazz_id") or c["clazzId"])
    login = str(args.get("login_name") or "").strip()
    real = str(args.get("real_name") or "").strip()
    if not login or not real:
        raise RuntimeError("需要 login_name(学号/手机号) 和 real_name(姓名)")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "clazzId": clazzid, "loginName": login, "realName": real},
            ensure_ascii=False)}]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/addstubyhand?loginName={urllib.parse.quote(login)}&cpi={c.get('cpi','')}"
                    f"&realName={urllib.parse.quote(real)}&fid=336860&courseId={c['courseId']}"
                    f"&handAddStudentType=1&clazzId={clazzid}", headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:400]}, ensure_ascii=False)}]


def tool_class_students(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    clazzid = str(args.get("clazz_id") or c["clazzId"])
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/clazz-student?courseid={c['courseId']}&clazzid={clazzid}"
                    f"&cpi={c.get('cpi','')}&pageNum=1&pageShowNum=200", headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"course": c["name"], "clazzId": clazzid, "htmlBytes": len(r.text),
         "note": "学生明细见返回 HTML；结构化名单可用 xt_teacher_students"},
        ensure_ascii=False)}]


def tool_team(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/teacher-team-manage?courseid={c['courseId']}&cpi={c.get('cpi','')}",
                    headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"course": c["name"], "htmlBytes": len(r.text),
         "note": "教师团队页"}, ensure_ascii=False)}]


def tool_score_weight(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/scoreweightdata?courseId={c['courseId']}&clazzId={c['clazzId']}"
                    f"&cpi={c.get('cpi','')}", headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"course": c["name"], "htmlBytes": len(r.text),
         "note": "成绩权重数据页"}, ensure_ascii=False)}]


def _read_course_setting(ctx, hdr):
    c = ctx["course"]
    h = base.robust(ctx["session"], "get",
                    f"{TCM}/getcoursesetting?courseId={c['courseId']}&cpi={c.get('cpi','')}"
                    f"&v=6&leftNavigation=0", headers=hdr).text
    def val(id_):
        m = re.search(r'id="' + id_ + r'"[^>]*value="([^"]*)"', h)
        return htmlmod.unescape(m.group(1)) if m else ""
    def ptext(id_):
        m = re.search(r'id="' + id_ + r'"[^>]*>(.*?)</p>', h, re.S)
        return htmlmod.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
    return {"courseName": val("curcourename"), "teachers": ptext("courseTeachers"),
            "v": val("corusesetv"), "group1": val("updateGroupId"),
            "subjectId": val("updateSubjectId"), "courseUnitFid": val("courseUnitFid"),
            "html": h}


def tool_course_info(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    cur = _read_course_setting(ctx, hdr)
    return [{"type": "text", "text": json.dumps(
        {"courseId": c["courseId"], "courseName": cur["courseName"],
         "teachers": cur["teachers"], "courseUnitFid": cur["courseUnitFid"]},
        ensure_ascii=False, indent=1)}]


def tool_update_course(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    cur = _read_course_setting(ctx, hdr)
    name = str(args.get("name") or cur["courseName"])
    teachers = str(args.get("teachers") or cur["teachers"])
    english = str(args.get("english") if args.get("english") is not None else "")
    schools = str(args.get("schools") if args.get("schools") is not None else "")
    data = {"courseId": c["courseId"], "cpi": c.get("cpi", ""), "courseName": name,
            "teachers": teachers, "infoContent": schools, "group1": cur["group1"],
            "studyModule": english, "v": cur["v"], "subjectId": cur["subjectId"],
            "courseUnitFid": cur["courseUnitFid"]}
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "url": f"{TCM}/updatecoursedata", "payload": data},
            ensure_ascii=False, indent=1)}]
    r = base.robust(ctx["session"], "post", f"{TCM}/updatecoursedata", data=data, headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False)}]


def tool_course_logs(args):
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/operational-log?courseId={c['courseId']}&cpi={c.get('cpi','')}"
                    f"&pageNum={int(args.get('page',1))}&kw={urllib.parse.quote(str(args.get('kw','')))}",
                    headers=hdr)
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.S)
    return [{"type": "text", "text": json.dumps(
        {"course": c["name"], "htmlBytes": len(r.text), "tableRows": len(rows),
         "note": "教师管理/学生退课/学生进班 日志"}, ensure_ascii=False)}]


def tool_set_navigation(args):
    """课程管理·课程·Navigation：设置 PC/手机 默认显示栏目。写操作默认 dry_run。

    GET tcm/update-default-navigation；pc_mode/phone_mode 为栏目编号(1-17)。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    pc = int(args.get("pc_mode", 1)); ph = int(args.get("phone_mode", 1))
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "pc_mode": pc, "phone_mode": ph}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/update-default-navigation?courseId={c['courseId']}&cpi={c.get('cpi','')}"
                    f"&pcDefaultNavigationMode={pc}&phoneDefaultNavigationMode={ph}", headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:250]}, ensure_ascii=False)}]


def tool_set_cover(args):
    """课程管理·课程：设置课程封面（header logo）。写操作默认 dry_run。

    POST tcm/updatecourseheaderlogo；image_url 为已托管的图片 URL。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    img = str(args.get("image_url") or "").strip()
    if not img:
        raise RuntimeError("需要 image_url（已托管的图片地址）")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "image_url": img}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "post", f"{TCM}/updatecourseheaderlogo",
                    data={"cpi": c.get("cpi", ""), "courseId": c["courseId"],
                          "v": 6, "imageUrl": img}, headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:250]}, ensure_ascii=False)}]


def tool_set_logo(args):
    """课程管理·课程：设置课程 logo。写操作默认 dry_run。

    POST tcm/updatecourselogo；image_data 为图片数据/URL。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    img = str(args.get("image_data") or "").strip()
    if not img:
        raise RuntimeError("需要 image_data")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "image_data": img[:80]}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "post", f"{TCM}/updatecourselogo",
                    data={"cpi": c.get("cpi", ""), "courseId": c["courseId"],
                          "imageData": img}, headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:250]}, ensure_ascii=False)}]


def tool_upload_cover(args):
    """课程管理·课程：上传本地图片作为课程封面。写操作默认 dry_run。

    两步：POST upload-ans/edit/uploadBase64 传图 -> POST tcm/updatecourseheaderlogo 设为封面。
    file_path 为本地 jpg/jpeg/png/gif（<=5MB）。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    fp = os.path.abspath(str(args.get("file_path") or ""))
    if not fp or not os.path.exists(fp):
        raise RuntimeError("file_path 不存在")
    if os.path.getsize(fp) > 5 * 1024 * 1024:
        raise RuntimeError("图片需 <=5MB")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "file_path": fp}, ensure_ascii=False)}]
    h = base.robust(ctx["session"], "get",
                    f"{TCM}/getcoursesetting?courseId={c['courseId']}&cpi={c.get('cpi','')}"
                    f"&v=6&leftNavigation=0", headers=hdr).text
    def val(id_):
        m = re.search(r'id="' + id_ + r'"[^>]*value="([^"]*)"', h)
        return m.group(1) if m else ""
    uid, enc, ts = val("uploadUid"), val("uploadEnc"), val("currentTime")
    suffix = os.path.splitext(fp)[1].lstrip(".").lower()
    with open(fp, "rb") as f:
        content = f.read()
    up = base.robust(ctx["session"], "post",
                     "https://mooc1.chaoxing.com/upload-ans/edit/uploadBase64"
                     f"?uid={uid}&enc2={enc}&t={ts}",
                     files={"filePart": (os.path.basename(fp), content, "image/" + suffix)},
                     data={"fileType": suffix, "name": os.path.basename(fp)},
                     headers={"Referer": hdr["Referer"]})
    try:
        uj = up.json()
    except Exception:
        return [{"type": "text", "text": json.dumps(
            {"error": "上传失败", "resp": up.text[:200]}, ensure_ascii=False)}]
    if not uj.get("status"):
        return [{"type": "text", "text": json.dumps(
            {"error": "上传未成功", "resp": up.text[:200]}, ensure_ascii=False)}]
    img_url = uj.get("url", "")
    r = base.robust(ctx["session"], "post", f"{TCM}/updatecourseheaderlogo",
                    data={"cpi": c.get("cpi", ""), "courseId": c["courseId"],
                          "v": 6, "imageUrl": img_url}, headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"uploadedUrl": img_url, "setStatus": r.status_code,
         "setResponse": r.text[:250]}, ensure_ascii=False, indent=1)}]


def _publish_defaults():
    return {"answerAfterEnd": 0, "passingStandard": 0, "redoTimes": 0, "redoHighestScore": 0,
            "allowAnswer": 1, "allowScore": 1, "viewTypeScore": 0, "allowPaste": 1,
            "knowTrueFalse": 1, "randomSort": 0, "randomOptions": 0, "redoDifferQuestion": 0,
            "endNoticeTime": 0, "intervalNotice": 0, "finishStandard": 0, "blankobj": 1,
            "completionIngoreCase": 1, "multiHalfScore": 1, "answerEmptyIsObj": 0,
            "blankIgnoreComma": 1, "evaluation": 0, "evaluationStandard": "", "evaluationNum": 0,
            "evaluationStartTime": "", "evaluationEndTime": "", "anonymousMarking": 0,
            "anonymousMarkingResult": 0, "teacherMarkScore": 0, "studentMarkScore": 0,
            "evalPartakeScore": 0, "stuMarkNum": 0, "teachPlan": 0, "sortAvgScore": 0,
            "randomNum": 0, "randomType": 0, "randomTypeSet": "", "randomCustomScore": 0,
            "setMarkScore": 0, "markScoreMin": 0, "markScoreMax": 0, "notShowLastAnswer": 0,
            "allowDownloadAttachment": 1, "redoDifferLibrary": 0, "saveAsTemplate": 0,
            "selfMark": 0, "aiReview": 0, "aiAutoMarkScore": 0, "aiReviewAllowFeedback": 0,
            "answerAfterEndDeadline": "", "prohibitViewWork": 0, "notShowTeacherComment": 0,
            "questionExplanation": 0, "limitReviewer": 0, "limitReviewerObj": "[]",
            "removeMaxMinScore": 0}


def tool_publish_work(args):
    """教师视角：把作业库的一份作业发放到班级。写操作默认 dry_run。

    POST work/library/publish。work_library_id 为作业库 id（create_work 返回的 workid）。
    clazz_ids 为要发放的班级 id 列表（缺省用当前班级）。start_time 格式 YYYY-MM-DD HH:MM:SS。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    wid = str(args.get("work_library_id") or "").strip()
    if not wid:
        raise RuntimeError("需要 work_library_id（create_work 返回的 workid）")
    clazz_ids = args.get("clazz_ids") or [c["clazzId"]]
    if isinstance(clazz_ids, str):
        clazz_ids = [x.strip() for x in clazz_ids.split(",") if x.strip()]
    start = str(args.get("start_time") or time.strftime("%Y-%m-%d %H:%M:%S"))
    end = str(args.get("end_time") or "")
    publish_obj = [{"classid": int(x), "publishType": 0} for x in clazz_ids]
    data = {"permissionPassword": "", "permissionUuid": "", "courseid": c["courseId"],
            "workLibraryId": wid, "cpi": c.get("cpi", ""),
            "publishObj": json.dumps(publish_obj), "startTime": start, "endTime": end}
    data.update(_publish_defaults())
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "workLibraryId": wid, "clazz_ids": clazz_ids,
             "startTime": start, "endTime": end}, ensure_ascii=False, indent=1)}]
    ref = (f"https://mooc2-ans.chaoxing.com/mooc2-ans/work/library/setting"
           f"?courseid={c['courseId']}&cpi={c.get('cpi','')}&workLibraryId={wid}&ut=t")
    r = base.robust(ctx["session"], "post",
                    "https://mooc2-ans.chaoxing.com/mooc2-ans/work/library/publish",
                    data=data, headers={"Referer": ref, "X-Requested-With": "XMLHttpRequest"})
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:400]}, ensure_ascii=False, indent=1)}]


def tool_publish_exam(args):
    """教师视角：把考试库的一份试卷发放到班级。写操作默认 dry_run。

    POST exam/test/publish。paper_id 为试卷 id（create_exam 返回的 paperId）。
    clazz_ids 班级 id 列表（缺省当前班级）；start/end_time 格式 YYYY-MM-DD HH:MM:SS；limit_time 考试时长(分钟)。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    pid = str(args.get("paper_id") or "").strip()
    if not pid:
        raise RuntimeError("需要 paper_id（create_exam 返回的 paperId）")
    clazz_ids = args.get("clazz_ids") or [c["clazzId"]]
    if isinstance(clazz_ids, str):
        clazz_ids = [x.strip() for x in clazz_ids.split(",") if x.strip()]
    start = str(args.get("start_time") or time.strftime("%Y-%m-%d %H:%M:%S"))
    end = str(args.get("end_time") or "")
    limit = int(args.get("limit_time", 60))
    publish_obj = [{"classid": int(x), "publishType": 0} for x in clazz_ids]
    data = {"courseid": c["courseId"], "clazzid": c["clazzId"], "paperid": pid, "ut": "t",
            "cpi": c.get("cpi", ""), "publishObj": json.dumps(publish_obj), "makeup": 0,
            "startTime": start, "endTime": end, "limitTime": limit, "blankobj": 1,
            "completionIngoreCase": 1, "blankIgnoreComma": 1, "multiHalfScore": 1,
            "passingStandard": 0, "retestNum": 0, "allowLookpaper": 1, "allowAnswer": 1,
            "allowScore": 1, "allowViewRightwrong": 1, "allowPaste": 0, "phoneUploadable": 1,
            "forbidCloudFile": 0, "forbidPhonePhoto": 0, "forbidPhoneRecording": 0,
            "finishStandard": 0, "submitLimitTimeMode": 0, "submitLimitTime": 0,
            "entryLimitTime": 0, "identifyCode": 0, "examCode": "", "examCodeExpiredTime": 0,
            "clientExam": 0, "examNotes": "", "pcExamNotes": "", "showRank": 0,
            "randomSort": 0, "randomOptions": 0, "randomNum": 0, "switchScreenNumberLimit": 0,
            "switchScreenThresholdTime": 0, "forbidMultiterminal": 1}
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "paperId": pid, "clazz_ids": clazz_ids,
             "startTime": start, "endTime": end, "limitTime": limit}, ensure_ascii=False, indent=1)}]
    ref = (f"https://mooc2-ans.chaoxing.com/mooc2-ans/exam/test/topublish?taskid=0"
           f"&clazzid={c['clazzId']}&courseid={c['courseId']}&ut=t&cpi={c.get('cpi','')}"
           f"&paperid={pid}")
    r = base.robust(ctx["session"], "post",
                    "https://mooc2-ans.chaoxing.com/mooc2-ans/exam/test/publish",
                    data=data, headers={"Referer": ref, "X-Requested-With": "XMLHttpRequest"})
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:400]}, ensure_ascii=False, indent=1)}]


def tool_add_teacher(args):
    """课程管理·教师团队：手动添加教师/助教。写操作默认 dry_run。

    GET tcm/addteacherbyhand。user_name=教师账号(工号/手机号)，real_name=姓名，is_assistant=1 为助教。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    uname = str(args.get("user_name") or "").strip()
    rname = str(args.get("real_name") or "").strip()
    if not uname or not rname:
        raise RuntimeError("需要 user_name 和 real_name")
    is_assist = bool(args.get("is_assistant", False))
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "userName": uname, "realName": rname,
             "isAssistant": is_assist}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/addteacherbyhand?courseId={c['courseId']}&cpi={c.get('cpi','')}"
                    f"&realName={urllib.parse.quote(rname)}&fid=336860"
                    f"&isAssistant={'true' if is_assist else 'false'}&handAddTchType=1"
                    f"&userName={urllib.parse.quote(uname)}", headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:350]}, ensure_ascii=False)}]


def tool_end_class(args):
    """课程管理·班级：结课/复课（归档班级）。写操作默认 dry_run。

    GET tcm/update-clazzretire。is_retire=1 结课，0 复课。clazz_id 缺省当前班级。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    clazzid = str(args.get("clazz_id") or c["clazzId"])
    retire = int(args.get("is_retire", 1))
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "clazzId": clazzid, "isRetire": retire,
             "action": "结课" if retire else "复课"}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/update-clazzretire?courseid={c['courseId']}&clazzid={clazzid}"
                    f"&cpi={c.get('cpi','')}&isRetire={retire}", headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False)}]


def tool_set_score_weight(args):
    """课程管理·成绩权重：设置各部分权重百分比(总和须100)。写操作默认 dry_run。

    POST tcm/setWeights。video视频/ceyan章节测验/work作业/test考试/aiEvaluate AI评价/pbl。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    w = {"video": int(args.get("video", 40)), "ceyan": int(args.get("ceyan", 20)),
         "work": int(args.get("work", 25)), "test": int(args.get("test", 15)),
         "aiEvaluate": int(args.get("ai_evaluate", 0)), "pbl": args.get("pbl", "")}
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "weights": w, "sum": sum(v for v in w.values() if isinstance(v, int))},
            ensure_ascii=False, indent=1)}]
    qs = (f"offlineName=&courseId={c['courseId']}&clazzId={c['clazzId']}&cpi={c.get('cpi','')}"
          f"&video={w['video']}&ceyan={w['ceyan']}&work={w['work']}&test={w['test']}"
          f"&aiEvaluate={w['aiEvaluate']}&allTaskType=1&passRateType=1&pbl={w['pbl']}")
    r = base.robust(ctx["session"], "post", f"{TCM}/setWeights?{qs}",
                    data={"customWeightJson": "[]", "classIdStr": c["clazzId"] + ","}, headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False)}]


def tool_import_students(args):
    """课程管理·学生：从其他班级批量导入学生到本班。写操作默认 dry_run。

    两步：getimportaddstuenc 取 enc -> POST import-export-ans/import/otherclazzstu。
    from_clazz_ids 源班级 id 列表；clazz_id 目标班级(缺省当前班级)。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    target = str(args.get("clazz_id") or c["clazzId"])
    src = args.get("from_clazz_ids") or []
    if isinstance(src, str):
        src = [x.strip() for x in src.split(",") if x.strip()]
    if not src:
        raise RuntimeError("需要 from_clazz_ids（源班级 id 列表）")
    src_str = ",".join(str(x) for x in src)
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "targetClazzId": target, "fromClazzIds": src},
            ensure_ascii=False, indent=1)}]
    re_ = base.robust(ctx["session"], "get",
                      f"{TCM}/getimportaddstuenc?courseId={c['courseId']}&clazzId={target}"
                      f"&cpi={c.get('cpi','')}&addClazzIdS={src_str}", headers=hdr)
    try:
        enc = re_.json()["enc"]
    except Exception:
        return [{"type": "text", "text": json.dumps(
            {"error": "取 enc 失败", "resp": re_.text[:200]}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "post",
                    "https://mooc1.chaoxing.com/import-export-ans/import/otherclazzstu",
                    data={"byClazzS": src_str, "courseId": c["courseId"], "clazzId": target,
                          "enc": enc, "curPersonId": c.get("cpi", "")}, headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:400]}, ensure_ascii=False, indent=1)}]


def tool_restart_course(args):
    """课程管理·再次开课：把当前课程克隆到新学期开课(会创建一门新课)。高风险，默认 dry_run。

    POST course/start-again。需 course_name/teachers/semester_type/semester_name/semester_id。
    注意：这是克隆建新课，不是原地重启；请先 dry_run 确认参数。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    cur = _read_course_setting(ctx, hdr)
    data = {"courseId": c["courseId"], "cpi": c.get("cpi", ""),
            "courseName": str(args.get("course_name") or cur["courseName"]),
            "teachers": str(args.get("teachers") or cur["teachers"]),
            "semesterType": int(args.get("semester_type", 1)),
            "semesterName": str(args.get("semester_name") or ""),
            "semesterId": int(args.get("semester_id", 0)),
            "personId": c.get("cpi", ""), "allSemesterName": str(args.get("all_semester_name") or ""),
            "destImgUr": ""}
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "warning": "将克隆当前课程创建一门新课", "payload": data},
            ensure_ascii=False, indent=1)}]
    r = base.robust(ctx["session"], "post",
                    "https://mooc2-ans.chaoxing.com/mooc2-ans/course/start-again",
                    data=data, headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:400]}, ensure_ascii=False, indent=1)}]


def tool_delete_course(args):
    """课程管理·删除(归档)课程。高风险，默认 dry_run。

    GET visit/teacherfilecourse。is_filed=1 删除/归档，0 恢复。学习通"删除课程"实为归档。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    filed = int(args.get("is_filed", 1))
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "courseId": c["courseId"], "courseName": c["name"],
             "isFiled": filed, "action": "删除/归档" if filed else "恢复",
             "warning": "删除课程为归档操作，请确认"}, ensure_ascii=False, indent=1)}]
    r = base.robust(ctx["session"], "get",
                    f"https://mooc1-1.chaoxing.com/visit/teacherfilecourse"
                    f"?courseId={c['courseId']}&isFiled={filed}&cpi={c.get('cpi','')}",
                    headers={"Referer": "https://i.chaoxing.com/base?t=1",
                             "X-Requested-With": "XMLHttpRequest"})
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False)}]


def tool_verify_import_code(args):
    """课程管理·批量导入：用短信验证码换 importEnc。需先在学习通界面触发发送验证码。

    GET course/validateverifycode。verify_code 为手机收到的短信验证码。返回 importEnc。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    code = str(args.get("verify_code") or "").strip()
    if not code:
        raise RuntimeError("需要 verify_code（手机短信验证码）")
    r = base.robust(ctx["session"], "get",
                    f"https://mooc2-ans.chaoxing.com/mooc2-ans/course/validateverifycode"
                    f"?verifyCode={code}&courseid={c['courseId']}&clazzid={c['clazzId']}"
                    f"&cpi={c.get('cpi','')}&type=5", headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False)}]


def tool_import_students_excel(args):
    """课程管理·学生：上传 Excel 批量导入学生。写操作默认 dry_run。

    POST import-export-ans/import/batchImportClass。需 importEnc（手机验证后获得，
    可用 xt_teacher_verify_import_code 换取）。file_path 为 xls/xlsx 模板文件。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    fp = os.path.abspath(str(args.get("file_path") or ""))
    enc = str(args.get("import_enc") or "").strip()
    clazzid = str(args.get("clazz_id") or c["clazzId"])
    if not fp or not os.path.exists(fp):
        raise RuntimeError("file_path 不存在")
    if not enc:
        raise RuntimeError("需要 import_enc（先手机验证：学习通界面发送验证码后用 "
                           "xt_teacher_verify_import_code 换取）")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "file_path": fp, "clazzId": clazzid}, ensure_ascii=False)}]
    with open(fp, "rb") as f:
        content = f.read()
    r = base.robust(ctx["session"], "post",
                    "https://mooc1.chaoxing.com/import-export-ans/import/batchImportClass",
                    files={"iframeFileName": (os.path.basename(fp), content,
                           "application/vnd.ms-excel")},
                    data={"courseId": c["courseId"], "teachingClassId": clazzid,
                          "personId": c.get("cpi", ""), "fid": "336860",
                          "enc": enc, "importtype": 1}, headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:400],
         "note": "导入为异步，可用 importstate 查询进度"}, ensure_ascii=False, indent=1)}]


def tool_create_qbank_question(args):
    """教师视角：在智能题库手动创建单题(支持全题型)。写操作默认 dry_run。

    POST qbank/add_question。type:1单选2多选3判断4填空5简答。
    questions=[{type,content,answer,options(选择题),analysis}]，可一次建多题。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    questions = args.get("questions")
    if not questions:
        questions = [{"type": 3, "content": "题库示例判断题，请修改。", "answer": "true"}]
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "course": c["name"], "questions": questions},
            ensure_ascii=False, indent=1)}]
    s = ctx["session"]
    ref = (f"https://mooc2-ans.chaoxing.com/mooc2-ans/qbank/create-question"
           f"?courseid={c['courseId']}&clazzid={c['clazzId']}&cpi={c.get('cpi','')}&ut=t")
    base.robust(s, "get", ref)
    hdr = {"Referer": ref, "X-Requested-With": "XMLHttpRequest"}
    out = []
    for q in questions:
        qtype = int(q.get("type", 3))
        content = q.get("content", "")
        if not content.startswith("<"):
            content = "<p>" + content + "</p>"
        data = {"courseid": c["courseId"], "clazzid": c["clazzId"], "cpi": c.get("cpi", ""),
                "qType": qtype, "courseQuestionTypeId": qtype, "originType": 3, "systemType": 0,
                "wrapAnswer": "", "answerForTF": "", "content": content, "dirId": 0,
                "isEdit": 0, "continueOperate": 0, "microTopicId": "",
                "answerAnalysis": q.get("analysis", "")}
        if qtype in (1, 2):
            opts = q.get("options") or []
            for i, L in enumerate("ABCDEFG"):
                ov = opts[i] if i < len(opts) else ""
                if ov and not ov.startswith("<"):
                    ov = "<p>" + ov + "</p>"
                data[L] = ov
            ans = q.get("answer", "A")
            data["defAnswer"] = ",".join(ans) if isinstance(ans, list) else str(ans)
        elif qtype == 4:
            ans = q.get("answer", "")
            data["wrapAnswer"] = "★".join(ans) if isinstance(ans, list) else str(ans)
        elif qtype == 5:
            data["answer"] = str(q.get("answer", ""))
            data["wrapAnswer"] = str(q.get("answer", ""))
        else:
            data["answerForTF"] = str(q.get("answer", "true")).lower()
        r = base.robust(s, "post",
                        f"https://mooc2-ans.chaoxing.com/mooc2-ans/qbank/add_question"
                        f"?questionBankId=&courseid={c['courseId']}&microTopicId=&saveAsNew=false"
                        f"&promptId=-1&useAi=0&autoScore=0&aiOptimized=0",
                        data=data, headers=hdr)
        try:
            qid = r.json().get("qid", "")
            ok = r.json().get("status", False)
        except Exception:
            qid, ok = "", False
        out.append({"qid": qid, "type": qtype, "content": q.get("content", ""), "saved": ok})
    return [{"type": "text", "text": json.dumps(
        {"course": c["name"], "questionCount": len(out), "questions": out},
        ensure_ascii=False, indent=1)}]


COURSE_SWITCHES = {
    "allow_download": ("updateallowdownload", "allowDownload"),
    "video_autoplay": ("updatevideoautoplay", "videoautoplay"),
    "ai_assistant": ("updateaiassistant", "aiAssistant"),
    "ai_student": ("updateaistudent", "aiStudent"),
    "video_watermark": ("updatevideowatermark", "videoWatermark"),
    "course_facecheck": ("updatecoursefacecheck", "courseFaceCheck"),
    "chapter_facecheck": ("updatechapterfacecheck", "chapterFaceCheck"),
    "allow_download_attachment": ("updateallowdownload", "allowDownload"),
    "send_notice_type": ("updatesendnoticetype", "sendNoticeType"),
    "video_trial_duration": ("updatevideotrialduration", "videoTrialDuration"),
}


def tool_set_course_switch(args):
    """课程管理·课程·Course子区：设置安全/AI/视频等开关。写操作默认 dry_run。

    switch 可选: allow_download/video_autoplay/ai_assistant/ai_student/video_watermark/
    course_facecheck/chapter_facecheck/send_notice_type/video_trial_duration。value 0/1。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    sw = str(args.get("switch") or "").strip()
    if sw not in COURSE_SWITCHES:
        raise RuntimeError("switch 须为: " + ", ".join(COURSE_SWITCHES))
    ep, param = COURSE_SWITCHES[sw]
    val = int(args.get("value", 1))
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "switch": sw, "endpoint": ep, "value": val}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "get",
                    f"{TCM}/{ep}?courseId={c['courseId']}&cpi={c.get('cpi','')}&{param}={val}",
                    headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:250]}, ensure_ascii=False)}]


def tool_create_score_activity(args):
    """教师视角：发起评分(打分)活动。写操作默认 dry_run。

    POST mobilelearn /v2/apis/score/saveOrStartScore。需参与学生 person_ids 列表。
    norms 为评分标准 [{content, score}]；time_long 时长分钟；is_anony 匿名。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    title = str(args.get("title") or ("评分活动" + time.strftime("%Y%m%d%H%M%S")))
    person_ids = args.get("person_ids") or []
    if isinstance(person_ids, str):
        person_ids = [x.strip() for x in person_ids.split(",") if x.strip()]
    norms = args.get("norms") or [{"content": "评分项1", "score": 10}]
    norm_content = [n.get("content", "") for n in norms]
    norm_score = [n.get("score", 10) for n in norms]
    sel = [{"classId": int(c["clazzId"]), "studentIdList": [int(x) for x in person_ids]}]
    data = {"courseId": c["courseId"], "classId": c["clazzId"], "title": title, "planId": 0,
            "normContentList": json.dumps(norm_content, ensure_ascii=False),
            "normScoreList": json.dumps(norm_score), "timeLong": int(args.get("time_long", 30)),
            "isanony": int(args.get("is_anony", 0)), "isresult": 1, "ifaveraged": 1,
            "isnorm": 1, "objects": "", "type": 0, "activeId": 0, "asynKey": 0,
            "score": sum(norm_score), "ifSendToOtherClass": 0, "sendToOtherClassList": "",
            "ifOpenPartialAttend": 0, "ifForbidUnsignedAttend": 0,
            "selectClassStudentIdListStr": json.dumps(sel)}
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "title": title, "person_ids": person_ids, "norms": norms},
            ensure_ascii=False, indent=1)}]
    r = base.robust(ctx["session"], "post",
                    "https://mobilelearn.chaoxing.com/v2/apis/score/saveOrStartScore",
                    data=data, headers={"Referer": hdr["Referer"],
                                        "X-Requested-With": "XMLHttpRequest"})
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:350]}, ensure_ascii=False, indent=1)}]


def tool_end_activity(args):
    """教师视角：结束签到活动(限时签到)。写操作默认 dry_run。

    GET mobilelearn /v2/apis/sign/finishTimerSign。active_id 为活动 id。
    注：仅限时签到有效；普通签到/其他活动类型结束接口不同。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    aid = str(args.get("active_id") or "").strip()
    if not aid:
        raise RuntimeError("需要 active_id")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "activeId": aid}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "get",
                    "https://mobilelearn.chaoxing.com/v2/apis/sign/finishTimerSign"
                    f"?DB_STRATEGY=PRIMARY_KEY&STRATEGY_PARA=activeId&activeId={aid}",
                    headers={"Referer": hdr["Referer"], "X-Requested-With": "XMLHttpRequest"})
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False)}]


def tool_create_ai_practice(args):
    """教师视角：创建 AI实践任务(AI角色扮演)。写操作默认 dry_run。

    POST ai-ans/ai-evaluate/v2/editor/save。title 名称，requirement 要求，
    ai_character AI角色，user_character 用户角色，chat_prompt 对话提示。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    title = str(args.get("title") or ("AI实践" + time.strftime("%Y%m%d%H%M%S")))
    form = {"type": 0, "title": title,
            "requirement": str(args.get("requirement") or "请完成本AI实践任务。"),
            "scoreStrictLevel": 0, "knowledgeBaseIds": "", "requirementFiles": [],
            "topics": [], "evaluateType": 0, "evaluateAppId": "",
            "sceneChat": {"aiCharacter": str(args.get("ai_character") or "助手"),
                          "userCharacter": str(args.get("user_character") or "学生"),
                          "chatPrompt": str(args.get("chat_prompt") or "引导学生完成任务。"),
                          "sceneType": 0, "chatScene": "", "prologueContent": "",
                          "isOpenCallChecked": False, "showSubtitleCall": True,
                          "sceneChatType": 0, "sceneChatCallTimeLimit": 10,
                          "figureId": 35, "speakerId": 1, "bgImage": "",
                          "historyAvatarList": [], "vrSpaceId": "",
                          "scoreStandards": [{"description": "", "dimension": "", "score": ""}]},
            "coverObjectId": None, "coverHistoryList": None}
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "title": title, "form": form}, ensure_ascii=False, indent=1)}]
    r = base.robust(ctx["session"], "post",
                    "https://mooc2-ans.chaoxing.com/mooc2-ans/ai-evaluate/v2/editor/save",
                    data={"courseid": c["courseId"], "cpi": c.get("cpi", ""),
                          "libraryUuid": "", "isPublish": "false",
                          "data": json.dumps(form, ensure_ascii=False)},
                    headers={"Referer": hdr["Referer"], "X-Requested-With": "XMLHttpRequest"})
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:350]}, ensure_ascii=False, indent=1)}]


def tool_create_ai_classroom(args):
    """教师视角：创建 AI课堂(Prism)。浏览器触发，AI 异步生成课程大纲。写操作默认 dry_run。

    topic 为教学主题(如"教学生认识HTML基础标签")。触发后 AI 自动构建课堂。
    """
    ctx, _ = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    topic = str(args.get("topic") or "").strip()
    if not topic:
        raise RuntimeError("需要 topic（教学主题）")
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "course": c["name"], "topic": topic}, ensure_ascii=False)}]
    from .browser import ops
    res = ops.create_ai_classroom(c["courseId"], c["clazzId"], c.get("cpi", ""), topic)
    return [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=1)}]


def tool_delete_activity(args):
    """教师视角：删除活动(移入回收站,可恢复)。写操作默认 dry_run。

    GET mobilelearn /ppt/taskAPI/setdel。active_id 活动id；status=1 删除，0 恢复。
    学生端同步删除，可在回收站找回。
    """
    ctx, hdr = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    aid = str(args.get("active_id") or "").strip()
    if not aid:
        raise RuntimeError("需要 active_id")
    status = int(args.get("status", 1))
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "activeId": aid, "status": status,
             "action": "删除(移入回收站)" if status else "恢复"}, ensure_ascii=False)}]
    r = base.robust(ctx["session"], "get",
                    f"https://mobilelearn.chaoxing.com/ppt/taskAPI/setdel?aid={aid}&status={status}",
                    headers={"Referer": hdr["Referer"], "X-Requested-With": "XMLHttpRequest"})
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:300]}, ensure_ascii=False)}]


def _kb_auth(ctx, c):
    """知识库鉴权：resource-info 拿 enc -> goCourseKnowledgeBase 换 rbtoken/robotId。"""
    s = ctx["session"]
    ri = base.robust(s, "get",
                     "https://mooc2-ans.chaoxing.com/mooc2-ans/coursemanagev3/resource-info"
                     f"?courseId={c['courseId']}&clazzId={c['clazzId']}&cpi={c.get('cpi','')}")
    href = ""
    try:
        for item in ri.json().get("data", []):
            if item.get("name") == "知识库":
                href = item.get("href", ""); break
    except Exception:
        pass
    if not href:
        raise RuntimeError("resource-info 未返回知识库入口")
    gh = base.robust(s, "get", href,
                     headers={"User-Agent": "Mozilla/5.0", "Referer": "https://mooc2-ans.chaoxing.com/"})
    rb = re.search(r"var rbtoken = '([^']+)'", gh.text)
    robot = re.search(r"var courseRobotId = '([^']+)'", gh.text)
    unit = re.search(r"var unitId = '([^']+)'", gh.text)
    if not rb or not robot:
        raise RuntimeError("goCourseKnowledgeBase 未返回 rbtoken")
    return {"rbtoken": rb.group(1), "robotId": robot.group(1),
            "unitId": unit.group(1) if unit else "336860"}


def tool_create_knowledge_base(args):
    """教师视角：创建课程知识库(robot-lc)。写操作默认 dry_run。

    链路：resource-info 拿 enc -> goCourseKnowledgeBase 换 rbtoken ->
    POST multi/knowledge/base/addOrUpdate?mode=ADD。base_name 名称，desc 描述，category 库类型(默认1)。
    """
    ctx, _ = _tcm_ctx(args.get("course", ""))
    c = ctx["course"]
    name = str(args.get("base_name") or "").strip()
    if not name:
        raise RuntimeError("需要 base_name（知识库名称）")
    desc = str(args.get("desc") or name)
    category = int(args.get("category", 1))
    if args.get("dry_run", True):
        return [{"type": "text", "text": json.dumps(
            {"dryRun": True, "course": c["name"], "baseName": name, "desc": desc,
             "category": category}, ensure_ascii=False, indent=1)}]
    auth = _kb_auth(ctx, c)
    hdr = {"User-Agent": "Mozilla/5.0", "Referer": "https://robot-lc.chaoxing.com/",
           "rbtoken": auth["rbtoken"], "robotId": auth["robotId"],
           "unitId": auth["unitId"], "isLcSimulateLogin": "false",
           "Content-Type": "application/json"}
    r = base.robust(ctx["session"], "post",
                    "https://robot-lc.chaoxing.com/v1/manage/multi/knowledge/base/addOrUpdate"
                    f"?mode=ADD&unitId={auth['unitId']}&robotId={auth['robotId']}",
                    data=json.dumps({"baseName": name, "desc": desc, "category": category},
                                    ensure_ascii=False).encode("utf-8"), headers=hdr)
    return [{"type": "text", "text": json.dumps(
        {"status": r.status_code, "response": r.text[:400]}, ensure_ascii=False, indent=1)}]


# ------------------------------------------------------------------ 注册


TOOLS = {
    "xt_teacher_courses": {
        "description": "列出教师课程（能打开教师课程页的课），带 courseId/classId 与可用标签（作业/资料）。",
        "inputSchema": {"type": "object", "properties": {"refresh": {"type": "boolean"}}}},
    "xt_teacher_works": {
        "description": "教师视角：一门课的作业清单（标题、起止时间、提交数/人数、待批数、workRelationId）。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}},
                        "required": ["course"]}},
    "xt_teacher_work_detail": {
        "description": "教师视角：某次作业的提交统计（发送给/已交/待批阅/待重做）、未交名单页与导出链接。work 传 workRelationId 或标题片段。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "work": {"type": "string"}},
            "required": ["course", "work"]}},
    "xt_teacher_students": {
        "description": "教师视角：班级学生名单 + 学习数据（姓名/学号/任务完成数/视频时长/讨论数/章节学习次数）。多班级课程可传 clazz_id 指定班级（不传则取课程默认班）；clazz_id 见 xt_teacher_classes。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "page_size": {"type": "integer"},
            "clazz_id": {"type": "string"}},
            "required": ["course"]}},
    "xt_teacher_stats": {
        "description": "教师视角：课程统计概览（任务点/学生人数/讨论/章节学习次数等，含各项详情链接）。多班级课程可传 clazz_id 指定班级。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"},
            "clazz_id": {"type": "string"}},
                        "required": ["course"]}},
    "xt_teacher_materials": {
        "description": "教师视角：课程资料列表（dataId/文件名/类型/objectId）。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}},
                        "required": ["course"]}},
    "xt_teacher_download_material": {
        "description": "下载课程资料到工作区（默认 教学研究/学习通/<课程>/<日期>/资料/）。传 data_id 或 name 精确/模糊匹配，都不传则全下。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "data_id": {"type": "string"},
            "name": {"type": "string"}, "out_dir": {"type": "string"}},
            "required": ["course"]}},
    "xt_teacher_download": {
        "description": "用教师登录态下载任意学习通文件/页面到工作区路径（dest 必须在工作区(XT_WORKSPACE)下）。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "url": {"type": "string"},
            "dest": {"type": "string"}},
            "required": ["course", "url", "dest"]}},
    "xt_teacher_export": {
        "description": "一键导出教师课程数据到 教学研究/学习通/<课程>/<日期>/：作业清单、学生名单+学习数据、统计、资料列表、章节树；可选下载资料原件与每次作业的成绩/未交名单 xlsx。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "out_dir": {"type": "string"},
            "download_materials": {"type": "boolean"},
            "export_workbooks": {"type": "boolean"}},
            "required": ["course"]}},
    "xt_teacher_chapters": {
        "description": "教师视角：列出课程章节目录树（id/名称/层级），用于课程建设定位章节。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}},
                        "required": ["course"]}},
    "xt_teacher_create_chapter": {
        "description": "课程建设：新建章节目录（写操作，默认 dry_run=true）。parent_id=0 为顶层，layer 为层级。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "name": {"type": "string"},
            "parent_id": {"type": "integer"}, "layer": {"type": "integer"},
            "dry_run": {"type": "boolean"}},
            "required": ["course", "name"]}},
    "xt_teacher_rename_chapter": {
        "description": "课程建设：重命名章节目录（写操作，默认 dry_run=true）。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "node_id": {"type": "integer"},
            "name": {"type": "string"}, "dry_run": {"type": "boolean"}},
            "required": ["course", "node_id", "name"]}},
    "xt_teacher_delete_chapter": {
        "description": "课程建设：删除章节目录（高风险，会连带内容）。必须传 confirm_name 且与当前名完全一致，默认 dry_run=true。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "node_id": {"type": "integer"},
            "confirm_name": {"type": "string"}, "dry_run": {"type": "boolean"}},
            "required": ["course", "node_id", "confirm_name"]}},
    "xt_teacher_upload_material": {
        "description": "教师视角：往课程资料上传本地文件（写操作，默认 dry_run=true）。dry_run=false 才真正上传并加入资料列表。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "file_path": {"type": "string"},
            "parent_id": {"type": "integer"}, "dry_run": {"type": "boolean"}},
            "required": ["course", "file_path"]}},
    "xt_teacher_delete_material": {
        "description": "删除课程资料（写操作，需 confirm_name 与资料名一致，默认 dry_run=true）。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "data_id": {"type": "string"},
            "name": {"type": "string"}, "confirm_name": {"type": "string"},
            "dry_run": {"type": "boolean"}},
            "required": ["course"]}},
    "xt_teacher_cards": {
        "description": "列出某章节下的卡片（任务点的载体），给出 cardId 与该卡片内已有的任务点类型。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "node": {"type": "string"},
            "node_id": {"type": "integer"}}, "required": ["course", "node"]}},
    "xt_teacher_create_card": {
        "description": "课程建设：在某章节新建一张卡片（任务点容器）。默认 dry_run=true；description 可放任务点 iframe。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "node": {"type": "string"},
            "node_id": {"type": "integer"}, "title": {"type": "string"},
            "description": {"type": "string"}, "dry_run": {"type": "boolean"}},
            "required": ["course", "node", "title"]}},
    "xt_teacher_delete_card": {
        "description": "课程建设：删除卡片（高风险，会连带该卡片的全部内容）。默认 dry_run=true，需 card_id。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "card_id": {"type": "integer"},
            "dry_run": {"type": "boolean"}},
            "required": ["course", "card_id"]}},
    "xt_teacher_create_work": {
        "description": "教师视角：在作业库新建作业并添加带内容的题目，返回 workid。写操作默认 dry_run=true。题型type:1单选/2多选/3判断/4填空/5简答。questions=[{type,content,answer,options(选择题),score,analysis}]。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "title": {"type": "string"},
            "question_type": {"type": "integer"},
            "questions": {"type": "array", "items": {"type": "object"}},
            "dry_run": {"type": "boolean"}},
            "required": ["course"]}},
    "xt_teacher_create_sign": {
        "description": "教师视角：发起签到活动。写操作默认 dry_run=true。other_id:0普通/2二维码/3手势/4位置/5签到码；minutes 时长；ifphoto 拍照。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "title": {"type": "string"},
            "other_id": {"type": "integer"}, "minutes": {"type": "integer"},
            "ifphoto": {"type": "integer"}, "sign_code": {"type": "string"},
            "dry_run": {"type": "boolean"}},
            "required": ["course"]}},
    "xt_teacher_create_exam": {
        "description": "教师视角：在考试库新建试卷并添加带内容的题目，返回 paperId。写操作默认 dry_run=true。题型type:1单选/2多选/3判断/4填空/5简答。questions=[{type,content,answer,options(选择题),score,analysis}]。",
        "inputSchema": {"type": "object", "properties": {
            "course": {"type": "string"}, "question_count": {"type": "integer"},
            "question_type": {"type": "integer"},
            "questions": {"type": "array", "items": {"type": "object"}},
            "dry_run": {"type": "boolean"}},
            "required": ["course"]}},
    "xt_teacher_classes": {
        "description": "课程管理：列出课程的所有班级（clazzId/名称）。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}}, "required": ["course"]}},
    "xt_teacher_create_class": {
        "description": "课程管理：新建班级。写操作默认 dry_run=true。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "name": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "name"]}},
    "xt_teacher_rename_class": {
        "description": "课程管理：重命名班级。写操作默认 dry_run=true。clazz_id 缺省用当前班级。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "clazz_id": {"type": "string"}, "name": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "name"]}},
    "xt_teacher_delete_class": {
        "description": "课程管理：删除班级（会移除该班学生关联，高风险）。写操作默认 dry_run=true，需 clazz_id。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "clazz_id": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "clazz_id"]}},
    "xt_teacher_add_student": {
        "description": "课程管理：手动添加学生到班级（需学生已有超星账号）。写操作默认 dry_run=true。login_name=学号/手机号，real_name=姓名。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "clazz_id": {"type": "string"}, "login_name": {"type": "string"}, "real_name": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "login_name", "real_name"]}},
    "xt_teacher_class_students": {
        "description": "课程管理：读取某班级学生名单页。clazz_id 缺省用当前班级。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "clazz_id": {"type": "string"}}, "required": ["course"]}},
    "xt_teacher_team": {
        "description": "课程管理：读取教师团队页。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}}, "required": ["course"]}},
    "xt_teacher_score_weight": {
        "description": "课程管理：读取成绩权重数据页。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}}, "required": ["course"]}},
    "xt_teacher_course_info": {
        "description": "课程管理·课程：读取课程基本信息（课程名/教师/ID）。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}}, "required": ["course"]}},
    "xt_teacher_update_course": {
        "description": "课程管理·课程：改课程名/教师/英文名/所属单位。写操作默认 dry_run=true；未提供字段保留当前值。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "name": {"type": "string"}, "teachers": {"type": "string"}, "english": {"type": "string"}, "schools": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course"]}},
    "xt_teacher_course_logs": {
        "description": "课程管理：读取课程操作日志（教师管理/学生退课/进班）。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "page": {"type": "integer"}, "kw": {"type": "string"}}, "required": ["course"]}},
    "xt_teacher_set_navigation": {
        "description": "课程管理·课程·Navigation：设置PC/手机默认显示栏目。写操作默认 dry_run=true。pc_mode/phone_mode 为栏目编号。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "pc_mode": {"type": "integer"}, "phone_mode": {"type": "integer"}, "dry_run": {"type": "boolean"}}, "required": ["course"]}},
    "xt_teacher_set_cover": {
        "description": "课程管理·课程：设置课程封面。写操作默认 dry_run=true。image_url 为已托管图片地址。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "image_url": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "image_url"]}},
    "xt_teacher_set_logo": {
        "description": "课程管理·课程：设置课程logo。写操作默认 dry_run=true。image_data 为图片数据/URL。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "image_data": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "image_data"]}},
    "xt_teacher_upload_cover": {
        "description": "课程管理·课程：上传本地图片作为课程封面(jpg/png/gif<=5MB)。写操作默认 dry_run=true。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "file_path": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "file_path"]}},
    "xt_teacher_publish_work": {
        "description": "教师视角：把作业库的作业发放到班级。写操作默认 dry_run=true。work_library_id=create_work返回的workid；clazz_ids班级id列表；start_time格式YYYY-MM-DD HH:MM:SS。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "work_library_id": {"type": "string"}, "clazz_ids": {"type": "array", "items": {"type": "string"}}, "start_time": {"type": "string"}, "end_time": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "work_library_id"]}},
    "xt_teacher_publish_exam": {
        "description": "教师视角：把考试库的试卷发放到班级。写操作默认 dry_run=true。paper_id=create_exam返回的paperId；clazz_ids班级id列表；limit_time考试时长分钟。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "paper_id": {"type": "string"}, "clazz_ids": {"type": "array", "items": {"type": "string"}}, "start_time": {"type": "string"}, "end_time": {"type": "string"}, "limit_time": {"type": "integer"}, "dry_run": {"type": "boolean"}}, "required": ["course", "paper_id"]}},
    "xt_teacher_add_teacher": {
        "description": "课程管理·教师团队：手动添加教师/助教(需对方已有超星账号)。写操作默认 dry_run=true。user_name账号/real_name姓名/is_assistant助教。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "user_name": {"type": "string"}, "real_name": {"type": "string"}, "is_assistant": {"type": "boolean"}, "dry_run": {"type": "boolean"}}, "required": ["course", "user_name", "real_name"]}},
    "xt_teacher_end_class": {
        "description": "课程管理·班级：结课/复课。写操作默认 dry_run=true。is_retire=1结课/0复课；clazz_id缺省当前班级。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "clazz_id": {"type": "string"}, "is_retire": {"type": "integer"}, "dry_run": {"type": "boolean"}}, "required": ["course"]}},
    "xt_teacher_set_score_weight": {
        "description": "课程管理·成绩权重：设置各部分权重百分比(总和须100)。写操作默认 dry_run=true。video视频/ceyan章节测验/work作业/test考试/ai_evaluate/pbl。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "video": {"type": "integer"}, "ceyan": {"type": "integer"}, "work": {"type": "integer"}, "test": {"type": "integer"}, "ai_evaluate": {"type": "integer"}, "pbl": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course"]}},
    "xt_teacher_import_students": {
        "description": "课程管理·学生：从其他班级批量导入学生到本班。写操作默认 dry_run=true。from_clazz_ids源班级id列表；clazz_id目标班级。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "from_clazz_ids": {"type": "array", "items": {"type": "string"}}, "clazz_id": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "from_clazz_ids"]}},
    "xt_teacher_restart_course": {
        "description": "课程管理·再次开课：克隆当前课程到新学期(会建新课)。高风险，默认 dry_run=true。需course_name/teachers/semester_type/semester_name/semester_id。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "course_name": {"type": "string"}, "teachers": {"type": "string"}, "semester_type": {"type": "integer"}, "semester_name": {"type": "string"}, "semester_id": {"type": "integer"}, "dry_run": {"type": "boolean"}}, "required": ["course"]}},
    "xt_teacher_delete_course": {
        "description": "课程管理·删除(归档)课程。高风险，默认 dry_run=true。is_filed=1删除/归档，0恢复。学习通删除课程实为归档。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "is_filed": {"type": "integer"}, "dry_run": {"type": "boolean"}}, "required": ["course"]}},
    "xt_teacher_verify_import_code": {
        "description": "课程管理·批量导入：用短信验证码换 importEnc。需先在学习通界面触发发送验证码。verify_code为短信验证码。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "verify_code": {"type": "string"}}, "required": ["course", "verify_code"]}},
    "xt_teacher_import_students_excel": {
        "description": "课程管理·学生：上传Excel批量导入学生。写操作默认 dry_run=true。需import_enc(手机验证后用verify_import_code换取)；file_path为xls/xlsx模板。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "file_path": {"type": "string"}, "import_enc": {"type": "string"}, "clazz_id": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "file_path", "import_enc"]}},
    "xt_teacher_create_qbank_question": {
        "description": "教师视角：在智能题库手动创建单题(全题型)。写操作默认 dry_run=true。type:1单选2多选3判断4填空5简答。questions=[{type,content,answer,options,analysis}]。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "questions": {"type": "array", "items": {"type": "object"}}, "dry_run": {"type": "boolean"}}, "required": ["course"]}},
    "xt_teacher_set_course_switch": {
        "description": "课程管理·Course子区：设置安全/AI/视频开关。写操作默认 dry_run=true。switch:allow_download/video_autoplay/ai_assistant/ai_student/video_watermark/course_facecheck/chapter_facecheck等；value 0/1。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "switch": {"type": "string"}, "value": {"type": "integer"}, "dry_run": {"type": "boolean"}}, "required": ["course", "switch"]}},
    "xt_teacher_create_score_activity": {
        "description": "教师视角：发起评分(打分)活动。写操作默认 dry_run=true。需person_ids参与学生；norms评分标准[{content,score}]；time_long时长分钟。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "title": {"type": "string"}, "person_ids": {"type": "array", "items": {"type": "string"}}, "norms": {"type": "array", "items": {"type": "object"}}, "time_long": {"type": "integer"}, "is_anony": {"type": "integer"}, "dry_run": {"type": "boolean"}}, "required": ["course", "person_ids"]}},
    "xt_teacher_end_activity": {
        "description": "教师视角：结束签到活动(限时签到)。写操作默认 dry_run=true。active_id活动id。仅限时签到有效。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "active_id": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "active_id"]}},
    "xt_teacher_create_ai_practice": {
        "description": "教师视角：创建AI实践任务(AI角色扮演)。写操作默认 dry_run=true。title名称/requirement要求/ai_character/user_character/chat_prompt。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "title": {"type": "string"}, "requirement": {"type": "string"}, "ai_character": {"type": "string"}, "user_character": {"type": "string"}, "chat_prompt": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course"]}},
    "xt_teacher_create_ai_classroom": {
        "description": "教师视角：创建AI课堂(Prism)。浏览器触发,AI异步生成课程大纲。写操作默认 dry_run=true。topic教学主题。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "topic": {"type": "string"}, "dry_run": {"type": "boolean"}}, "required": ["course", "topic"]}},
    "xt_teacher_delete_activity": {
        "description": "教师视角：删除活动(移入回收站,可恢复)。写操作默认 dry_run=true。active_id活动id；status=1删除/0恢复。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "active_id": {"type": "string"}, "status": {"type": "integer"}, "dry_run": {"type": "boolean"}}, "required": ["course", "active_id"]}},
    "xt_teacher_create_knowledge_base": {
        "description": "教师视角：创建课程知识库(robot-lc)。写操作默认 dry_run=true。base_name名称/desc描述/category库类型(默认1)。",
        "inputSchema": {"type": "object", "properties": {"course": {"type": "string"}, "base_name": {"type": "string"}, "desc": {"type": "string"}, "category": {"type": "integer"}, "dry_run": {"type": "boolean"}}, "required": ["course", "base_name"]}},
}

HANDLERS = {
    "xt_teacher_courses": tool_teacher_courses,
    "xt_teacher_works": tool_teacher_works,
    "xt_teacher_work_detail": tool_teacher_work_detail,
    "xt_teacher_students": tool_teacher_students,
    "xt_teacher_stats": tool_teacher_stats,
    "xt_teacher_materials": tool_teacher_materials,
    "xt_teacher_download_material": tool_download_material,
    "xt_teacher_download": tool_download,
    "xt_teacher_export": tool_export_dataset,
    "xt_teacher_chapters": tool_teacher_chapters,
    "xt_teacher_create_chapter": tool_create_chapter,
    "xt_teacher_rename_chapter": tool_rename_chapter,
    "xt_teacher_delete_chapter": tool_delete_chapter,
    "xt_teacher_upload_material": tool_upload_material,
    "xt_teacher_delete_material": tool_delete_material,
    "xt_teacher_cards": tool_teacher_cards,
    "xt_teacher_create_card": tool_create_card,
    "xt_teacher_delete_card": tool_delete_card,
    "xt_teacher_create_work": tool_create_work,
    "xt_teacher_create_sign": tool_create_sign,
    "xt_teacher_create_exam": tool_create_exam,
    "xt_teacher_classes": tool_classes,
    "xt_teacher_create_class": tool_create_class,
    "xt_teacher_rename_class": tool_rename_class,
    "xt_teacher_delete_class": tool_delete_class,
    "xt_teacher_add_student": tool_add_student,
    "xt_teacher_class_students": tool_class_students,
    "xt_teacher_team": tool_team,
    "xt_teacher_score_weight": tool_score_weight,
    "xt_teacher_course_info": tool_course_info,
    "xt_teacher_update_course": tool_update_course,
    "xt_teacher_course_logs": tool_course_logs,
    "xt_teacher_set_navigation": tool_set_navigation,
    "xt_teacher_set_cover": tool_set_cover,
    "xt_teacher_set_logo": tool_set_logo,
    "xt_teacher_upload_cover": tool_upload_cover,
    "xt_teacher_publish_work": tool_publish_work,
    "xt_teacher_publish_exam": tool_publish_exam,
    "xt_teacher_add_teacher": tool_add_teacher,
    "xt_teacher_end_class": tool_end_class,
    "xt_teacher_set_score_weight": tool_set_score_weight,
    "xt_teacher_import_students": tool_import_students,
    "xt_teacher_restart_course": tool_restart_course,
    "xt_teacher_delete_course": tool_delete_course,
    "xt_teacher_verify_import_code": tool_verify_import_code,
    "xt_teacher_import_students_excel": tool_import_students_excel,
    "xt_teacher_create_qbank_question": tool_create_qbank_question,
    "xt_teacher_set_course_switch": tool_set_course_switch,
    "xt_teacher_create_score_activity": tool_create_score_activity,
    "xt_teacher_end_activity": tool_end_activity,
    "xt_teacher_create_ai_practice": tool_create_ai_practice,
    "xt_teacher_create_ai_classroom": tool_create_ai_classroom,
    "xt_teacher_delete_activity": tool_delete_activity,
    "xt_teacher_create_knowledge_base": tool_create_knowledge_base,
}


def handle(req):
    rid = req.get("id")
    method = req.get("method")
    if method == "tools/list":
        tools = [{"name": n, "description": d["description"], "inputSchema": d["inputSchema"]}
                 for n, d in base.TOOLS.items()]
        tools += [{"name": n, "description": d["description"], "inputSchema": d["inputSchema"]}
                  for n, d in TOOLS.items()]
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": tools}}
    if method == "tools/call":
        name = req["params"]["name"]
        if name in HANDLERS:
            try:
                result = {"content": HANDLERS[name](req["params"].get("arguments", {}) or {})}
            except Exception as e:  # noqa: BLE001
                result = {"content": [{"type": "text",
                                       "text": "[ERROR] %s: %s" % (type(e).__name__, e)}]}
            return {"jsonrpc": "2.0", "id": rid, "result": result}
    return base.handle(req)


def main():
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            resp = handle(json.loads(raw))
        except Exception as e:  # noqa: BLE001
            resp = {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32700, "message": "%s: %s" % (type(e).__name__, e)}}
        if resp:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()