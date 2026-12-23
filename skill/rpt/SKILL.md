---
name: rpt
description: >-
  RPT (Replay Proof Test) — 默认面向 Web 浏览器且默认走完整大循环的视觉实证 QA 闭环技能
  （仅在用户明确要求测终端/命令行/SSH/部署脚本时才切换托管终端模式；仅在用户明确说「只测不改/只检查/只出报告」或无本地源码时才停在建单阶段）。
  默认必须跑完「录屏取证 → 建单 → 领单修码/派发修复 → 回调 notify-fixed → 独立盲测验收/打回重修」整条大循环，严禁只检查建单不推进、严禁修完不回调验收。
  用户说“用 rpt 测一下 xxx”“跑一轮视觉实证验收”“测并修 xxx”时触发。
---

# RPT (Replay Proof Test) — 默认全闭环大循环的视觉实证 QA 技能

> **默认走大循环（查 → 建单 → 修 → 回调 → 盲测 → 打回重修） · 默认 Web 浏览器 · 全程 MP4 录屏 · 原生视觉审图 · 自动磁盘瘦身**

本技能将 Web 浏览器录屏引擎（Playwright + F12 监控）与托管终端引擎（`questpool-term`）统一接入本地企业级控制台（`http://127.0.0.1:39899`）。

## 配置环境变量（可选）

- `QUESTPOOL_WEB_ENGINE_DIR`：指向本仓库克隆目录（默认自动向上推导）。
- `QUESTPOOL_TERM_DIR`：指向 `questpool-term` 技能目录（可选，用于接入终端托管记录）。

## 强制默认规则（必须遵守，不得降级）

1. **默认走完整大循环，禁止只检查不回调**：
   - 触发 `rpt` 后，**默认必须跑完四阶段大循环**：`Scout 实机探查建单 → Hunter 领单修复并构建部署 → 必须回调 notify-fixed → Inquisitor 独立盲测复验（不通过打回重修，最多 3 轮）`，直到所有本次工单核销为 `FIXED`（或达到 3 轮上限）。
   - **严禁只建单不推进**：发现缺陷建单后，只要本地有被测代码仓库（或配置了外部修复器），必须继续进入修复与验收闭环，不许停在「已发现 N 个 Bug」。
   - **严禁修完不回调**：改完代码并构建/部署后，**必须调用 `notify-fixed` 回调控制台并完成独立盲测 `verify`**，严禁跳过回调直接口头结单。
   - **仅限两种情况允许只测不改**：① 用户明确说了「只测不改」「只检查」「仅出报告」；② 被测对象为无本地源码的外部只读环境。
2. **默认使用 Web 浏览器模式**：
   - 未点名终端时，一律默认走 Web 浏览器引擎（`solo.py`）。
   - 仅当用户明确提到「终端」「托管终端」「命令行」「SSH」「部署脚本」时，才切换到 `questpool-term`。
3. **看图说话 + 独立盲测铁律**：
   - 建单或标记 `FIXED` 前，必须通过 `read_file` 实际查看 PNG 截图，并确认 F12 零报错（终端任务确认 `exit_code == 0`）。
   - 验收必须在独立新上下文中执行，逐像素核对修复前后截图；未通过自动打回 `STILL_BROKEN`（上限 3 轮）。
4. **标准桌面视口（防误报）**：
   - 所有 Web 引擎默认使用 **1920×1080 标准桌面视口**（可通过环境变量 `RPT_VIEWPORT_WIDTH` / `RPT_VIEWPORT_HEIGHT` 覆盖），避免小屏挤压导致的假排版 Bug。
5. **存储保护**：
   - `solo.py` 默认关闭超大 `trace.zip`（排查疑难时加 `--trace`），结束自动转码 H.264 MP4 并删原始 WebM。

## 四阶段大循环命令速查

1. **启动控制台**：`py -3 "<ENGINE_DIR>\scripts\dashboard.py" --port 39899`
2. **Scout 录屏与建单**：
   - `py -3 "<ENGINE_DIR>\scripts\solo.py" serve --port 39895 --case-name my-test --base-url "https://..."`
   - `py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" bug --title "..." --url "..." --expected "..." --actual "..." --fix-idea "..." --screenshot "<png>"`
3. **Hunter 领单修复**：
   - `py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" claim --repo "<仓库路径>" --worker rpt-hunter`
4. **强制回调复测（不可跳过）**：
   - `py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" notify-fixed --bug-id <ID> --summary "已完成修复并构建部署"`
5. **Inquisitor 独立盲测裁决（不通过自动打回重修）**：
   - `py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" verify --bug-id <ID> --fixed <true|false> --evidence "..." --remaining "..."`
