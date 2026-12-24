<div align="center">

# RPT · Replay Proof Test

**Coding Agent 时代的独立质检中台：Visual E2E + 自主修复对接 + 反摆烂验收闭环**

**[简体中文](./README.md) | [English](./README.en.md)**

[![Release](https://img.shields.io/badge/Release-v1.0.0%20Stable-16a34a.svg)](https://github.com/acoustic-solver-lab/RPT/releases/tag/v1.0.0)
[![License: MIT](https://img.shields.io/badge/License-MIT-2563eb.svg)](./LICENSE)
[![Playwright](https://img.shields.io/badge/Viewport-1920%C3%971080%20Desktop-0ea5e9.svg)](https://playwright.dev/)
[![Unity Branch](https://img.shields.io/badge/Branch-unity%20(3D%20Game)-4f46e5.svg)](https://github.com/acoustic-solver-lab/RPT/tree/unity)

<br/>

![RPT 企业级控制台动态演示](./assets/demo-console.gif)

</div>

---

## 为什么做 RPT：生态定位与三环闭环

写代码交给 Claude Code / Codex，浏览器驱动交给 Playwright。**RPT 定位为 Coding Agent 的外挂质检中台（QA Sidecar）**，打通 **Visual E2E → Autonomous Bug Fixing → Blind Verification Gate** 三环闭环：

| 工具类别 | 代表项目 | 视觉 E2E 探索与留证 | 对接 AI 自主修码 | 独立盲测防摆烂门禁 | 0-Token 确定性回归 | 本地 / 内网部署 |
|---|---|:-:|:-:|:-:|:-:|:-:|
| **传统 E2E 底座** | Playwright / Cypress | 需手写脚本 | — | — | ✅ | ✅ |
| **AI 浏览器 / 商业 SaaS** | Browser-Use / Midscene / Mabl | ✅ | — | — | 每次重烧 Token | 部分仅云端 |
| **Coding Agent** | Claude Code / Codex / Cursor | 弱（易假装过关） | ✅ | 自测自审 | — | ✅ |
| **RPT（本项目）** | **Replay Proof Test** | **✅ 1080P 实拍 + F12** | **✅ 原子领单派发** | **✅ 5 道服务端硬门禁** | **✅ 4.7 KB JSON 零消耗** | **✅ 纯本地零外传** |

---

## 1. 标杆实测：OrangeHRM OS 5.7（22 步端到端真机跑分）

![OrangeHRM 5.7 实测效能报告](./assets/benchmark-card.png)

<div align="center">

![OrangeHRM 5.7 实机 10FPS 录屏演示](./assets/demo-orangehrm.gif)

</div>

| 1. 登录认证 | 2. Dashboard 巡检 & F12 零报错 |
|---|---|
| ![登录页](./assets/orangehrm-1-login.png) | ![仪表盘巡检](./assets/orangehrm-2-dashboard.png) |

| 3. 新建测试员工 `TEST-RPT` 落库 | 4. 自动清理自建脏数据（0 残留） |
|---|---|
| ![员工落库档案](./assets/orangehrm-3-employee.png) | ![脏数据已清空](./assets/orangehrm-4-cleanup.png) |

> 完整 22 步结构化用例源码（`4.73 KB`）：[`cases/orangehrm-57-benchmark.json`](./cases/orangehrm-57-benchmark.json)

---

## 2. 真机抓 Bug 实证：SauceDemo（55 秒连抓 3 条真实缺陷 · MP4 仅 0.66 MB）

<div align="center">

![SauceDemo 真机抓 Bug 10FPS 实录](./assets/demo-saucedemo-bugs.gif)

</div>

| Bug 1 · 商品列表 6 件商品全错显为占位狗图 | Bug 2 · Remove 按钮完全失效（红框锁定位） | Bug 3 · P0 阻塞：填 Last Name 串改 First Name 无法结账 |
|---|---|---|
| ![Bug 1 商品图片错乱](./assets/saucedemo-bug-1.png) | ![Bug 2 Remove 失效](./assets/saucedemo-bug-2.png) | ![Bug 3 结账阻塞](./assets/saucedemo-bug-3.png) |

---

## 3. 衍生功能：交互式「人工测试向导（Guided Manual QA Coach）」

直接复用沉淀的结构化用例，一键拉起带教浏览器——顶部冰蓝向导栏跨页持久化 + 脉冲红框聚光灯（`✏️ 填写这里` / `👉 点击这里` / `⚠️ 高危删除拦截`），支持 **上一步 / 替我执行 / 下一步 / 现场截图建单**，结束后自动保存 H.264 MP4。

<div align="center">

![OrangeHRM 5.7 交互式人工测试向导 10FPS 演示](./assets/demo-guide.gif)

</div>

---

## 4. 企业级架构与跨角色研发 / QA 闭环

![RPT 企业级五层分层技术架构](./assets/arch-enterprise.png)

![RPT 跨角色研发 QA 闭环业务泳道图](./assets/workflow-swimlane.png)

---

## 5. TestOps 控制台实拍

| 效能总览 (KPI) | 缺陷工单池（修复前后对比 + 反摆烂门禁） |
|---|---|
| ![KPI 效能总览](./assets/kpi-overview.png) | ![缺陷工单池](./assets/issue-pool.png) |

| 0-Token 用例库（一键「回放 / 人工向导」） | 快速开始（三模式一键复制指令） |
|---|---|
| ![0-Token 用例库](./assets/cases-library.png) | ![快速开始](./assets/quick-start.png) |

---

## 6. 快速开始 & 分支说明

```powershell
# 1. 拉取稳定版（Web / 终端默认 main 分支；Unity 3D 游戏版切 -b unity）
git clone -b v1.0.0 https://github.com/acoustic-solver-lab/RPT.git
cd RPT

# 2. 安装依赖
pip install -r requirements.txt openpyxl pillow imageio-ffmpeg
playwright install chromium

# 3. 启动企业控制台（Web/终端 :39899；unity 分支 :39900）
py -3 scripts/dashboard.py --port 39899

# 4. 或直接启动交互式人工测试向导
py -3 scripts/guide.py --case cases/orangehrm-57-benchmark.json
```

- **Agent Skill**：将 [`skill/rpt`](./skill/rpt) 复制到本地 Skills 目录（如 `~/.agents/skills/rpt/`）即可被 Antigravity / DeepSeek Harness / Claude Code / Codex 直接调用。
- **Unity 3D 游戏版**：切至 [**`unity` 分支**](https://github.com/acoustic-solver-lab/RPT/tree/unity)（Tag `v1.0.0-unity`，独立端口 `39900`，含 2D 战术雷达与 NTFS 零拷贝并发沙箱池）。

## License

[MIT](./LICENSE)
