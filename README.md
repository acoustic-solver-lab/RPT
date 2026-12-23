# RPT / QuestPool (Web) — 视觉实证型 AI QA 任务池

> **全程 MP4 录屏留证 · 冰蓝玻璃顶部 HUD · 原生视觉审图 · 独立盲测验货 · 假修一键打回**

**RPT（Replay Proof Test / QuestPool Web）** 是一套面向 AI 编程代理（Harness，如 Antigravity、DeepSeek Harness、Claude Code、Codex）的**视觉实证 QA 闭环技能与企业级看板**。

核心定位很清晰：**执行交给 Harness 跑 Skill，看板只做四件事——效能总览（KPI）、缺陷工单池（含实图 Excel 导出）、Web/终端录屏批次管理、0-Token 确定性回放。**

---

## 快速开始（3 分钟上手）

### 第 1 步：安装依赖

```powershell
git clone https://github.com/acoustic-solver-lab/questpool-web.git
cd questpool-web
pip install -r requirements.txt
pip install openpyxl pillow imageio-ffmpeg
playwright install chromium
```

### 第 2 步：安装为本地 Agent Skill（简称 `rpt`）

将 [`skill/rpt`](./skill/rpt)（或 [`skill/questpool-web`](./skill/questpool-web)）复制到你的 Agent Skills 目录（例如 `~/.agents/skills/rpt/` 或 `~/.gemini/config/skills/rpt/`）。

### 第 3 步：启动企业级控制台

```powershell
py -3 scripts/dashboard.py --port 39899
```

浏览器打开 `http://127.0.0.1:39899`，即可看到 4 个核心页面：
- **效能总览 (KPI)**：闭环率、首次盲测通过率、打回率、缺陷分级分布、端侧覆盖与近 7 天趋势。
- **缺陷工单池**：分页展示、状态筛选、实拍图点击放大灯箱、一键导出 **Excel（内嵌实图） / CSV / JSON**。
- **录屏与批次**：Web 浏览器（H.264 MP4 / MOV）与托管终端（`questpool-term` WebP + 完整日志）统一管理，支持按单次测试批次导出工单。
- **0-Token 用例库**：沉淀每次探索的确定性回放脚本，零模型消耗重复回归。

---

## 三种核心使用方式（含流程图）

### 方式一：单兵全自动闭环（让 Harness 直接调 `rpt` 跑完整个循环）

适合**个人开发或单项目自测自修**：你只需给 Harness 发一句话，它自己完成探索录屏、建单、改代码、独立盲测验收，直到全部缺陷核销。

**直接对 Harness 说：**
> “用 `rpt` 对 `http://localhost:3000` 跑一轮深度测试，发现真缺陷直接建单、在当前仓库修复并独立盲测验收。”

```mermaid
flowchart LR
    U["用户发一句话<br/>「用 rpt 测并修」"] --> S["Scout 斥候（Harness 调 rpt）<br/>真机录屏 MP4 + 监听 F12<br/>红框截图写入工单池"]
    S --> P["QuestPool 工单池<br/>http://127.0.0.1:39899"]
    P --> H["Hunter 猎人（同 Harness 领单）<br/>看实拍图 + F12 定位根因<br/>改码 · 单测 · 构建部署"]
    H --> I["Inquisitor 裁判官（独立新会话）<br/>拉真机复测 + 逐像素对比<br/>F12 零报错硬门禁"]
    I -->|铁证通过| D["FIXED 核销结单"]
    I -->|假修 / 仍有报错| R["打回 STILL_BROKEN<br/>（最多 3 轮防震荡）"]
    R --> H
```

---

### 方式二：分工流水线（测试入池，另一批 Harness 上看板领单修复）

适合**测试与研发分离**、**多窗口并发修 Bug**，或者**先把线上问题扫全，再批量交给编码 Agent 修**。

1. **测试侧**：用 `rpt` 跑完探索或验收文档，缺陷自动入池到 `http://127.0.0.1:39899`。
2. **修复侧**：点看板右上角 **「复制 Harness 领单指令」**，粘贴进任意编码 Agent（DSH / Claude Code / Codex）。
3. **自动循环**：编码 Agent 会自动循环领单 → 修码部署 → 回调 `/api/bugs/notify-fixed` 触发复测 → 未通过自动打回重修。

```mermaid
flowchart TB
    subgraph QA["测试阶段（只管找 Bug 与留证）"]
        A["Harness / QA 跑 rpt 技能<br/>或导入验收文档实机操作"] --> B["看板沉淀工单 + 实拍图 + MP4<br/>http://127.0.0.1:39899"]
    end

    subgraph DEV["修复阶段（多编码 Agent 领单）"]
        B -->|点击「复制 Harness 领单指令」| C["DSH / Claude Code / Codex<br/>GET /api/bugs/next 原子抢单"]
        C --> D["看图定位根因<br/>修改代码 · 构建 · 部署"]
        D -->|POST /api/bugs/notify-fixed| E["触发独立盲测复验"]
    end

    E -->|通过| F["FIXED 结单<br/>（人工仍可一键打回）"]
    E -->|不通过| G["STILL_BROKEN<br/>附打回原因重新入队"]
    G --> C
```

---

### 方式三：只测不改 · 一键交付验收包（适合 Stage / 客户环境验收）

当你**不能改被测平台源码**（例如只测 Stage 环境或第三方系统）时：
1. 让 Harness 按验收文档用 `rpt` 跑完一遍，自动收集所有不符合预期的问题。
2. 打开 `http://127.0.0.1:39899` → **录屏与批次** → 对本次测试记录直接下载：
   - **「本次工单 Excel(含图)」**：每条缺陷附带真实嵌入的红框截图，发群里直接用 Excel 打开即可看图。
   - **「下载 MP4」**：H.264 编码，微信、Windows、macOS 直接播放。
   - **「0-Token 用例」**：后续研发修完后零成本一键回放复测。

---

## 内置存储与防爆盘机制

长时间跑测试最怕录屏和追踪文件把硬盘塞满，本引擎已内置四层保护：
1. **`trace.zip` 默认关闭**：日常录屏已有 MP4 + 红框截图 + 0-Token 回放，仅排查疑难时加 `--trace` 开启，单次立省 400–500 MB。
2. **结束自动转 MP4 并删原始 WebM**：体积直接压缩 65%–70%。
3. **常规步骤不堆积 PNG**：只永久保留 `bug_XX.png` 与 `inspect_XX.png`，普通步骤复用单张 `latest.png`。
4. **顶部一键「存储瘦身」**：随时查看磁盘占用，一键清理冗余文件（自动保护所有工单关联截图与 MP4）。

---

## 配套终端技能

- 如需同时对命令行、SSH 部署脚本做托管窗口录屏与完整日志旁路，可配合安装 `questpool-term`，控制台会自动合并展示终端录屏批次、日志、工单与 0-Token 回放。

## License

[MIT](./LICENSE)
