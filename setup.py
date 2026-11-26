"""兼容旧版 setuptools（<61 不认 pyproject 的 [project] 表）的兜底入口。

新版 setuptools 会优先读 pyproject.toml，两者不冲突。
"""
from setuptools import find_packages, setup

setup(
    name="xuexitong-mcp",
    version="1.0.0",
    description="学习通（超星）MCP Server —— 教师侧教学全流程操作能力",
    packages=find_packages(include=["xuexitong_mcp*"]),
    python_requires=">=3.10",
    install_requires=["requests>=2.28", "pycryptodome>=3.15"],
    extras_require={"browser": ["playwright>=1.40"]},
    entry_points={"console_scripts": ["xuexitong-mcp=xuexitong_mcp.server:main"]},
    license="MIT",
)