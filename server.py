#!/usr/bin/env python3
"""直接运行入口：python /path/to/xuexitong-mcp/server.py

不安装包也能跑（把本文件所在目录加入 sys.path）。
任何 MCP 客户端配置成 `command: python3, args: ["/path/to/server.py"]` 即可。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from xuexitong_mcp.server import main  # noqa: E402

if __name__ == "__main__":
    main()