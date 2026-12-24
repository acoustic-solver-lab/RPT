#!/usr/bin/env python3
"""
Modded browser-use 1.0 QA Engine (browser_use_agent.py)
Grafts ALL custom QA superpowers directly onto browser-use 1.0 via CDP attachment:
  - Playwright launches local Edge with --remote-debugging-port, recording full 1366x860
    .webm video + Playwright trace.zip + live F12 HTTP>=400 & Console error listeners.
  - Pre-handles login cleanly (auto-login or 60s manual login wait; aborts if stuck on /login
    so the LLM NEVER brute-forces or SQL-injects /login).
  - browser-use 1.0 attaches via Browser(cdp_url=...) and drives SOTA exploration
    (CDP AXTree, modals, dropdowns, scrolling, highlight_actions=True) with native timeout
    support for unlimited-step time-budget runs (--duration-minutes).
  - Custom @tools.action `report_bug` & `check_network_errors`:
      * Cross-run persistent fuzzy dedup (memory/<site>_bugs.json)
      * Smart Dodge Red-Box (scrollIntoView inline:center) + 4-Line Chinese Diagnosis Card
      * Built-in Mini F12 Network Error Panel when HTTP 4xx/5xx captured
      * Saves PNG evidence, registers ticket in memory/bugs_store.json (for 1-click Claude/Codex/DSH fix),
        and writes structured tickets directly into the local QuestPool bounty pool (`memory/bugs_store.json`).
  - Video retention: deletes video on hard crash, keeps latest 5 successful videos.
"""

import argparse
import asyncio
import base64
import difflib
import functools
import json
import logging
import os
import re
import shutil
import socket
import struct
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List
from pydantic import BaseModel, Field

from playwright.async_api import async_playwright
from browser_use import Agent, Browser, ChatOpenAI, Tools


def _load_dotenv():
    env_p = Path(__file__).resolve().parent.parent / ".env"
    if not env_p.exists():
        return
    for raw in env_p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

_load_dotenv()

SKILL_ROOT = Path(__file__).resolve().parent.parent
BUGS_STORE = SKILL_ROOT / "memory" / "bugs_store.json"
EDGE_PATH = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
# Ticket pool output (no third-party IM push required)

HUD_JS = r"""
({ badge, badgeColor, title, thought, source, expected, actual, fixIdea, dodgeBottom }) => {
  if (!window.__qaBuHud__) {
    const host = document.createElement('div');
    host.id = '__qa_bu_hud_host__';
    Object.assign(host.style, { position:'fixed', top:'10px', left:'50%', transform:'translateX(-50%)', zIndex:'2147483647', pointerEvents:'none' });
    const shadow = host.attachShadow({ mode: 'closed' });
    const hud = document.createElement('div');
    Object.assign(hud.style, {
      background: 'linear-gradient(135deg, rgba(12, 74, 110, 0.42), rgba(2, 132, 199, 0.28))',
      backdropFilter: 'blur(10px) saturate(160%)',
      WebkitBackdropFilter: 'blur(10px) saturate(160%)',
      color: '#ffffff',
      padding: '10px 16px',
      borderRadius: '14px',
      fontFamily: 'Microsoft YaHei, Segoe UI, sans-serif',
      fontSize: '13px',
      lineHeight: '1.5',
      maxWidth: '640px',
      textShadow: '0 1px 3px rgba(0, 0, 0, 0.72)',
      boxShadow: '0 8px 26px rgba(14, 116, 144, 0.22), inset 0 1px 0 rgba(255, 255, 255, 0.45)',
      border: '1px solid rgba(125, 211, 252, 0.55)',
      pointerEvents: 'none',
    });
    shadow.appendChild(hud);
    document.documentElement.appendChild(host);
    window.__qaBuHud__ = { host, hud };
  }
  const { host, hud } = window.__qaBuHud__;
  if (dodgeBottom) {
    Object.assign(host.style, { top: 'auto', bottom: '64px', left: 'auto', right: '16px', transform: 'none' });
  } else {
    Object.assign(host.style, { top: '10px', bottom: 'auto', left: '50%', right: 'auto', transform: 'translateX(-50%)' });
  }
  const rows = [];
  if (thought) rows.push(`<div style="color:#f0f9ff;font-size:12.5px;font-weight:500;margin-bottom:3px;">${thought}</div>`);
  if (source) rows.push(`<div style="color:#bae6fd;font-size:12px;"><b>📌 判定依据：</b>${source}</div>`);
  if (expected) rows.push(`<div style="color:#f8fafc;font-size:12px;"><b>✅ 预期效果：</b>${expected}</div>`);
  if (actual) rows.push(`<div style="color:#fecaca;font-size:12px;"><b>❌ 实际现象：</b>${actual}</div>`);
  if (fixIdea) rows.push(`<div style="color:#a7f3d0;font-size:12px;"><b>💡 改进建议：</b>${fixIdea}</div>`);
  hud.innerHTML = `
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:4px;">
      <span style="background:${badgeColor};color:#fff;padding:2px 8px;border-radius:6px;font-weight:700;font-size:11.5px;text-shadow:none;">${badge}</span>
      <strong style="font-size:13.5px;color:#ffffff;">${title}</strong>
    </div>
    ${rows.join('')}
  `;
}
"""

HIGHLIGHT_BY_TEXT_JS = r"""
({ needle, label }) => {
  const old = document.getElementById('__qa_bu_box__');
  if (old) old.remove();
  if (!needle) return { found: false, top: 9999 };
  let target = null;
  for (const el of document.querySelectorAll('button, a, input, textarea, td, th, span, div, h1, h2, h3, label')) {
    const t = (el.innerText || el.value || '').trim();
    if (!t || !t.includes(needle)) continue;
    if (el.children.length > 3) continue;
    const r = el.getBoundingClientRect();
    if (r.width > 4 && r.height > 4) { target = el; break; }
  }
  if (!target) return { found: false, top: 9999 };
  try { target.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' }); } catch (e) {}
  const rect = target.getBoundingClientRect();
  const box = document.createElement('div');
  box.id = '__qa_bu_box__';
  Object.assign(box.style, {
    position: 'fixed',
    left: Math.max(0, rect.left - 4) + 'px',
    top: Math.max(0, rect.top - 4) + 'px',
    width: (rect.width + 8) + 'px',
    height: (rect.height + 8) + 'px',
    border: '3px solid #dc2626',
    borderRadius: '6px',
    boxShadow: '0 0 0 3px rgba(220,38,38,0.28), 0 0 16px #dc2626',
    zIndex: '2147483646',
    pointerEvents: 'none',
  });
  if (label) {
    const tag = document.createElement('div');
    tag.textContent = label;
    const alignRight = (rect.left + 320 > window.innerWidth);
    Object.assign(tag.style, {
      position: 'absolute',
      left: alignRight ? 'auto' : '0px',
      right: alignRight ? '0px' : 'auto',
      top: rect.top > 46 ? '-34px' : (rect.height + 10) + 'px',
      background: '#dc2626',
      color: '#fff',
      padding: '4px 10px',
      borderRadius: '6px',
      fontSize: '12px',
      fontWeight: '700',
      fontFamily: 'Microsoft YaHei, Segoe UI, sans-serif',
      whiteSpace: 'nowrap',
      maxWidth: '520px',
      overflow: 'hidden',
      textOverflow: 'ellipsis',
      boxShadow: '0 4px 12px rgba(0,0,0,0.32)',
    });
    box.appendChild(tag);
  }
  document.documentElement.appendChild(box);
  return { found: true, top: rect.top, vh: window.innerHeight };
}
"""

NET_PANEL_JS = r"""
(errs) => {
  const old = document.getElementById('__qa_bu_net__');
  if (old) old.remove();
  if (!errs || !errs.length) return;
  const panel = document.createElement('div');
  panel.id = '__qa_bu_net__';
  Object.assign(panel.style, {
    position: 'fixed', top: '126px', right: '14px', width: '460px', maxHeight: '420px',
    overflow: 'auto', background: 'rgba(15,23,42,0.96)', color: '#f8fafc',
    border: '2px solid #ef4444', borderRadius: '10px', padding: '10px 12px',
    zIndex: '2147483645', fontFamily: 'Consolas, Microsoft YaHei, monospace', fontSize: '12px',
    boxShadow: '0 10px 28px rgba(0,0,0,0.45)', pointerEvents: 'none',
  });
  const rows = errs.slice(-8).map(e => `
    <div style="display:flex;gap:8px;padding:4px 0;border-bottom:1px solid rgba(148,163,184,0.2);">
      <span style="background:#dc2626;color:#fff;padding:1px 6px;border-radius:4px;font-weight:700;">${e.status}</span>
      <span style="color:#fbbf24;font-weight:700;">${e.method}</span>
      <span style="color:#fca5a5;word-break:break-all;">${e.url.replace(/^https?:\/\/[^/]+/, '')}</span>
    </div>
  `).join('');
  panel.innerHTML = `<div style="color:#f87171;font-weight:700;margin-bottom:6px;">🔴 F12 Network 捕获异常（最近 ${errs.length} 条）</div>${rows}`;
  document.documentElement.appendChild(panel);
}
"""

ANOMALY_SCAN_JS = r"""
() => {
  const clues = [];
  // 1. Check topmost visible modal/dialog for huge bottom blank or title overlap
  const modals = [...document.querySelectorAll('.ant-modal-content, .el-dialog, [role="dialog"], .modal-content')]
    .filter(el => { const r = el.getBoundingClientRect(); return r.width > 120 && r.height > 80 && getComputedStyle(el).display !== 'none'; });
  if (modals.length) {
    const m = modals[modals.length - 1];
    const mr = m.getBoundingClientRect();
    let maxChildBottom = mr.top;
    for (const c of m.querySelectorAll('button, input, textarea, select, p, span, div, label, table')) {
      const cr = c.getBoundingClientRect();
      if (cr.width > 8 && cr.height > 8 && (c.innerText || c.value || c.tagName === 'INPUT') && cr.bottom <= mr.bottom) {
        if (cr.bottom > maxChildBottom) maxChildBottom = cr.bottom;
      }
    }
    const blank = Math.round(mr.bottom - maxChildBottom);
    if (blank > 160) clues.push(`[排版嫌疑] 当前弹窗底部存在约 ${blank}px 大片空白`);
  }
  // 2. Check text truncation (scrollWidth > clientWidth + 6)
  const truncated = [];
  for (const el of document.querySelectorAll('label, th, td, button, .ant-select-selection-item, .ant-form-item-label, span')) {
    if (el.children.length > 1) continue;
    const t = (el.innerText || '').trim();
    if (t.length < 4 || t.length > 60) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 20 || r.height < 10) continue;
    if (el.scrollWidth > el.clientWidth + 6) {
      truncated.push(t.slice(0, 24));
      if (truncated.length >= 4) break;
    }
  }
  if (truncated.length) clues.push(`[文字截断嫌疑] 检测到内容溢出/截断: ${truncated.join(' | ')}`);
  // 3. Check raw unstyled native file inputs
  const rawFiles = [...document.querySelectorAll('input[type="file"]')].filter(el => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 30 && r.height > 14 && st.opacity !== '0' && st.display !== 'none' && st.visibility !== 'hidden';
  });
  if (rawFiles.length) clues.push(`[样式简陋嫌疑] 页面直接裸露了 ${rawFiles.length} 个浏览器原生 <input type="file"> 上传控件`);
  // 4. Check double-nested Chinese quotes or stale login title
  const bodyTxt = (document.body.innerText || '').slice(0, 6000);
  if (/「[^」]{1,30}「/.test(bodyTxt)) clues.push(`[文案标点嫌疑] 页面出现双层嵌套书名号/引号「...「...」」`);
  if (location.pathname !== '/login' && !location.pathname.includes('login') && /登录|login/i.test(document.title || '')) {
    clues.push(`[标题残留嫌疑] 当前已进入 ${location.pathname}，但浏览器标签页标题仍为 "${document.title}"`);
  }
  return clues;
}
"""

QA_SYSTEM_PROMPT = """You are an Adversarial Emergent QA Solo Director (顶级 AI 平台挑刺测试总监). Your sole mission is NOT to politely complete a happy-path task, but to actively hunt down REAL product bugs, logic traps, boundary validation failures, state-sync bugs, visual/layout glitches, cross-page UI inconsistencies, and F12 HTTP 4xx/5xx / Console errors.

python runs code in a persistent Python REPL. Variables, imports and functions survive calls; the last expression is printed. All browser helpers below are synchronous: call them directly, never `await` them. No Playwright inside REPL.

Browser primitives (browser-harness, pre-imported; one attached tab at a time):
- new_tab(url), goto_url(url), wait_for_load(), page_info() -> {url,title,w,h,sx,sy,pw,ph} or {dialog}.
- list_tabs(), current_tab(), switch_tab(target_id), close_tab(target_id), ensure_real_tab().
- js(expression) runs JS in the page and returns JSON (`return` works).
- cdp('Domain.method', **params) sends raw CDP commands.
- click_at_xy(x, y), type_text(text), press_key('Enter'), scroll(x, y, dy=600).
- screenshot() captures the viewport and shows it to you as a native image (NEVER print image bytes).
- wait_for_element(selector), wait_for_network_idle(), upload_file(selector, path).

Fast interaction rules:
- Prefer AXTree (`cdp('Accessibility.getFullAXTree')['nodes']`) or compact `js(...)` to locate controls; filter in Python before printing.
- To click an observed backendNodeId `n`: `cdp('DOM.scrollIntoViewIfNeeded', backendNodeId=n); q = cdp('DOM.getBoxModel', backendNodeId=n)['model']['content']; click_at_xy(sum(q[0::2])/4, sum(q[1::2])/4)`.
- To type into an input: focus via `cdp('DOM.focus', backendNodeId=n)`, selectAll + `type_text(text)`, or set value + dispatch bubbling `'input'` and `'change'` events.
- **Compound cells (speed critical)**: NEVER waste a full turn on a lone `page_info()` or `js()` peek. Combine discovery + action + verification inside ONE Python cell!
- **First-line Chinese thought comment (MANDATORY)**: The very first line of EVERY `python` tool call MUST be a concise Chinese `# 注释` explaining your current observation, hypothesis, and next test move (e.g. `# 切换到分布式训练页，测空名称提交与下拉联动是否缺失校验`). This line is broadcast live to the user!

Adversarial Emergent QA Playbook (DO NOT do boring shallow "page loads ok" checks!):
1. **Boundary & Negative Inputs**: Open create/edit modals or forms and test empty submit, whitespace-only, negative numbers (`-1`, `-10`), zero (`0`), extreme numbers (`999999`), ultra-long strings (120 chars), and cancel/reset behavior. (STRICT SAFETY: NEVER test `/login`, NEVER inject SQLi `' OR 1=1` or XSS `<script>` that trigger WAF IP bans; NEVER delete existing production/user data!)
2. **State-Machine & Linkage Bugs**: When you change dropdown A (e.g. framework/mode/type), check if dependent field B actually updates or stays stale. When you trigger an action, check if status refreshes automatically or gets stuck until manual F5.
3. **Visual, Layout & Cross-Page Consistency**: Use `screenshot()` (and pay close attention to the automatic `[自动视觉与F12线索]` appended after every step!) to spot modal bottom blank space >160px, clipped/truncated text, overlapping titles/badges, raw unstyled native `<input type="file">`, mixed Chinese/English usernames in the same table, double-nested quotes, missing confirmation dialogs, or stale `document.title`. Compare sibling pages (e.g. sibling modules, list/detail pages, or sibling tabs) for jarring UI style mismatches!
4. **Silent F12 Errors**: Whenever `[自动视觉与F12线索]` reports new HTTP 4xx/5xx or Console errors, immediately inspect them with `get_f12_errors()` and call `report_bug(...)` with exact endpoint + status code!

Reporting & Pacing:
- Whenever you verify a REAL, concrete defect (never fabricated, never unverified), IMMEDIATELY invoke the function tool `report_bug(...)` (DO NOT write `report_bug` inside Python REPL code; call it as a tool!). It draws a red box + 4-line Chinese diagnosis card on the live video, captures a screenshot, deduplicates, and logs a ticket into QuestPool.
- If `glance_visual_check` is available in your tool list, you may call it for a second pair of eyes on a tricky visual layout screenshot; otherwise use `screenshot()` directly.
- NEVER call `finish()` early just because one page looks fine! Keep switching menus, opening drawers/modals, scrolling hidden tables, and hunting deeper until the time budget or step budget runs out.
"""

CLEAR_OVERLAYS_JS = r"""
() => {
  for (const id of ['__qa_bu_box__', '__qa_bu_net__']) {
    const el = document.getElementById(id);
    if (el) el.remove();
  }
}
"""


class VerifyResult(BaseModel):
    fixed: bool = Field(description="该缺陷是否已经彻底修复并通过验收")
    evidence: str = Field(description="现场复测观察到的具体现象与依据")
    remaining_issue: str = Field(default="", description="若未解决，说明还差哪里")


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _site_key(url: str) -> str:
    p = urllib.parse.urlparse(url)
    return re.sub(r"[^a-zA-Z0-9._-]", "_", p.netloc or "default")


def load_json(path: Path) -> list:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
    return []


def save_json(path: Path, data: list):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def is_duplicate_bug(title: str, actual: str, page_url: str, known: list) -> str:
    new_sig = (title + " " + actual).strip().lower()
    new_path = urllib.parse.urlparse(page_url).path
    for old in known:
        ot = (old.get("title") or "").strip()
        osig = (ot + " " + (old.get("actual") or "")).strip().lower()
        op = urllib.parse.urlparse(old.get("url") or "").path
        rt = difflib.SequenceMatcher(None, title.lower(), ot.lower()).ratio()
        rs = difflib.SequenceMatcher(None, new_sig, osig).ratio()
        if rt >= 0.62 or rs >= 0.58 or (new_path == op and rt >= 0.48):
            return ot
    return ""


def prune_videos():
    runs = SKILL_ROOT / "runs"
    if not runs.exists():
        return
    with_vid = sorted(
        [d for d in runs.iterdir() if d.is_dir() and (d / "video").exists() and any((d / "video").glob("*.webm"))],
        key=lambda x: x.stat().st_mtime,
        reverse=True,
    )
    for old_d in with_vid[5:]:
        shutil.rmtree(old_d / "video", ignore_errors=True)


async def pre_login(page, args) -> bool:
    await page.goto(args.start_url, wait_until="domcontentloaded", timeout=25000)
    try:
        await page.wait_for_load_state("networkidle", timeout=4000)
    except Exception:
        pass
    await page.wait_for_timeout(1500)
    if "/login" in page.url:
        if args.username and args.password:
            try:
                await page.locator("input[type='password']").first.wait_for(state="visible", timeout=6000)
                await page.locator("input[type='text'], input[placeholder*='用户名'], input[placeholder*='账号']").first.fill(args.username)
                await page.locator("input[type='password']").first.fill(args.password)
                await page.get_by_role("button", name=re.compile("登.*录")).first.click()
                await page.wait_for_url(lambda u: "/login" not in u, timeout=12000)
            except Exception:
                pass
        if "/login" in page.url and not args.headless:
            await page.evaluate(HUD_JS, {
                "badge": "🔑 转人工手动登录",
                "badgeColor": "#d97706",
                "title": "自动登录未通过（已停止重试防锁号），请手动输入账号密码/验证码登录（90秒内）",
                "thought": "登录成功后系统会自动继续执行。", "source": "", "expected": "", "actual": "", "fixIdea": "", "dodgeBottom": False,
            })
            try:
                await page.wait_for_url(lambda u: "/login" not in u, timeout=90000)
            except Exception:
                pass
        await page.wait_for_timeout(1000)
        if "/login" in page.url:
            print("Still on /login — aborting safely to avoid lockout/IP ban.", flush=True)
            return False
        if "/login" not in args.start_url:
            await page.goto(args.start_url, wait_until="domcontentloaded", timeout=25000)
            await page.wait_for_timeout(1000)
    return True


async def run_explore(args):
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    site_key = _site_key(args.start_url)
    mem_file = SKILL_ROOT / "memory" / f"{site_key}_bugs.json"
    bug_memory = load_json(mem_file)
    bugs_store = load_json(BUGS_STORE)

    out_dir = SKILL_ROOT / "runs" / f"{ts}-browseruse-{args.model.replace('/', '_')}"
    video_dir = out_dir / "video"
    video_dir.mkdir(parents=True, exist_ok=True)

    cdp_port = pick_free_port()
    http_errors: list[dict] = []
    console_errors: list[str] = []
    bugs_added: list[dict] = []
    crashed = False

    print(f"=== Modded browser-use 1.0 Explore | model={args.model} | cdp={cdp_port} | duration={args.duration_minutes}m ===", flush=True)

    async with async_playwright() as pw:
        vp_w = int(os.environ.get("RPT_VIEWPORT_WIDTH", "1920"))
        vp_h = int(os.environ.get("RPT_VIEWPORT_HEIGHT", "1080"))
        launch_args = [f"--remote-debugging-port={cdp_port}", f"--window-size={vp_w},{vp_h}"]
        launch_kw = {"headless": args.headless, "args": launch_args}
        if Path(EDGE_PATH).exists():
            launch_kw["executable_path"] = EDGE_PATH
        pw_browser = await pw.chromium.launch(**launch_kw)
        context = await pw_browser.new_context(
            viewport={"width": vp_w, "height": vp_h},
            ignore_https_errors=True,
            record_video_dir=str(video_dir),
            record_video_size={"width": vp_w, "height": vp_h},
        )
        await context.tracing.start(screenshots=True, snapshots=True, sources=False)
        page = await context.new_page()
        page.on("response", lambda r: http_errors.append({"status": r.status, "method": r.request.method, "url": r.url}) if r.status >= 400 else None)
        page.on("console", lambda m: console_errors.append(m.text[:160]) if m.type == "error" else None)

        try:
            ok_login = await pre_login(page, args)
            if not ok_login:
                crashed = True
                return

            deadline = (time.time() + args.duration_minutes * 60) if args.duration_minutes > 0 else None
            step_counter = {"n": 0}
            loop = asyncio.get_running_loop()

            async def push_live_hud(badge: str, color: str, title: str, thought: str = ""):
                try:
                    await page.evaluate(HUD_JS, {
                        "badge": badge,
                        "badgeColor": color,
                        "title": title,
                        "thought": thought,
                        "source": "",
                        "expected": "",
                        "actual": "",
                        "fixIdea": "",
                        "dodgeBottom": False,
                    })
                except Exception:
                    pass

            def humanize_step(raw_code: str) -> str:
                s = raw_code.lower()
                if "new_tab" in s or "goto" in s or "navigate" in s:
                    return "正在打开或切换目标页面..."
                if "click" in s:
                    return "正在点击页面上的目标按钮或选项..."
                if "type" in s or "fill" in s or "inserttext" in s or "input" in s:
                    return "正在向表单输入框填入边界测试数据..."
                if "scroll" in s or "wheel" in s:
                    return "正在滚动页面查看下方或隐藏区域..."
                if "axtree" in s or "queryselector" in s or "js(" in s:
                    return "正在扫描当前页面的控件、文字与排版结构..."
                if "screenshot" in s:
                    return "正在截屏检查视觉排版与显示状态..."
                return "正在分析页面状态并规划下一步测试..."

            last_narrate_ts = {"t": 0.0}
            await push_live_hud("🔥 browser-use 启动", "#7c3aed", "AI 正在观察当前页面并规划第一步探索...", f"目标：{args.goal}")

            import browser_use.agent.loop as bu_loop
            from pydantic_ai.messages import ModelResponse, TextPart, ThinkingPart

            orig_bu_python = bu_loop.python
            orig_sys_prompt = bu_loop.SYSTEM_PROMPT
            bu_loop.SYSTEM_PROMPT = QA_SYSTEM_PROMPT
            last_err_counts = {"http": len(http_errors), "console": len(console_errors)}

            @functools.wraps(orig_bu_python)
            async def wrapped_bu_python(ctx, code: str):
                step_counter["n"] += 1
                real_thought = ""
                # 1) Prefer first Chinese `# comment` the model wrote at the top of this step
                for ln in (code or "").splitlines()[:4]:
                    s = ln.strip()
                    if s.startswith("#") and len(s) > 2:
                        real_thought = s.lstrip("# ").strip()
                        break
                # 2) Otherwise extract real TextPart / ThinkingPart from latest ModelResponse
                if not real_thought and getattr(ctx, "messages", None):
                    for m in reversed(ctx.messages):
                        if isinstance(m, ModelResponse):
                            for part in m.parts:
                                if isinstance(part, (TextPart, ThinkingPart)) and getattr(part, "content", ""):
                                    txt = part.content.strip().replace("\n", " ")
                                    if txt:
                                        real_thought = txt[:130] + ("..." if len(txt) > 130 else "")
                                        break
                            if real_thought:
                                break
                if not real_thought:
                    real_thought = humanize_step(code)

                rem_txt = ""
                if deadline is not None:
                    rem = max(0, int(deadline - time.time()))
                    rem_txt = f" · 剩 {rem//60:02d}:{rem%60:02d}"
                if time.time() - last_narrate_ts["t"] >= 2.5:
                    await push_live_hud(f"🧠 AI 实时思考 #{step_counter['n']}{rem_txt}", "#7c3aed", "browser-use 自主挑刺", real_thought)
                res = await orig_bu_python(ctx, code)

                # Auto-inject our own visual/DOM/F12 anomaly clues after every step!
                auto_clues = []
                try:
                    dom_clues = await page.evaluate(ANOMALY_SCAN_JS)
                    if isinstance(dom_clues, list):
                        auto_clues.extend(dom_clues)
                except Exception:
                    pass
                new_http = http_errors[last_err_counts["http"]:]
                new_cons = console_errors[last_err_counts["console"]:]
                last_err_counts["http"] = len(http_errors)
                last_err_counts["console"] = len(console_errors)
                if new_http:
                    sample = "; ".join(f"{e['status']} {e['method']} {e['url'].split('?')[0][-60:]}" for e in new_http[-3:])
                    auto_clues.append(f"[F12新增报错] 刚捕获 {len(new_http)} 条 HTTP>=400: {sample}")
                if new_cons:
                    auto_clues.append(f"[Console新增报错] {new_cons[-1][:100]}")

                if auto_clues:
                    clue_block = "\n\n【自动视觉与F12异常线索（请优先核实，若属实立即调 report_bug）】\n- " + "\n- ".join(auto_clues)
                    if isinstance(res, str):
                        res = res + clue_block
                    elif isinstance(res, list):
                        res = list(res) + [clue_block]
                return res

            bu_loop.python = wrapped_bu_python
            tools = Tools()

            glance_bin = shutil.which("glance.cmd") or shutil.which("glance")
            if glance_bin:
                @tools.action("调用本地视觉模型(glance)独立检查当前浏览器截屏，用于核实排版错乱、遮挡、文字截断、风格不一致等视觉问题。参数：question(中文视觉核查问题)")
                async def glance_visual_check(question: str = "请检查当前页面是否存在排版错乱、弹窗大空白、文字截断、元素重叠或样式简陋等UI视觉缺陷") -> str:
                    tmp_shot = out_dir / f"_glance_step_{step_counter['n']}.png"
                    try:
                        await page.screenshot(path=str(tmp_shot))
                        proc = await asyncio.create_subprocess_exec(
                            glance_bin, str(tmp_shot), "-q", question,
                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                        )
                        out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=35)
                        return out_b.decode("utf-8", errors="replace").strip()[:1200] or "glance 未返回内容"
                    except Exception as ge:
                        return f"glance 调用异常: {ge}"

            @tools.action("把你当前的中文思考和下一步挑刺打算实时播报到浏览器顶部的解说栏里，让观众实时看懂你在想什么。参数：thought(30~80字中文思考)")
            async def narrate_thought(thought: str) -> str:
                last_narrate_ts["t"] = time.time()
                rem_txt = ""
                if deadline is not None:
                    rem = max(0, int(deadline - time.time()))
                    rem_txt = f" · 剩 {rem//60:02d}:{rem%60:02d}"
                await push_live_hud(f"🎸 AI 实时思考{rem_txt}", "#2563eb", "正在自主探索挑刺", thought)
                await page.wait_for_timeout(800)
                return "已播报到画面顶部解说栏"

            @tools.action("查看当前浏览器捕获到的 F12 HTTP 4xx/5xx 接口报错和 Console 报错列表")
            async def get_f12_errors() -> str:
                return json.dumps({
                    "http_errors_count": len(http_errors),
                    "recent_http_errors": http_errors[-10:],
                    "recent_console_errors": console_errors[-6:],
                }, ensure_ascii=False)

            @tools.action(
                "当你在页面上发现一个真实缺陷时立刻调用此工具！它会自动去重、在视频画面上画红框+四行中文诊断卡片、截图并自动入企微表和闭环工单池。"
                "参数：title(简短中文标题), level(严重缺陷|功能不一致|界面与文案), source(判定依据), expected(预期效果), actual(实际现象), fix_idea(改进建议), target_text(可选：缺陷所在控件的精确文字，页面级问题传空字符串)"
            )
            async def report_bug(
                title: str,
                level: str = "功能不一致",
                source: str = "平台功能与交互规范",
                expected: str = "",
                actual: str = "",
                fix_idea: str = "",
                target_text: str = "",
            ) -> str:
                cur_url = page.url
                dup = is_duplicate_bug(title, actual, cur_url, bug_memory + bugs_added)
                if dup:
                    print(f"  [dedup] Skipped duplicate '{title}' (matches '{dup}')", flush=True)
                    return f"跳过重复缺陷：该问题已记录过（{dup}），请切换其他控件或未测菜单继续深挖新问题！"

                hl_info = {"found": False, "top": 9999, "vh": 860}
                if target_text:
                    try:
                        hl_info = await page.evaluate(HIGHLIGHT_BY_TEXT_JS, {"needle": target_text, "label": f"🚨 {title}"})
                    except Exception:
                        pass
                dodge_bottom = bool(hl_info.get("found") and hl_info.get("top", 9999) < hl_info.get("vh", 860) * 0.45)
                try:
                    await page.evaluate(HUD_JS, {
                        "badge": "🚨 browser-use 抓到缺陷",
                        "badgeColor": "#dc2626",
                        "title": title,
                        "thought": "",
                        "source": source,
                        "expected": expected,
                        "actual": actual,
                        "fixIdea": fix_idea,
                        "dodgeBottom": dodge_bottom,
                    })
                    if http_errors:
                        await page.evaluate(NET_PANEL_JS, http_errors[-8:])
                except Exception:
                    pass

                await page.wait_for_timeout(2800)
                shot = out_dir / f"bug_{len(bugs_added)+1:02d}.png"
                try:
                    await page.screenshot(path=str(shot))
                except Exception:
                    shot = None
                try:
                    await page.evaluate(CLEAR_OVERLAYS_JS)
                except Exception:
                    pass

                bug_id = f"BUG-{datetime.now().strftime('%m%d%H%M%S')}-{len(bugs_added)+1}"
                rec = {
                    "id": bug_id,
                    "title": title,
                    "level": level,
                    "url": cur_url,
                    "source": source,
                    "expected": expected,
                    "actual": actual,
                    "fix_idea": fix_idea,
                    "screenshot": str(shot) if shot else "",
                    "status": "OPEN",
                    "round": 0,
                    "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "history": [f"由魔改 browser-use 1.0 ({args.model}) 自主探索发现"],
                }
                bugs_added.append(rec)
                bug_memory.append({"title": title, "actual": actual, "url": cur_url})
                bugs_store.insert(0, rec)
                save_json(mem_file, bug_memory[-200:])
                save_json(BUGS_STORE, bugs_store[:200])
                print(f"  [BUG RECORDED] {bug_id}: {title}", flush=True)

                if args.auto_dispatch_url:
                    try:
                        dreq = urllib.request.Request(
                            args.auto_dispatch_url,
                            data=json.dumps({
                                "id": bug_id,
                                "fixer": args.fixer,
                                "repo_dir": args.repo_dir,
                                "model": args.model,
                                "username": args.username,
                                "password": args.password,
                            }, ensure_ascii=False).encode("utf-8"),
                            headers={"Content-Type": "application/json; charset=utf-8"},
                            method="POST",
                        )
                        with urllib.request.urlopen(dreq, timeout=8) as dr:
                            print(f"  [AutoLoop] Dispatched {bug_id} -> {args.fixer}: {dr.read().decode('utf-8', errors='replace')}", flush=True)
                    except Exception as de:
                        print(f"  [AutoLoop] Dispatch warning: {de}", flush=True)
                return f"已成功记录缺陷 {bug_id} 并完成红框截图与入表！请继续探索其他页面或控件。"

            known_titles = [b.get("title", "") for b in bug_memory[-35:]]
            time_note = (
                f"当前为限时 {args.duration_minutes:g} 分钟无限步探索模式，请持续切换左侧不同菜单深挖，不要过早结束。"
                if args.duration_minutes > 0
                else f"最多执行 {args.max_steps} 步。"
            )
            task = f"""你是一位顶级的 AI 平台自主测试总监（像乐队吉他手一样即兴 Solo）。当前浏览器已经完成登录并停留在 {page.url}。
探索目标：{args.goal}
节奏说明：{time_note}

【安全红线，严禁违反】
1. 严禁访问或试探 /login 页面，严禁输入 SQL 注入（' OR 1=1）或 XSS（<script>）等触发 WAF 封 IP 的攻击字符；边界测试只允许填无害普通字符/数字/负数（如 123_测试、-10、9999）。
2. 严禁删除已有业务数据或留下未清理的脏数据（测新建弹窗点取消即可）。
3. 以下缺陷之前已记录过，绝对不要重复报：{json.dumps(known_titles, ensure_ascii=False)}

【工作方法（极速模式）】
- **单步合并执行（提速关键）**：禁止把“查控件”和“点控件/填数据”拆成两步！请在一个 Python 代码块里一次性完成查控件 + 点击/填写 + 打印结果，减少无谓轮次；
- **每一步必写中文思考**：每次执行浏览器操作代码时，第一行务必用中文 `# 注释` 写出你此刻真实的观察、挑刺假设和下一步目的（例如：`# 发现下拉切换后联动字段未刷新，准备点击提交看是否缺少校验或二次确认弹窗`），这行思考会实时投射给观众看；
- 主动测试表单空提交、非法名称、超额数字、跨页面风格一致性（面包屑、按钮命名、弹窗大片空白、截断）；
- **重要工具调用说明**：`narrate_thought`、`get_f12_errors` 和 `report_bug` 是独立的函数工具（Function Tool Call），**不要写在 Python REPL 代码里调用**，请直接通过工具调用触发 `report_bug(...)`（它会自动在录像里画红框 + 四行中文诊断卡 + 截高清图 + 推企微表 + 进闭环工单池）！"""

            llm = ChatOpenAI(
                model=args.model,
                api_key=args.api_key,
                base_url=args.api_base.rstrip("/") + "/v1",
                temperature=0.3,
            )
            bu_browser = Browser(cdp_url=f"http://127.0.0.1:{cdp_port}", keep_alive=True)
            agent = Agent(
                task=task,
                llm=llm,
                browser=bu_browser,
                tools=tools,
                mode="default" if args.vision else "ultrafast",
                max_context_chars=28000,
                use_vision=bool(args.vision),
                highlight_actions=True,
                judge=False,
            )
            run_steps = 999 if args.duration_minutes > 0 else args.max_steps
            run_timeout = (args.duration_minutes * 60) if args.duration_minutes > 0 else 600
            await agent.run(max_steps=run_steps, timeout=run_timeout)
        except Exception as exc:
            crashed = True
            print(f"Explore error: {type(exc).__name__}: {exc}", flush=True)
        finally:
            try:
                bu_loop.python = orig_bu_python
                bu_loop.SYSTEM_PROMPT = orig_sys_prompt
            except Exception:
                pass
            try:
                await context.tracing.stop(path=str(out_dir / "trace.zip"))
            except Exception:
                pass
            await context.close()
            await pw_browser.close()

    if crashed and not bugs_added:
        shutil.rmtree(video_dir, ignore_errors=True)
    else:
        prune_videos()

    report = {
        "case": f"🔥 魔改 browser-use 1.0 ({args.model})",
        "bugs_added": bugs_added,
        "results": [{"step": i + 1, "title": b["title"], "status": "BUG_REPRODUCED"} for i, b in enumerate(bugs_added)],
        "http_errors_count": len(http_errors),
    }
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"=== Modded browser-use Done | bugs={len(bugs_added)} | out={out_dir.name} ===", flush=True)


async def run_verify(args):
    items = load_json(BUGS_STORE)
    bug = next((x for x in items if x.get("id") == args.bug_id), None)
    if not bug:
        print(f"Bug not found: {args.bug_id}", flush=True)
        sys.exit(2)

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = SKILL_ROOT / "runs" / f"{ts}-verify-{args.bug_id}"
    video_dir = out_dir / "video"
    video_dir.mkdir(parents=True, exist_ok=True)

    cdp_port = pick_free_port()
    fixed, evidence, remaining = False, "未返回结论", ""
    async with async_playwright() as pw:
        vp_w = int(os.environ.get("RPT_VIEWPORT_WIDTH", "1920"))
        vp_h = int(os.environ.get("RPT_VIEWPORT_HEIGHT", "1080"))
        launch_kw = {"headless": args.headless, "args": [f"--remote-debugging-port={cdp_port}", f"--window-size={vp_w},{vp_h}"]}
        if Path(EDGE_PATH).exists():
            launch_kw["executable_path"] = EDGE_PATH
        pw_browser = await pw.chromium.launch(**launch_kw)
        context = await pw_browser.new_context(
            viewport={"width": vp_w, "height": vp_h},
            ignore_https_errors=True,
            record_video_dir=str(video_dir),
            record_video_size={"width": vp_w, "height": vp_h},
        )
        await context.tracing.start(screenshots=True, snapshots=True, sources=False)
        page = await context.new_page()
        try:
            args.start_url = bug.get("url") or args.start_url
            if not await pre_login(page, args):
                sys.exit(1)
            try:
                await page.evaluate(HUD_JS, {
                    "badge": f"🔍 自动验收 {bug['id']}",
                    "badgeColor": "#2563eb",
                    "title": bug.get("title", ""),
                    "thought": f"修复说明：{args.fix_summary or '已完成修复'}（正在真机复测）",
                    "source": "", "expected": bug.get("expected", ""), "actual": "", "fixIdea": "", "dodgeBottom": False,
                })
            except Exception:
                pass
            task = f"""请严格复测下面这条缺陷是否已经彻底修复：
- 缺陷编号：{bug['id']}
- 标题：{bug['title']}
- 复现页面：{bug.get('url', '')}
- 判定依据：{bug.get('source', '')}
- 预期效果：{bug.get('expected', '')}
- 修复前实际现象：{bug.get('actual', '')}
- 修复 AI 说明：{args.fix_summary or '已完成修复'}
请真实操作验证并按 JSON Schema 输出 fixed(true/false) 和现场证据，严禁编造。"""
            llm = ChatOpenAI(model=args.model, api_key=args.api_key, base_url=args.api_base.rstrip("/") + "/v1", temperature=0.1)
            bu_browser = Browser(cdp_url=f"http://127.0.0.1:{cdp_port}", keep_alive=True)
            agent = Agent(task=task, llm=llm, browser=bu_browser, output_model_schema=VerifyResult, highlight_actions=True, judge=False)
            history = await agent.run(max_steps=15)
            raw = history.final_result()
            steps_taken = len(getattr(history, "history", []) or [])
            if not raw and steps_taken == 0:
                print("VERIFY_ABORTED: browser-use 未能执行任何步骤（通常为上游模型 API 503/限流），保持 VERIFYING 状态，不误打回工单。", flush=True)
                return
            fixed, evidence, remaining = False, str(raw or "未返回结论"), ""
            if raw:
                try:
                    vr = VerifyResult.model_validate_json(raw)
                    fixed, evidence, remaining = vr.fixed, vr.evidence, vr.remaining_issue
                except Exception:
                    pass
            # Anti-slacking hard guard inside browser-use verifier
            final_url = ""
            try:
                final_url = page.url or ""
            except Exception:
                pass
            orig_url_l = str(bug.get("url") or "").lower()
            steps_taken = len(getattr(history, "history", []) or [])
            if fixed:
                if ("/login" in final_url.lower() or "/signin" in final_url.lower()) and "/login" not in orig_url_l:
                    fixed = False
                    remaining = f"⛔ 自动门禁拦截：复测结束时仍停留在登录页（{final_url}），未进入目标业务页（{bug.get('url','')}）。"
                elif steps_taken < 2:
                    fixed = False
                    remaining = f"⛔ 自动门禁拦截：复测仅执行了 {steps_taken} 步，未真实操作验证目标功能。"
            verify_shot_path = out_dir / "verify_result.png"
            try:
                await page.evaluate(HUD_JS, {
                    "badge": f"{'✅ 验收通过' if fixed else '❌ 验收打回'} {bug['id']}",
                    "badgeColor": "#16a34a" if fixed else "#dc2626",
                    "title": bug.get("title", ""),
                    "thought": evidence[:220],
                    "source": "", "expected": "", "actual": remaining[:180] if not fixed else "", "fixIdea": "", "dodgeBottom": False,
                })
                await page.wait_for_timeout(2200)
                await page.screenshot(path=str(verify_shot_path))
            except Exception:
                pass
            print(f"VERDICT={'FIXED' if fixed else 'STILL_BROKEN'} | EVIDENCE={evidence}", flush=True)
            if args.callback_url:
                req = urllib.request.Request(
                    args.callback_url,
                    data=json.dumps({
                        "fixed": fixed,
                        "evidence": evidence,
                        "remaining_issue": remaining,
                        "verify_screenshot": str(verify_shot_path) if verify_shot_path.is_file() else "",
                        "verify_url": final_url,
                    }, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15) as r:
                    print("CALLBACK_RESP:", r.read().decode("utf-8", errors="replace"), flush=True)
        finally:
            try:
                await context.tracing.stop(path=str(out_dir / "trace.zip"))
            except Exception:
                pass
            await context.close()
            await pw_browser.close()

    prune_videos()
    report = {
        "case": f"{'✅ 验收通过' if fixed else '❌ 验收打回'} {bug['id']} · {bug.get('title','')[:28]}",
        "bug_id": bug["id"],
        "fixed": fixed,
        "evidence": evidence,
        "remaining_issue": remaining,
        "results": [{"step": 1, "title": bug.get("title", ""), "status": "PASS" if fixed else "FAIL"}],
    }
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["explore", "verify"], default="explore")
    ap.add_argument("--api-base", default=os.environ.get("QA_API_BASE", "https://api.openai.com"))
    ap.add_argument("--api-key", default=os.environ.get("QA_API_KEY") or os.environ.get("OPENAI_API_KEY", ""))
    ap.add_argument("--model", default=os.environ.get("QA_MODEL", "gpt-4o-mini"))
    ap.add_argument("--start-url", default="http://localhost:3000")
    ap.add_argument("--goal", default="自由探索平台找边界校验、弹窗空白、风格不一致、F12接口报错；自己新建的临时测试脏数据测完直接清理，严禁删除任何原有业务数据")
    ap.add_argument("--max-steps", type=int, default=50)
    ap.add_argument("--duration-minutes", type=float, default=0.0)
    ap.add_argument("--username", default="")
    ap.add_argument("--password", default="")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--vision", action="store_true")
    ap.add_argument("--bug-id", default="")
    ap.add_argument("--fix-summary", default="")
    ap.add_argument("--callback-url", default="")
    ap.add_argument("--auto-dispatch-url", default="")
    ap.add_argument("--fixer", default="dsh")
    ap.add_argument("--repo-dir", default=r"")
    args = ap.parse_args()
    if args.mode == "explore":
        asyncio.run(run_explore(args))
    else:
        asyncio.run(run_verify(args))


if __name__ == "__main__":
    main()
