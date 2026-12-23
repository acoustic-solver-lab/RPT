---
name: rpt
description: >-
  RPT (Replay Proof Test) — 默认面向 Web 浏览器的视觉实证 QA 闭环技能（仅在用户明确要求测终端/命令行/SSH/部署脚本时才切换托管终端模式）。
  支持让 Harness 直接调技能跑完「录屏取证 → 建单 → 修码 → 独立盲测验收/打回」全闭环，
  也支持只测不改导出带图 Excel/MP4，或让外部编码 Agent 从控制台领单修复并自动复测。
---

# RPT (Replay Proof Test) — Web 与托管终端视觉实证 QA 技能

> **全程录屏留证 · 原生视觉审图 · 独立盲测验货 · 假修一键打回 · 自动磁盘瘦身**

本技能将 `questpool-web`（Web 浏览器录屏与 F12 监控）与 `questpool-term`（托管终端录屏与日志旁路）统一接入本地企业级控制台（`http://127.0.0.1:39899`）。

## 配置环境变量（可选）

- `QUESTPOOL_WEB_ENGINE_DIR`：指向本仓库克隆目录（默认自动向上推导）。
- `QUESTPOOL_TERM_DIR`：指向 `questpool-term` 技能目录（可选，用于接入终端托管记录）。

## 模式路由规则（必须遵守）

- **默认使用 Web 浏览器模式（`questpool-web`）**：未点名终端时，一律默认走 Web 浏览器引擎（`solo.py`）。
- **仅在明确要求时使用托管终端模式（`questpool-term`）**：只有用户明确提到「终端」「托管终端」「命令行」「SSH」「部署脚本」时，才切换到 `questpool-term`。

## 实证铁律

1. **看图说话，拒绝脑补**：建单或标记 `FIXED` 前，必须通过 `read_file` 实际查看 PNG 截图，并确认 F12 零报错（终端任务确认 `exit_code == 0`）。
2. **默认怀疑（Guilty Until Proven Fixed）**：验收必须在独立新上下文中进行，逐像素核对修复前后截图；未通过自动打回 `STILL_BROKEN`（上限 3 轮）。
3. **存储保护**：`solo.py` 默认关闭超大 `trace.zip`（排查疑难时加 `--trace`），结束自动转码 H.264 MP4 并删原始 WebM。

## 核心命令速查

- 启动控制台：`py -3 "<ENGINE_DIR>\scripts\dashboard.py" --port 39899`
- 拉起 Web 录屏：`py -3 "<ENGINE_DIR>\scripts\solo.py" serve --port 39895 --case-name my-test --base-url "https://..."`
- 写入缺陷工单：`py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" bug --title "..." --url "..." --expected "..." --actual "..." --fix-idea "..." --screenshot "<png>"`
- 原子领单修复：`py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" claim --repo "<仓库路径>" --worker rpt-hunter`
- 独立盲测裁决：`py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" verify --bug-id <ID> --fixed <true|false> --evidence "..."`
