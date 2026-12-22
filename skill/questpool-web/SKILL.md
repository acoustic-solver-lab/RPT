---
name: questpool-web
description: >-
  QuestPool (Web) — Vision-Verified QA Bounty Pool. Self-contained Web application QA closed loop
  (Scout 50-step Deep Raid with real browser .webm recording, F12 Console/HTTP error capture, and
  screenshot visual inspection -> QuestPool atomic bounty claim -> Hunter code fix -> Skeptical
  Inquisitor blind verification & up to 3 bounce-back rounds) powered by Playwright, solo.py,
  and 0-Token deterministic replay.
---

# QuestPool (Web) — Vision-Verified QA Bounty Pool

> **全程录屏留证 · 原生视觉审图 · 独立盲测验货 · 假修一键驳回重做**

Runs the complete **Scout (Explore & Record) → QuestPool (Bounty Board) → Hunter (Fix Code) → Inquisitor (Independent Blind Verify / Reject)** loop for any Web app using real headed Chromium/Edge recording (`.webm` + Playwright `trace.zip`), automatic F12 Console & HTTP 4xx/5xx interception, native multimodal screenshot inspection (`read_file`), and strict blind verification with up to 3 bounce-back rounds.

## Configuration

- `QUESTPOOL_WEB_ENGINE_DIR`: Path to your cloned `questpool-web` repository (default: auto-resolved two levels above `skill/questpool-web/`).
- `QUESTPOOL_REPO_DIR`: Path to your Web project Git repository.
- Dashboard URL: `http://127.0.0.1:39899`

## Ironclad Anti-Hallucination & Evidence Rules

1. **Eye-Witness Proof Required**: ALWAYS inspect actual PNG screenshots via `read_file` AND verify F12 Console/HTTP errors before filing a bounty or marking a ticket `FIXED`.
2. **Skeptical Blind Verification (Guilty Until Visually Proven Fixed)**:
   - Default assumption for the Inquisitor is **`fixed=false`**.
   - ALWAYS launch the Inquisitor in a **fresh subagent** (never let the Hunter grade its own patch).
   - Compare the **original bug screenshot** and the **new live screenshot** side-by-side pixel-by-pixel, AND confirm zero new Console errors & zero HTTP 4xx/5xx responses.
   - If layout overflow, clipped text, blank modal, broken interaction, or any F12 error remains, reject (`fixed=false`) and bounce back!
3. **Auth Safety**: Never brute-force logins; if an auth page blocks for >60s, pause and ask the user to log in manually.

---

## 4-Stage QuestPool Web Closed-Loop SOP

### Stage 0: Boot QuestPool Dashboard

```powershell
py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" ensure-dashboard
```

### Stage 1: Role 1 — Scout (50-Step Deep Raid Explorer)

Spawn an isolated subagent (`Role: "QuestPool Web Scout"`):

1. Start the persistent browser recording daemon (`solo.py`) on port `39891`:
   ```powershell
   py -3 "<ENGINE_DIR>\scripts\solo.py" serve --port 39891 --case-name scout-web-r1
   ```
2. Choose exploration depth preset:
   - **Deep Raid (50 steps, recommended default)**: Cover primary user journeys + boundary form validation + modal/drawer interactions + responsive viewport resize + repeated route navigation (back/forward/reload) + zero F12 Console/HTTP errors.
   - **Quick Smoke (10–15 steps)**: Targeted regression check after a small UI/API change.
   - **Unattended Boss Hunt (`/goal`)**: Repeat 50-step Deep Raid rounds until 2 consecutive rounds find **0 new real bugs**.
3. Drive the browser via `web_solo_ctl.py cmd --port 39891 --json ...` (actions: `goto`, `click`, `fill`, `highlight`, `screenshot`, `hud`, `close`) — inspect every screenshot PNG via `read_file` and check `f12_errors`.
4. Whenever a 100% real defect is verified, file a bounty into QuestPool:
   ```powershell
   py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" bug --title "..." --url "http://..." --expected "..." --actual "..." --fix-idea "..." --screenshot "<exact_png_path>"
   ```
5. Close cleanly (`action: "close"`) so `.webm`, `trace.zip`, and the lossless 0-Token replay JSON (`cases/solo-*.json`) are saved.

---

### Stage 2: Role 2 — Hunter (Atomic Bounty Claim & Fix)

Spawn an isolated subagent (`Role: "QuestPool Web Hunter"`):

1. Claim atomically:
   ```powershell
   py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" claim --repo "$env:QUESTPOOL_REPO_DIR" --worker questpool-web-hunter
   ```
2. Inspect the ticket's screenshot via `read_file` and reproduce/fix the root cause on a clean Git branch, run build/unit tests (`0 errors`), and commit.
3. If duplicate/invalid, call `web_solo_ctl.py dismiss --bug-id <ID> --status DUPLICATE --reason "..."`.

---

### Stage 3: Role 3 — Inquisitor (Independent Blind Verifier & Reject Gate)

Spawn a **brand-new** subagent (`Role: "QuestPool Web Inquisitor"`):

1. Start a fresh browser session (e.g. `solo.py serve --port 39894 --case-name verify-<BUG_ID>` or `replay.py` for 0-Token regression).
2. Actively reproduce the exact original bug flow, capture a clean PNG screenshot, inspect it via `read_file` alongside the original bug screenshot, and confirm `f12_errors == []`.
3. Submit strict verdict to QuestPool:
   ```powershell
   py -3 "<SKILL_DIR>\scripts\web_solo_ctl.py" verify --bug-id <BUG_ID> --fixed <true|false> --evidence "<pixel & F12 observations>" --remaining "<remaining defect if false>"
   ```
   - `fixed=true` → ticket becomes **`FIXED`**.
   - `fixed=false` → ticket bounces back to **`STILL_BROKEN`** (up to `MAX_FIX_ROUNDS = 3`).

---

### Stage 4: Termination Conditions

- **Per-Round Scout Stop**: Reached step budget (default **50 steps Deep Raid**) OR target feature matrix complete OR blocking auth/crash encountered.
- **Per-Ticket Bounce-Back Stop**: Verified `FIXED`, dismissed, or reached Round 3 (`MAX_FIX_ROUNDS = 3`).
- **Human Reject Override**: Click **`❌ 误判打回`** on the Dashboard (`http://127.0.0.1:39899`) to reject any false-pass verification back to `STILL_BROKEN`.
