#!/usr/bin/env python3
"""
Emergent QA Visual Replay Engine (emergent-qa-loop)
Replays structured JSON action logs in a visible (headed) Edge/Chrome browser
with live HUD step narration, red-box element highlighting, async state waiting,
bug verification checks, and Playwright trace.zip recording.
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

HUD_JS = r"""
({ stepText, detail, badge, badgeColor, source, expected, actual, fixIdea }) => {
  if (!window.__qaReplayHudRoot__) {
    const host = document.createElement('div');
    host.id = '__qa_replay_hud_host__';
    Object.assign(host.style, {
      position: 'fixed',
      top: '10px',
      left: '50%',
      transform: 'translateX(-50%)',
      zIndex: '2147483647',
      pointerEvents: 'none',
    });
    const shadow = host.attachShadow({ mode: 'closed' });
    const hud = document.createElement('div');
    Object.assign(hud.style, {
      background: 'rgba(255, 255, 255, 0.76)',
      backdropFilter: 'blur(10px) saturate(140%)',
      WebkitBackdropFilter: 'blur(10px) saturate(140%)',
      color: '#0f172a',
      padding: '7px 12px',
      borderRadius: '9px',
      fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif',
      fontSize: '12px',
      lineHeight: '1.45',
      maxWidth: '390px',
      boxShadow: '0 8px 24px rgba(15, 23, 42, 0.14)',
      border: '1px solid rgba(148, 163, 184, 0.48)',
      borderLeft: '3.5px solid #2563eb',
      pointerEvents: 'none',
    });
    shadow.appendChild(hud);
    document.documentElement.appendChild(host);
    window.__qaReplayHudRoot__ = hud;
  }
  const rows = [];
  if (source) rows.push(`<div style="color:#0369a1;font-size:12px;"><b>📌 判定依据：</b>${source}</div>`);
  if (expected) rows.push(`<div style="color:#166534;font-size:12px;"><b>✅ 预期效果：</b>${expected}</div>`);
  if (actual) rows.push(`<div style="color:#b91c1c;font-size:12px;"><b>❌ 实际现象：</b>${actual}</div>`);
  if (fixIdea) rows.push(`<div style="color:#0f766e;font-size:12px;margin-top:2px;"><b>💡 改进建议：</b>${fixIdea}</div>`);
  if (!rows.length && detail) rows.push(`<div style="color:#475569;font-size:12.5px;font-weight:500;">${detail}</div>`);
  window.__qaReplayHudRoot__.style.borderLeftColor = badgeColor || '#2563eb';
  window.__qaReplayHudRoot__.innerHTML = `
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:${rows.length ? '4px' : '0'};">
      <span style="background:${badgeColor};color:#fff;padding:2px 8px;border-radius:6px;font-weight:700;font-size:11.5px;flex-shrink:0;">${badge}</span>
      <strong style="font-size:14px;color:#0f172a;">${stepText}</strong>
    </div>
    ${rows.join('')}
  `;
}
"""

HIGHLIGHT_JS = r"""
({ el, label, color }) => {
  if (!el) return;
  const old = document.getElementById('__qa_replay_box__');
  if (old) old.remove();
  try { el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' }); } catch (e) {}
  const c = color || '#ef4444';
  const rect = el.getBoundingClientRect();
  // Place HUD in open side margin beside the red box first (right -> left -> above -> below) so it doesn't cover content
  const hudHost = document.getElementById('__qa_replay_hud_host__');
  let hudPlacedAbove = false;
  if (hudHost) {
    const hr = hudHost.getBoundingClientRect();
    const hw = hr.width || 320;
    const hh = hr.height || 64;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    let left, top;
    if (vw - rect.right >= hw + 26) {
      left = rect.right + 16;
      top = Math.max(12, Math.min(vh - hh - 12, rect.top + rect.height / 2 - hh / 2));
    } else if (rect.left >= hw + 26) {
      left = rect.left - hw - 16;
      top = Math.max(12, Math.min(vh - hh - 12, rect.top + rect.height / 2 - hh / 2));
    } else if (rect.top >= hh + 20) {
      left = Math.max(12, Math.min(vw - hw - 12, rect.left + rect.width / 2 - hw / 2));
      top = rect.top - hh - 16;
      hudPlacedAbove = true;
    } else if (vh - rect.bottom >= hh + 20) {
      left = Math.max(12, Math.min(vw - hw - 12, rect.left + rect.width / 2 - hw / 2));
      top = rect.bottom + 16;
    } else {
      left = Math.max(12, vw - hw - 16);
      top = 12;
    }
    Object.assign(hudHost.style, { top: Math.round(top) + 'px', bottom: 'auto', left: Math.round(left) + 'px', right: 'auto', transform: 'none' });
  }
  const box = document.createElement('div');
  box.id = '__qa_replay_box__';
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
    transition: 'all 0.15s ease'
  });
  if (label) {
    const tag = document.createElement('div');
    tag.textContent = label;
    const alignRight = (rect.left + 320 > window.innerWidth);
    Object.assign(tag.style, {
      position: 'absolute',
      left: alignRight ? 'auto' : '0px',
      right: alignRight ? '0px' : 'auto',
      top: hudPlacedAbove ? (rect.height + 10) + 'px' : (rect.top > 46 ? '-34px' : (rect.height + 10) + 'px'),
      background: c,
      color: '#ffffff',
      padding: '4px 10px',
      borderRadius: '6px',
      fontSize: '12.5px',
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
}
"""

CLEAR_HIGHLIGHT_JS = r"""
() => {
  const old = document.getElementById('__qa_replay_box__');
  if (old) old.remove();
  const net = document.getElementById('__qa_replay_net_panel__');
  if (net) net.remove();
}
"""

NET_PANEL_JS = r"""
(errs) => {
  const old = document.getElementById('__qa_replay_net_panel__');
  if (old) old.remove();
  const panel = document.createElement('div');
  panel.id = '__qa_replay_net_panel__';
  Object.assign(panel.style, {
    position: 'fixed',
    top: '126px',
    right: '14px',
    width: '470px',
    maxHeight: '520px',
    overflow: 'auto',
    background: 'rgba(15, 23, 42, 0.96)',
    color: '#f8fafc',
    border: '2px solid #ef4444',
    borderRadius: '10px',
    padding: '10px 12px',
    zIndex: '2147483645',
    fontFamily: 'Consolas, Microsoft YaHei, monospace',
    fontSize: '12px',
    boxShadow: '0 10px 28px rgba(0,0,0,0.45)',
    pointerEvents: 'none',
  });
  const rows = errs.slice(0, 10).map(e => `
    <div style="display:flex;gap:8px;align-items:flex-start;padding:5px 0;border-bottom:1px solid rgba(148,163,184,0.2);">
      <span style="background:#dc2626;color:#fff;padding:1px 6px;border-radius:4px;font-weight:700;flex-shrink:0;">${e.status}</span>
      <span style="color:#fbbf24;font-weight:700;flex-shrink:0;">${e.method}</span>
      <span style="color:#fca5a5;word-break:break-all;">${e.url.replace(/^https?:\/\/[^/]+/, '')}</span>
    </div>
  `).join('');
  panel.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;padding-bottom:6px;border-bottom:1px solid rgba(239,68,68,0.4);">
      <strong style="color:#f87171;">🔴 F12 Network 实时捕获异常请求（共 ${errs.length} 条）</strong>
    </div>
    ${rows}
  `;
  document.documentElement.appendChild(panel);
}
"""


def interpolate(obj, ctx):
    if isinstance(obj, str):
        def repl(m):
            return str(ctx.get(m.group(1), m.group(0)))
        return re.sub(r"\{\{(\w+)\}\}", repl, obj)
    if isinstance(obj, list):
        return [interpolate(x, ctx) for x in obj]
    if isinstance(obj, dict):
        return {k: interpolate(v, ctx) for k, v in obj.items()}
    return obj


_TEMP_ATTR_RE = re.compile(
    r"\[\s*data-(?:rpt|tmp|temp|agent|solo|qa-tmp)[a-zA-Z0-9_-]*(?:\s*[\^*$|~]?=\s*(?:\"[^\"]*\"|'[^']*'|[^\]]*))?\s*\]"
)


def _locate_css_with_fallback(scope, css: str):
    """Strip ephemeral AI-injected DOM attributes (e.g. [data-rpt=spec]) when absent on replay."""
    raw = str(css or "").strip()
    if not raw or not _TEMP_ATTR_RE.search(raw):
        return scope.locator(raw)
    try:
        if scope.locator(raw).count() > 0:
            return scope.locator(raw)
    except Exception:
        pass
    cleaned = _TEMP_ATTR_RE.sub("", raw).strip()
    if cleaned and cleaned != raw:
        print(f"    [fallback] stripped ephemeral attr: {raw!r} -> {cleaned!r}", flush=True)
        return scope.locator(cleaned).first
    return scope.locator(raw)


def resolve_locator(page, loc_spec):
    """Resolve semantic locator dict into a Playwright Locator."""
    if isinstance(loc_spec, str):
        return _locate_css_with_fallback(page, loc_spec)
    scope = page
    if loc_spec.get("within"):
        scope = resolve_locator(page, loc_spec["within"])

    if "role" in loc_spec:
        kwargs = {}
        if "name" in loc_spec:
            kwargs["name"] = loc_spec["name"]
        if "exact" in loc_spec:
            kwargs["exact"] = bool(loc_spec["exact"])
        loc = scope.get_by_role(loc_spec["role"], **kwargs)
    elif "label" in loc_spec:
        loc = scope.get_by_label(loc_spec["label"], exact=bool(loc_spec.get("exact", False)))
    elif "placeholder" in loc_spec:
        loc = scope.get_by_placeholder(loc_spec["placeholder"], exact=bool(loc_spec.get("exact", False)))
    elif "text" in loc_spec:
        loc = scope.get_by_text(loc_spec["text"], exact=bool(loc_spec.get("exact", False)))
    elif "css" in loc_spec:
        loc = _locate_css_with_fallback(scope, loc_spec["css"])
    elif "input_value_contains" in loc_spec:
        # Match actual DOM .value (not just HTML attribute) on input/textarea
        needle = loc_spec["input_value_contains"]
        loc = scope.locator(f"xpath=//*[(self::input or self::textarea)]").filter(
            has=page.locator("xpath=.")
        )
        # Use JS marker to tag exact matching input/textarea
        page.evaluate(
            """(needle) => {
                document.querySelectorAll('[data-qa-val-match]').forEach(e => e.removeAttribute('data-qa-val-match'));
                for (const el of document.querySelectorAll('input, textarea')) {
                    if ((el.value || '').includes(needle)) {
                        el.setAttribute('data-qa-val-match', '1');
                        break;
                    }
                }
            }""",
            needle,
        )
        loc = page.locator("[data-qa-val-match='1']")
    else:
        raise ValueError(f"Unsupported locator spec: {loc_spec}")

    if "has_text" in loc_spec:
        loc = loc.filter(has_text=loc_spec["has_text"])
    if "nth" in loc_spec:
        loc = loc.nth(int(loc_spec["nth"]))
    elif loc_spec.get("first", False):
        loc = loc.first
    return loc


def update_hud(page, idx, total, title, detail="", badge="执行中", badge_color="#2563eb", source="", expected="", actual="", fix_idea=""):
    try:
        page.evaluate(
            HUD_JS,
            {
                "stepText": f"[{idx}/{total}] {title}",
                "detail": detail,
                "badge": badge,
                "badgeColor": badge_color,
                "source": source,
                "expected": expected,
                "actual": actual,
                "fixIdea": fix_idea,
            },
        )
    except Exception:
        pass


def highlight_el(page, loc, pause_ms=450, label="", color="#ef4444"):
    try:
        loc.scroll_into_view_if_needed(timeout=5000)
        el = loc.element_handle(timeout=5000)
        if el:
            page.evaluate(HIGHLIGHT_JS, {"el": el, "label": label, "color": color})
            if pause_ms > 0:
                page.wait_for_timeout(pause_ms)
    except Exception:
        pass


def clear_highlight(page):
    try:
        page.evaluate(CLEAR_HIGHLIGHT_JS)
    except Exception:
        pass


def run_case(case_path: Path, slow_ms: int, headless: bool, keep_open: float):
    raw = json.loads(case_path.read_text(encoding="utf-8-sig"))
    run_id = datetime.now().strftime("%H%M%S")
    ctx = {
        "run_id": run_id,
        "base_url": raw.get("base_url", "http://localhost:3000"),
        "username": os.environ.get("QA_USERNAME", raw.get("auth", {}).get("username", "")),
        "password": os.environ.get("QA_PASSWORD", raw.get("auth", {}).get("password", "")),
    }
    ctx.update(raw.get("vars", {}))
    case = interpolate(raw, ctx)

    skill_root = Path(__file__).resolve().parent.parent
    out_dir = skill_root / "runs" / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{case_path.stem}"
    out_dir.mkdir(parents=True, exist_ok=True)

    steps = case["steps"]
    total = len(steps)
    results = []
    http_errors = []

    print(f"=== Emergent QA Replay: {case.get('name', case_path.stem)} ===")
    print(f"Run ID: {run_id} | Steps: {total} | Mode: {'headless' if headless else 'headed'} | SlowMo: {slow_ms}ms")
    print(f"Output: {out_dir}")

    with sync_playwright() as p:
        vp_w = int(os.environ.get("RPT_VIEWPORT_WIDTH", "1920"))
        vp_h = int(os.environ.get("RPT_VIEWPORT_HEIGHT", "1080"))
        launch_kwargs = {
            "headless": headless,
            "slow_mo": slow_ms if not headless else 0,
            "args": [
                f"--window-size={vp_w},{vp_h}",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                "--disable-background-timer-throttling",
                "--disable-features=CalculateNativeWinOcclusion",
            ],
        }
        try:
            browser = p.chromium.launch(channel="msedge", **launch_kwargs)
        except Exception:
            browser = p.chromium.launch(**launch_kwargs)

        video_dir = out_dir / "video"
        video_dir.mkdir(parents=True, exist_ok=True)
        rec_w = 1280 if vp_w > 1280 else vp_w
        rec_h = int(vp_h * rec_w / vp_w) if vp_w > 1280 else vp_h
        rec_w -= rec_w % 2
        rec_h -= rec_h % 2
        context = browser.new_context(
            viewport={"width": vp_w, "height": vp_h},
            ignore_https_errors=True,
            record_video_dir=str(video_dir),
            record_video_size={"width": rec_w, "height": rec_h},
        )
        context.tracing.start(screenshots=True, snapshots=True, sources=False)
        page = context.new_page()

        def on_response(resp):
            if resp.status >= 400:
                http_errors.append({"status": resp.status, "method": resp.request.method, "url": resp.url})

        page.on("response", on_response)

        try:
            for idx, step in enumerate(steps, 1):
                action = step["action"]
                title = step.get("title", action)
                expect = step.get("expect", "")
                bug_tag = step.get("bug_tag", "")
                timeout_ms = int(step.get("timeout_ms", 20000))
                t0 = time.time()
                status = "PASS"
                note = ""

                update_hud(page, idx, total, title, detail=expect)
                print(f"[{idx}/{total}] {title} ({action})")

                try:
                    if action == "goto":
                        page.goto(step["url"], wait_until="domcontentloaded", timeout=timeout_ms)
                        page.wait_for_timeout(800)

                    elif action == "ensure_login":
                        page.wait_for_timeout(1200)
                        if "/login" in page.url:
                            user_loc = page.locator("input[type='text'], input[placeholder*='用户名'], input[placeholder*='账号']").first
                            pwd_loc = page.locator("input[type='password']").first
                            highlight_el(page, user_loc, 250)
                            user_loc.fill(step.get("username", ctx["username"]))
                            highlight_el(page, pwd_loc, 250)
                            pwd_loc.fill(step.get("password", ctx["password"]))
                            btn = page.get_by_role("button", name=re.compile("登.*录")).first
                            highlight_el(page, btn, 300)
                            btn.click()
                            page.wait_for_url(lambda u: "/login" not in u, timeout=20000)
                            page.wait_for_timeout(1000)
                            note = f"Logged in -> {page.url}"
                        else:
                            note = f"Already logged in -> {page.url}"

                    elif action == "click":
                        loc = resolve_locator(page, step["locator"])
                        loc.wait_for(state="visible", timeout=timeout_ms)
                        highlight_el(page, loc, 450 if not headless else 0)
                        loc.click(timeout=timeout_ms)
                        clear_highlight(page)

                    elif action == "fill":
                        loc = resolve_locator(page, step["locator"])
                        loc.wait_for(state="visible", timeout=timeout_ms)
                        highlight_el(page, loc, 350 if not headless else 0)
                        loc.click(timeout=timeout_ms)
                        loc.fill(str(step["value"]), timeout=timeout_ms)
                        loc.dispatch_event("input")
                        loc.dispatch_event("change")
                        loc.blur()
                        clear_highlight(page)

                    elif action == "wait_text":
                        text = step["text"]
                        page.get_by_text(text, exact=bool(step.get("exact", False))).first.wait_for(
                            state="visible", timeout=timeout_ms
                        )
                        note = f"Found text: {text}"

                    elif action == "wait_ms":
                        ms = int(step["ms"])
                        # Tick HUD countdown every 2s so viewer sees it's alive
                        remaining = ms
                        while remaining > 0:
                            chunk = min(2000, remaining)
                            update_hud(page, idx, total, title, detail=f"{expect}（剩余 {remaining // 1000}s）")
                            page.wait_for_timeout(chunk)
                            remaining -= chunk

                    elif action == "reload":
                        page.reload(wait_until="domcontentloaded", timeout=timeout_ms)
                        page.wait_for_timeout(1000)

                    elif action == "check_truncated":
                        loc = resolve_locator(page, step["locator"])
                        loc.wait_for(state="visible", timeout=timeout_ms)
                        metrics = loc.evaluate(
                            "el => ({ text: el.innerText.trim(), scrollWidth: el.scrollWidth, clientWidth: el.clientWidth, truncated: el.scrollWidth > el.clientWidth + 1 })"
                        )
                        src = step.get("source", "界面显示规范：关键字段不应被截断")
                        exp_d = step.get("expected_detail", "完整显示文字，无省略号截断")
                        fix_d = step.get("fix_idea", "将半宽卡片改为整行展示或允许换行")
                        if metrics["truncated"]:
                            status = "BUG_REPRODUCED"
                            note = f"文字被截断：'{metrics['text']}'（内容宽 {metrics['scrollWidth']}px > 容器宽 {metrics['clientWidth']}px）"
                            update_hud(page, idx, total, title, badge="🚨 复现缺陷", badge_color="#dc2626", source=src, expected=exp_d, actual=note, fix_idea=fix_d)
                            highlight_el(page, loc, 2800, label=f"🚨 文字溢出截断（依据：{src}）", color="#dc2626")
                        else:
                            status = "FIXED_OR_OK"
                            note = f"当前视口(1366px)未截断：'{metrics['text']}'（{metrics['scrollWidth']} <= {metrics['clientWidth']}px）"
                            update_hud(page, idx, total, title, badge="✅ 当前视口正常", badge_color="#16a34a", source=src, expected=exp_d, actual=note)
                            highlight_el(page, loc, 1200 if not headless else 0, label="✅ 当前 1366px 视口未截断（窄屏如 1200px 会截断）", color="#16a34a")
                        page.screenshot(path=str(out_dir / f"step_{idx:02d}_truncated.png"))
                        clear_highlight(page)

                    elif action == "check_modal_missing_keywords":
                        loc = resolve_locator(page, step["locator"])
                        loc.wait_for(state="visible", timeout=timeout_ms)
                        body_text = loc.inner_text()
                        missing = [kw for kw in step["required_keywords"] if kw not in body_text]
                        src = step.get("source", "验收文档二次确认规范")
                        exp_d = step.get("expected_detail", f"弹窗须写明：{'、'.join(step['required_keywords'])}")
                        fix_d = step.get("fix_idea", "在确认弹窗正文补齐缺失的风险与审计说明")
                        if missing:
                            status = "BUG_REPRODUCED"
                            note = f"弹窗正文漏掉了关键说明：{'、'.join(missing)}"
                            update_hud(page, idx, total, title, badge="🚨 复现缺陷", badge_color="#dc2626", source=src, expected=exp_d, actual=note, fix_idea=fix_d)
                            highlight_el(page, loc, 3200, label=f"🚨 漏掉「{'、'.join(missing)}」说明（详见左下角判定依据）", color="#dc2626")
                        else:
                            status = "FIXED_OR_OK"
                            note = "所有关键说明均已包含"
                            update_hud(page, idx, total, title, badge="✅ 已正常", badge_color="#16a34a", source=src, expected=exp_d, actual=note)
                            highlight_el(page, loc, 1000 if not headless else 0, label="✅ 确认弹窗说明完整", color="#16a34a")
                        page.screenshot(path=str(out_dir / f"step_{idx:02d}_modal.png"))
                        clear_highlight(page)

                    elif action == "check_text_still_present":
                        text = step["text"]
                        target_loc = page.get_by_text(text, exact=bool(step.get("exact", False))).first
                        visible = target_loc.is_visible()
                        src = step.get("source", "异步状态流转规范：操作后页面应自动更新状态")
                        exp_d = step.get("expected_detail", "页面状态应通过轮询或实时推送自动更新")
                        fix_d = step.get("fix_idea", "在过渡态开启定时轮询或 WebSocket 推送，无需用户手动刷新页面")
                        if visible:
                            status = "BUG_REPRODUCED"
                            note = f"原地等待后页面仍死卡在「{text}」，必须手动刷新浏览器才会更新"
                            update_hud(page, idx, total, title, badge="🚨 复现缺陷", badge_color="#dc2626", source=src, expected=exp_d, actual=note, fix_idea=fix_d)
                            highlight_el(page, target_loc, 3200, label=f"🚨 状态卡死在「{text}」未自动刷新（详见左下角依据）", color="#dc2626")
                        else:
                            status = "FIXED_OR_OK"
                            note = f"「{text}」已自动消失/刷新"
                            update_hud(page, idx, total, title, badge="✅ 已正常", badge_color="#16a34a", source=src, expected=exp_d, actual=note)
                        page.screenshot(path=str(out_dir / f"step_{idx:02d}_status.png"))
                        clear_highlight(page)

                    elif action == "check_bug_visible":
                        loc = resolve_locator(page, step["locator"])
                        visible = False
                        try:
                            loc.wait_for(state="visible", timeout=int(step.get("timeout_ms", 4000)))
                            visible = True
                        except Exception:
                            visible = False
                        src = step.get("source", "验收文档与平台规范")
                        exp_d = step.get("expected_detail", expect)
                        act_d = step.get("actual_detail", f"页面出现异常元素：{title}")
                        fix_d = step.get("fix_idea", "")
                        if visible:
                            status = "BUG_REPRODUCED"
                            note = act_d
                            update_hud(page, idx, total, title, badge="🚨 复现缺陷", badge_color="#dc2626", source=src, expected=exp_d, actual=act_d, fix_idea=fix_d)
                            highlight_el(page, loc, 3000, label=f"🚨 {step.get('callout', title)}", color="#dc2626")
                        else:
                            status = "FIXED_OR_OK"
                            note = "未出现该缺陷现象（可能已修复）"
                            update_hud(page, idx, total, title, badge="✅ 未复现", badge_color="#16a34a", source=src, expected=exp_d, actual=note)
                        page.screenshot(path=str(out_dir / f"step_{idx:02d}_bug.png"))
                        clear_highlight(page)

                    elif action == "check_url_contains":
                        substr = step["substr"]
                        src = step.get("source", "验收文档")
                        exp_d = step.get("expected_detail", expect)
                        act_d = step.get("actual_detail", f"当前 URL 为 {page.url}")
                        fix_d = step.get("fix_idea", "")
                        if substr in page.url:
                            status = "BUG_REPRODUCED"
                            note = act_d
                            update_hud(page, idx, total, title, badge="🚨 复现缺陷", badge_color="#dc2626", source=src, expected=exp_d, actual=act_d, fix_idea=fix_d)
                            page.wait_for_timeout(3000)
                        else:
                            status = "FIXED_OR_OK"
                            note = f"当前 URL: {page.url}"
                            update_hud(page, idx, total, title, badge="✅ 已正常", badge_color="#16a34a", source=src, expected=exp_d, actual=note)
                        page.screenshot(path=str(out_dir / f"step_{idx:02d}_url.png"))

                    elif action == "check_http_errors":
                        pattern = step.get("url_contains", "")
                        matched = [e for e in http_errors if (not pattern or pattern in e["url"])]
                        src = step.get("source", "接口可用性规范：页面请求应正常返回 2xx")
                        exp_d = step.get("expected_detail", "所有接口返回 2xx，页面正常加载")
                        fix_d = step.get("fix_idea", "检查后端接口路由、鉴权与请求参数，消除 4xx/5xx 响应")
                        if matched:
                            status = "BUG_REPRODUCED"
                            codes = sorted(set(str(e["status"]) for e in matched))
                            note = f"捕获 {len(matched)} 个异常接口请求（HTTP {'/'.join(codes)}），例如 {matched[0]['method']} {matched[0]['url'][-60:]}"
                            update_hud(page, idx, total, title, badge="🚨 复现缺陷", badge_color="#dc2626", source=src, expected=exp_d, actual=note, fix_idea=fix_d)
                            try:
                                page.evaluate(NET_PANEL_JS, matched)
                            except Exception:
                                pass
                            page.wait_for_timeout(3400)
                        else:
                            status = "FIXED_OR_OK"
                            note = "未捕获到 4xx/5xx 接口错误"
                            update_hud(page, idx, total, title, badge="✅ 已正常", badge_color="#16a34a", source=src, expected=exp_d, actual=note)
                        page.screenshot(path=str(out_dir / f"step_{idx:02d}_http.png"))
                        clear_highlight(page)

                    elif action == "switch_user":
                        # Clear cookies & localStorage and sign in as another user
                        context.clear_cookies()
                        page.goto(f"{ctx['base_url']}/login", wait_until="domcontentloaded", timeout=timeout_ms)
                        page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
                        page.goto(f"{ctx['base_url']}/login", wait_until="domcontentloaded", timeout=timeout_ms)
                        page.wait_for_timeout(800)
                        user_loc = page.locator("input[type='text'], input[placeholder*='用户名'], input[placeholder*='账号']").first
                        pwd_loc = page.locator("input[type='password']").first
                        user_loc.fill(step["username"])
                        pwd_loc.fill(step["password"])
                        btn = page.get_by_role("button", name=re.compile("登.*录")).first
                        btn.click()
                        page.wait_for_url(lambda u: "/login" not in u, timeout=20000)
                        page.wait_for_timeout(1000)
                        note = f"Switched user to {step['username']} -> {page.url}"

                    elif action == "poll_reload_until_text":
                        target_text = step["text"]
                        max_rounds = int(step.get("max_rounds", 6))
                        interval_ms = int(step.get("interval_ms", 8000))
                        found = False
                        for r in range(1, max_rounds + 1):
                            update_hud(page, idx, total, title, detail=f"第 {r}/{max_rounds} 次刷新检查「{target_text}」")
                            page.reload(wait_until="domcontentloaded", timeout=timeout_ms)
                            page.wait_for_timeout(1500)
                            if page.get_by_text(target_text).first.is_visible():
                                found = True
                                note = f"第 {r} 次手动刷新后变为「{target_text}」"
                                break
                            page.wait_for_timeout(interval_ms)
                        if not found:
                            status = "FAIL"
                            note = f"刷新 {max_rounds} 次后仍未出现「{target_text}」"

                    elif action == "highlight":
                        loc = resolve_locator(page, step["locator"])
                        loc.wait_for(state="visible", timeout=timeout_ms)
                        src = step.get("source", "")
                        exp_d = step.get("expected_detail", expect)
                        act_d = step.get("actual", step.get("actual_detail", ""))
                        fix_d = step.get("fix_idea", "")
                        color = step.get("color", "#2563eb")
                        pause_ms = int(step.get("pause_ms", 1600))
                        update_hud(page, idx, total, title, detail=expect, badge="🔍 视觉核查", badge_color=color, source=src, expected=exp_d, actual=act_d, fix_idea=fix_d)
                        highlight_el(page, loc, pause_ms if not headless else 0, label=step.get("callout", title), color=color)
                        page.screenshot(path=str(out_dir / f"step_{idx:02d}_highlight.png"))
                        clear_highlight(page)
                        note = act_d or f"Highlighted: {title}"

                    elif action == "screenshot":
                        fname = step.get("filename", f"step_{idx:02d}.png")
                        page.screenshot(path=str(out_dir / fname))
                        note = f"Saved {fname}"

                    else:
                        raise ValueError(f"Unknown action: {action}")

                except Exception as exc:
                    status = "FAIL"
                    note = f"{type(exc).__name__}: {exc}"
                    update_hud(page, idx, total, title, detail=note[:180], badge="执行失败", badge_color="#b91c1c")
                    try:
                        page.screenshot(path=str(out_dir / f"step_{idx:02d}_error.png"))
                    except Exception:
                        pass
                    print(f"  -> FAIL: {note}")
                    results.append({"step": idx, "title": title, "action": action, "bug_tag": bug_tag, "status": status, "elapsed_s": round(time.time() - t0, 2), "note": note})
                    if not step.get("continue_on_error", False):
                        break
                    continue

                elapsed = round(time.time() - t0, 2)
                print(f"  -> {status} ({elapsed}s) {note}")
                results.append({"step": idx, "title": title, "action": action, "bug_tag": bug_tag, "status": status, "elapsed_s": elapsed, "note": note})

            # Run teardown steps (always executes to restore clean initial state)
            teardown_steps = case.get("teardown", [])
            if teardown_steps:
                print(f"--- Teardown ({len(teardown_steps)} steps: restoring initial state) ---")
                for t_idx, t_step in enumerate(teardown_steps, 1):
                    t_act = t_step["action"]
                    t_title = t_step.get("title", t_act)
                    t_timeout = int(t_step.get("timeout_ms", 15000))
                    update_hud(page, t_idx, len(teardown_steps), f"[清理] {t_title}", detail="回归初始状态，避免残留测试资源", badge="自动清理", badge_color="#0284c7")
                    print(f"  [Teardown {t_idx}/{len(teardown_steps)}] {t_title} ({t_act})")
                    try:
                        if t_act == "goto":
                            page.goto(t_step["url"], wait_until="domcontentloaded", timeout=t_timeout)
                            page.wait_for_timeout(800)
                        elif t_act == "click":
                            loc = resolve_locator(page, t_step["locator"])
                            loc.wait_for(state="visible", timeout=t_timeout)
                            highlight_el(page, loc, 300 if not headless else 0)
                            loc.click(timeout=t_timeout)
                            clear_highlight(page)
                            page.wait_for_timeout(600)
                        elif t_act == "wait_ms":
                            page.wait_for_timeout(int(t_step.get("ms", 1000)))
                    except Exception as te:
                        print(f"    -> Teardown warning (ignored): {te}")

            # Final HUD summary
            bugs_hit = sum(1 for r in results if r["status"] == "BUG_REPRODUCED")
            fails = sum(1 for r in results if r["status"] == "FAIL")
            summary = f"回放结束：共 {len(results)}/{total} 步，复现缺陷 {bugs_hit} 项，失败 {fails} 项（已自动清理回归初始态）"
            update_hud(page, total, total, "回放完成", detail=summary, badge="完成", badge_color="#0f766e" if fails == 0 else "#b91c1c")
            if not headless and keep_open > 0:
                print(f"Keeping browser open for {keep_open}s for inspection...")
                page.wait_for_timeout(int(keep_open * 1000))
        finally:
            trace_path = out_dir / "trace.zip"
            context.tracing.stop(path=str(trace_path))
            try:
                context.close()
            except Exception:
                pass
            browser.close()

    has_fail = any(r["status"] == "FAIL" for r in results)
    if has_fail:
        # Do not keep video for failed runs
        import shutil
        shutil.rmtree(video_dir, ignore_errors=True)
    else:
        # Keep only the latest 5 successful run videos
        import shutil
        run_dirs_with_vid = sorted(
            [d for d in (skill_root / "runs").iterdir() if d.is_dir() and (d / "video").exists() and any((d / "video").glob("*.webm"))],
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        )
        for old_d in run_dirs_with_vid[5:]:
            shutil.rmtree(old_d / "video", ignore_errors=True)

    report = {
        "case": case.get("name", case_path.stem),
        "run_id": run_id,
        "output_dir": str(out_dir),
        "trace_zip": str(out_dir / "trace.zip"),
        "results": results,
        "http_errors_count": len(http_errors),
        "http_errors": http_errors[:50],
    }
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"=== Report saved: {out_dir / 'report.json'} ===")
    print(f"=== Trace saved:  {out_dir / 'trace.zip'} (view via: npx playwright show-trace \"{out_dir / 'trace.zip'}\") ===")
    return 1 if has_fail else 0


def main():
    ap = argparse.ArgumentParser(description="Emergent QA Visual Replay Engine")
    ap.add_argument("case", help="Path to replay JSON case file")
    ap.add_argument("--slow", type=int, default=650, help="SlowMo delay in ms (default: 650)")
    ap.add_argument("--headless", action="store_true", help="Run headless without visible window")
    ap.add_argument("--keep-open", type=float, default=5.0, help="Seconds to keep browser open at end (default: 5)")
    args = ap.parse_args()
    sys.exit(run_case(Path(args.case), args.slow, args.headless, args.keep_open))


if __name__ == "__main__":
    main()
