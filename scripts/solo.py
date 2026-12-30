#!/usr/bin/env python3
"""
Emergent QA Live Solo Engine (solo.py)
A persistent headed Edge browser server that lets an AI agent improvise ("solo")
step-by-step in real time on the user's screen:
  - Projects the agent's live inner monologue (thought / hypothesis / bug / fix idea)
    into a sleek bottom-left HUD inside a closed Shadow DOM.
  - Highlights every target element in red before interacting.
  - Captures Console errors and HTTP >= 400 Network errors on every step.
  - Automatically & losslessly records every action into a replay.py-compatible
    JSON log (cases/solo-<timestamp>.json) so zero extra LLM calls are needed to replay!

Usage:
  Start daemon (background):  py -3 solo.py serve --port 39891 --case-name my-solo
  Send commands (sync CLI):   py -3 solo.py cmd --port 39891 <json-payload>
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from playwright.sync_api import sync_playwright

HUD_JS = r"""
({ badge, badgeColor, title, thought, fixIdea }) => {
  if (!window.__qaSoloHudRoot__) {
    const host = document.createElement('div');
    host.id = '__qa_solo_hud_host__';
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
    window.__qaSoloHudRoot__ = hud;
  }
  window.__qaSoloHudRoot__.innerHTML = `
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:4px;">
      <span style="background:${badgeColor};color:#fff;padding:2px 8px;border-radius:6px;font-weight:700;font-size:11px;text-shadow:none;box-shadow:0 2px 6px rgba(0,0,0,0.2);">${badge}</span>
      <strong style="font-size:13.5px;color:#ffffff;">${title}</strong>
    </div>
    ${thought ? `<div style="color:#f0f9ff;font-size:12.5px;font-weight:500;margin-bottom:3px;">${thought}</div>` : ''}
    ${fixIdea ? `<div style="color:#a7f3d0;font-size:12px;font-weight:500;border-top:1px dashed rgba(186,230,253,0.45);padding-top:4px;margin-top:4px;">💡 改进建议：${fixIdea}</div>` : ''}
  `;
}
"""

HIGHLIGHT_JS = r"""
({ el, label, color }) => {
  if (!el) return;
  const old = document.getElementById('__qa_solo_box__');
  if (old) old.remove();
  const c = color || '#f43f5e';
  const rect = el.getBoundingClientRect();
  const box = document.createElement('div');
  box.id = '__qa_solo_box__';
  Object.assign(box.style, {
    position: 'fixed',
    left: Math.max(0, rect.left - 4) + 'px',
    top: Math.max(0, rect.top - 4) + 'px',
    width: (rect.width + 8) + 'px',
    height: (rect.height + 8) + 'px',
    border: `3px solid ${c}`,
    borderRadius: '6px',
    boxShadow: `0 0 0 3px rgba(244,63,94,0.28), 0 0 16px ${c}`,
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
      color: '#ffffff',
      padding: '4px 10px',
      borderRadius: '6px',
      fontSize: '12.5px',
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

CLEAR_HIGHLIGHT_JS = r"""
() => { const old = document.getElementById('__qa_solo_box__'); if (old) old.remove(); }
"""


def resolve_locator(page, loc_spec):
    if isinstance(loc_spec, str):
        return page.locator(loc_spec)
    scope = page
    if loc_spec.get("within"):
        scope = resolve_locator(page, loc_spec["within"])
    if "role" in loc_spec:
        kw = {}
        if "name" in loc_spec:
            kw["name"] = loc_spec["name"]
        if "exact" in loc_spec:
            kw["exact"] = bool(loc_spec["exact"])
        loc = scope.get_by_role(loc_spec["role"], **kw)
    elif "placeholder" in loc_spec:
        loc = scope.get_by_placeholder(loc_spec["placeholder"], exact=bool(loc_spec.get("exact", False)))
    elif "label" in loc_spec:
        loc = scope.get_by_label(loc_spec["label"], exact=bool(loc_spec.get("exact", False)))
    elif "text" in loc_spec:
        loc = scope.get_by_text(loc_spec["text"], exact=bool(loc_spec.get("exact", False)))
    elif "css" in loc_spec:
        loc = scope.locator(loc_spec["css"])
    else:
        raise ValueError(f"Unsupported locator: {loc_spec}")
    if "has_text" in loc_spec:
        loc = loc.filter(has_text=loc_spec["has_text"])
    if "nth" in loc_spec:
        loc = loc.nth(int(loc_spec["nth"]))
    elif loc_spec.get("first", True) and not loc_spec.get("strict", False):
        loc = loc.first
    return loc


def _is_code_like_title(t: str, action: str) -> bool:
    s = (t or "").strip()
    if not s or s.lower() == (action or "").lower():
        return True
    if re.search(r"\.(js|ts|py|json|ps1|sh|cjs|mjs)$", s, re.IGNORECASE):
        return True
    has_zh = bool(re.search(r"[\u4e00-\u9fff]", s))
    if not has_zh and (re.search(r"[_/\\]|^[a-zA-Z0-9.\-: ]{1,24}$", s)):
        return True
    return False


def _humanize_hud(action: str, title: str, thought: str, cmd: dict) -> tuple[str, str, str]:
    badge_map = {
        "goto": ("🌐 页面跳转", "#0284c7"),
        "ensure_login": ("🔑 登录校验", "#0369a1"),
        "click": ("🖱️ 点击操作", "#2563eb"),
        "fill": ("✏️ 表单输入", "#2563eb"),
        "upload": ("📎 文件上传", "#0284c7"),
        "press": ("⌨️ 键盘操作", "#2563eb"),
        "inspect": ("🔎 画面核查", "#0f766e"),
        "eval": ("🧪 数据校验", "#4f46e5"),
        "wait_ms": ("⏳ 等待加载", "#475569"),
        "note_bug": ("🚨 发现缺陷", "#dc2626"),
    }
    def_badge, def_color = badge_map.get(action, ("🔍 实机测试", "#2563eb"))
    badge = cmd.get("badge") or def_badge
    if "即兴挑刺" in str(badge):
        badge = def_badge
    badge_color = cmd.get("badge_color") or def_color

    clean_title = (title or "").strip()
    if _is_code_like_title(clean_title, action):
        th = (thought or "").strip()
        if th and re.search(r"[\u4e00-\u9fff]", th):
            clean_title = th[:36] + ("…" if len(th) > 36 else "")
        elif action == "goto":
            u = str(cmd.get("url") or "")
            path = re.sub(r"^https?://[^/]+", "", u) or u
            clean_title = f"打开页面 {path[:40]}"
        elif action == "ensure_login":
            clean_title = "检查并完成测试账号登录"
        elif action == "click":
            loc = cmd.get("locator") or {}
            t_lbl = loc.get("name") or loc.get("text") or loc.get("label") or ""
            clean_title = f"点击「{t_lbl}」" if t_lbl else "点击目标按钮或菜单"
        elif action == "fill":
            loc = cmd.get("locator") or {}
            t_lbl = loc.get("placeholder") or loc.get("label") or loc.get("name") or ""
            clean_title = f"在「{t_lbl}」输入内容" if t_lbl else "填写表单输入框"
        elif action == "upload":
            clean_title = "上传测试文件"
        elif action == "press":
            clean_title = f"按下按键 {cmd.get('key', 'Enter')}"
        elif action == "inspect":
            clean_title = "截取当前画面并核查页面展示"
        elif action == "eval":
            clean_title = "读取并校验当前页面数据与元素状态"
        elif action == "wait_ms":
            clean_title = "等待页面数据加载完成"
        else:
            clean_title = "执行实机页面核验操作"
    return badge, badge_color, clean_title


class SoloSession:
    def __init__(self, case_name: str, base_url: str, username: str, password: str, enable_trace: bool = False):
        self.skill_root = Path(__file__).resolve().parent.parent
        self.ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.case_name = case_name
        self.base_url = base_url
        self.username = username
        self.password = password
        self.enable_trace = enable_trace
        self.run_dir = self.skill_root / "runs" / f"{self.ts}-solo-{case_name}"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.case_file = self.skill_root / "cases" / f"solo-{case_name}-{self.ts}.json"
        self.recorded_steps = []
        self.bugs_found = []
        self.step_no = 0
        self.http_errors = []
        self.console_errors = []
        self.should_stop = False
        self.login_fail_count = 0
        self._last_cmd_ts = 0.0
        self._rapid_no_inspect_streak = 0
        self.script_bypass_warnings = 0

        vp_w = int(os.environ.get("RPT_VIEWPORT_WIDTH", "1920"))
        vp_h = int(os.environ.get("RPT_VIEWPORT_HEIGHT", "1080"))
        self.pw = sync_playwright().start()
        launch_args = [
            f"--window-size={vp_w},{vp_h}",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-background-timer-throttling",
            "--disable-features=CalculateNativeWinOcclusion",
        ]
        try:
            self.browser = self.pw.chromium.launch(channel="msedge", headless=False, slow_mo=0, args=launch_args)
        except Exception:
            self.browser = self.pw.chromium.launch(headless=False, slow_mo=0, args=launch_args)
        video_dir = self.run_dir / "video"
        video_dir.mkdir(parents=True, exist_ok=True)
        rec_w = 1280 if vp_w > 1280 else vp_w
        rec_h = int(vp_h * rec_w / vp_w) if vp_w > 1280 else vp_h
        rec_w -= rec_w % 2
        rec_h -= rec_h % 2
        self.context = self.browser.new_context(
            viewport={"width": vp_w, "height": vp_h},
            ignore_https_errors=True,
            record_video_dir=str(video_dir),
            record_video_size={"width": rec_w, "height": rec_h},
        )
        if self.enable_trace:
            self.context.tracing.start(screenshots=True, snapshots=True, sources=False)
        self.page = self.context.new_page()
        self._rec_start_ts = time.time()
        self._first_active_ts = 0.0
        if self.base_url and self.base_url.startswith(("http://", "https://")):
            try:
                self.page.goto(self.base_url, wait_until="domcontentloaded", timeout=10000)
            except Exception:
                pass

        self.page.on("response", lambda r: self.http_errors.append({"status": r.status, "method": r.request.method, "url": r.url}) if r.status >= 400 else None)
        self.page.on("console", lambda m: self.console_errors.append(m.text) if m.type == "error" else None)

    def _hud(self, badge, badge_color, title, thought="", fix_idea=""):
        try:
            self.page.evaluate(HUD_JS, {"badge": badge, "badgeColor": badge_color, "title": title, "thought": thought, "fixIdea": fix_idea})
        except Exception:
            pass

    def _highlight(self, loc, pause=400, label="", color="#f43f5e"):
        try:
            loc.scroll_into_view_if_needed(timeout=4000)
            el = loc.element_handle(timeout=4000)
            if el:
                self.page.evaluate(HIGHLIGHT_JS, {"el": el, "label": label, "color": color})
                if pause > 0:
                    self.page.wait_for_timeout(pause)
        except Exception:
            pass

    def _clear_hl(self):
        try:
            self.page.evaluate(CLEAR_HIGHLIGHT_JS)
        except Exception:
            pass

    def _save_case(self):
        doc = {
            "name": f"Solo 即兴探索：{self.case_name}",
            "base_url": self.base_url,
            # Never persist plaintext credentials into cases/*.json; resolve via .env / env vars at runtime
            "auth": {"username_env": "QA_USER", "password_env": "QA_PASS"},
            "bugs_discovered": self.bugs_found,
            "steps": self.recorded_steps,
        }
        self.case_file.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

    def _capture_compact_shot(self, out_path: Path, max_w: int = 1280, quality: int = 72) -> Path:
        """Capture fast compact JPEG (max 1280px wide, ~60-100KB) for routine LLM vision steps (5-10x smaller than 1080P PNG)."""
        raw_jpg = self.page.screenshot(type="jpeg", quality=quality)
        try:
            import io
            from PIL import Image as PILImage
            im = PILImage.open(io.BytesIO(raw_jpg))
            if im.width > max_w:
                nh = int(im.height * max_w / im.width)
                im = im.resize((max_w, nh), PILImage.Resampling.BILINEAR)
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=quality, optimize=True)
                raw_jpg = buf.getvalue()
        except Exception:
            pass
        out_path.write_bytes(raw_jpg)
        return out_path

    def _collect_dom_alerts(self) -> dict:
        """Zero-LLM 25ms DOM health scan: broken images, horizontal overflow, and visible error toasts/banners."""
        try:
            res = self.page.evaluate(
                """() => {
                    const out = {};
                    const broken = [];
                    for (const img of document.querySelectorAll('img')) {
                        const r = img.getBoundingClientRect();
                        if (r.width >= 16 && r.height >= 16 && img.complete && img.naturalWidth === 0) {
                            broken.push((img.getAttribute('src') || img.alt || 'img').slice(0, 80));
                        }
                    }
                    if (broken.length) out.broken_images = { count: broken.length, samples: broken.slice(0, 3) };
                    const ov = Math.round((document.documentElement.scrollWidth || 0) - (window.innerWidth || 0));
                    if (ov > 12) out.horizontal_overflow_px = ov;
                    const errRe = /(失败|报错|异常|错误|无权限|权限不足|不存在|超时|500|502|503|404|exception|failed|error)/i;
                    const errs = [];
                    const seen = new Set();
                    for (const el of document.querySelectorAll('[role="alert"],.ant-message,.ant-notification,.el-message,.el-notification,.toast,.alert-danger,.error,.ant-form-item-explain-error')) {
                        const r = el.getBoundingClientRect();
                        if (r.width < 10 || r.height < 10) continue;
                        const st = getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden') continue;
                        const t = (el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 100);
                        if (t && errRe.test(t) && !seen.has(t)) {
                            seen.add(t);
                            errs.push(t);
                            if (errs.length >= 3) break;
                        }
                    }
                    if (errs.length) out.error_banners = errs;
                    return out;
                }"""
            )
            return res if isinstance(res, dict) else {}
        except Exception:
            return {}

    def _collect_interactive_hints(self, limit: int = 28) -> list[dict]:
        """Return compact visible native buttons/links/inputs so Agents never stall guessing blind CSS selectors."""
        try:
            return self.page.evaluate(
                """(lim) => {
                    const els = document.querySelectorAll('a,button,input,select,textarea,[role="button"],[role="tab"],[role="menuitem"]');
                    const out = [];
                    const seen = new Set();
                    for (const el of els) {
                        if (out.length >= lim) break;
                        const r = el.getBoundingClientRect();
                        if (r.width < 8 || r.height < 8 || r.bottom < 0 || r.top > window.innerHeight) continue;
                        const st = getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) continue;
                        const tag = el.tagName.toLowerCase();
                        const txt = (el.innerText || el.value || '').replace(/\\s+/g, ' ').trim().slice(0, 36);
                        const ph = (el.getAttribute('placeholder') || el.getAttribute('aria-label') || '').trim().slice(0, 36);
                        const label = txt || ph;
                        if (!label) continue;
                        const key = tag + '|' + label;
                        if (seen.has(key)) continue;
                        seen.add(key);
                        const item = { tag, text: label };
                        if (ph && ph !== label) item.placeholder = ph;
                        if (el.id) item.id = el.id;
                        out.push(item);
                    }
                    return out;
                }""",
                limit,
            ) or []
        except Exception:
            return []

    def execute(self, cmd: dict) -> dict:
        action = cmd["action"]
        title = cmd.get("title", action)
        thought = cmd.get("thought", "")
        fix_idea = cmd.get("fix_idea", "")
        err_before_http = len(self.http_errors)
        err_before_con = len(self.console_errors)

        if action == "stop":
            self._hud("✅ 测试完成", "#15803d", f"本次实机测试完成，共发现 {len(self.bugs_found)} 个新问题", thought=f"已自动保存 {len(self.recorded_steps)} 步回放用例：{self.case_file.name}")
            self.page.wait_for_timeout(int(cmd.get("keep_open_ms", 2000)))
            self._save_case()
            trace_path = self.run_dir / "trace.zip"
            if self.enable_trace:
                self.context.tracing.stop(path=str(trace_path))
            try:
                self.context.close()
            except Exception:
                pass
            self.browser.close()
            self.pw.stop()
            self.should_stop = True
            # Finalize video: auto-detect & trim leading white frames, encode compact 720P 8fps H.264 MP4 with +faststart
            try:
                import subprocess, imageio_ffmpeg
                vid_dir = self.run_dir / "video"
                webms = list(vid_dir.glob("*.webm"))
                if webms:
                    src = webms[0]
                    fallback_trim = 0.0
                    if self._first_active_ts > self._rec_start_ts:
                        fallback_trim = max(0.0, self._first_active_ts - self._rec_start_ts - 0.5)
                    out = vid_dir / (src.stem + ".mp4")
                    tmp_out = vid_dir / (src.stem + ".tmp.mp4")
                    ff_exe = imageio_ffmpeg.get_ffmpeg_exe()
                    helper_code = (
                        "import pathlib, subprocess\n"
                        f"ff_exe = {ff_exe!r}\n"
                        f"src = pathlib.Path({str(src)!r})\n"
                        f"out = pathlib.Path({str(out)!r})\n"
                        f"tmp_out = pathlib.Path({str(tmp_out)!r})\n"
                        f"trim_ss = {fallback_trim!r}\n"
                        "try:\n"
                        "    import av\n"
                        "    c = av.open(str(src))\n"
                        "    st = c.streams.video[0]\n"
                        "    tb = float(st.time_base)\n"
                        "    for i, fr in enumerate(c.decode(st)):\n"
                        "        if i % 3 != 0:\n"
                        "            continue\n"
                        "        t = float(fr.pts) * tb if fr.pts is not None else (i / 25.0)\n"
                        "        if fr.to_ndarray(format='rgb24').std() > 12.0:\n"
                        "            trim_ss = max(0.0, t - 0.3)\n"
                        "            break\n"
                        "        if t > 180.0:\n"
                        "            break\n"
                        "    c.close()\n"
                        "except Exception:\n"
                        "    pass\n"
                        "ff_cmd = [ff_exe, '-y', '-err_detect', 'ignore_err', '-i', str(src)]\n"
                        "if trim_ss >= 0.8:\n"
                        "    ff_cmd.extend(['-ss', f'{trim_ss:.2f}'])\n"
                        "ff_cmd.extend([\n"
                        "    '-vf', \"scale='min(1280,iw)':-2\", '-r', '8',\n"
                        "    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '28',\n"
                        "    '-pix_fmt', 'yuv420p', '-movflags', '+faststart', '-an', str(tmp_out),\n"
                        "])\n"
                        "r = subprocess.run(ff_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                        "if r.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 10000:\n"
                        "    tmp_out.replace(out)\n"
                        "    if src != out:\n"
                        "        src.unlink(missing_ok=True)\n"
                        "else:\n"
                        "    tmp_out.unlink(missing_ok=True)\n"
                    )
                    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
                    if os.name == "nt":
                        kw["creationflags"] = (
                            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                        )
                    subprocess.Popen([sys.executable, "-c", helper_code], **kw)
            except Exception:
                pass
            return {
                "ok": True,
                "case_file": str(self.case_file),
                "run_dir": str(self.run_dir),
                "trace_zip": str(trace_path) if self.enable_trace else "",
                "steps_recorded": len(self.recorded_steps),
                "bugs_found": self.bugs_found,
            }

        self.step_no += 1
        now_ts = time.time()
        if self._first_active_ts == 0.0 and action != "stop":
            self._first_active_ts = now_ts
        gap_s = (now_ts - self._last_cmd_ts) if self._last_cmd_ts > 0 else 99.0
        self._last_cmd_ts = now_ts
        if action in ("inspect", "note_bug", "stop"):
            self._rapid_no_inspect_streak = 0
        elif gap_s < 1.2:
            self._rapid_no_inspect_streak += 1
        else:
            self._rapid_no_inspect_streak = max(0, self._rapid_no_inspect_streak - 1)
        anti_script_warn = ""
        if self._rapid_no_inspect_streak >= 4:
            self.script_bypass_warnings += 1
            anti_script_warn = "⛔ 检测到连续高频无看图连点（疑似用脚本循环巡检代替真实视觉验证与模型推理）。请立刻停止脚本批处理，改为单步操作 + inspect 看图思考后再执行下一步！"
        badge, badge_color, clean_title = _humanize_hud(action, title, thought, cmd)
        hud_title = f"步骤 {self.step_no} · {clean_title}"
        self._hud(badge, badge_color, hud_title, thought=thought, fix_idea=fix_idea)

        try:
            if action == "goto":
                url = cmd["url"]
                self.page.goto(url, wait_until="domcontentloaded", timeout=25000)
                self.page.wait_for_timeout(900)
                self._hud(badge, badge_color, hud_title, thought=thought, fix_idea=fix_idea)
                self.recorded_steps.append({"action": "goto", "title": clean_title, "url": url, "expect": thought})

            elif action == "ensure_login":
                self.page.wait_for_timeout(1000)
                if "/login" in self.page.url:
                    max_auto = int(cmd.get("max_auto_attempts", 2))
                    if self.login_fail_count >= max_auto or not (self.username and self.password):
                        self._hud("🔑 请手动登录", "#d97706", "密码多次错误或未配置凭证，已停止自动重试（防锁号）", thought="请在浏览器里手动输入账号密码完成登录，登录后继续。")
                        try:
                            self.page.wait_for_url(lambda x: "/login" not in x, timeout=int(cmd.get("manual_wait_ms", 120000)))
                            self.login_fail_count = 0
                        except Exception:
                            return {"ok": False, "manual_required": True, "url": self.page.url, "error": "密码多次错误，已停止自动重试防锁号，请人工手动登录"}
                    else:
                        u = self.page.locator("input[type='text'], input[placeholder*='用户名'], input[placeholder*='账号']").first
                        p = self.page.locator("input[type='password']").first
                        self._highlight(u, 200)
                        u.fill(self.username)
                        self._highlight(p, 200)
                        p.fill(self.password)
                        b = self.page.get_by_role("button", name=re.compile("登.*录")).first
                        self._highlight(b, 250)
                        b.click()
                        try:
                            self.page.wait_for_url(lambda x: "/login" not in x, timeout=10000)
                            self.login_fail_count = 0
                        except Exception:
                            self.login_fail_count += 1
                            body_txt = ""
                            try:
                                body_txt = self.page.evaluate("() => document.body ? document.body.innerText.slice(0, 600) : ''")
                            except Exception:
                                pass
                            pwd_err = bool(re.search(r"密码错误|账号或密码|登录失败|验证码|锁定|invalid|incorrect", body_txt, re.I))
                            if self.login_fail_count >= max_auto or pwd_err:
                                self._hud("🔑 请手动登录", "#d97706", f"自动登录失败（第 {self.login_fail_count} 次），已转人工手动操作防锁号", thought="请直接在浏览器输入正确账号密码或验证码登录。")
                                try:
                                    self.page.wait_for_url(lambda x: "/login" not in x, timeout=int(cmd.get("manual_wait_ms", 120000)))
                                    self.login_fail_count = 0
                                except Exception:
                                    return {"ok": False, "manual_required": True, "url": self.page.url, "error": f"登录失败（已尝试 {self.login_fail_count} 次），已转人工手动登录防锁号"}
                            else:
                                return {"ok": False, "url": self.page.url, "error": f"第 {self.login_fail_count} 次自动登录未跳转，请核对凭证"}
                    self.page.wait_for_timeout(1000)
                self.recorded_steps.append({"action": "ensure_login", "title": clean_title, "expect": "确保登录态"})

            elif action == "click":
                loc = resolve_locator(self.page, cmd["locator"])
                loc.wait_for(state="visible", timeout=int(cmd.get("timeout_ms", 12000)))
                self._highlight(loc, 100)
                loc.click(timeout=12000)
                self._clear_hl()
                self.page.wait_for_timeout(int(cmd.get("wait_ms", 180)))
                self.recorded_steps.append({"action": "click", "title": title, "locator": cmd["locator"], "expect": thought})

            elif action == "fill":
                loc = resolve_locator(self.page, cmd["locator"])
                loc.wait_for(state="visible", timeout=int(cmd.get("timeout_ms", 12000)))
                loc.click(timeout=10000)
                loc.fill(str(cmd["value"]), timeout=10000)
                loc.dispatch_event("input")
                loc.dispatch_event("change")
                loc.blur()
                self.page.wait_for_timeout(int(cmd.get("wait_ms", 100)))
                raw_val = str(cmd["value"])
                loc_str = json.dumps(cmd.get("locator", {}), ensure_ascii=False).lower()
                is_secret = (
                    (bool(self.password) and raw_val == self.password)
                    or any(k in (str(title).lower() + " " + loc_str) for k in ("password", "密码", "passwd", "pwd", "secret", "token"))
                )
                safe_val = "${QA_PASS}" if is_secret else raw_val
                self.recorded_steps.append({"action": "fill", "title": title, "locator": cmd["locator"], "value": safe_val, "expect": thought})

            elif action == "note_bug":
                shot = self.run_dir / f"bug_{len(self.bugs_found)+1:02d}.png"
                self._hud("🚨 抓到新 Bug", "#dc2626", title, thought=thought, fix_idea=fix_idea)
                if cmd.get("locator"):
                    try:
                        self._highlight(resolve_locator(self.page, cmd["locator"]), 700, label=f"🚨 {title}", color="#dc2626")
                    except Exception:
                        pass
                self.page.screenshot(path=str(shot))
                self.page.wait_for_timeout(2600)
                self._clear_hl()
                entry = {"title": title, "detail": thought, "fix_idea": fix_idea, "url": self.page.url, "screenshot": str(shot)}
                self.bugs_found.append(entry)
                rec_step = {"action": "highlight" if cmd.get("locator") else "screenshot", "title": f"【缺陷取证】{title}", "filename": shot.name, "expect": thought}
                if cmd.get("locator"):
                    rec_step["locator"] = cmd["locator"]
                self.recorded_steps.append(rec_step)
                self._save_case()
                visible_text = self.page.evaluate("() => document.body ? document.body.innerText.slice(0, 1800) : ''")
                return {
                    "ok": True,
                    "step": self.step_no,
                    "url": self.page.url,
                    "screenshot": str(shot),
                    "visible_text": visible_text,
                    "new_http_errors": self.http_errors[err_before_http:],
                    "new_console_errors": self.console_errors[err_before_con:],
                }

            elif action == "inspect":
                shot = self.run_dir / f"inspect_{self.step_no:02d}.png"
                self.page.screenshot(path=str(shot))
                visible_text = self.page.evaluate("() => document.body ? document.body.innerText.slice(0, 2200) : ''")
                hints = self._collect_interactive_hints()
                dom_alerts = self._collect_dom_alerts()
                self._save_case()
                out_res = {
                    "ok": True,
                    "url": self.page.url,
                    "screenshot": str(shot),
                    "visible_text": visible_text,
                    "interactive_hints": hints,
                    "new_http_errors": self.http_errors[err_before_http:],
                    "new_console_errors": self.console_errors[err_before_con:],
                }
                if dom_alerts:
                    out_res["dom_alerts"] = dom_alerts
                return out_res

            elif action == "batch":
                sub_steps = cmd.get("steps") or []
                if not isinstance(sub_steps, list) or not sub_steps:
                    return {"ok": False, "error": "batch requires non-empty steps list"}
                if len(sub_steps) > 8:
                    return {"ok": False, "error": "batch supports at most 8 atomic form/click steps per visual check"}
                done_cnt = 0
                for sub in sub_steps:
                    sa = str(sub.get("action") or "").lower()
                    stitle = str(sub.get("title") or sa)
                    sthought = str(sub.get("thought") or "")
                    if sa == "fill":
                        loc = resolve_locator(self.page, sub["locator"])
                        loc.fill(str(sub.get("value", "")), timeout=int(sub.get("timeout_ms", 8000)))
                        self.recorded_steps.append({"action": "fill", "title": stitle, "locator": sub["locator"], "value": str(sub.get("value", "")), "expect": sthought})
                    elif sa == "click":
                        loc = resolve_locator(self.page, sub["locator"])
                        loc.click(timeout=int(sub.get("timeout_ms", 8000)))
                        self.page.wait_for_timeout(int(sub.get("wait_ms", 150)))
                        self.recorded_steps.append({"action": "click", "title": stitle, "locator": sub["locator"], "expect": sthought})
                    elif sa == "press":
                        key = sub.get("key", "Enter")
                        if sub.get("locator"):
                            resolve_locator(self.page, sub["locator"]).press(key, timeout=8000)
                        else:
                            self.page.keyboard.press(key)
                        self.page.wait_for_timeout(120)
                        self.recorded_steps.append({"action": "press", "title": stitle, "key": key, "expect": sthought})
                    elif sa == "wait_ms":
                        self.page.wait_for_timeout(int(sub.get("ms", 300)))
                        self.recorded_steps.append({"action": "wait_ms", "title": stitle, "ms": int(sub.get("ms", 300)), "expect": sthought})
                    else:
                        return {"ok": False, "error": f"Unsupported batch sub-action: {sa}", "completed": done_cnt}
                    done_cnt += 1

            elif action == "wait_ms":
                self.page.wait_for_timeout(int(cmd.get("ms", 1500)))
                self.recorded_steps.append({"action": "wait_ms", "title": title, "ms": int(cmd.get("ms", 1500)), "expect": thought})

            elif action == "upload":
                loc = resolve_locator(self.page, cmd["locator"])
                loc.set_input_files(cmd["files"], timeout=int(cmd.get("timeout_ms", 12000)))
                self.page.wait_for_timeout(600)
                self.recorded_steps.append({"action": "upload", "title": title, "locator": cmd["locator"], "files": cmd["files"], "expect": thought})

            elif action == "press":
                key = cmd.get("key", "Enter")
                if cmd.get("locator"):
                    loc = resolve_locator(self.page, cmd["locator"])
                    loc.press(key, timeout=10000)
                else:
                    self.page.keyboard.press(key)
                self.page.wait_for_timeout(400)
                self.recorded_steps.append({"action": "press", "title": title, "key": key, "expect": thought})

            elif action == "eval":
                res_val = self.page.evaluate(cmd["script"])
                shot = self.run_dir / "latest.png"
                if cmd.get("save_shot"):
                    shot = self.run_dir / f"step_{self.step_no:02d}.png"
                self.page.screenshot(path=str(shot))
                return {
                    "ok": True,
                    "step": self.step_no,
                    "url": self.page.url,
                    "screenshot": str(shot),
                    "eval_result": res_val,
                    "new_http_errors": self.http_errors[err_before_http:],
                    "new_console_errors": self.console_errors[err_before_con:],
                }

            else:
                return {"ok": False, "error": f"Unknown action: {action}"}

            self._save_case()
            # Routine steps save compact 1280px JPEG (latest.jpg, 5-10x smaller for fast LLM vision); explicit save_shot keeps full PNG
            if cmd.get("save_shot"):
                shot = self.run_dir / f"step_{self.step_no:02d}.png"
                self.page.screenshot(path=str(shot))
            else:
                shot = self._capture_compact_shot(self.run_dir / "latest.jpg")
            visible_text = self.page.evaluate("() => document.body ? document.body.innerText.slice(0, 1800) : ''")
            hints = self._collect_interactive_hints()
            dom_alerts = self._collect_dom_alerts()
            new_h = self.http_errors[err_before_http:]
            new_c = self.console_errors[err_before_con:]
            if new_h or new_c:
                err_summary = (
                    f"HTTP {new_h[0]['status']} {new_h[0]['url'][-50:]}" if new_h else str(new_c[0])[:90]
                )
                self._hud("🚨 捕获 F12 / 接口报错", "#dc2626", f"步骤 {self.step_no} 出现异常：{err_summary}", thought="视频已自动标红提示该报错时刻，请核查原因并决定是否 note_bug 建单")
                self.page.wait_for_timeout(1800)
            ret = {
                "ok": True,
                "step": self.step_no,
                "url": self.page.url,
                "screenshot": str(shot),
                "visible_text": visible_text,
                "interactive_hints": hints,
                "new_http_errors": new_h,
                "new_console_errors": new_c,
            }
            if dom_alerts:
                ret["dom_alerts"] = dom_alerts
            if anti_script_warn:
                ret["anti_script_warning"] = anti_script_warn
            return ret
        except Exception as e:
            return {
                "ok": False,
                "step": self.step_no,
                "url": self.page.url,
                "error": f"{type(e).__name__}: {e}",
                "new_http_errors": self.http_errors[err_before_http:],
                "new_console_errors": self.console_errors[err_before_con:],
            }


def run_server(port: int, case_name: str, base_url: str, username: str, password: str, enable_trace: bool = False):
    session = SoloSession(case_name, base_url, username, password, enable_trace=enable_trace)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8")
            cmd = json.loads(body)
            res = session.execute(cmd)
            out = json.dumps(res, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    server = HTTPServer(("127.0.0.1", port), Handler)
    print(f"SOLO_READY http://127.0.0.1:{port} case={session.case_file}", flush=True)
    while not session.should_stop:
        server.handle_request()
    server.server_close()


def send_cmd(port: int, payload_json: str):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/",
        data=payload_json.encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        print(r.read().decode("utf-8", errors="replace"))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="mode", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=39891)
    s.add_argument("--case-name", default="web-explore")
    s.add_argument("--base-url", default="http://localhost:3000")
    s.add_argument("--username", default="")
    s.add_argument("--password", default="")
    s.add_argument("--trace", action="store_true", help="Record Playwright trace.zip (off by default to save disk)")

    c = sub.add_parser("cmd")
    c.add_argument("--port", type=int, default=39891)
    c.add_argument("payload", help="JSON command string or @file.json")

    args = ap.parse_args()
    if args.mode == "serve":
        run_server(args.port, args.case_name, args.base_url, args.username, args.password, enable_trace=args.trace)
    else:
        raw = Path(args.payload[1:]).read_text(encoding="utf-8") if args.payload.startswith("@") else args.payload
        send_cmd(args.port, raw)


if __name__ == "__main__":
    main()
