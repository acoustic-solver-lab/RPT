#!/usr/bin/env python3
"""
QuestPool (Web) CLI helper for AI Agents (web_solo_ctl.py).
Cleanly drives solo.py and the QuestPool Web Dashboard without PowerShell JSON quoting headaches.

Usage:
  py -3 web_solo_ctl.py ensure-dashboard
  py -3 web_solo_ctl.py cmd --port 39891 --json '{"action":"goto","url":"https://example.com"}'
  py -3 web_solo_ctl.py bug --title "..." --url "..." --expected "..." --actual "..." --fix-idea "..." --screenshot "..."
  py -3 web_solo_ctl.py claim --repo PATH [--worker questpool-web-hunter]
  py -3 web_solo_ctl.py notify-fixed --bug-id BUG-xxx --summary "..."
  py -3 web_solo_ctl.py verify --bug-id BUG-xxx --fixed true --evidence "..."
  py -3 web_solo_ctl.py reject --bug-id BUG-xxx --reason "..."
  py -3 web_solo_ctl.py dismiss --bug-id BUG-xxx --status DUPLICATE --reason "..."
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

_AUTO_ENGINE = Path(__file__).resolve().parents[3]
ENGINE_DIR = Path(os.environ.get("QUESTPOOL_WEB_ENGINE_DIR", str(_AUTO_ENGINE)))
DASHBOARD_PY = ENGINE_DIR / "scripts" / "dashboard.py"
BUGS_STORE = ENGINE_DIR / "memory" / "bugs_store.json"
DASHBOARD_BASE = os.environ.get("QUESTPOOL_DASHBOARD_URL", "http://127.0.0.1:39899").rstrip("/")
DEFAULT_REPO = os.environ.get("QUESTPOOL_REPO_DIR", "")


def _req(url: str, payload: dict | None = None, timeout: float = 25.0) -> dict:
    data = None
    headers = {}
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"ok": True, "raw": raw}


def _print(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2), flush=True)


def cmd_ensure_dashboard(_args):
    alive = False
    try:
        _req(f"{DASHBOARD_BASE}/api/bugs", timeout=2.5)
        alive = True
    except Exception:
        alive = False
    if not alive:
        if not DASHBOARD_PY.exists():
            _print({"ok": False, "error": f"dashboard.py not found at {DASHBOARD_PY}. Set QUESTPOOL_WEB_ENGINE_DIR."})
            sys.exit(1)
        flags = 0
        if os.name == "nt":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        subprocess.Popen(
            [sys.executable, str(DASHBOARD_PY), "--port", "39899"],
            cwd=str(ENGINE_DIR),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        t0 = time.time()
        while time.time() - t0 < 15.0:
            time.sleep(0.5)
            try:
                _req(f"{DASHBOARD_BASE}/api/bugs", timeout=2.0)
                alive = True
                break
            except Exception:
                pass
    _print({"ok": alive, "dashboard": DASHBOARD_BASE, "engine_dir": str(ENGINE_DIR)})


def cmd_solo_cmd(args):
    payload = json.loads(args.json)
    _print(_req(f"http://127.0.0.1:{args.port}/cmd", payload, timeout=45.0))


def cmd_bug(args):
    BUGS_STORE.parent.mkdir(parents=True, exist_ok=True)
    bugs = []
    if BUGS_STORE.exists():
        try:
            bugs = json.loads(BUGS_STORE.read_text(encoding="utf-8-sig"))
        except Exception:
            bugs = []
    bug_id = f"BUG-{datetime.now().strftime('%m%d%H%M%S')}-1"
    run_id = getattr(args, "run_id", "") or ""
    if not run_id and args.screenshot:
        parts = Path(args.screenshot).parts
        if "runs" in parts:
            idx = parts.index("runs")
            if idx + 1 < len(parts):
                run_id = parts[idx + 1]
    rec = {
        "id": bug_id,
        "run_id": run_id,
        "target_type": "web",
        "title": args.title,
        "level": args.level,
        "url": args.url,
        "source": args.source,
        "expected": args.expected,
        "actual": args.actual,
        "fix_idea": args.fix_idea,
        "screenshot": args.screenshot,
        "status": "OPEN",
        "round": 0,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "history": ["由 QuestPool Web Scout 实机看图与 F12 核实发现"],
    }
    bugs.insert(0, rec)
    BUGS_STORE.write_text(json.dumps(bugs[:200], ensure_ascii=False, indent=2), encoding="utf-8")
    _print({"ok": True, "bug": rec})


def cmd_claim(args):
    qs = urllib.parse.urlencode({"repo": args.repo, "worker": args.worker})
    _print(_req(f"{DASHBOARD_BASE}/api/bugs/next?{qs}", timeout=10.0))


def cmd_notify_fixed(args):
    _print(_req(f"{DASHBOARD_BASE}/api/bugs/notify-fixed", {
        "id": args.bug_id,
        "summary": args.summary,
    }, timeout=20.0))


def cmd_verify(args):
    fixed_bool = str(args.fixed).strip().lower() in ("1", "true", "yes", "pass")
    shot = (getattr(args, "screenshot", "") or "").strip()
    v_url = (getattr(args, "url", "") or "").strip()
    if fixed_bool:
        if not shot or not Path(shot).is_file():
            _print({
                "ok": False,
                "error": "⛔ 拒绝虚假验收：--fixed true 必须提供真实存在的验收后实拍截图（--screenshot <new.png>），严禁只登个录或只看 commit 就通过！",
            })
            sys.exit(2)
    qs = urllib.parse.urlencode({"id": args.bug_id})
    _print(_req(f"{DASHBOARD_BASE}/api/bugs/verify-result?{qs}", {
        "id": args.bug_id,
        "fixed": fixed_bool,
        "evidence": args.evidence,
        "remaining_issue": args.remaining,
        "verify_screenshot": shot,
        "verify_url": v_url,
    }))


def cmd_reject(args):
    qs = urllib.parse.urlencode({"id": args.bug_id})
    _print(_req(f"{DASHBOARD_BASE}/api/bugs/verify-result?{qs}", {
        "id": args.bug_id,
        "fixed": False,
        "evidence": "人工/复核驳回虚假验收",
        "remaining_issue": args.reason,
    }))


def cmd_dismiss(args):
    _print(_req(f"{DASHBOARD_BASE}/api/bugs/dismiss", {
        "id": args.bug_id,
        "status": args.status,
        "reason": args.reason,
    }))


def main():
    ap = argparse.ArgumentParser(description="QuestPool (Web) Agent CLI Helper")
    sub = ap.add_subparsers(dest="subcmd", required=True)

    p = sub.add_parser("ensure-dashboard")
    p.set_defaults(func=cmd_ensure_dashboard)

    p = sub.add_parser("cmd")
    p.add_argument("--port", type=int, default=39891)
    p.add_argument("--json", required=True)
    p.set_defaults(func=cmd_solo_cmd)

    p = sub.add_parser("bug")
    p.add_argument("--title", required=True)
    p.add_argument("--url", required=True)
    p.add_argument("--level", default="功能不一致")
    p.add_argument("--source", default="Scout 实机看图与 F12 核实")
    p.add_argument("--expected", required=True)
    p.add_argument("--actual", required=True)
    p.add_argument("--fix-idea", required=True)
    p.add_argument("--screenshot", default="")
    p.add_argument("--run-id", default="")
    p.set_defaults(func=cmd_bug)

    p = sub.add_parser("claim")
    p.add_argument("--repo", default=DEFAULT_REPO)
    p.add_argument("--worker", default="questpool-web-hunter")
    p.set_defaults(func=cmd_claim)

    p = sub.add_parser("notify-fixed")
    p.add_argument("--bug-id", required=True)
    p.add_argument("--summary", default="已完成修复并构建部署")
    p.set_defaults(func=cmd_notify_fixed)

    p = sub.add_parser("verify")
    p.add_argument("--bug-id", required=True)
    p.add_argument("--fixed", required=True)
    p.add_argument("--evidence", required=True)
    p.add_argument("--screenshot", default="", help="Required when --fixed true: path to post-fix PNG screenshot")
    p.add_argument("--url", default="", help="Verified target page URL (must not stay on /login)")
    p.add_argument("--remaining", default="")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("reject")
    p.add_argument("--bug-id", required=True)
    p.add_argument("--reason", default="复核截图未体现真实修复，打回重做")
    p.set_defaults(func=cmd_reject)

    p = sub.add_parser("dismiss")
    p.add_argument("--bug-id", required=True)
    p.add_argument("--status", default="DUPLICATE", choices=["DUPLICATE", "DISMISSED"])
    p.add_argument("--reason", default="重复或误报")
    p.set_defaults(func=cmd_dismiss)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
