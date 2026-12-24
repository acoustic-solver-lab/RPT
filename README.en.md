<div align="center">

# RPT · Replay Proof Test

**The Independent QA Sidecar for Coding Agents: Visual E2E + Autonomous Bug-Fix Loop + Anti-Slacking Verification Gate**

**[English](./README.en.md) | [简体中文](./README.md)**

[![Release](https://img.shields.io/badge/Release-v1.0.0%20Stable-16a34a.svg)](https://github.com/acoustic-solver-lab/RPT/releases/tag/v1.0.0)
[![License: MIT](https://img.shields.io/badge/License-MIT-2563eb.svg)](./LICENSE)
[![Playwright](https://img.shields.io/badge/Viewport-1920%C3%971080%20Desktop-0ea5e9.svg)](https://playwright.dev/)
[![Unity Branch](https://img.shields.io/badge/Branch-unity%20(3D%20Game)-4f46e5.svg)](https://github.com/acoustic-solver-lab/RPT/tree/unity)

*Stop letting coding agents claim "Fixed!" without looking at the real UI. RPT enforces 5 server-side anti-slacking gates, stores 4.7 KB action scripts instead of bloated videos, replays regressions at **0 tokens**, and turns every test case into an interactive Guided Manual QA Coach.*

<br/>

![RPT Enterprise Console Demo](./assets/demo-console.gif)

</div>

---

## Why RPT: Positioning & The Test-Fix-Verify Loop

Leave code generation to Claude Code / Codex and browser automation to Playwright. **RPT acts as an independent Verification Control Plane (QA Sidecar)** that closes the **Visual E2E → Autonomous Bug Fixing → Blind Verification Gate** loop:

| Category | Examples | Visual E2E & Proof | Auto-Fix Dispatch | Anti-Slacking Blind Gate | 0-Token Deterministic Replay | Local / Intranet Ready |
|---|---|:-:|:-:|:-:|:-:|:-:|
| **Traditional E2E** | Playwright / Cypress | Manual scripts | — | — | ✅ | ✅ |
| **AI Browser / QA SaaS** | Browser-Use / Midscene / Mabl | ✅ | — | — | Re-burns tokens | Often cloud-only |
| **Coding Agents** | Claude Code / Codex / Cursor | Weak (self-grades) | ✅ | Self-verified | — | ✅ |
| **RPT (This Repo)** | **Replay Proof Test** | **✅ 1080P + F12** | **✅ Atomic Queue** | **✅ 5 Server-Side Gates** | **✅ 4.7 KB JSON, 0 Tokens** | **✅ 100% Local** |

---

## 1. Benchmark: OrangeHRM OS 5.7 (22-Step End-to-End Run)

Instead of archiving 85 MB raw recordings that fill up disks in days, RPT stores a **4.73 KB structured action script** (`1,000 runs < 5 MB`, Git-friendly for years) and re-shoots an identical **1080P H.264 MP4 in 28.7 seconds at 0 tokens** whenever needed.

![OrangeHRM 5.7 Benchmark Card](./assets/benchmark-card-en.png)

<div align="center">

![OrangeHRM 5.7 Live 10FPS Recording](./assets/demo-orangehrm.gif)

</div>

| 1. Login Authentication | 2. Dashboard Audit & F12 Zero-Error Check |
|---|---|
| ![Login](./assets/orangehrm-1-login.png) | ![Dashboard](./assets/orangehrm-2-dashboard.png) |

| 3. Create Test Employee `TEST-RPT` & Verify Persistence | 4. Auto-Cleanup Self-Created Test Data (0 Leftovers) |
|---|---|
| ![Employee Saved](./assets/orangehrm-3-employee.png) | ![Cleanup Done](./assets/orangehrm-4-cleanup.png) |

> Full 22-step structured case JSON (`4.73 KB`): [`cases/orangehrm-57-benchmark.json`](./cases/orangehrm-57-benchmark.json)

---

## 2. Live Bug-Hunting Proof: SauceDemo (3 Real Bugs Caught in 55s · 0.66 MB MP4)

<div align="center">

![SauceDemo Live Bug Hunt 10FPS](./assets/demo-saucedemo-bugs.gif)

</div>

| Bug 1 · All 6 Products Render Identical Placeholder Dog Image | Bug 2 · `Remove` Button Completely Unresponsive | Bug 3 · P0 Blocker: Typing Last Name Overwrites First Name |
|---|---|---|
| ![Bug 1](./assets/saucedemo-bug-1.png) | ![Bug 2](./assets/saucedemo-bug-2.png) | ![Bug 3](./assets/saucedemo-bug-3.png) |

---

## 3. Derived Feature: Interactive Guided Manual QA Coach (`guide.py`)

Any recorded 0-token case turns into a live step-by-step browser coach for onboarding QA engineers, PMs, or client UAT — with a persistent frosted-glass Coach Bar across page reloads, pulsing red element spotlights, **Previous / Auto-Execute Step / Next (Pass) / File Bug with Live Screenshot**, and automatic protection against accidental delete clicks or password lockouts.

<div align="center">

![Guided Manual QA Coach on OrangeHRM 5.7](./assets/demo-guide.gif)

</div>

---

## 4. Enterprise Architecture & Dev/QA Closed-Loop BPMN

- **5 Server-Side Anti-Slacking Gates**: `POST /api/bugs/verify-result` rejects `fixed=true` with HTTP 400 if no fresh post-fix screenshot (≥ 15 KB) is attached, if the original bug screenshot or an older image is reused, or if the verifier stayed on `/login` or the root `/` page.
- **Role Separation**: Coding agents (`GET /api/bugs/next`) only fix code and hand off via `POST /api/bugs/notify-fixed` (`VERIFYING`); independent QA agents poll and verify with visual evidence.

![RPT Enterprise Layered Architecture](./assets/arch-enterprise-en.png)

![RPT Cross-Functional Dev/QA BPMN Swimlane](./assets/workflow-swimlane-en.png)

---

## 5. TestOps Console Gallery

| KPI Analytics Overview | Defect Pool (Before/After Proof & Gates) |
|---|---|
| ![KPI Overview](./assets/kpi-overview-en.png) | ![Defect Pool](./assets/issue-pool-en.png) |

| 0-Token Case Library (Replay & Coach) | Quick Start (3 Modes & Copyable Prompts) |
|---|---|
| ![Case Library](./assets/cases-library-en.png) | ![Quick Start](./assets/quick-start-en.png) |

---

## 6. Quick Start & Branches

```powershell
# 1. Clone stable release (main = Web & Terminal; -b unity = Unity 3D Game Edition)
git clone -b v1.0.0 https://github.com/acoustic-solver-lab/RPT.git
cd RPT

# 2. Install dependencies
pip install -r requirements.txt openpyxl pillow imageio-ffmpeg
playwright install chromium

# 3. Launch TestOps Console (Web/Terminal :39899 | Unity branch :39900)
py -3 scripts/dashboard.py --port 39899

# 4. Or launch the interactive Guided Manual QA Coach directly
py -3 scripts/guide.py --case cases/orangehrm-57-benchmark.json
```

- **Agent Skill**: Copy [`skill/rpt`](./skill/rpt) to your local Agent Skills folder (`~/.agents/skills/rpt/`) to use RPT natively in Antigravity, DeepSeek Harness, Claude Code, or Codex.
- **Unity 3D Game Edition**: Switch to the [**`unity` branch**](https://github.com/acoustic-solver-lab/RPT/tree/unity) (Tag `v1.0.0-unity`, port `39900`, featuring 2D tactical radar replay and zero-copy NTFS-junction multi-slot sandboxes).

## License

[MIT](./LICENSE)
