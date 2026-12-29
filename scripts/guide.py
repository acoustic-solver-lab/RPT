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
        0%, 100% { box-shadow: 0 0 0 3px rgba(239,68,68,0.85), 0 0 16px rgba(239,68,68,0.45); }
        50% { box-shadow: 0 0 0 6px rgba(239,68,68,0.38), 0 0 24px rgba(239,68,68,0.68); }
      }
      #__rpt_coach_bar {
        position: fixed; top: 14px; left: 50%; transform: translateX(-50%);
        z-index: 2147483647; width: min(440px, 90vw);
        background: rgba(255, 255, 255, 0.74);
        backdrop-filter: blur(10px) saturate(140%);
        -webkit-backdrop-filter: blur(10px) saturate(140%);
        border: 1px solid rgba(148, 163, 184, 0.45);
        border-top: 3px solid #2563eb;
        border-radius: 10px; padding: 9px 12px;
        max-height: calc(100vh - 28px); overflow-y: auto;
        color: #0f172a; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
        box-shadow: 0 10px 28px rgba(15,23,42,0.14);
        user-select: none;
        transition: background .15s ease, box-shadow .15s ease;
      }
      #__rpt_coach_bar:hover {
        background: rgba(255, 255, 255, 0.93);
        box-shadow: 0 14px 34px rgba(15,23,42,0.20);
      }
      #__rpt_coach_bar.anchored {
        width: min(370px, 88vw);
        border-top-color: #ef4444;
      }
      #__rpt_coach_bar * { box-sizing: border-box; }
      #__rpt_coach_bar .rc-arrow {
        display: none; position: absolute; width: 10px; height: 10px;
        background: rgba(255, 255, 255, 0.84); transform: rotate(45deg);
      }
      #__rpt_coach_bar.arrow-bottom .rc-arrow {
        display: block; bottom: -6px;
        border-right: 1px solid rgba(148, 163, 184, 0.5); border-bottom: 1px solid rgba(148, 163, 184, 0.5);
      }
      #__rpt_coach_bar.arrow-top .rc-arrow {
        display: block; top: -6px;
        border-left: 1px solid #ef4444; border-top: 1px solid #ef4444;
      }
      #__rpt_coach_bar.arrow-left .rc-arrow {
        display: block; left: -6px;
        border-left: 1px solid rgba(148, 163, 184, 0.55); border-bottom: 1px solid rgba(148, 163, 184, 0.55);
      }
      #__rpt_coach_bar.arrow-right .rc-arrow {
        display: block; right: -6px;
        border-right: 1px solid rgba(148, 163, 184, 0.55); border-top: 1px solid rgba(148, 163, 184, 0.55);
      }
      #__rpt_coach_bar .rc-head {
        display: flex; align-items: center; justify-content: space-between; gap: 6px;
        cursor: move; padding-bottom: 5px; border-bottom: 1px solid rgba(148, 163, 184, 0.28);
      }
      #__rpt_coach_bar .rc-badge {
        display: inline-flex; align-items: center; gap: 4px;
        background: rgba(239, 246, 255, 0.85); color: #1d4ed8; border: 1px solid rgba(191, 219, 254, 0.9);
        border-radius: 999px; padding: 1px 8px; font-size: 11px; font-weight: 700;
        white-space: nowrap;
      }
      #__rpt_coach_bar.anchored .rc-badge {
        background: rgba(254, 242, 242, 0.88); color: #dc2626; border-color: rgba(254, 202, 202, 0.9);
      }
      #__rpt_coach_bar .rc-title {
        font-size: 13.5px; font-weight: 700; margin: 6px 0 3px;
        color: #0f172a; line-height: 1.35;
      }
      #__rpt_coach_bar .rc-guide {
        font-size: 12px; line-height: 1.48; color: #1e293b;
        white-space: pre-line;
      }
      #__rpt_coach_bar .rc-expect {
        margin-top: 5px; padding: 4px 8px; border-radius: 6px;
        background: rgba(240, 253, 244, 0.82); border-left: 3px solid #16a34a;
        font-size: 11.5px; color: #166534; line-height: 1.4; font-weight: 500;
      }
      #__rpt_coach_bar .rc-actions {
        display: flex; flex-wrap: wrap; align-items: center; gap: 5px; margin-top: 8px;
      }
      #__rpt_coach_bar button {
        border: 1px solid rgba(148, 163, 184, 0.55); border-radius: 6px;
        padding: 4px 8px; font-size: 11.5px; font-weight: 600;
        cursor: pointer; color: #1e293b; background: rgba(255, 255, 255, 0.78);
        transition: all .15s;
      }
      #__rpt_coach_bar button:hover { background: #ffffff; border-color: #64748b; color: #0f172a; }
      #__rpt_coach_bar button:disabled { opacity: 0.42; cursor: not-allowed; }
      #__rpt_coach_bar button.rc-next { background: rgba(22, 163, 74, 0.92); border-color: #16a34a; color: #fff; }
      #__rpt_coach_bar button.rc-next:hover { background: #15803d; color: #fff; }
      #__rpt_coach_bar button.rc-auto { background: rgba(37, 99, 235, 0.92); border-color: #2563eb; color: #fff; }
      #__rpt_coach_bar button.rc-auto:hover { background: #1d4ed8; color: #fff; }
      #__rpt_coach_bar button.rc-bug { background: rgba(254, 242, 242, 0.85); border-color: #fca5a5; color: #dc2626; margin-left: auto; }
      #__rpt_coach_bar button.rc-bug:hover { background: #dc2626; border-color: #dc2626; color: #fff; }
      #__rpt_coach_bar .rc-bug-box {
        display: none; margin-top: 10px; padding: 10px; border-radius: 8px;
        background: #fef2f2; border: 1px solid #fca5a5;
      }
      #__rpt_coach_bar .rc-bug-box.open { display: block; }
      #__rpt_coach_bar .rc-toc {
        display: none; margin-top: 8px; max-height: 210px; overflow-y: auto;
        background: rgba(255,255,255,0.96); border: 1px solid #cbd5e1; border-radius: 8px; padding: 4px;
      }
      #__rpt_coach_bar .rc-toc.open { display: block; }
      #__rpt_coach_bar .rc-toc-item {
        display: flex; align-items: center; gap: 6px; width: 100%; text-align: left;
        border: none; background: transparent; padding: 5px 8px; border-radius: 5px;
        font-size: 11.5px; color: #334155; cursor: pointer;
      }
      #__rpt_coach_bar .rc-toc-item:hover { background: #eff6ff; color: #1d4ed8; }
      #__rpt_coach_bar .rc-toc-item.cur { background: #dbeafe; color: #1d4ed8; font-weight: 700; }
      #__rpt_coach_bar input, #__rpt_coach_bar textarea, #__rpt_coach_bar select {
        width: 100%; border-radius: 6px; border: 1px solid #cbd5e1;
        background: #ffffff; color: #0f172a; padding: 6px 8px;
        font-size: 12.5px; margin-bottom: 6px; user-select: text;
      }
      #__rpt_coach_bar.collapsed .rc-body { display: none; }
      #__rpt_coach_hl {
        position: fixed; z-index: 2147483645; pointer-events: none;
        border: 3px solid #ef4444; border-radius: 8px;
        background: rgba(239, 68, 68, 0.05);
        animation: __rptPulse 1.5s infinite;
        transition: all .2s ease;
      }
      #__rpt_coach_hl_tag {
        position: fixed; z-index: 2147483646; pointer-events: none;
        background: #dc2626; color: #fff; font-size: 12px; font-weight: 700;
        padding: 3px 9px; border-radius: 6px; box-shadow: 0 4px 12px rgba(220,38,38,0.35);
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
      window.__rptCoachUserDragged = true;
      bar.classList.remove('arrow-top', 'arrow-bottom', 'arrow-left', 'arrow-right');
      bar.style.transition = 'none';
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
    window.addEventListener('mouseup', () => {
      if (dragging) {
        dragging = false;
        bar.style.transition = '';
      }
    });
  }

  window.__rptRenderCoach = function(state) {
    ensureStyle();
    let bar = document.getElementById('__rpt_coach_bar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = '__rpt_coach_bar';
      bar.innerHTML = `
        <div class="rc-arrow" id="__rpt_c_arrow"></div>
        <div class="rc-head" id="__rpt_coach_drag">
          <div style="display:flex;align-items:center;gap:8px;min-width:0;">
            <span class="rc-badge" id="__rpt_c_step" style="cursor:pointer;" title="点击展开步骤目录，一键跳步">RPT 人工测试向导 ▾</span>
            <span style="font-size:12px;color:#64748b;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" id="__rpt_c_status"></span>
          </div>
          <div style="display:flex;gap:5px;flex-shrink:0;">
            <button id="__rpt_c_hlbtn" style="padding:2px 8px;font-size:11.5px;">重新定位</button>
            <button id="__rpt_c_toggle" style="padding:2px 8px;font-size:11.5px;">折叠</button>
          </div>
        </div>
        <div class="rc-toc" id="__rpt_c_toc"></div>
        <div class="rc-body">
          <div class="rc-title" id="__rpt_c_title"></div>
          <div class="rc-guide" id="__rpt_c_guide"></div>
          <div class="rc-expect" id="__rpt_c_expect"></div>
          <div class="rc-actions">
            <button id="__rpt_c_prev">← 上一步</button>
            <button id="__rpt_c_auto" class="rc-auto">⚡ 替我执行</button>
            <button id="__rpt_c_next" class="rc-next">✅ 下一步 →</button>
            <button id="__rpt_c_bug" class="rc-bug">🐞 标记异常</button>
          </div>
          <div class="rc-bug-box" id="__rpt_c_bugbox">
            <div style="font-size:12px;color:#b91c1c;margin-bottom:6px;font-weight:700;">记录当前步骤异常（自动隐藏向导栏截纯净实拍图 + F12 报错入池）</div>
            <select id="__rpt_c_buglevel">
              <option value="P0">P0 阻塞崩溃（无法继续/白屏/500）</option>
              <option value="P1" selected>P1 功能缺陷（按钮失效/数据错误）</option>
              <option value="P2">P2 界面交互（遮挡/截断/体验问题）</option>
              <option value="P3">P3 文案优化（错别字/建议优化）</option>
            </select>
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
      document.getElementById('__rpt_c_prev').onclick = () => { window.__rptCoachAction('prev', {}); };
      document.getElementById('__rpt_c_next').onclick = () => { window.__rptCoachAction('next', {}); };
      document.getElementById('__rpt_c_auto').onclick = () => {
        const ab = document.getElementById('__rpt_c_auto');
        if (ab) { ab.disabled = true; ab.textContent = '⏳ 执行中...'; }
        window.__rptCoachAction('auto', {});
      };
      document.getElementById('__rpt_c_hlbtn').onclick = () => { window.__rptCoachUserDragged = false; window.__rptCoachAction('relocate', {}); };
      document.getElementById('__rpt_c_bug').onclick = () => {
        document.getElementById('__rpt_c_bugbox').classList.toggle('open');
        if (window.__rptClampBar) window.__rptClampBar();
      };
      document.getElementById('__rpt_c_bugcancel').onclick = () => {
        document.getElementById('__rpt_c_bugbox').classList.remove('open');
      };
      document.getElementById('__rpt_c_step').onclick = (e) => {
        e.stopPropagation();
        document.getElementById('__rpt_c_toc').classList.toggle('open');
      };
      document.getElementById('__rpt_c_bugsubmit').onclick = () => {
        const t = document.getElementById('__rpt_c_bugtitle').value.trim();
        const a = document.getElementById('__rpt_c_bugactual').value.trim();
        const lv = (document.getElementById('__rpt_c_buglevel')?.value || 'P1').trim();
        document.getElementById('__rpt_c_bugbox').classList.remove('open');
        document.getElementById('__rpt_c_bugtitle').value = '';
        document.getElementById('__rpt_c_bugactual').value = '';
        window.__rptCoachAction('bug', { title: t, actual: a, level: lv });
      };
    }

    document.getElementById('__rpt_c_step').textContent = `RPT 人工测试向导 · 第 ${state.index + 1} / ${state.total} 步 ▾`;
    const tocEl = document.getElementById('__rpt_c_toc');
    if (tocEl && Array.isArray(state.toc)) {
      tocEl.innerHTML = state.toc.map((label, i) =>
        `<button class="rc-toc-item ${i === state.index ? 'cur' : ''}" data-jump="${i}">${i < state.index ? '✓' : (i === state.index ? '▶' : (i + 1) + '.')} ${label}</button>`
      ).join('');
      tocEl.querySelectorAll('[data-jump]').forEach(btn => {
        btn.onclick = () => {
          tocEl.classList.remove('open');
          window.__rptCoachAction('jump', { index: Number(btn.getAttribute('data-jump')) });
        };
      });
    }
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
    const autoBtn = document.getElementById('__rpt_c_auto');
    if (autoBtn) {
      autoBtn.disabled = !!state.autoDisabled;
      autoBtn.textContent = state.autoDisabled ? '⚠️ 需人工操作' : '⚡ 替我执行';
    }
    document.getElementById('__rpt_c_next').textContent = (state.index + 1 >= state.total)
      ? '🎉 完成最后一步并保存录屏'
      : '✅ 下一步 (通过) →';
  };

  window.__rptClampBar = function() {
    const bar = document.getElementById('__rpt_coach_bar');
    if (!bar) return;
    const vw = Math.min(window.innerWidth || 1280, document.documentElement.clientWidth || 1280);
    const vh = Math.min(window.innerHeight || 720, document.documentElement.clientHeight || 720);
    const bw = bar.offsetWidth || 370;
    const bh = bar.offsetHeight || 160;
    const cur = bar.getBoundingClientRect();
    if (cur.bottom > vh - 16 || cur.top < 10) {
      const safeTop = Math.max(12, Math.min(vh - bh - 20, cur.top));
      bar.style.top = Math.round(safeTop) + 'px';
    }
    if (cur.right > vw - 12 || cur.left < 10) {
      bar.style.transform = 'none';
      const safeLeft = Math.max(12, Math.min(vw - bw - 12, cur.left));
      bar.style.left = Math.round(safeLeft) + 'px';
    }
  };
  window.addEventListener('resize', () => { if (window.__rptClampBar) window.__rptClampBar(); });

  window.__rptHighlightRect = function(rect, label) {
    let box = document.getElementById('__rpt_coach_hl');
    let tag = document.getElementById('__rpt_coach_hl_tag');
    const bar = document.getElementById('__rpt_coach_bar');
    const arrow = document.getElementById('__rpt_c_arrow');
    if (!rect) {
      if (box) box.remove();
      if (tag) tag.remove();
      if (bar && !window.__rptCoachUserDragged) {
        bar.classList.remove('anchored', 'arrow-top', 'arrow-bottom', 'arrow-left', 'arrow-right');
        bar.style.top = '14px';
        bar.style.left = '50%';
        bar.style.transform = 'translateX(-50%)';
      }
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

    let placement = 'top';
    if (bar && !window.__rptCoachUserDragged) {
      bar.classList.add('anchored');
      bar.classList.remove('arrow-top', 'arrow-bottom', 'arrow-left', 'arrow-right');
      bar.style.transform = 'none';
      void bar.offsetHeight; // force sync reflow after width change
      const vw = Math.min(window.innerWidth || 1280, document.documentElement.clientWidth || 1280);
      const vh = Math.min(window.innerHeight || 720, document.documentElement.clientHeight || 720);
      const bw = bar.offsetWidth || Math.min(370, vw * 0.88);
      const bh = bar.offsetHeight || 160;
      const maxSafeTop = Math.max(12, Math.min(vh - bh - 24, Math.round(vh * 0.65)));
      const targetCx = rect.x + rect.width / 2;
      const targetCy = rect.y + rect.height / 2;
      const spaceRight = vw - (rect.x + rect.width) - 16;
      const spaceLeft = rect.x - 16;
      const spaceAbove = rect.y - 16;
      const spaceBelow = vh - (rect.y + rect.height) - 24;

      let left = 12, top = 12;
      if (spaceRight >= bw + 14) {
        placement = 'right';
        left = rect.x + rect.width + 18;
        top = Math.max(12, Math.min(maxSafeTop, targetCy - bh / 2));
        bar.classList.add('arrow-left');
      } else if (spaceLeft >= bw + 14) {
        placement = 'left';
        left = rect.x - bw - 18;
        top = Math.max(12, Math.min(maxSafeTop, targetCy - bh / 2));
        bar.classList.add('arrow-right');
      } else if (spaceAbove >= bh + 14) {
        placement = 'above';
        left = Math.max(12, Math.min(vw - bw - 12, targetCx - bw / 2));
        top = Math.max(12, Math.min(maxSafeTop, rect.y - bh - 16));
        bar.classList.add('arrow-bottom');
      } else if (spaceBelow >= bh + 14 && (rect.y + rect.height + 16) <= maxSafeTop) {
        placement = 'below';
        left = Math.max(12, Math.min(vw - bw - 12, targetCx - bw / 2));
        top = rect.y + rect.height + 16;
        bar.classList.add('arrow-top');
      } else {
        placement = 'corner';
        left = Math.max(12, vw - bw - 16);
        top = 14;
      }
      left = Math.max(12, Math.min(vw - bw - 12, left));
      top = Math.max(12, Math.min(maxSafeTop, top));
      bar.style.left = Math.round(left) + 'px';
      bar.style.top = Math.round(top) + 'px';
      requestAnimationFrame(() => { if (window.__rptClampBar) window.__rptClampBar(); });
      if (arrow) {
        arrow.style.left = '';
        arrow.style.top = '';
        if (placement === 'right' || placement === 'left') {
          const arrowTop = Math.max(18, Math.min(bh - 28, targetCy - top - 5));
          arrow.style.top = Math.round(arrowTop) + 'px';
        } else if (placement === 'above' || placement === 'below') {
          const arrowLeft = Math.max(20, Math.min(bw - 30, targetCx - left - 5));
          arrow.style.left = Math.round(arrowLeft) + 'px';
        }
      }
    }

    tag.style.left = Math.max(4, Math.min(window.innerWidth - 180, rect.x)) + 'px';
    if (placement === 'above') {
      tag.style.top = Math.min(window.innerHeight - 30, rect.y + rect.height + 8) + 'px';
    } else {
      tag.style.top = Math.max(4, rect.y - 30) + 'px';
    }
  };

  window.addEventListener('DOMContentLoaded', () => {
    if (window.__rptCoachAction) {
      window.__rptCoachAction('sync', {});
    }
  });
})();
"""


def _is_delete_step(step: dict) -> bool:
    action = str(step.get("action") or "").lower()
    # Only interactive mutating actions (click / press) can actually trigger deletion; wait/check/goto never delete anything
    if action not in ("click", "press", ""):
        return False
    txt = " ".join([
        str(step.get("title") or ""),
        str(step.get("guide") or ""),
        str(step.get("instruction") or ""),
        str(step.get("selector") or ""),
        json.dumps(step.get("locator") or {}, ensure_ascii=False),
    ])
    return bool(re.search(r"删除|清空|移除|卸载|注销|销毁|delete|remove|destroy|purge|drop", txt, re.IGNORECASE))


def _prepare_human_steps(raw_steps: list) -> list:
    """Filter out purely mechanical machine wait/screenshot steps so humans aren't forced to click Next on empty pauses."""
    cleaned = []
    for s in raw_steps:
        act = str(s.get("action") or "").lower()
        title = str(s.get("title") or "").strip()
        if act == "screenshot" and not (s.get("guide") or s.get("instruction")):
            continue
        if act == "wait_ms":
            # Keep meaningful verification checkpoints (e.g. '核查...', '验证...'), drop pure '等待...' machine pauses
            if re.search(r"核查|验证|检查|确认|巡检|check|verify|assert", title, re.IGNORECASE):
                cp = dict(s)
                cp["action"] = "check"
                cleaned.append(cp)
            continue
        cleaned.append(s)
    return cleaned or list(raw_steps)


def _build_guide_text(step: dict) -> tuple[str, str]:
    """Generate plain-Chinese manual testing instruction and spotlight tag from a case step."""
    custom = (step.get("guide") or step.get("instruction") or "").strip()
    action = str(step.get("action") or "check").lower()
    title = str(step.get("title") or action).strip()
    url = str(step.get("url") or "")
    raw_val = str(step.get("value") or "")
    val = "（测试账号密码）" if raw_val in ("${QA_PASS}", "${RPT_LOGIN_PASS}") else raw_val
    loc = step.get("locator") or {}
    # Prefer human-readable label/text/name/title over raw CSS selectors
    friendly_target = (
        loc.get("text")
        or loc.get("name")
        or loc.get("label")
        or loc.get("placeholder")
        or title
        or step.get("selector")
        or loc.get("css")
        or "目标区域"
    )
    friendly_target = str(friendly_target).strip()

    if custom:
        tag = str(step.get("tag") or "").strip()
        if not tag:
            if action == "fill":
                tag = f"✏️ 填写这里：{val}" if val else "✏️ 填写这里"
            elif action == "click":
                tag = "👉 点击这里"
            elif action == "goto":
                tag = "🌐 点「替我执行」跳转"
            elif action in ("highlight", "inspect", "check"):
                tag = "👀 检查这里"
            else:
                tag = "👉 按指引操作"
        return custom, tag

    if action == "goto":
        return f"打开页面：{url}（可直接点下方「⚡ 替我执行」自动跳转），确认无白屏或报错。", "🌐 目标页面"
    if action == "ensure_login":
        return "确认已登录测试账号；如在登录页，请手动输入账号密码登录，或配置 .env 后点「⚡ 替我执行」。", "🔑 登录这里"
    if action == "click":
        return f"在页面上点击「{friendly_target}」（红框已标出位置），完成后点「下一步」。", "👉 点击这里"
    if action == "fill":
        return f"在红框标出的「{friendly_target}」输入框中填入：{val}", "✏️ 填写这里"
    if action == "upload":
        return f"在红框位置上传测试文件：{val or step.get('file', '')}", "📎 上传这里"
    if action == "press":
        return f"按下键盘按键：{val or step.get('key', 'Enter')}", "⌨️ 按键"
    if action in ("highlight", "inspect", "check", "note_bug"):
        return f"目视核对红框区域「{friendly_target}」，确认数据与排版符合下方检查点后点「下一步」。", "👀 检查这里"
    return f"按步骤「{title}」完成操作，确认无误后点「下一步」。", "👉 操作这里"


_TEMP_ATTR_RE = re.compile(
    r"\[\s*data-(?:rpt|tmp|temp|agent|solo|qa-tmp)[a-zA-Z0-9_-]*(?:\s*[\^*$|~]?=\s*(?:\"[^\"]*\"|'[^']*'|[^\]]*))?\s*\]"
)


def _locate_css_safe(page, css: str):
    raw = str(css or "").strip()
    if not raw or not _TEMP_ATTR_RE.search(raw):
        return page.locator(raw).first
    try:
        if page.locator(raw).count() > 0:
            return page.locator(raw).first
    except Exception:
        pass
    cleaned = _TEMP_ATTR_RE.sub("", raw).strip()
    return page.locator(cleaned or raw).first


def _resolve_locator(page, step: dict):
    sel = step.get("selector")
    loc = step.get("locator") or {}
    if isinstance(sel, str) and sel.strip():
        return _locate_css_safe(page, sel.strip())
    if isinstance(loc, dict) and loc:
        if loc.get("css"):
            return _locate_css_safe(page, loc["css"])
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
        tmp_mp4 = wm.with_name(wm.stem + ".tmp.mp4")
        trim_ss = 0.0
        try:
            import av
            c = av.open(str(wm))
            st = c.streams.video[0]
            tb = float(st.time_base)
            for i, fr in enumerate(c.decode(st)):
                if i % 3 != 0:
                    continue
                t = float(fr.pts) * tb if fr.pts is not None else (i / 25.0)
                if fr.to_ndarray(format="rgb24").std() > 12.0:
                    trim_ss = max(0.0, t - 0.3)
                    break
                if t > 180.0:
                    break
            c.close()
        except Exception:
            pass
        try:
            cmd = [ffmpeg_exe, "-y", "-err_detect", "ignore_err", "-i", str(wm)]
            if trim_ss >= 0.8:
                cmd.extend(["-ss", f"{trim_ss:.2f}"])
            cmd.extend([
                "-vf", "scale='min(1280,iw)':-2", "-r", "8",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(tmp_mp4),
            ])
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, check=True)
            if tmp_mp4.exists() and tmp_mp4.stat().st_size > 4096:
                tmp_mp4.replace(mp4)
                wm.unlink(missing_ok=True)
            else:
                tmp_mp4.unlink(missing_ok=True)
        except Exception:
            tmp_mp4.unlink(missing_ok=True)


def _save_bug_ticket(run_id: str, title: str, url: str, expected: str, actual: str, shot_path: str, level: str = "P1"):
    BUGS_STORE.parent.mkdir(parents=True, exist_ok=True)
    bugs = []
    if BUGS_STORE.exists():
        try:
            bugs = json.loads(BUGS_STORE.read_text(encoding="utf-8-sig"))
        except Exception:
            bugs = []
    bug_id = f"BUG-{datetime.now().strftime('%m%d%H%M%S')}-M"
    lv = str(level or "P1").strip().upper()
    if lv not in ("P0", "P1", "P2", "P3"):
        lv = "P1"
    rec = {
        "id": bug_id,
        "run_id": run_id,
        "target_type": "web",
        "title": title,
        "level": lv,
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
    raw_steps = data.get("steps") or []
    steps = _prepare_human_steps(raw_steps)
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
        launch_kw = {
            "headless": headless_test,
            "args": [
                f"--window-size={vp_w},{vp_h}",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                "--disable-background-timer-throttling",
                "--disable-features=CalculateNativeWinOcclusion",
            ],
        }
        try:
            browser = p.chromium.launch(channel="msedge", **launch_kw)
        except Exception:
            browser = p.chromium.launch(**launch_kw)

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
            is_del = _is_delete_step(step)
            if is_del:
                guide_txt = "⚠️【高危删除确认】" + guide_txt + "（请务必核实删除对象无误，已禁用自动执行）"
                hl_tag = "⚠️ 高危删除·请先确认"
            rect = None
            has_loc_spec = bool(step.get("selector") or step.get("locator"))
            if relocate and has_loc_spec:
                try:
                    loc = _resolve_locator(page, step)
                    if loc is not None:
                        try:
                            loc.wait_for(state="visible", timeout=1800)
                        except Exception:
                            pass
                        if loc.count() > 0:
                            loc.scroll_into_view_if_needed(timeout=1500)
                            rect = loc.bounding_box(timeout=1500)
                except Exception:
                    rect = None
                if rect is None and str(step.get("action") or "").lower() in ("click", "fill"):
                    state["notice"] = "当前视野暂未找到红框目标，可滚动页面、手动操作或点「重新定位」"
            ui_state = {
                "index": idx,
                "total": len(steps),
                "title": step.get("title") or step.get("action") or f"步骤 {idx + 1}",
                "guide": guide_txt,
                "expect": step.get("expect") or "",
                "notice": state["notice"],
                "autoDisabled": is_del,
                "toc": [str(s.get("title") or s.get("action") or f"步骤 {i+1}")[:28] for i, s in enumerate(steps)],
            }
            try:
                page.evaluate("s => window.__rptRenderCoach && window.__rptRenderCoach(s)", ui_state)
            except Exception:
                return
            if relocate:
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
                    case_auth = data.get("auth") or {}
                    u_val = str(
                        step.get("username")
                        or case_auth.get("username")
                        or os.environ.get("RPT_LOGIN_USER")
                        or os.environ.get("QA_USER")
                        or os.environ.get("QA_USERNAME")
                        or ""
                    ).strip()
                    p_val = str(
                        step.get("password")
                        or case_auth.get("password")
                        or os.environ.get("RPT_LOGIN_PASS")
                        or os.environ.get("QA_PASS")
                        or os.environ.get("QA_PASSWORD")
                        or ""
                    ).strip()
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
                        fill_val = str(step.get("value") or "")
                        if fill_val in ("${QA_PASS}", "${RPT_LOGIN_PASS}"):
                            fill_val = str(os.environ.get("RPT_LOGIN_PASS") or os.environ.get("QA_PASS") or os.environ.get("QA_PASSWORD") or "")
                            if not fill_val:
                                state["notice"] = "🔑 该步为密码框且未配置环境变量 QA_PASS，请手动输入密码后点「下一步」"
                                return False
                        loc.fill(fill_val, timeout=5000)
                        try:
                            loc.dispatch_event("input")
                            loc.dispatch_event("change")
                        except Exception:
                            pass
                        state["notice"] = "已替你填入内容，自动进入下一步"
                        return True
                    state["notice"] = "未找到该步输入框，请手动输入后点「下一步」"
                    return False
                elif act == "upload":
                    loc = _resolve_locator(page, step)
                    files = step.get("files") or ([step.get("file")] if step.get("file") else [])
                    existing = [f for f in files if f and Path(str(f)).exists()]
                    if loc and loc.count() > 0 and existing:
                        loc.set_input_files(existing, timeout=8000)
                        page.wait_for_timeout(600)
                        state["notice"] = "已替你上传测试文件，自动进入下一步"
                        return True
                    state["notice"] = "未找到上传控件或本地测试文件，请手动选择文件上传后点「下一步」"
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
                # Auto-advance past initial redundant 'goto' step so user lands directly on first real action
                if len(steps) > 1 and str(steps[0].get("action") or "").lower() == "goto" and steps[0].get("url") == first_url:
                    state["results"].append({"step": 1, "title": steps[0].get("title", "打开首页"), "status": "PASS"})
                    state["index"] = 1
                    state["notice"] = "已自动打开目标页，直接按红框开始操作（可拖动本向导栏到任意角落）"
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
                    elif act == "jump":
                        target_i = int(payload.get("index", state["index"]))
                        if 0 <= target_i < len(steps):
                            state["index"] = target_i
                            state["notice"] = f"已跳转到第 {target_i + 1} 步"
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
                            state["notice"] = f"第 {state['index']} 步已通过 · 请点「⚡ 替我执行这一步」前往下一页，或手动切换"
                        else:
                            state["notice"] = f"第 {state['index']} 步已通过，请按红框指引操作"
                        sync_ui(relocate=True)
                    elif act == "bug":
                        cur = steps[state["index"]]
                        shot_file = out_dir / f"bug_{state['index'] + 1:02d}.png"
                        try:
                            # Temporarily hide the Coach Bar so the defect screenshot is 100% unobstructed
                            page.evaluate("() => { const b=document.getElementById('__rpt_coach_bar'); if(b) b.style.visibility='hidden'; }")
                            page.screenshot(path=str(shot_file))
                        except Exception:
                            pass
                        finally:
                            try:
                                page.evaluate("() => { const b=document.getElementById('__rpt_coach_bar'); if(b) b.style.visibility='visible'; }")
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
                            level=payload.get("level") or "P1",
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
