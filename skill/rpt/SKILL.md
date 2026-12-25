---
name: rpt
description: >-
  RPT (Replay Proof Test) — 默认面向 Web 浏览器的视觉实证 QA 技能（仅在用户明确要求测终端/命令行/SSH/部署脚本时才切换托管终端模式）。
  模型可根据用户意图与上下文自主选择执行深度：既可只测不改（录屏取证、建单、导出带图 Excel/MP4 与 0-Token 回放），
  也可走完整闭环（录屏建单 → 领单修码 → 回调 notify-fixed → 独立盲测验收/打回重修）。
  用户说“用 rpt 测一下 xxx”“跑一轮视觉实证验收”“测并修 xxx”时触发。
---

# RPT (Replay Proof Test) — Web 与托管终端视觉实证 QA 技能

> **默认 Web 浏览器（1920×1080 桌面视口） · 全程 MP4 录屏 · 原生视觉审图 · 独立盲测验货 · 自动磁盘瘦身**

本技能将 Web 浏览器录屏引擎（Playwright + F12 监控）与托管终端引擎（`questpool-term`）统一接入本地企业级控制台（`http://127.0.0.1:39899`）。

## 配置环境变量（可选）

- `QUESTPOOL_WEB_ENGINE_DIR`：指向本仓库克隆目录（默认自动向上推导）。
- `QUESTPOOL_TERM_DIR`：指向 `questpool-term` 技能目录（可选，用于接入终端托管记录）。
- `RPT_VIEWPORT_WIDTH` / `RPT_VIEWPORT_HEIGHT`：浏览器默认视口（默认 `1920` × `1080`）。

## 执行模式（由模型按场景自主选择）

- **只测不改（探查与取证）**：适合验收测试、外部环境排查、无本地源码或用户只想先看缺陷清单的场景。
- **完整闭环（测 → 修 → 回调 → 盲测）**：适合有本地仓库或用户希望边测边修的场景；若执行了代码修复，修完后调用 `notify-fixed` 回调控制台并做独立盲测 `verify`。
- **默认使用 Web 浏览器模式**：未点名终端时，一律默认走 Web 浏览器引擎（`solo.py`）；仅当用户明确提到「终端」「托管终端」「命令行」「SSH」「部署脚本」时，才切换到 `questpool-term`。

## 实证规范

1. **删除操作分级红线（重要）**：
   - **自己新建的临时测试脏数据可以直接清理**：测试过程中由自己刚刚新建的临时数据（建议带 `TEST-` / `RPT-` 前缀），测完后可直接清理删除，不留脏数据。
   - **已有数据与本地文件删除必须先询问确认**：任何平台原有数据、非本次新建的数据，以及本地文件、目录、工单、录屏的删除操作，**一律必须先向用户确认并获得明确同意后才能执行**。
2. **密码错误防锁号（转人工手动登录）**：自动登录最多尝试 2 次；若出现密码错误、验证码、登录失败提示，立刻停止自动重试并切回人工手动登录，严禁死循环试密码导致锁号。
3. **严禁以脚本代替视觉验证与模型推理（反机械巡检红线）**：
   - 探索与验收必须按「单步操作 → `inspect` 截图 → 真实看图推理 → 决定下一步」逐拍推进，**严禁编写 `.py`/`.js`/`.ps1` 循环脚本批量点菜单代替视觉验证与模型推理**（仅明确要求 0-Token 回归时才用 `replay.py`）。
4. **看图说话，拒绝脑补**：建单或标记 `FIXED` 前，必须通过 `read_file` 实际查看 PNG 截图，并确认 F12 零报错（终端任务确认 `exit_code == 0`）。
2. **标准桌面视口（防误报）**：所有 Web 引擎默认使用 **1920×1080 标准桌面视口**，避免小屏挤压导致的假排版 Bug。
3. **独立盲测（Guilty Until Proven Fixed）**：验收建议在独立新上下文中执行，逐像素核对修复前后截图；未通过打回 `STILL_BROKEN`（上限 3 轮）。
4. **存储保护**：`solo.py` 默认关闭超大 `trace.zip`（排查疑难时加 `--trace`），结束自动转码 H.264 MP4 并删原始 WebM。
5. **中文人话播报**：录屏 HUD 每一步的 `title` / `thought` 必须写清正在核查什么中文业务动作，禁止直接传 `.js` 文件名或英文动词。
6. **禁止向 DOM 注入临时属性作为定位器**：探索与录制点击/填表时，只允许使用页面原生 `role` / `text` / `placeholder` / 原生 CSS 选择器，严禁通过 JS 往网页 DOM 塞入 `[data-rpt=...]`、`[data-tmp=...]` 等临时属性并当作定位器写入用例，否则 0-Token 回放重新打开网页时会因缺少该临时属性而超时失败。

## 核心命令速查

- 启动控制台：`py -3 "<ENGINE_DIR>\scripts\dashboard.py" --port 39899`
- Scout 录屏：`py -3 "<ENGINE_DIR>\scripts\solo.py" serve --port 39895 --case-name my-test --base-url "https://..."`
- 视频内红框点出缺陷（建单前必调，带 `locator` 红框定格 2.6 秒并截 `bug_XX.png`）：`py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" cmd --port 39895 --json '{"action":"note_bug","title":"...","locator":{"css":"..."},"thought":"...","fix_idea":"..."}'`
- 写入缺陷工单（**标准 REST 接口，严禁直接手改 `memory/bugs_store.json` 防并发覆写**；`level` 仅允许填固定四档 `P0` 阻塞崩溃 / `P1` 功能缺陷 / `P2` 界面交互 / `P3` 文案优化，支持 `screenshot` 本地路径或 `screenshot_b64`，自动去重）：
  `POST http://127.0.0.1:39899/api/bugs`
  JSON 体：`{"title":"缺陷标题","level":"P1","url":"https://...","expected":"预期","actual":"实测现象","fix_idea":"建议","screenshot":"<bug_XX.png 绝对路径>","run_id":"<批次ID>"}`
  （也可使用 `web_solo_ctl.py bug --title ... --level P1 ...`）
- 原子领单修复：`py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" claim --repo "<仓库路径>" --worker rpt-hunter`
- 修完回调交接为 `VERIFYING`（分工模式下研发只调此接口等独立 QA 轮询复测，严禁自批通过）：`py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" notify-fixed --bug-id <ID> --summary "已完成修复并构建部署"`
- 人工测试向导（交互带教浏览器）：`py -3 "<ENGINE_DIR>\scripts\guide.py" --case "<ENGINE_DIR>\cases\<用例.json>"`
- 独立盲测裁决（硬门禁：通过必须传验收后新图与目标页 URL）：`py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" verify --bug-id <ID> --fixed <true|false> --screenshot "<new.png>" --url "<target_url>" --evidence "..." --remaining "..."`
