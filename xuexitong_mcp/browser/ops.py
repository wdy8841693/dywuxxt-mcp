"""可复用的浏览器操作：用真实 UI 完成写操作（可靠，绕过接口风控）。"""
"""浏览器兜底：少量写接口直连会被风控挡，改用真实 UI 操作。

Playwright 为可选依赖（pip install xuexitong-mcp[browser]）。
Chromium 路径可用 XT_CHROME_PATH 指定，留空则由 Playwright 自行解析。
"""
import os
import sys

from .. import config as _cfg
from ..session import ensure_session as _ensure
from ..session import new_session as _new_session

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # 可选依赖缺失时，浏览器类工具给出明确提示
    sync_playwright = None

CHROME = _cfg.CHROME_PATH or None

def _launch_kw():
    """仅当显式配置了 Chromium 路径时才传 executable_path。"""
    return {"executable_path": CHROME} if CHROME else {}


def _cookies():
    S = _ensure()
    return [{'name': c.name, 'value': c.value,
             'domain': c.domain if c.domain.startswith('.') else '.' + c.domain.lstrip('.'),
             'path': c.path or '/', 'secure': bool(c.secure), 'sameSite': 'Lax'} for c in S.cookies]

def _base(cid, clz, cpi):
    return (f'https://mooc2-ans.chaoxing.com/mooc2-ans-vue/fanyav3/tch?courseId={cid}'
            f'&clazzId={clz}&cpi={cpi}&enc=&v=6&perspectiveType=0&ut=t')

def _dismiss(pg):
    for t in ('跳过引导', '我知道了', '下一步', 'Understood'):
        try:
            el = pg.locator(f'text={t}').first
            if el.count() and el.is_visible(timeout=300):
                el.click(force=True, timeout=1000); pg.wait_for_timeout(300)
        except Exception:
            pass

def _open_lib(pg, card_xy, key):
    pg.get_by_text('资源中心', exact=True).first.click(force=True, timeout=5000)
    pg.wait_for_timeout(4500)
    pg.mouse.click(*card_xy); pg.wait_for_timeout(8000)
    return next((f for f in pg.frames if key in f.url), None)

def _require_playwright():
    if sync_playwright is None:
        raise RuntimeError(
            "此工具需要 Playwright：pip install 'xuexitong-mcp[browser]' "
            "然后 python -m playwright install chromium")


def create_homework(cid, clz, cpi, title=None, qtype_label='True or'):
    _require_playwright()
    """浏览器手动创建作业，返回 {workid, questionid} 或 {error}。"""
    import json
    captured = {}
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, **(_launch_kw()),
                              args=['--no-sandbox', '--disable-dev-shm-usage'])
        ctx = b.new_context(viewport={'width': 1600, 'height': 1000})
        ctx.add_cookies(_cookies())
        pg = ctx.new_page()
        def onresp(r):
            if 'questionInit' in r.url and r.request.method == 'POST':
                try:
                    captured.update(r.json())
                except Exception:
                    pass
        pg.on('response', onresp)
        try:
            pg.goto(_base(cid, clz, cpi), timeout=60000, wait_until='domcontentloaded')
            pg.wait_for_timeout(5500); _dismiss(pg)
            lib = _open_lib(pg, (660, 578), '/work/library')
            if not lib:
                return {'error': '未找到作业库 frame'}
            lib.locator('text=Create').first.click(force=True, timeout=3000)
            pg.wait_for_timeout(1500)
            with ctx.expect_page(timeout=12000) as npi:
                lib.locator('text=Hand Create').first.click(force=True, timeout=3000)
            ed = npi.value
            ed.wait_for_load_state('domcontentloaded', timeout=20000)
            ed.wait_for_timeout(6000); _dismiss(ed)
            ed.on('response', onresp)
            if title:
                try:
                    t = ed.locator('input[value*="新建作业"], [contenteditable=true]').first
                    # 标题通常是可编辑文本，直接跳过改名（用默认标题也可）
                except Exception:
                    pass
            # 加一道题
            try:
                q = ed.locator(f'text={qtype_label}').first
                if q.count() and q.is_visible(timeout=2000):
                    q.click(force=True, timeout=3000); ed.wait_for_timeout(3000)
            except Exception:
                pass
            # Save
            try:
                ed.locator('text=Save').first.click(force=True, timeout=3000)
                ed.wait_for_timeout(6000)
            except Exception:
                pass
        finally:
            b.close()
    if captured.get('workid'):
        return {'workid': captured.get('workid'), 'questionid': captured.get('questionid'),
                'relationid': captured.get('relationid'), 'status': captured.get('status')}
    return {'error': '未捕获到 questionInit 成功响应', 'captured': captured}

if __name__ == '__main__':
    import json
    print(json.dumps(create_homework('269149645', '159590734', '476870279'), ensure_ascii=False))


def create_ai_classroom(cid, clz, cpi, topic):
    """浏览器触发 AI课堂(maic-ans/Prism)创建：输入主题→Enter Classroom→AI生成。

    返回 {status, note}。AI 生成为异步，触发后即返回。
    """
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, **(_launch_kw()),
                              args=['--no-sandbox', '--disable-dev-shm-usage'])
        ctx = b.new_context(viewport={'width': 1500, 'height': 1100})
        ctx.add_cookies(_cookies())
        pg = ctx.new_page()
        try:
            lj = (f'https://mooc2-ans.chaoxing.com/mooc2-ans-vue/lengjingV3'
                  f'?courseId={cid}&clazzId={clz}&cpi={cpi}')
            pg.goto(lj, timeout=60000, wait_until='domcontentloaded')
            pg.wait_for_timeout(8000)
            with ctx.expect_page(timeout=12000) as npi:
                pg.get_by_text('新建AI课堂', exact=True).first.click(force=True, timeout=5000)
            np = npi.value
            np.wait_for_load_state('domcontentloaded'); np.wait_for_timeout(8000)
            if 'Access denied' in (np.evaluate("()=>document.body.innerText||''")):
                return {'error': 'maic-ans 签名校验失败'}
            ta = np.locator('textarea,input[placeholder*="learn" i],input[placeholder*="Ready" i]').first
            ta.click(force=True, timeout=4000); ta.fill(topic); np.wait_for_timeout(1200)
            np.get_by_text('Enter Classroom', exact=True).first.click(force=True, timeout=6000)
            np.wait_for_timeout(9000)
            txt = np.evaluate("()=>(document.body.innerText||'').slice(0,300)")
            started = ('Drafting' in txt) or ('AI AGENTS' in txt) or ('Outline' in txt)
            return {'status': 'triggered' if started else 'unknown',
                    'note': 'AI课堂创建已触发，AI正在生成课程大纲(异步)', 'pageText': txt[:150]}
        except Exception as e:
            return {'error': str(e)[:200]}
        finally:
            b.close()
