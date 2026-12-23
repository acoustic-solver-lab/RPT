#!/usr/bin/env python3
"""
Autonomous Emergent QA Agent (emergent_agent.py)
True scriptless Observe -> Think -> Act -> Record -> Evolve loop:
  - Observes live DOM interactive elements, visible text, layout/CSS anomaly hints
    (truncation, giant blank modals, native file inputs), and F12 HTTP/Console errors.
  - Calls an OpenAI-compatible LLM (e.g. gpt-4o-mini / deepseek-chat)
    to improvise the single next action, form hypotheses, verify cross-page consistency,
    and report bugs with 4-line diagnosis cards (依据 / 预期 / 实际 / 改进建议).
  - Records a full .webm video with red boxes + live Chinese HUD + Playwright trace.zip.
  - Losslessly exports executed actions to cases/emergent-<ts>.json for 0-token replay.
  - Writes deduplicated tickets + screenshots directly into QuestPool (`memory/bugs_store.json`).
"""

import argparse
import base64
import difflib
import json
import os
import re
import struct
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from playwright.sync_api import sync_playwright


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
# Local QuestPool ticket persistence

HUD_JS = r"""
({ badge, badgeColor, title, thought, source, expected, actual, fixIdea }) => {
  if (!window.__qaEmergentHud__) {
    const host = document.createElement('div');
    host.id = '__qa_emergent_hud_host__';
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
    window.__qaEmergentHud__ = hud;
  }
  const rows = [];
  if (thought) rows.push(`<div style="color:#f0f9ff;font-size:12.5px;font-weight:500;margin-bottom:3px;">${thought}</div>`);
  if (source) rows.push(`<div style="color:#bae6fd;font-size:12px;"><b>📌 判定依据：</b>${source}</div>`);
  if (expected) rows.push(`<div style="color:#f8fafc;font-size:12px;"><b>✅ 预期效果：</b>${expected}</div>`);
  if (actual) rows.push(`<div style="color:#fecaca;font-size:12px;"><b>❌ 实际现象：</b>${actual}</div>`);
  if (fixIdea) rows.push(`<div style="color:#a7f3d0;font-size:12px;"><b>💡 改进建议：</b>${fixIdea}</div>`);
  window.__qaEmergentHud__.innerHTML = `
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:4px;">
      <span style="background:${badgeColor};color:#fff;padding:2px 8px;border-radius:6px;font-weight:700;font-size:11.5px;text-shadow:none;">${badge}</span>
      <strong style="font-size:13.5px;color:#ffffff;">${title}</strong>
    </div>
    ${rows.join('')}
  `;
}
"""

HIGHLIGHT_JS = r"""
({ el, label, color }) => {
  const old = document.getElementById('__qa_emergent_box__');
  if (old) old.remove();
  if (!el) return;
  try { el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' }); } catch (e) {}
  const c = color || '#ef4444';
  const rect = el.getBoundingClientRect();
  const hudHost = document.getElementById('__qa_emergent_hud_host__');
  if (hudHost) {
    if (rect.top < window.innerHeight * 0.45) {
      Object.assign(hudHost.style, { top: 'auto', bottom: '64px', left: 'auto', right: '16px', transform: 'none' });
    } else {
      Object.assign(hudHost.style, { top: '8px', bottom: 'auto', left: '50%', right: 'auto', transform: 'translateX(-50%)' });
    }
  }
  const box = document.createElement('div');
  box.id = '__qa_emergent_box__';
  Object.assign(box.style, {
    position: 'fixed',
    left: Math.max(0, rect.left - 4) + 'px',
    top: Math.max(0, rect.top - 4) + 'px',
    width: (rect.width + 8) + 'px',
    height: (rect.height + 8) + 'px',
    border: `3px solid ${c}`,
    borderRadius: '6px',
    boxShadow: `0 0 0 3px rgba(239,68,68,0.28), 0 0 16px ${c}`,
    zIndex: '2147483646',
    pointerEvents: 'none',
  });
  if (label) {
    const tag = document.createElement('div');
    tag.textContent = label;
    Object.assign(tag.style, {
      position: 'absolute',
      left: '0px',
      top: rect.top > 42 ? '-34px' : (rect.height + 10) + 'px',
      background: c,
      color: '#fff',
      padding: '4px 10px',
      borderRadius: '6px',
      fontSize: '12px',
      fontWeight: '700',
      fontFamily: 'Microsoft YaHei, Segoe UI, sans-serif',
      whiteSpace: 'nowrap',
      maxWidth: '540px',
      overflow: 'hidden',
      textOverflow: 'ellipsis',
      boxShadow: '0 4px 12px rgba(0,0,0,0.32)',
    });
    box.appendChild(tag);
  }
  document.documentElement.appendChild(box);
}
"""

OBSERVE_JS = r"""
() => {
  const vw = window.innerWidth, vh = window.innerHeight;
  // Detect topmost visible modal/drawer/dialog so we focus ONLY on it instead of background buttons!
  let activeRoot = document;
  let activeModalTitle = '';
  const modalCandidates = Array.from(document.querySelectorAll('.ant-modal-content, .ant-drawer-open .ant-drawer-content, [role="dialog"], .modal-content, .fixed.inset-0 > div'));
  for (let i = modalCandidates.length - 1; i >= 0; i--) {
    const m = modalCandidates[i];
    const r = m.getBoundingClientRect();
    const st = getComputedStyle(m);
    if (r.width > 200 && r.height > 120 && st.display !== 'none' && st.visibility !== 'hidden' && Number(st.opacity) > 0 && r.left < vw && r.right > 0) {
      activeRoot = m;
      const h = m.querySelector('h1, h2, h3, h4, .ant-modal-title, .ant-drawer-title');
      activeModalTitle = (h ? h.innerText : m.innerText.split('\n')[0] || '').trim().slice(0, 50);
      break;
    }
  }

  document.querySelectorAll('[data-qa-eid]').forEach(e => e.removeAttribute('data-qa-eid'));
  const elements = [];
  const selectors = 'button, a[href], input, textarea, select, [role="button"], [role="tab"], .ant-select-selector';
  let idx = 0;
  for (const el of activeRoot.querySelectorAll(selectors)) {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    if (r.right < 0 || r.left > vw || r.bottom < 0 || r.top > vh) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) === 0) continue;
    el.setAttribute('data-qa-eid', String(idx));
    const tag = el.tagName.toLowerCase();
    const text = (el.innerText || el.value || el.getAttribute('placeholder') || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    elements.push({
      id: idx,
      tag,
      type: el.getAttribute('type') || '',
      text,
      placeholder: (el.getAttribute('placeholder') || '').slice(0, 40),
      disabled: !!el.disabled,
    });
    idx++;
    if (idx >= 55) break;
  }

  // Automatic layout & UX anomaly detectors
  const anomalies = [];
  for (const el of document.querySelectorAll('.ant-modal-content')) {
    const r = el.getBoundingClientRect();
    if (r.width > 100 && r.height > 100) {
      let maxChildBottom = r.top;
      for (const ch of el.querySelectorAll('button, input, p, .ant-modal-footer, .ant-form')) {
        const cr = ch.getBoundingClientRect();
        if (cr.height > 0 && cr.bottom > maxChildBottom) maxChildBottom = cr.bottom;
      }
      const gap = Math.round(r.bottom - maxChildBottom);
      if (gap > 160) anomalies.push(`Modal弹窗底部存在异常空白约 ${gap}px`);
    }
  }
  for (const el of document.querySelectorAll('input[type="file"]')) {
    const r = el.getBoundingClientRect();
    if (r.width > 20 && r.height > 10) anomalies.push('发现原生浏览器 <input type="file"> 未统一样式');
  }
  const truncated = [];
  for (const el of (activeRoot === document ? document : activeRoot).querySelectorAll('div, span, td, p')) {
    if (el.children.length > 0) continue;
    const r = el.getBoundingClientRect();
    if (r.width > 30 && r.height > 10 && r.top >= 0 && r.bottom <= vh && el.scrollWidth > el.clientWidth + 4) {
      const t = (el.innerText || '').trim();
      if (t.length >= 6 && t.length <= 60) truncated.push(t);
      if (truncated.length >= 4) break;
    }
  }
  if (truncated.length) anomalies.push('检测到文字溢出截断: ' + truncated.join(' | '));

  const textSrc = activeRoot === document ? (document.body ? document.body.innerText : '') : activeRoot.innerText;
  const visibleText = (activeModalTitle ? `[当前已打开弹窗: ${activeModalTitle}]\n` : '') + textSrc.replace(/\n{2,}/g, '\n').slice(0, 2000);
  return { url: location.href, title: document.title, activeModal: activeModalTitle, elements, anomalies, visibleText };
}
"""

SYSTEM_PROMPT = """你是一位经验极其丰富的「AI 平台自主涌现测试专家（像乐队吉他手一样即兴 Solo）」。
你的任务是：在没有预设脚本的情况下，自主操作浏览器探索目标 Web 平台，主动提出挑刺假设、验证边界输入、核查跨页面风格一致性、捕捉 F12 报错和排版异常，并且绝不留下脏数据（不真正提交破坏性删除，测试表单报错后记得取消/不建垃圾资源）。

每次你会收到当前页面 URL、可见文字、带编号的可交互控件列表 `elements`、自动检测到的排版/DOM 异常线索 `anomalies`、F12 报错 `http_errors/console_errors`，以及你的历史步骤和已报 bug。
你必须严格输出**单个 JSON 对象**（不要 Markdown 代码块包裹，不要额外文字），格式如下：
{
  "thought": "用简明大白话说出你当前的观察、即兴想法和下一步挑刺假设（30~80字）",
  "action": "click | fill | scroll | goto | back | note_bug | finish",
  "target_id": null,
  "value": "仅 fill 时填写，或 scroll 时填 down/up/left/right",
  "url": "仅 goto 时填写完整 URL",
  "bug": {
    "title": "仅 note_bug 时填写：简短缺陷标题",
    "level": "严重缺陷 | 功能不一致 | 界面与文案",
    "source": "判定依据（如平台一致性规范、表单校验规范或具体场景要求）",
    "expected": "预期效果",
    "actual": "实际现象",
    "fix_idea": "具体改进建议"
  }
}

规则：
1. 【安全红线，绝对禁止】：
   - 严禁在登录页（`/login`）反复试探提交错误密码，防止触发账号锁定或封 IP；
   - 严禁输入 SQL 注入（如 `' OR 1=1`、`UNION SELECT`）、XSS（如 `<script>`）等会触发 WAF/安全设备封 IP 的攻击性字符；边界测试只允许用无害的中文、数字开头、超长普通字母或负数（如 `123_测试`、`-10`、`9999`）；
   - 严禁删除已有业务数据、修改管理员密码或执行不可逆的破坏性操作。
2. 发现真问题（例如 HTTP 400/405/500、非法输入不拦截、弹窗大片空白、文字截断、面包屑/文案矛盾、原生难看控件、风格割裂）时，优先用 `note_bug` 标红记录（同个问题不要重复报）。**重要**：`note_bug` 时，只有缺陷确实落在某个具体控件上才填对应的 `target_id`；如果是页面级、浏览器标签页标题或后台接口类问题，必须填 `"target_id": null`，严禁随便填 `0` 导致乱框第一个按钮！
3. 每次只做 1 步，善用 `scroll` 滚动页面或下拉框，善用 `fill` 测无害边界值，善用 `goto`/`click` 跨页面交叉验证。
4. 探索充分或达到步数上限前，输出 `action: "finish"` 收尾。"""


def call_llm(api_base: str, api_key: str, model: str, user_prompt: str) -> dict:
    url = api_base.rstrip("/") + "/v1/chat/completions"
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.4,
        "max_tokens": 16000,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        res = json.loads(resp.read().decode("utf-8", errors="replace"))
    content = res["choices"][0]["message"]["content"]
    # Strip markdown fences or thinking tags if any
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
    m = re.search(r"\{.*\}", content, flags=re.S)
    if not m:
        raise ValueError(f"LLM did not return JSON: {content[:200]}")
    return json.loads(m.group(0))


def _site_key(url: str) -> str:
    p = urllib.parse.urlparse(url)
    return re.sub(r"[^a-zA-Z0-9._-]", "_", p.netloc or "default")


def load_bug_memory(site_key: str) -> list:
    mem_file = SKILL_ROOT / "memory" / f"{site_key}_bugs.json"
    if mem_file.exists():
        try:
            return json.loads(mem_file.read_text(encoding="utf-8"))
        except Exception:
            return []
    return []


def save_bug_memory(site_key: str, entries: list):
    mem_dir = SKILL_ROOT / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    mem_file = mem_dir / f"{site_key}_bugs.json"
    mem_file.write_text(json.dumps(entries[-200:], ensure_ascii=False, indent=2), encoding="utf-8")


def is_duplicate_bug(bug: dict, page_url: str, known_bugs: list) -> str:
    """Return matching existing bug title if duplicate, else empty string."""
    new_title = (bug.get("title") or "").strip()
    new_sig = (new_title + " " + (bug.get("actual") or "")).strip().lower()
    new_path = urllib.parse.urlparse(page_url).path
    for old in known_bugs:
        old_title = (old.get("title") or "").strip()
        old_sig = (old_title + " " + (old.get("actual") or "")).strip().lower()
        old_path = urllib.parse.urlparse(old.get("url") or "").path
        r_title = difflib.SequenceMatcher(None, new_title.lower(), old_title.lower()).ratio()
        r_sig = difflib.SequenceMatcher(None, new_sig, old_sig).ratio()
        if r_title >= 0.62 or r_sig >= 0.58 or (new_path == old_path and r_title >= 0.48):
            return old_title
    return ""


def run_emergent(args):
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    site_key = _site_key(args.start_url)
    bug_memory = load_bug_memory(site_key)
    out_dir = SKILL_ROOT / "runs" / f"{ts}-emergent-{args.model.replace('/', '_')}"
    video_dir = out_dir / "video"
    video_dir.mkdir(parents=True, exist_ok=True)
    case_file = SKILL_ROOT / "cases" / f"emergent-{ts}.json"

    recorded_steps = [
        {"action": "goto", "title": "打开自主涌现起点页", "url": args.start_url, "expect": args.goal},
        {"action": "ensure_login", "title": "自动登录测试账号", "expect": "确保已登录"},
        {"action": "goto", "title": "回到起点页", "url": args.start_url, "expect": args.goal},
    ]
    history = []
    bugs_found = []
    http_errors = []
    console_errors = []

    print(f"=== Emergent QA Agent Started | model={args.model} | max_steps={args.max_steps} ===", flush=True)
    print(f"Start URL: {args.start_url}", flush=True)
    print(f"Goal: {args.goal}", flush=True)

    with sync_playwright() as p:
        vp_w = int(os.environ.get("RPT_VIEWPORT_WIDTH", "1920"))
        vp_h = int(os.environ.get("RPT_VIEWPORT_HEIGHT", "1080"))
        launch_kw = {"headless": args.headless, "slow_mo": 400 if not args.headless else 0, "args": [f"--window-size={vp_w},{vp_h}"]}
        try:
            browser = p.chromium.launch(channel="msedge", **launch_kw)
        except Exception:
            browser = p.chromium.launch(**launch_kw)
        context = browser.new_context(
            viewport={"width": vp_w, "height": vp_h},
            ignore_https_errors=True,
            record_video_dir=str(video_dir),
            record_video_size={"width": vp_w, "height": vp_h},
        )
        context.tracing.start(screenshots=True, snapshots=True, sources=False)
        page = context.new_page()
        page.on("response", lambda r: http_errors.append({"status": r.status, "method": r.request.method, "url": r.url}) if r.status >= 400 else None)
        page.on("console", lambda m: console_errors.append(m.text[:160]) if m.type == "error" else None)

        try:
            page.goto(args.start_url, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(1200)
            if "/login" in page.url:
                if args.username and args.password:
                    page.locator("input[type='text'], input[placeholder*='用户名'], input[placeholder*='账号']").first.fill(args.username)
                    page.locator("input[type='password']").first.fill(args.password)
                    page.get_by_role("button", name=re.compile("登.*录")).first.click()
                    try:
                        page.wait_for_url(lambda u: "/login" not in u, timeout=10000)
                    except Exception:
                        pass
                if "/login" in page.url and not args.headless:
                    page.evaluate(HUD_JS, {
                        "badge": "🔑 等待登录",
                        "badgeColor": "#d97706",
                        "title": "请直接在浏览器里完成登录（60秒内）",
                        "thought": "账号密码未填或与当前平台不匹配，你手动登录成功后我会自动接管继续自主探索！",
                        "source": "", "expected": "", "actual": "", "fixIdea": ""
                    })
                    try:
                        page.wait_for_url(lambda u: "/login" not in u, timeout=60000)
                    except Exception:
                        pass
                page.wait_for_timeout(1000)
                if "/login" in page.url:
                    print("Still on /login — aborting safely to avoid login lockout or IP ban.", flush=True)
                    page.evaluate(HUD_JS, {
                        "badge": "🛑 安全退出",
                        "badgeColor": "#dc2626",
                        "title": "未完成登录，已自动停止（防止在登录页试错导致锁号/封IP）",
                        "thought": "请在控制台填入该平台的正确账号密码，或留空后在 60 秒内手动登录。",
                        "source": "", "expected": "", "actual": "", "fixIdea": ""
                    })
                    page.wait_for_timeout(2500)
                    return
                # Only navigate back to start_url if start_url is NOT itself a /login URL!
                if "/login" not in args.start_url:
                    page.goto(args.start_url, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(1200)

            deadline = (time.time() + args.duration_minutes * 60) if args.duration_minutes > 0 else None
            step_idx = 0
            while True:
                step_idx += 1
                if deadline is not None:
                    rem_sec = int(deadline - time.time())
                    if rem_sec <= 0:
                        print(f"Duration limit ({args.duration_minutes}m) reached — finishing cleanly.", flush=True)
                        page.evaluate(HUD_JS, {
                            "badge": "⏱ 计时结束",
                            "badgeColor": "#0f766e",
                            "title": f"限时 {args.duration_minutes} 分钟探索完成，共跑 {step_idx-1} 步，发现 {len(bugs_found)} 个缺陷",
                            "thought": "已自动保存视频、时间轴与可复放日志。",
                            "source": "", "expected": "", "actual": "", "fixIdea": ""
                        })
                        page.wait_for_timeout(2000)
                        break
                    step_label = f"第 {step_idx} 步（剩余 {rem_sec//60:02d}:{rem_sec%60:02d}）"
                    hud_badge = f"🧠 涌现 #{step_idx} · 剩 {rem_sec//60:02d}:{rem_sec%60:02d}"
                else:
                    if step_idx > args.max_steps:
                        break
                    step_label = f"{step_idx}/{args.max_steps}"
                    hud_badge = f"🧠 自主涌现 #{step_idx}"

                if "/login" in page.url:
                    print("Redirected to /login during exploration — stopping safely.", flush=True)
                    break
                err_h0, err_c0 = len(http_errors), len(console_errors)
                obs = page.evaluate(OBSERVE_JS)
                goal_text = args.goal
                if deadline is not None and (deadline - time.time()) > 45:
                    goal_text += "（当前为限时无限步持续探索模式，时间未到不要提前输出 finish，当前页测完请主动切换左侧菜单探索其他未测模块！）"
                prompt = json.dumps({
                    "goal": goal_text,
                    "step": step_label,
                    "current_url": obs["url"],
                    "page_title": obs["title"],
                    "active_modal": obs.get("activeModal", ""),
                    "layout_anomalies": obs["anomalies"],
                    "recent_http_errors": http_errors[-8:],
                    "recent_console_errors": console_errors[-5:],
                    "elements": obs["elements"],
                    "visible_text": obs["visibleText"][:1500],
                    "history": history[-12:],
                    "bugs_already_reported": [b["title"] for b in (bug_memory[-40:] + bugs_found)],
                }, ensure_ascii=False)

                try:
                    decision = call_llm(args.api_base, args.api_key, args.model, prompt)
                except Exception as le:
                    print(f"[Step {step_idx}] LLM error: {le}", flush=True)
                    if deadline is not None and time.time() < deadline:
                        page.wait_for_timeout(3000)
                        continue
                    break

                act = decision.get("action", "finish")
                thought = decision.get("thought", "")
                print(f"[{step_label}] ({act}) {thought}", flush=True)

                if act == "finish":
                    if deadline is not None and (deadline - time.time()) > 30:
                        # Keep exploring other pages if time remains
                        history.append(f"#{step_idx} model tried finish early; continuing exploration")
                        continue
                    page.evaluate(HUD_JS, {
                        "badge": "🧠 涌现探索完成",
                        "badgeColor": "#0f766e",
                        "title": f"共自主探索 {step_idx-1} 步，发现 {len(bugs_found)} 个缺陷",
                        "thought": thought,
                        "source": "", "expected": "", "actual": "", "fixIdea": ""
                    })
                    page.wait_for_timeout(2000)
                    break

                page.evaluate(HUD_JS, {
                    "badge": hud_badge,
                    "badgeColor": "#7c3aed",
                    "title": f"动作：{act}",
                    "thought": thought,
                    "source": "", "expected": "", "actual": "", "fixIdea": ""
                })

                try:
                    if act == "goto":
                        u = decision["url"]
                        page.goto(u, wait_until="domcontentloaded", timeout=20000)
                        page.wait_for_timeout(1200)
                        recorded_steps.append({"action": "goto", "title": thought[:40], "url": u, "expect": thought})
                        history.append(f"#{step_idx} goto {u}: {thought}")

                    elif act == "back":
                        page.go_back(wait_until="domcontentloaded", timeout=15000)
                        page.wait_for_timeout(1000)
                        history.append(f"#{step_idx} back: {thought}")

                    elif act == "scroll":
                        direction = str(decision.get("value", "down")).lower()
                        dx, dy = {"down": (0, 480), "up": (0, -480), "right": (400, 0), "left": (-400, 0)}.get(direction, (0, 480))
                        if decision.get("target_id") is not None:
                            try:
                                tid = str(decision["target_id"])
                                page.locator(f"[data-qa-eid='{tid}']").first.evaluate("(el, [dx, dy]) => { el.scrollBy(dx, dy); }", [dx, dy])
                            except Exception:
                                page.mouse.wheel(dx, dy)
                        else:
                            page.mouse.wheel(dx, dy)
                        page.wait_for_timeout(700)
                        history.append(f"#{step_idx} scroll {direction}: {thought}")

                    elif act in ("click", "fill"):
                        tid = str(decision.get("target_id", 0))
                        loc = page.locator(f"[data-qa-eid='{tid}']").first
                        el_info = next((e for e in obs["elements"] if str(e["id"]) == tid), {})
                        el_handle = loc.element_handle(timeout=6000)
                        page.evaluate(HIGHLIGHT_JS, {"el": el_handle, "label": f"🧠 {thought[:45]}", "color": "#7c3aed"})
                        page.wait_for_timeout(800)
                        if act == "click":
                            loc.click(timeout=10000)
                            page.wait_for_timeout(1000)
                            if el_info.get("text"):
                                recorded_steps.append({"action": "click", "title": thought[:40], "locator": {"text": el_info["text"], "first": True}, "expect": thought})
                            history.append(f"#{step_idx} click [{tid}] '{el_info.get('text','')}': {thought}")
                        else:
                            val = str(decision.get("value", ""))
                            loc.click(timeout=8000)
                            loc.fill(val, timeout=8000)
                            loc.dispatch_event("input")
                            loc.dispatch_event("change")
                            loc.blur()
                            page.wait_for_timeout(700)
                            if el_info.get("placeholder"):
                                recorded_steps.append({"action": "fill", "title": thought[:40], "locator": {"placeholder": el_info["placeholder"], "first": True}, "value": val, "expect": thought})
                            history.append(f"#{step_idx} fill [{tid}]='{val}': {thought}")

                    elif act == "note_bug":
                        bug = decision.get("bug", {})
                        title = bug.get("title", "发现新缺陷")
                        dup = is_duplicate_bug(bug, page.url, bug_memory + bugs_found)
                        if dup:
                            print(f"  -> Skipped duplicate bug '{title}' (already recorded as '{dup}')", flush=True)
                            history.append(f"#{step_idx} 跳过重复缺陷「{title}」（已记录过「{dup}」），请换其他控件或未测菜单继续深挖新问题")
                            continue
                        page.evaluate(HUD_JS, {
                            "badge": "🚨 涌现抓到缺陷",
                            "badgeColor": "#dc2626",
                            "title": title,
                            "thought": "",
                            "source": bug.get("source", ""),
                            "expected": bug.get("expected", ""),
                            "actual": bug.get("actual", thought),
                            "fixIdea": bug.get("fix_idea", ""),
                        })
                        if decision.get("target_id") is not None:
                            try:
                                loc = page.locator(f"[data-qa-eid='{decision['target_id']}']").first
                                page.evaluate(HIGHLIGHT_JS, {"el": loc.element_handle(timeout=3000), "label": f"🚨 {title}", "color": "#dc2626"})
                            except Exception:
                                pass
                        page.wait_for_timeout(2800)
                        shot = out_dir / f"bug_{len(bugs_found)+1:02d}.png"
                        page.screenshot(path=str(shot))
                        entry = {**bug, "url": page.url, "screenshot": shot.name}
                        bugs_found.append(entry)
                        bug_memory.append({"title": title, "actual": bug.get("actual", ""), "url": page.url})
                        save_bug_memory(site_key, bug_memory)
                        # Also register into shared closed-loop ticket store
                        store_p = SKILL_ROOT / "memory" / "bugs_store.json"
                        store_items = json.loads(store_p.read_text(encoding="utf-8")) if store_p.exists() else []
                        bug_id = f"BUG-{datetime.now().strftime('%m%d%H%M%S')}-{len(bugs_found)}"
                        store_items.insert(0, {
                            "id": bug_id,
                            "title": title,
                            "level": bug.get("level", "功能不一致"),
                            "url": page.url,
                            "source": bug.get("source", ""),
                            "expected": bug.get("expected", ""),
                            "actual": bug.get("actual", ""),
                            "fix_idea": bug.get("fix_idea", ""),
                            "screenshot": str(shot),
                            "status": "OPEN",
                            "round": 0,
                            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "history": [f"由自研涌现引擎 ({args.model}) 发现"],
                        })
                        store_p.parent.mkdir(parents=True, exist_ok=True)
                        store_p.write_text(json.dumps(store_items[:200], ensure_ascii=False, indent=2), encoding="utf-8")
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
                                    print(f"  -> [AutoLoop] Dispatched {bug_id} -> {args.fixer}: {dr.read().decode('utf-8', errors='replace')}", flush=True)
                            except Exception as de:
                                print(f"  -> [AutoLoop] Dispatch warning: {de}", flush=True)
                        recorded_steps.append({"action": "screenshot", "title": f"【缺陷】{title}", "filename": shot.name, "expect": bug.get("actual", "")})
                        history.append(f"#{step_idx} note_bug '{title}'")
                except Exception as ae:
                    print(f"  -> Action warning: {ae}", flush=True)
                    history.append(f"#{step_idx} {act} failed: {str(ae)[:80]}")
        finally:
            context.tracing.stop(path=str(out_dir / "trace.zip"))
            browser.close()

    parsed_start = urllib.parse.urlparse(args.start_url)
    base_origin = f"{parsed_start.scheme}://{parsed_start.netloc}" if parsed_start.scheme and parsed_start.netloc else args.start_url
    case_doc = {
        "name": f"AI 自主涌现探索 ({args.model} · {ts})",
        "base_url": base_origin,
        "auth": {"username": args.username, "password": args.password},
        "bugs_discovered": bugs_found,
        "steps": recorded_steps,
    }
    case_file.write_text(json.dumps(case_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    report = {
        "case": case_doc["name"],
        "model": args.model,
        "goal": args.goal,
        "bugs_found": bugs_found,
        "results": [{"step": i + 1, "title": b["title"], "status": "BUG_REPRODUCED"} for i, b in enumerate(bugs_found)],
        "case_file": str(case_file),
    }
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"=== Emergent Run Done! Bugs={len(bugs_found)} | Case={case_file.name} ===", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api-base", default=os.environ.get("QA_API_BASE", "https://api.openai.com"))
    ap.add_argument("--api-key", default=os.environ.get("QA_API_KEY") or os.environ.get("OPENAI_API_KEY", ""))
    ap.add_argument("--model", default=os.environ.get("QA_MODEL", "gpt-4o-mini"))
    ap.add_argument("--start-url", default="http://localhost:3000")
    ap.add_argument("--goal", default="像资深测试总监一样自由探索平台，寻找边界校验漏洞、界面截断与空白、风格不一致、F12 接口报错，不留下脏数据")
    ap.add_argument("--max-steps", type=int, default=50)
    ap.add_argument("--duration-minutes", type=float, default=0.0, help=">0 enables unlimited steps until time runs out")
    ap.add_argument("--username", default="")
    ap.add_argument("--password", default="")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--auto-dispatch-url", default="")
    ap.add_argument("--fixer", default="dsh")
    ap.add_argument("--repo-dir", default=r"")
    args = ap.parse_args()
    run_emergent(args)


if __name__ == "__main__":
    main()
