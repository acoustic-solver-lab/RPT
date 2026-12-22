# QuestPool (Web) — Vision-Verified QA Bounty Pool

> **全程录屏留证 · 原生视觉审图 · 独立盲测验货 · 假修一键驳回重做**

**QuestPool (Web)** 是一套面向 Web 应用的**视觉实证型 AI QA 任务池、录屏回放与自动修复验收闭环引擎**。

拒绝“只看 HTTP 200 就盲目放行”的虚假通过——QuestPool 把自动化测试变成一座**全证据链、可驳回的冒险者悬赏公会**：

```mermaid
flowchart LR
    S["🔭 Scout (斥候)<br/>50步深度扫图 + .webm 录屏<br/>F12 监控 + 视觉排版扫描"] -->|红框四行诊断卡入池| P["📜 QuestPool (悬赏任务池)<br/>模糊去重 · 原子抢单<br/>Playwright Trace + 0-Token 回放"]
    P -->|GET /api/bugs/next| H["🛠 Hunter (猎人)<br/>看红框截图 + F12 日志定位根因<br/>修码 · 单测 · 构建"]
    H -->|独立新会话盲测| I["⚖️ Inquisitor (盲测裁判官)<br/>前后截图逐像素对比<br/>F12 零报错硬门禁"]
    I -->|铁证通过| D["✅ FIXED 核销结单"]
    I -->|假修 / UI 截断 / F12 报错| R["❌ REJECT 打回 STILL_BROKEN<br/>(最多 3 轮防震荡)"]
    R --> P
```

## 核心特性

- **🎥 真实浏览器录屏 (`.webm`) + Playwright Trace Viewer + 红框四行中文诊断卡**
  - 内置 `browser_use_agent.py`（Playwright CDP + browser-use）、`emergent_agent.py`（轻量 Observe-Think-Act）与 `solo.py`（常驻交互浏览器守护进程），每步自动监听 **F12 Console 报错与 HTTP 4xx/5xx** 并自动扫描弹窗空白、文字截断与样式错位。
- **🔁 0-Token 确定性回放引擎 (`replay.py`)**
  - 每次探索自动沉淀可复现的 `cases/*.json`，无需再消耗任何 LLM Token 即可带红框高亮、自动避让四行诊断卡、F12 浮层与 `trace.zip` 确定性复现并自动清理脏数据。
- **⚖️ 怀疑主义独立盲测 + 一键驳回打回（Reject Bounce-Back）**
  - 修复完成后由独立新上下文的盲测裁判官拉起真机浏览器复测，必须同时满足**截图逐像素核验通过 + F12 零报错**才会核销为 `FIXED`；未通过自动打回 `STILL_BROKEN` 重修（上限 3 轮防震荡）。
  - 看板每张验收记录和工单均支持 **`❌ 误判打回`** 一键人工驳回。
- **🧩 开箱即用的 Agent Skill (`skill/questpool-web/`)**
  - 内置完整 `SKILL.md` 与 `web_solo_ctl.py`，可直接装入 Antigravity / Claude Code / Codex 等 AI 编程代理，由 Agent 自己驱动真机浏览器完成 **50 步 Deep Raid** 探索、领单修码与独立盲测验收。

## 快速开始

### 1. 安装依赖

```powershell
pip install -r requirements.txt
playwright install chromium
copy .env.example .env
```

### 2. 一键体验 0-Token 回放

```powershell
py -3 scripts/replay.py cases/example-demo.json --headless --keep-open 0
```

### 3. 启动 QuestPool 控制台

Windows 双击 [`start.cmd`](./start.cmd)，或命令行运行：

```powershell
py -3 scripts/dashboard.py --port 39899
```

打开浏览器访问 `http://127.0.0.1:39899`，即可直接启动 50 步自主探索、播放 `.webm` 录屏、拉起 Playwright Trace Viewer、管理工单池与一键驳回误判。

### 4. 安装为 Agent Skill（推荐）

将 [`skill/questpool-web`](./skill/questpool-web) 复制到你的 Agent Skills 目录（例如 `~/.gemini/config/skills/questpool-web/` 或项目的 `.agent/skills/questpool-web/`），并设置环境变量 `QUESTPOOL_WEB_ENGINE_DIR` 指向本仓库目录。

之后只需在对话中对 Agent 说：
> “用 `questpool-web` 对 `http://localhost:3000` 跑一轮 50 步深度扫图，发现真实 Bug 自动修复并独立盲测验收。”

## 姊妹项目

- 🎮 Unity 游戏端视觉实证任务池：**[`questpool-unity`](https://github.com/acoustic-solver-lab/questpool-unity)**（多槽位 NTFS-Junction 沙盒池 + H.264 `.mp4` 录屏 + 2D 战术雷达回放 + `--evidence-shot` 证据帧锁定 + 重复进图回归）

## License

[MIT](./LICENSE)
