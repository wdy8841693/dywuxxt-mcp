# 学习通（超星）MCP Server

把学习通**教师侧教学全流程操作**封装成标准 MCP Server。任何支持 MCP 的 agent（Claude Desktop / Claude Code / Cline / Cursor / Codex CLI / ZCode / Continue…）加一条配置即可使用。

**60 个工具**：25 个读 + 35 个写（写操作全部默认 `dry_run=true`，显式传 `dry_run:false` 才真正落库）。

---

## 一、能力范围

### 读（直连 HTTP，稳定）
课程列表 · 作业清单与提交统计/未交名单 · 学生名单+学习数据 · 课程统计 · 资料清单 · 章节目录树 · 章节卡片与任务点 · 班级/教师团队/成绩权重/课程信息/操作日志 · 一键全量导出

### 写（默认 dry_run）

| 域 | 能力 |
|---|---|
| 课程建设 | 建/改/删章节、建/删卡片（任务点） |
| 资料库 | 上传 / 下载 / 删除 |
| 作业考试 | 建作业、建试卷（单选/多选/判断/填空/简答全题型）、发放到班级、题库单题 |
| 课堂活动 | 签到 6 种（普通/二维码/手势/位置/签到码/拍照）、抢答、选人、投票、评分、结束签到、删除活动（回收站可恢复） |
| 课程管理 | 建/改名/删班级、加学生、批量导入（含 Excel+短信验证）、加教师、结课复课、成绩权重、封面/logo/导航、安全与 AI 开关、归档课程、再次开课 |
| AI | AI 实践（角色扮演）、AI 课堂（Prism）、知识库 |

---

## 二、安装

```bash
# 1) 装依赖（MCP server 本体只需要这两个）
pip install requests pycryptodome

# 2) 可选：需要浏览器兜底的写操作（课件上传等）
pip install playwright && python -m playwright install chromium
```

不需要 `pip install` 本包本身——**直接用 `server.py` 路径跑**即可。

---

## 三、账号配置（二选一）

**方式 A：环境变量**（推荐，简单）
```json
"env": { "XT_PHONE": "13800000000", "XT_PASSWORD": "yourpassword" }
```

**方式 B：账号文件**
```markdown
| 账号（手机号） | 13800000000 |
| 密码 | yourpassword |
```
```json
"env": { "XT_ACCOUNT_FILE": "/path/to/账号.md" }
```

> 首次调用任意工具时自动登录，cookie 落盘到 `XT_COOKIE_FILE`（默认包目录 `cookies.json`），之后重启不掉线。

---

## 四、客户端接入配置

把 `<PATH>` 换成 `server.py` 的绝对路径，`<PYTHON>` 换成 python 绝对路径（`which python3`）。

### Claude Desktop / Claude Code / Cline / Cursor（`mcpServers` 结构）

```json
{
  "mcpServers": {
    "xuexitong": {
      "command": "<PYTHON>",
      "args": ["-u", "<PATH>/server.py"],
      "env": {
        "XT_PHONE": "13800000000",
        "XT_PASSWORD": "yourpassword"
      }
    }
  }
}
```

各客户端配置文件位置：

| 客户端 | 配置文件 |
|---|---|
| Claude Desktop (Win) | `%APPDATA%\Claude\claude_desktop_config.json` |
| Claude Desktop (macOS) | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Claude Code | `~/.claude.json` 或项目 `.mcp.json` |
| Cline | VS Code 扩展设置里的 MCP Servers |
| Cursor | `~/.cursor/mcp.json` |
| ZCode | `~/.zcode/cli/config.json`（注意是 `mcp.servers` 嵌套两层） |
| Continue | `~/.continue/config.json` 的 `mcpServers` |

### Codex CLI（`~/.codex/config.toml`）

```toml
[mcp_servers.xuexitong]
command = "<PYTHON>"
args = ["-u", "<PATH>/server.py"]
startup_timeout_sec = 60

[mcp_servers.xuexitong.env]
XT_PHONE = "13800000000"
XT_PASSWORD = "yourpassword"
```

---

## 五、环境变量

| 变量 | 作用 | 默认 |
|---|---|---|
| `XT_PHONE` / `XT_PASSWORD` | 账号密码 | — |
| `XT_ACCOUNT_FILE` | 账号 markdown 路径（替代上两项） | — |
| `XT_COOKIE_FILE` | cookie 落盘位置 | 包目录 `cookies.json` |
| `XT_ENC_FILE` | enc 映射位置 | 包目录 `enc_map.json` |
| `XT_WORKSPACE` | 上传/下载/导出的路径白名单根 | 包目录 `workspace/` |
| `XT_STUDY_ROOT` | 数据导出根目录 | `$XT_WORKSPACE/教学研究/学习通` |
| `XT_CHROME_PATH` | Chromium 可执行文件 | Playwright 自动解析 |
| `XT_TOOL_TIMEOUT_S` | 工具超时提示（秒） | 120 |

---

## 六、验证

```bash
cd <PATH>
python3 selfcheck.py          # 协议 + 工具注册（不联网）
python3 selfcheck.py --live   # 额外跑真实读工具（需账号）
```

或者在客户端里直接说「列一下我的学习通课程」，应触发 `xt_courses`。

---

## 七、工具清单要点

**学生侧只读（6）**：`xt_login` `xt_courses` `xt_homework` `xt_homework_all` `xt_seed_enc` `xt_page_text`

**教师侧（54）**，命名前缀 `xt_teacher_`：
- 读：`courses` `works` `work_detail` `students` `stats` `materials` `chapters` `cards` `export` `download_material` `download` `classes` `class_students` `team` `score_weight` `course_info` `course_logs`
- 课程建设：`upload_material` `delete_material` `create_chapter` `rename_chapter` `delete_chapter` `create_card` `delete_card`
- 作业考试：`create_work` `create_exam` `publish_work` `publish_exam` `create_qbank_question`
- 活动：`create_sign` `create_score_activity` `end_activity` `delete_activity`
- 课程管理：`create_class` `rename_class` `delete_class` `add_student` `import_students` `import_students_excel` `verify_import_code` `add_teacher` `end_class` `set_score_weight` `update_course` `set_navigation` `upload_cover` `set_cover` `set_logo` `set_course_switch` `delete_course` `restart_course`
- AI：`create_ai_practice` `create_ai_classroom` `create_knowledge_base`

---

## 八、安全设计

1. **写操作默认 dry_run**：先返回 `{dryRun:true, url, payload}` 供确认。
2. **高危二次确认**：删资料/删章节需 `confirm_name` 与当前名精确一致。
3. **路径白名单**：上传/下载限定在 `XT_WORKSPACE` 内。
4. **凭据隔离**：账号只在环境变量或 600 权限文件；`cookies.json`/`enc_map.json` 已 gitignore。
5. **可恢复**：删活动=回收站（`status=1/0`）；删课程=归档（`isFiled`）。

---

## 九、已知限制

- 普通签到以外活动类型的**结束**接口未通（`finishTimerSign` 只对限时签到有效）。
- 少数写接口（如 `work/questionInit`）直连会被风控挡，需 Playwright 兜底（`[browser]` 可选依赖）。
- 全部依赖逆向出的私有接口，学习通改版可能失效；接口变更后需修 `tools_impl.py`。

---

## 十、许可证

本项目代码为 MIT。学生侧能力内聚自 [Han-maker-wp/chaoxing-mcp](https://github.com/Han-maker-wp/chaoxing-mcp)（MIT），见 `LICENSE-UPSTREAM`。