"""学习通（超星）MCP Server —— 标准 stdio JSON-RPC 2.0 实现。

对外暴露 tools_impl 里注册的全部工具，协议层面只依赖标准库，
任何支持 MCP stdio 传输的客户端（Claude Desktop/Code、Cline、Cursor、
Codex CLI、ZCode、Continue 等）加一条配置即可使用。

运行：
    python -m xuexitong_mcp
或直接：
    python /path/to/xuexitong-mcp/server.py
"""
import json
import sys
import traceback

from . import config
from . import tools_impl as impl

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "xuexitong"
SERVER_VERSION = "1.0.0"

# 上游学生侧只读工具（保留兼容）
try:
    from . import student_tools as _student
    _STUDENT_TOOLS = _student.TOOLS
    _STUDENT_HANDLERS = _student.HANDLERS
except ImportError:  # 学生侧模块可选
    _STUDENT_TOOLS = {}
    _STUDENT_HANDLERS = {}


def _all_tools():
    tools = {}
    tools.update(_STUDENT_TOOLS)
    tools.update(impl.TOOLS)
    return tools


def _all_handlers():
    h = {}
    h.update(_STUDENT_HANDLERS)
    h.update(impl.HANDLERS)
    return h


TOOLS = _all_tools()
HANDLERS = _all_handlers()


# ---------------------------------------------------------------- JSON-RPC

def _write(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _ok(msg_id, result):
    _write({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _err(msg_id, code, message, data=None):
    e = {"code": code, "message": message}
    if data is not None:
        e["data"] = data
    _write({"jsonrpc": "2.0", "id": msg_id, "error": e})


def _handle_initialize(msg_id, params):
    _ok(msg_id, {
        "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        "instructions": (
            "学习通（超星）教师侧操作工具集。读取类工具随时可用；"
            "所有写操作默认 dry_run=true，只有显式传 dry_run=false 才会真正写入。"
            "高风险操作（删除课程、再次开课）建议先 dry_run 预览再执行。"
        ),
    })


def _handle_tools_list(msg_id):
    out = []
    for name, spec in TOOLS.items():
        out.append({
            "name": name,
            "description": spec.get("description", ""),
            "inputSchema": spec.get("inputSchema") or {"type": "object", "properties": {}},
        })
    _ok(msg_id, {"tools": out})


def _handle_tools_call(msg_id, params):
    name = params.get("name")
    args = params.get("arguments") or {}
    handler = HANDLERS.get(name)
    if handler is None:
        _err(msg_id, -32602, f"未知工具：{name}")
        return
    try:
        content = handler(args)
        if not isinstance(content, list):
            content = [{"type": "text", "text": str(content)}]
        _ok(msg_id, {"content": content, "isError": False})
    except Exception as e:  # noqa: BLE001
        _write({"jsonrpc": "2.0", "id": msg_id, "result": {
            "content": [{"type": "text", "text": f"[ERROR] {e}"}],
            "isError": True,
        }})
        if "--debug" in sys.argv:
            traceback.print_exc(file=sys.stderr)


def serve():
    config.ensure_dirs()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue

        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        # 通知类消息没有 id，不回包
        if msg_id is None and method:
            if method == "notifications/initialized":
                continue
            if method.startswith("notifications/"):
                continue

        if method == "initialize":
            _handle_initialize(msg_id, params)
        elif method == "tools/list":
            _handle_tools_list(msg_id)
        elif method == "tools/call":
            _handle_tools_call(msg_id, params)
        elif method == "ping":
            _ok(msg_id, {})
        elif method in ("resources/list", "prompts/list"):
            _ok(msg_id, {"resources": []} if method == "resources/list" else {"prompts": []})
        elif msg_id is not None:
            _err(msg_id, -32601, f"未实现的方法：{method}")


def main():
    try:
        serve()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()