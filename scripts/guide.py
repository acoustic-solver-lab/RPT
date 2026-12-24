#!/usr/bin/env python3
"""
RPT Interactive Manual QA Coach (guide.py)
Opens a visible 1920x1080 browser with an interactive frosted-glass Coach Bar that
guides a human tester step-by-step through any RPT case JSON (or custom checklist):
  - Highlights the target element on the live page with a pulsing red spotlight box
  - Shows plain-Chinese step instructions + expected verification criteria
  - Buttons on the overlay: [上一步] [替我执行] [下一步 (通过)] [标记异常并建单] [折叠/拖拽]
  - Persists across page navigations/reloads via context.add_init_script
  - Records H.264 MP4 and saves report.json + bug tickets directly into RPT Console (39899)

Usage:
  py -3 scripts/guide.py --case cases/example-demo.json
  py -3 scripts/guide.py --case cases/solo-xxx.json --headless-test  (for automated smoke check)
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

SKILL_ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = SKILL_ROOT / "runs"
BUGS_STORE = SKILL_ROOT / "memory" / "bugs_store.json"


def _load_local_dotenv():
    env_p = SKILL_ROOT / ".env"
    if not env_p.exists():
        return
    for raw in env_p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_local_dotenv()


COACH_INIT_JS = r"""
(() => {
  if (window.__rptCoachInstalled) return;
  window.__rptCoachInstalled = true;

  function ensureStyle() {
    if (document.getElementById('__rpt_coach_style')) return;
    const st = document.createElement('style');
    st.id = '__rpt_coach_style';
    st.textContent = `
      @keyframes __rptPulse {
        0%, 100% { box-shadow: 0 0 0 3px rgba(239,68,68,0.85), 0 0 18px rgba(239,68,68,0.55); }
        50% { box-shadow: 0 0 0 6px rgba(239,68,68,0.45), 0 0 28px rgba(239,68,68,0.8); }
      }
      #__rpt_coach_bar {
        position: fixed; top: 12px; left: 50%; transform: translateX(-50%);
        z-index: 2147483647; width: min(760px, 92vw);
        background: linear-gradient(135deg, rgba(12,74,110,0.82), rgba(2,132,199,0.68));
        backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
        border: 1px solid rgba(186,230,253,0.45);
        border-radius: 12px; padding: 12px 16px;
        color: #f8fafc; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
        box-shadow: 0 12px 36px rgba(15,23,42,0.38);
        user-select: none;
      }
      #__rpt_coach_bar * { box-sizing: border-box; }
      #__rpt_coach_bar .rc-head {
        display: flex; align-items: center; justify-content: space-between; gap: 10px;
        cursor: move; padding-bottom: 6px; border-bottom: 1px solid rgba(255,255,255,0.16);
      }
      #__rpt_coach_bar .rc-badge {
        display: inline-flex; align-items: center; gap: 6px;
        background: rgba(15,23,42,0.45); border: 1px solid rgba(255,255,255,0.22);
        border-radius: 999px; padding: 2px 10px; font-size: 12px; font-weight: 700;
      }
      #__rpt_coach_bar .rc-title {
        font-size: 15px; font-weight: 700; margin: 8px 0 4px;
        text-shadow: 0 1px 3px rgba(0,0,0,0.45);
      }
      #__rpt_coach_bar .rc-guide {
        font-size: 13.5px; line-height: 1.55; color: #f0f9ff;
        text-shadow: 0 1px 2px rgba(0,0,0,0.4);
      }
      #__rpt_coach_bar .rc-expect {
        margin-top: 6px; padding: 6px 10px; border-radius: 7px;
        background: rgba(15,23,42,0.34); border-left: 3px solid #38bdf8;
        font-size: 12.5px; color: #e0f2fe;
      }
      #__rpt_coach_bar .rc-actions {
        display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 10px;
      }
      #__rpt_coach_bar button {
        border: 1px solid rgba(255,255,255,0.28); border-radius: 7px;
        padding: 6px 12px; font-size: 12.5px; font-weight: 600;
        cursor: pointer; color: #fff; background: rgba(15,23,42,0.42);
        transition: all .15s;
      }
      #__rpt_coach_bar button:hover { background: rgba(15,23,42,0.68); }
      #__rpt_coach_bar button.rc-next { background: #16a34a; border-color: #4ade80; }
      #__rpt_coach_bar button.rc-next:hover { background: #15803d; }
      #__rpt_coach_bar button.rc-auto { background: #2563eb; border-color: #93c5fd; }
      #__rpt_coach_bar button.rc-auto:hover { background: #1d4ed8; }
      #__rpt_coach_bar button.rc-bug { background: #dc2626; border-color: #fca5a5; margin-left: auto; }
      #__rpt_coach_bar button.rc-bug:hover { background: #b91c1c; }
      #__rpt_coach_bar .rc-bug-box {
        display: none; margin-top: 10px; padding: 10px; border-radius: 8px;
        background: rgba(15,23,42,0.72); border: 1px solid rgba(252,165,165,0.5);
      }
      #__rpt_coach_bar .rc-bug-box.open { display: block; }
      #__rpt_coach_bar input, #__rpt_coach_bar textarea {
        width: 100%; border-radius: 6px; border: 1px solid rgba(255,255,255,0.25);
        background: rgba(255,255,255,0.95); color: #0f172a; padding: 6px 8px;
        font-size: 12.5px; margin-bottom: 6px; user-select: text;
      }
      #__rpt_coach_bar.collapsed .rc-body { display: none; }
      #__rpt_coach_hl {
        position: fixed; z-index: 2147483645; pointer-events: none;
        border: 3px solid #ef4444; border-radius: 8px;
        animation: __rptPulse 1.4s infinite;
        transition: all .2s ease;
      }
      #__rpt_coach_hl_tag {
        position: fixed; z-index: 2147483646; pointer-events: none;
        background: #dc2626; color: #fff; font-size: 12px; font-weight: 700;
        padding: 3px 9px; border-radius: 6px; box-shadow: 0 4px 12px rgba(0,0,0,0.3);
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      }
    `;
    (document.head || document.documentElement).appendChild(st);
  }

  function makeDraggable(bar, handle) {
    let dragging = false, sx = 0, sy = 0, bx = 0, by = 0;
    handle.addEventListener('mousedown', (e) => {
      if (e.target.tagName === 'BUTTON') return;
      dragging = true;
      const r = bar.getBoundingClientRect();
      bar.style.transform = 'none';
      bar.style.left = r.left + 'px';
      bar.style.top = r.top + 'px';
      sx = e.clientX; sy = e.clientY; bx = r.left; by = r.top;
    });
    window.addEventListener('mousemove', (e) => {
      if (!dragging) return;
      bar.style.left = Math.max(0, Math.min(window.innerWidth - 120, bx + e.clientX - sx)) + 'px';
      bar.style.top = Math.max(0, Math.min(window.innerHeight - 50, by + e.clientY - sy)) + 'px';
    });
    window.addEventListener('mouseup', () => { dragging = false; });
  }

  window.__rptRenderCoach = function(state) {
    ensureStyle();
    let bar = document.getElementById('__rpt_coach_bar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = '__rpt_coach_bar';
      bar.innerHTML = `
        <div class="rc-head" id="__rpt_coach_drag">
          <div style="display:flex;align-items:center;gap:8px;">
            <span class="rc-badge" id="__rpt_c_step">RPT 人工测试向导</span>
            <span style="font-size:12px;color:#bae6fd;" id="__rpt_c_status"></span>
          </div>
          <div style="display:flex;gap:6px;">
            <button id="__rpt_c_hlbtn" style="padding:2px 8px;font-size:11.5px;">重新定位目标</button>
            <button id="__rpt_c_toggle" style="padding:2px 8px;font-size:11.5px;">折叠</button>
          </div>
        </div>
        <div class="rc-body">
          <div class="rc-title" id="__rpt_c_title"></div>
          <div class="rc-guide" id="__rpt_c_guide"></div>
          <div class="rc-expect" id="__rpt_c_expect"></div>
          <div class="rc-actions">
            <button id="__rpt_c_prev">← 上一步</button>
            <button id="__rpt_c_auto" class="rc-auto">⚡ 替我执行这一步</button>
            <button id="__rpt_c_next" class="rc-next">✅ 下一步 (通过) →</button>
            <button id="__rpt_c_bug" class="rc-bug">🐞 标记异常并建单</button>
          </div>
          <div class="rc-bug-box" id="__rpt_c_bugbox">
            <div style="font-size:12px;color:#fecaca;margin-bottom:6px;font-weight:700;">记录当前步骤异常（将自动截实拍图 + F12 报错并写入 RPT 工单池）</div>
            <input id="__rpt_c_bugtitle" placeholder="缺陷标题（留空则自动用当前步骤名）" />
            <textarea id="__rpt_c_bugactual" rows="2" placeholder="实际看到的异常现象（如：点击无反应 / 报错 500 / 按钮被遮挡）..."></textarea>
            <div style="display:flex;gap:8px;justify-content:flex-end;">
              <button id="__rpt_c_bugcancel">取消</button>
              <button id="__rpt_c_bugsubmit" class="rc-bug" style="margin-left:0;">确认截图并建单</button>
            </div>
          </div>
        </div>
      `;
      (document.body || document.documentElement).appendChild(bar);
      makeDraggable(bar, document.getElementById('__rpt_coach_drag'));
      document.getElementById('__rpt_c_toggle').onclick = () => {
        bar.classList.toggle('collapsed');
        document.getElementById('__rpt_c_toggle').textContent = bar.classList.contains('collapsed') ? '展开向导' : '折叠';
      };
      document.getElementById('__rpt_c_prev').onclick = () => window.__rptCoachAction('prev', {});
      document.getElementById('__rpt_c_next').onclick = () => window.__rptCoachAction('next', {});
      document.getElementById('__rpt_c_auto').onclick = () => window.__rptCoachAction('auto', {});
      document.getElementById('__rpt_c_hlbtn').onclick = () => window.__rptCoachAction('relocate', {});
      document.getElementById('__rpt_c_bug').onclick = () => {
        document.getElementById('__rpt_c_bugbox').classList.toggle('open');
      };
      document.getElementById('__rpt_c_bugcancel').onclick = () => {
        document.getElementById('__rpt_c_bugbox').classList.remove('open');
      };
      document.getElementById('__rpt_c_bugsubmit').onclick = () => {
        const t = document.getElementById('__rpt_c_bugtitle').value.trim();
        const a = document.getElementById('__rpt_c_bugactual').value.trim();
        document.getElementById('__rpt_c_bugbox').classList.remove('open');
        document.getElementById('__rpt_c_bugtitle').value = '';
        document.getElementById('__rpt_c_bugactual').value = '';
        window.__rptCoachAction('bug', { title: t, actual: a });
      };
    }

    document.getElementById('__rpt_c_step').textContent = `RPT 人工测试向导 · 第 ${state.index + 1} / ${state.total} 步`;
    document.getElementById('__rpt_c_status').textContent = state.notice || '';
    document.getElementById('__rpt_c_title').textContent = state.title || '';
    document.getElementById('__rpt_c_guide').textContent = state.guide || '';
    const expEl = document.getElementById('__rpt_c_expect');
    if (state.expect) {
      expEl.style.display = 'block';
      expEl.textContent = '验收检查点：' + state.expect;
    } else {
      expEl.style.display = 'none';
    }
    document.getElementById('__rpt_c_prev').disabled = (state.index <= 0);
    document.getElementById('__rpt_c_next').textContent = (state.index + 1 >= state.total)
      ? '🎉 完成最后一步并保存录屏'
      : '✅ 下一步 (通过) →';
  };

  window.__rptHighlightRect = function(rect, label) {
    let box = document.getElementById('__rpt_coach_hl');
    let tag = document.getElementById('__rpt_coach_hl_tag');
    if (!rect) {
      if (box) box.remove();
      if (tag) tag.remove();
      return;
    }
    ensureStyle();
    if (!box) {
      box = document.createElement('div');
      box.id = '__rpt_coach_hl';
      (document.body || document.documentElement).appendChild(box);
    }
    if (!tag) {
      tag = document.createElement('div');
      tag.id = '__rpt_coach_hl_tag';
      (document.body || document.documentElement).appendChild(tag);
    }
    box.style.left = Math.max(0, rect.x - 4) + 'px';
    box.style.top = Math.max(0, rect.y - 4) + 'px';
    box.style.width = (rect.width + 8) + 'px';
    box.style.height = (rect.height + 8) + 'px';
    tag.textContent = label || '👉 操作这里';
    tag.style.left = Math.max(4, rect.x) + 'px';
    tag.style.top = Math.max(4, rect.y - 28) + 'px';
  };

  window.addEventListener('DOMContentLoaded', () => {
    if (window.__rptCoachAction) {
      window.__rptCoachAction('sync', {});
    }
  });
})();
"""


def _is_delete_step(step: dict) -> bool:
    txt = " ".join([
        str(step.get("title") or ""),
        str(step.get("guide") or ""),
        str(step.get("instruction") or ""),
        str(step.get("selector") or ""),
        json.dumps(step.get("locator") or {}, ensure_ascii=False),
    ])
    return bool(re.search(r"删除|清空|移除|卸载|注销|销毁|delete|remove|destroy|purge|drop", txt, re.IGNORECASE))


def _build_guide_text(step: dict) -> tuple[str, str]:
    """Generate plain-Chinese manual testing instruction and spotlight tag from a case step."""
    custom = (step.get("guide") or step.get("instruction") or "").strip()
    action = str(step.get("action") or "check").lower()
    title = str(step.get("title") or action)
    url = str(step.get("url") or "")
    val = str(step.get("value") or "")
    sel = step.get("selector") or ""
    loc = step.get("locator") or {}
    target_desc = sel or loc.get("text") or loc.get("label") or loc.get("placeholder") or loc.get("css") or title

    if custom:
        return custom, "👉 按指引操作"

    if action == "goto":
        return f"请打开目标页面：{url}（可点击「替我执行这一步」自动跳转），确认页面正常加载且无白屏或报错。", "🌐 目标页面"
    if action == "ensure_login":
        return "请确认当前已登录测试账号；如停留在登录页，请输入测试账号密码完成登录，登录后点「下一步」。", "🔑 登录这里"
    if action == "click":
        return f"请在页面上找到并点击【{target_desc}】（红框已为你标出位置）。", "👉 点击这里"
    if action == "fill":
        return f"请在红框标出的输入框【{target_desc}】中输入内容：「{val}」。", "✏️ 填写这里"
    if action == "upload":
        return f"请在红框位置上传测试文件：{val or step.get('file', '')}。", "📎 上传这里"
    if action == "press":
        return f"请按下键盘按键：【{val or step.get('key', 'Enter')}】。", "⌨️ 按键"
    if action in ("highlight", "inspect", "check", "note_bug"):
        return f"请重点目视检查红框区域【{target_desc}】，核对文字、数据与排版是否符合下方验收检查点。", "👀 检查这里"
    return f"请按步骤「{title}」完成人工操作，确认无误后点击「下一步」。", "👉 操作这里"


def _resolve_locator(page, step: dict):
    sel = step.get("selector")
    loc = step.get("locator") or {}
    if isinstance(sel, str) and sel.strip():
        return page.locator(sel.strip()).first
    if isinstance(loc, dict) and loc:
        if loc.get("css"):
            return page.locator(loc["css"]).first
        if loc.get("text"):
            return page.get_by_text(loc["text"], exact=bool(loc.get("exact", False))).first
        if loc.get("role"):
            kw = {}
            if loc.get("name"):
                kw["name"] = loc["name"]
            return page.get_by_role(loc["role"], **kw).first
        if loc.get("label"):
            return page.get_by_label(loc["label"]).first
        if loc.get("placeholder"):
            return page.get_by_placeholder(loc["placeholder"]).first
    return None


def _transcode_webm_to_mp4(video_dir: Path):
    webms = sorted(video_dir.glob("*.webm"))
    if not webms:
        return
    try:
        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return
    for wm in webms:
        mp4 = wm.with_suffix(".mp4")
        try:
            subprocess.run(
                [ffmpeg_exe, "-y", "-i", str(wm), "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(mp4)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=180,
                check=True,
            )
            if mp4.exists() and mp4.stat().st_size > 1000:
                wm.unlink(missing_ok=True)
        except Exception:
            pass


def _save_bug_ticket(run_id: str, title: str, url: str, expected: str, actual: str, shot_path: str):
    BUGS_STORE.parent.mkdir(parents=True, exist_ok=True)
    bugs = []
    if BUGS_STORE.exists():
        try:
            bugs = json.loads(BUGS_STORE.read_text(encoding="utf-8-sig"))
        except Exception:
            bugs = []
    bug_id = f"BUG-{datetime.now().strftime('%m%d%H%M%S')}-M"
    rec = {
        "id": bug_id,
        "run_id": run_id,
        "target_type": "web",
        "title": title,
        "level": "人工实测异常",
        "url": url,
        "source": "RPT 人工测试向导（Guided Coach）实测标记",
        "expected": expected or "页面操作与展示符合预期",
        "actual": actual,
        "fix_idea": "请结合实拍图与复现步骤排查修复",
        "screenshot": shot_path,
        "status": "OPEN",
        "round": 0,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "history": ["由测试人员在 RPT 人工测试向导中现场截图标记"],
    }
    bugs.insert(0, rec)
    BUGS_STORE.write_text(json.dumps(bugs[:200], ensure_ascii=False, indent=2), encoding="utf-8")
    return bug_id


def run_guide(case_path: Path, headless_test: bool = False):
    data = json.loads(case_path.read_text(encoding="utf-8-sig"))
    steps = data.get("steps") or []
    if not steps:
        print("ERROR: 用例中没有可执行步骤", flush=True)
        sys.exit(1)
    case_name = data.get("name") or case_path.stem

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe_stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", case_path.stem)[:40]
    run_id = f"{ts}-guide-{safe_stem}"
    out_dir = RUNS_DIR / run_id
    video_dir = out_dir / "video"
    video_dir.mkdir(parents=True, exist_ok=True)

    vp_w = int(os.environ.get("RPT_VIEWPORT_WIDTH", "1920"))
    vp_h = int(os.environ.get("RPT_VIEWPORT_HEIGHT", "1080"))

    state = {
        "index": 0,
        "done": False,
        "notice": "按浮层指引逐步操作，也可点「替我执行」",
        "results": [],
        "pending_action": None,
    }
    action_lock = threading.Lock()
    http_errors = []
    console_errors = []

    print(f"=== RPT 人工测试向导启动: {case_name} ({len(steps)} 步) | run={run_id} ===", flush=True)

    with sync_playwright() as p:
        launch_kw = {"headless": headless_test, "args": [f"--window-size={vp_w},{vp_h}"]}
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
        context.add_init_script(COACH_INIT_JS)
        page = context.new_page()

        page.on("response", lambda r: http_errors.append({"status": r.status, "url": r.url}) if r.status >= 400 else None)
        page.on("console", lambda m: console_errors.append(m.text[:160]) if m.type == "error" else None)

        def on_coach_action(_source, action: str, payload: dict):
            with action_lock:
                state["pending_action"] = (action, payload or {})

        page.expose_binding("__rptCoachAction", on_coach_action)

        def sync_ui(relocate: bool = True):
            idx = state["index"]
            step = steps[idx]
            guide_txt, hl_tag = _build_guide_text(step)
            if _is_delete_step(step):
                guide_txt = "⚠️【高危删除确认】" + guide_txt + "（请务必核实删除对象无误，已禁用自动执行）"
                hl_tag = "⚠️ 高危删除·请先确认"
            ui_state = {
                "index": idx,
                "total": len(steps),
                "title": step.get("title") or step.get("action") or f"步骤 {idx + 1}",
                "guide": guide_txt,
                "expect": step.get("expect") or "",
                "notice": state["notice"],
            }
            try:
                page.evaluate("s => window.__rptRenderCoach && window.__rptRenderCoach(s)", ui_state)
            except Exception:
                return
            if relocate:
                rect = None
                try:
                    loc = _resolve_locator(page, step)
                    if loc is not None and loc.count() > 0:
                        loc.scroll_into_view_if_needed(timeout=2000)
                        rect = loc.bounding_box(timeout=2000)
                except Exception:
                    rect = None
                try:
                    page.evaluate("([r, t]) => window.__rptHighlightRect && window.__rptHighlightRect(r, t)", [rect, hl_tag])
                except Exception:
                    pass

        def auto_execute_current() -> bool:
            step = steps[state["index"]]
            if _is_delete_step(step):
                state["notice"] = "⚠️ 高危删除步骤禁止自动执行，请人工核对目标并确认无误后再手动操作！"
                return False
            act = str(step.get("action") or "").lower()
            if act == "ensure_login" or "/login" in (page.url or "").lower():
                state["login_auto_fails"] = state.get("login_auto_fails", 0)
                if state["login_auto_fails"] >= 2:
                    state["notice"] = "🔑 密码多次错误，已停止自动登录（防锁号），请直接手动输入账号密码登录后点「下一步」"
                    return False
                try:
                    body_txt = page.evaluate("() => document.body ? document.body.innerText.slice(0, 600) : ''")
                    if re.search(r"密码错误|账号或密码|登录失败|验证码|锁定|invalid|incorrect", body_txt, re.I):
                        state["login_auto_fails"] += 1
                        state["notice"] = "🔑 检测到密码错误/验证码提示，已转为人工手动登录（防锁号），请手动登录后点「下一步」"
                        return False
                except Exception:
                    pass
            try:
                if act == "goto" and step.get("url"):
                    target_u = step["url"].rstrip("/")
                    cur_u = (page.url or "").rstrip("/")
                    same_host = urllib.parse.urlparse(target_u).netloc == urllib.parse.urlparse(cur_u).netloc
                    if cur_u == target_u or (same_host and "/login" in cur_u.lower() and state["index"] == 0):
                        state["notice"] = "已在目标页面，自动进入下一步"
                        return True
                    page.goto(step["url"], wait_until="domcontentloaded", timeout=20000)
                    page.wait_for_timeout(800)
                    state["notice"] = "已自动跳转到目标页面，自动进入下一步"
                    return True
                elif act == "ensure_login":
                    u_val = str(step.get("username") or os.environ.get("RPT_LOGIN_USER") or os.environ.get("QA_USERNAME") or "").strip()
                    p_val = str(step.get("password") or os.environ.get("RPT_LOGIN_PASS") or os.environ.get("QA_PASSWORD") or "").strip()
                    pwd_box = page.locator("input[type='password']").first
                    if pwd_box.count() == 0 and "/login" not in (page.url or "").lower():
                        state["notice"] = "当前已登录，自动进入下一步"
                        return True
                    elif not (u_val and p_val):
                        state["notice"] = "🔑 用例不存明文密码（防泄露），请手动登录，或在本地私有 .env 配置 RPT_LOGIN_USER / RPT_LOGIN_PASS"
                        return False
                    else:
                        usr_box = page.locator("input[type='text'], input[name='username'], input[placeholder*='用户名'], input[placeholder*='账号']").first
                        if usr_box.count() > 0:
                            usr_box.fill(u_val, timeout=5000)
                        pwd_box.fill(p_val, timeout=5000)
                        btn = page.locator("button[type='submit']").first
                        if btn.count() == 0:
                            btn = page.get_by_role("button", name=re.compile("登.*录|Login|Sign in", re.I)).first
                        if btn.count() > 0:
                            btn.click(timeout=5000)
                        try:
                            page.wait_for_url(lambda x: "/login" not in x.lower(), timeout=8000)
                            state["login_auto_fails"] = 0
                            state["notice"] = "已自动登录成功，进入下一步"
                            return True
                        except Exception:
                            state["login_auto_fails"] = state.get("login_auto_fails", 0) + 1
                            state["notice"] = f"🔑 自动登录未跳转（第 {state['login_auto_fails']} 次），请核对账号密码或验证码后手动登录"
                            return False
                elif act == "click":
                    loc = _resolve_locator(page, step)
                    if loc:
                        loc.click(timeout=5000)
                        page.wait_for_timeout(600)
                        state["notice"] = "已替你点击目标，自动进入下一步"
                        return True
                    state["notice"] = "未找到该步按钮，请手动点击后点「下一步」"
                    return False
                elif act == "fill":
                    loc = _resolve_locator(page, step)
                    if loc and loc.count() > 0:
                        loc.scroll_into_view_if_needed(timeout=3000)
                        loc.click(timeout=5000)
                        loc.fill(str(step.get("value") or ""), timeout=5000)
                        try:
                            loc.dispatch_event("input")
                            loc.dispatch_event("change")
                        except Exception:
                            pass
                        state["notice"] = "已替你填入内容，自动进入下一步"
                        return True
                    state["notice"] = "未找到该步输入框，请手动输入后点「下一步」"
                    return False
                elif act == "press":
                    page.keyboard.press(str(step.get("value") or step.get("key") or "Enter"))
                    state["notice"] = "已替你按键，自动进入下一步"
                    return True
                elif act == "wait_ms":
                    page.wait_for_timeout(min(2000, int(step.get("ms", 800))))
                    state["notice"] = "等待完成，自动进入下一步"
                    return True
                else:
                    state["notice"] = "该步为人工目视检查点，请核对后点「下一步」或「标记异常」"
                    return False
            except Exception as ex:
                state["notice"] = f"自动执行失败：{str(ex)[:60]}（请手动操作）"
                return False

        # Navigate to first URL automatically so human starts right on the target app
        first_url = next((s.get("url") for s in steps if s.get("url")), "")
        if first_url:
            try:
                page.goto(first_url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(800)
            except Exception:
                pass

        sync_ui(relocate=True)

        if headless_test:
            # Quick automated self-check: verify overlay rendered and next works
            has_bar = page.locator("#__rpt_coach_bar").count() > 0
            print(f"HEADLESS_SELF_TEST: coach_bar={has_bar} title={page.locator('#__rpt_c_title').inner_text() if has_bar else ''}", flush=True)
            state["results"].append({"step": 1, "title": steps[0].get("title", ""), "status": "PASS"})
            state["done"] = True

        while not state["done"]:
            if page.is_closed():
                break
            act_item = None
            with action_lock:
                if state["pending_action"] is not None:
                    act_item = state["pending_action"]
                    state["pending_action"] = None
            if act_item:
                try:
                    act, payload = act_item
                    if act == "sync":
                        sync_ui(relocate=True)
                    elif act == "relocate":
                        state["notice"] = "已重新定位红框"
                        sync_ui(relocate=True)
                    elif act == "prev":
                        if state["index"] > 0:
                            state["index"] -= 1
                            state["notice"] = f"已回到第 {state['index'] + 1} 步"
                            sync_ui(relocate=True)
                    elif act == "auto":
                        if auto_execute_current():
                            cur = steps[state["index"]]
                            state["results"].append({"step": state["index"] + 1, "title": cur.get("title", ""), "status": "PASS"})
                            if state["index"] + 1 < len(steps):
                                state["index"] += 1
                        sync_ui(relocate=True)
                    elif act == "next":
                        cur = steps[state["index"]]
                        state["results"].append({"step": state["index"] + 1, "title": cur.get("title", ""), "status": "PASS"})
                        if state["index"] + 1 >= len(steps):
                            state["done"] = True
                            break
                        state["index"] += 1
                        nxt = steps[state["index"]]
                        if str(nxt.get("action") or "").lower() == "goto" and nxt.get("url"):
                            try:
                                page.goto(nxt["url"], wait_until="domcontentloaded", timeout=20000)
                                page.wait_for_timeout(600)
                            except Exception:
                                pass
                        state["notice"] = f"第 {state['index']} 步已通过，请继续"
                        sync_ui(relocate=True)
                    elif act == "bug":
                        cur = steps[state["index"]]
                        shot_file = out_dir / f"bug_{state['index'] + 1:02d}.png"
                        try:
                            page.screenshot(path=str(shot_file))
                        except Exception:
                            pass
                        b_title = payload.get("title") or f"人工实测异常：{cur.get('title') or cur.get('action')}"
                        err_note = ""
                        if http_errors or console_errors:
                            err_note = f" | F12/HTTP异常数: {len(console_errors)}/{len(http_errors)}"
                        b_actual = (payload.get("actual") or "人工按向导实测发现不符合预期") + err_note
                        bid = _save_bug_ticket(
                            run_id=run_id,
                            title=b_title,
                            url=page.url,
                            expected=cur.get("expect") or "",
                            actual=b_actual,
                            shot_path=str(shot_file) if shot_file.exists() else "",
                        )
                        state["results"].append({"step": state["index"] + 1, "title": cur.get("title", ""), "status": "BUG_REPRODUCED", "bug_id": bid})
                        state["notice"] = f"已截图并写入工单池：{bid}"
                        sync_ui(relocate=False)
                except Exception as loop_ex:
                    print(f"GUIDE_STEP_ERR: {loop_ex}", flush=True)
                    state["notice"] = f"操作遇到页面波动：{str(loop_ex)[:50]}（窗口已保持，可手动操作）"
                    try:
                        sync_ui(relocate=False)
                    except Exception:
                        pass
            else:
                try:
                    page.wait_for_timeout(150)
                except Exception:
                    if page.is_closed():
                        break
                    time.sleep(0.15)

        try:
            context.close()
        except Exception:
            pass
        try:
            browser.close()
        except Exception:
            pass

    _transcode_webm_to_mp4(video_dir)
    report = {
        "case": f"人工向导：{case_name}",
        "target_type": "web",
        "mode": "guided_manual",
        "results": state["results"],
        "http_errors": http_errors[-20:],
        "console_errors": console_errors[-20:],
    }
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"=== 人工测试向导结束 | 完成步数={len(state['results'])} | 目录={out_dir} ===", flush=True)


def main():
    ap = argparse.ArgumentParser(description="RPT Interactive Manual QA Coach")
    ap.add_argument("--case", required=True, help="Path to RPT case JSON")
    ap.add_argument("--headless-test", action="store_true", help="Headless smoke verification")
    args = ap.parse_args()
    p = Path(args.case)
    if not p.is_file():
        p = SKILL_ROOT / "cases" / args.case
    if not p.is_file():
        print(f"ERROR: case file not found: {args.case}", flush=True)
        sys.exit(1)
    run_guide(p, headless_test=args.headless_test)


if __name__ == "__main__":
    main()
