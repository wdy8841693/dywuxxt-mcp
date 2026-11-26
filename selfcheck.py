#!/usr/bin/env python3
"""自检脚本：起一个 stdio 客户端，握手 tools/list，并按需跑几个真实读工具。

用法：
    python selfcheck.py            # 只测协议与工具注册（不联网）
    python selfcheck.py --live     # 额外跑真实读工具（需要账号配置）
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def probe(live=False):
    env = dict(os.environ)
    p = subprocess.Popen(
        [sys.executable, "-u", "-m", "xuexitong_mcp"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=HERE, env=env,
    )

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def recv():
        line = p.stdout.readline()
        if not line.strip():
            return None
        return json.loads(line)

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                         "clientInfo": {"name": "selfcheck", "version": "1"}}})
        r = recv()
        if not r or "result" not in r:
            print("[FAIL] initialize 失败：", r)
            return 1
        info = r["result"]["serverInfo"]
        print(f"[OK] initialize：{info['name']} v{info['version']}")

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        r = recv()
        tools = r["result"]["tools"]
        print(f"[OK] tools/list：{len(tools)} 个工具")

        no_schema = [t["name"] for t in tools if not t.get("inputSchema")]
        if no_schema:
            print("[WARN] 缺 inputSchema：", no_schema)
        else:
            print("[OK] 所有工具都有 inputSchema")

        if live:
            print("\n--- 真实读工具测试 ---")
            send({"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                  "params": {"name": "xt_courses", "arguments": {}}})
            r = recv()
            res = r.get("result", {})
            err = res.get("isError")
            text = (res.get("content") or [{}])[0].get("text", "")
            if err:
                print("[FAIL] xt_courses：", text[:200])
            else:
                first = text.splitlines()[0] if text else ""
                print(f"[OK] xt_courses：{first}")
        print("\n自检完成。")
        return 0
    finally:
        p.terminate()
        try:
            p.wait(timeout=5)
        except Exception:
            p.kill()


if __name__ == "__main__":
    sys.exit(probe(live="--live" in sys.argv))