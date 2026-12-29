#!/usr/bin/env python3
"""
Emergent QA Replay & Trace Web Console (dashboard.py)
Unified Zero-CLI visual control panel for BOTH Unity Games & Web Apps:
  - Web Browser Mode: Playwright + browser-use / solo recording, F12 console & HTTP error capture, Trace Viewer
    with burned-in Chinese HUD / 4-line red diagnosis cards / 2D mini-radar, run 0-token
    Unity replays, inspect 2D tactical radar trace replay, and close the auto-fix/verify loop.
  - Web Browser Mode: original browser-use 1.0 + emergent_agent + Playwright replay & trace.zip.
  - Shared Closed-Loop Ticket Pool (memory/bugs_store.json): auto-dispatch to DSH/Claude/Codex
    or desktop agent claim (/api/bugs/next), auto-verify on notify-fixed, bounce back up to 3 rounds.

Run: py -3 scripts/dashboard.py --port 39899
"""

import argparse
import json
import mimetypes
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from unity_sandbox_pool import UnitySandboxPool
except ImportError:
    class UnitySandboxPool:
        def __init__(self, *a, **kw): pass
        def status(self): return {"ok": False, "slots": [], "note": "web-only mode"}
        def list_slots(self): return []
        def acquire(self, *a, **kw): raise RuntimeError("UnitySandboxPool not available in questpool-web")
        def release(self, *a, **kw): pass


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
CASES_DIR = SKILL_ROOT / "cases"
RUNS_DIR = SKILL_ROOT / "runs"
REPLAY_PY = SKILL_ROOT / "scripts" / "replay.py"
GUIDE_PY = SKILL_ROOT / "scripts" / "guide.py"
EMERGENT_PY = SKILL_ROOT / "scripts" / "emergent_agent.py"
BROWSER_USE_PY = SKILL_ROOT / "scripts" / "browser_use_agent.py"
UNITY_AGENT_PY = SKILL_ROOT / "scripts" / "unity_agent.py"
UNITY_REPLAY_PY = SKILL_ROOT / "scripts" / "unity_replay.py"
UNITY_TRACE_HTML = SKILL_ROOT / "scripts" / "unity_trace_viewer.html"
TERM_SKILL_ROOT = Path(os.environ.get("QUESTPOOL_TERM_DIR", r"C:\Users\Lenovo\.agents\skills\questpool-term"))
TERM_RUNTIME_DIR = TERM_SKILL_ROOT / "runtime"
TERM_CTL_PY = TERM_SKILL_ROOT / "scripts" / "term_solo_ctl.py"
TERM_REPLAY_PY = TERM_SKILL_ROOT / "scripts" / "term_replay.py"
TERM_BUGS_STORE = TERM_RUNTIME_DIR / "bugs_store.json"
TERM_SESSIONS_JSON = TERM_RUNTIME_DIR / "sessions.json"
BUGS_STORE = SKILL_ROOT / "memory" / "bugs_store.json"
CASE_FAVS_STORE = SKILL_ROOT / "memory" / "case_favorites.json"
RUN_FAVS_STORE = SKILL_ROOT / "memory" / "run_favorites.json"


def _load_fav_set(store_path: Path) -> set:
    if store_path.exists():
        try:
            data = json.loads(store_path.read_text(encoding="utf-8-sig"))
            if isinstance(data, list):
                return set(str(x) for x in data if x)
        except Exception:
            pass
    return set()


def _toggle_fav_set(store_path: Path, item_key: str):
    key = str(item_key or "").strip()
    if not key:
        return False, False, []
    favs = _load_fav_set(store_path)
    if key in favs:
        favs.remove(key)
        is_fav = False
    else:
        favs.add(key)
        is_fav = True
    fav_list = sorted(favs)
    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.write_text(json.dumps(fav_list, ensure_ascii=False, indent=2), encoding="utf-8")
    return True, is_fav, fav_list


def load_case_favorites() -> set:
    return _load_fav_set(CASE_FAVS_STORE)


def toggle_case_favorite(filename: str):
    return _toggle_fav_set(CASE_FAVS_STORE, filename)


def load_run_favorites() -> set:
    return _load_fav_set(RUN_FAVS_STORE)


def toggle_run_favorite(run_id: str):
    return _toggle_fav_set(RUN_FAVS_STORE, run_id)
BUGS_LOCK = threading.Lock()
MAX_FIX_ROUNDS = 3

JOBS = {}
JOB_SEQ = 0
JOB_LOCK = threading.Lock()
REPO_QUEUES: dict[str, queue.Queue] = {}
QUEUE_LOCK = threading.Lock()
LIVE_FIXER_CFG = {"fixer": "antigravity-auto", "repo_dir": ""}
UNITY_POOL = UnitySandboxPool(max_slots=3)


def resolve_repo_dir(bug_url: str, requested_repo: str) -> str:
    req = (requested_repo or "").strip()
    return req or LIVE_FIXER_CFG["repo_dir"] or os.getcwd()


def list_cases():
    CASES_DIR.mkdir(parents=True, exist_ok=True)
    favs = load_case_favorites()
    items = []
    for p in sorted(CASES_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            items.append({
                "file": p.name,
                "name": data.get("name", p.stem),
                "target_type": data.get("target_type", "web"),
                "steps": len(data.get("steps", [])),
                "has_teardown": bool(data.get("teardown")),
                "bugs_count": len(data.get("bugs_discovered", [])),
                "favorite": p.name in favs,
            })
        except Exception as e:
            items.append({"file": p.name, "name": p.stem, "target_type": "web", "steps": 0, "favorite": p.name in favs, "error": str(e)})
    term_cases_dir = TERM_RUNTIME_DIR / "cases"
    if term_cases_dir.exists():
        for p in sorted(term_cases_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
                cmds = data.get("commands") or data.get("steps") or []
                items.append({
                    "file": p.name,
                    "name": f"终端回放：{data.get('case_name') or data.get('name') or p.stem}",
                    "target_type": "terminal",
                    "steps": len(cmds),
                    "has_teardown": False,
                    "bugs_count": 0,
                    "term_case_path": str(p),
                    "favorite": p.name in favs,
                })
            except Exception as e:
                items.append({"file": p.name, "name": p.stem, "target_type": "terminal", "steps": 0, "favorite": p.name in favs, "error": str(e)})
    items.sort(key=lambda x: 0 if x.get("favorite") else 1)
    _RUNS_CACHE["ts"] = time.time()
    _RUNS_CACHE["data"] = items
    return items


def _infer_run_context(run_id: str, case_name: str, report: dict | None, matched_bugs: list[dict], cases_url_map: dict[str, str]) -> tuple[str, str]:
    """Infer (project_name, login_url) for a recording run from report, case JSON, linked bugs, or name heuristics."""
    rep = report or {}
    login_url = str(rep.get("base_url") or rep.get("start_url") or rep.get("url") or "").strip()
    if not login_url:
        for res in (rep.get("results") or []):
            u = str(res.get("url") or "").strip()
            if u.startswith("http"):
                login_url = u
                break
    if not login_url:
        rid_l = (run_id or "").lower()
        cname_l = (case_name or "").lower()
        for ckey, curl in cases_url_map.items():
            if ckey and (ckey in rid_l or ckey in cname_l):
                login_url = curl
                break
    if not login_url:
        for b in matched_bugs:
            u = str(b.get("url") or "").strip()
            if u.startswith("http"):
                p = urllib.parse.urlparse(u)
                login_url = f"{p.scheme}://{p.netloc}" if p.netloc else u
                break

    project = str(rep.get("project") or "").strip()
    if not project:
        for b in matched_bugs:
            ctx = b.get("context") or {}
            if isinstance(ctx, dict) and ctx.get("project"):
                project = str(ctx["project"]).strip()
                break
    hay = f"{run_id} {case_name} {login_url}".lower()
    if not login_url:
        if "zhimo" in hay or "dsw" in hay or "paratera" in hay:
            login_url = "https://train.stg.paratera.com/"
        elif "calt" in hay or "paragateway" in hay or "pgw" in hay:
            login_url = "http://36.103.177.150:9000/login"
        elif "aero" in hay or "8010" in hay or "119" in hay:
            login_url = "http://127.0.0.1:28010/"
    if not project:
        if "calt" in hay or "paragateway" in hay or ":9000" in hay or "pgw" in hay:
            project = "CALT K8s · ParaGateway 网关与智模双平台"
        elif "zhimo" in hay or "train.stg.paratera.com" in hay or "dsw" in hay:
            project = "智模训推平台（Paratera AI Platform）"
        elif "aero" in hay or "119" in hay or "28010" in hay or "8010" in hay:
            project = "声学智能体平台（119 候选）"
        elif "unity" in hay:
            project = "Unity 视觉测试项目"
        elif login_url.startswith("http"):
            project = urllib.parse.urlparse(login_url).netloc or case_name
        else:
            project = case_name or run_id
    return project, login_url


_RUNS_CACHE = {"ts": 0.0, "data": None}
_CASES_URL_CACHE = {"ts": 0.0, "data": {}}


def list_runs(force: bool = False):
    now_ts = time.time()
    if not force and _RUNS_CACHE["data"] is not None and (now_ts - _RUNS_CACHE["ts"]) < 6.0:
        return _RUNS_CACHE["data"]
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    all_bugs = load_bugs()
    run_favs = load_run_favorites()
    if (now_ts - _CASES_URL_CACHE["ts"]) < 30.0 and _CASES_URL_CACHE["data"]:
        cases_meta_map = _CASES_URL_CACHE["data"]
    else:
        cases_meta_map = {}
        if CASES_DIR.exists():
            for cp in CASES_DIR.glob("*.json"):
                try:
                    cd = json.loads(cp.read_text(encoding="utf-8-sig"))
                    bu = str(cd.get("base_url") or "").strip()
                    if not bu:
                        for st in (cd.get("steps") or []):
                            if str(st.get("url") or "").startswith("http"):
                                bu = str(st["url"]).strip()
                                break
                    cases_meta_map[cp.stem.lower()] = {
                        "url": bu,
                        "steps": len(cd.get("steps") or []),
                        "name": str(cd.get("name") or "").strip(),
                    }
                except Exception:
                    pass
        _CASES_URL_CACHE["ts"] = now_ts
        _CASES_URL_CACHE["data"] = cases_meta_map
    cases_url_map = {k: v["url"] for k, v in cases_meta_map.items() if isinstance(v, dict) and v.get("url")}
    items = []
    for d in sorted([x for x in RUNS_DIR.iterdir() if x.is_dir()], key=lambda x: x.stat().st_mtime, reverse=True)[:60]:
        trace = d / "trace.zip"
        unity_trace = d / "emergent_trace.jsonl"
        report_p = d / "report.json"
        vid_dir = d / "video"
        videos = []
        if vid_dir.exists():
            raw_mp4s = [f for f in vid_dir.glob("*.mp4") if ".tmp." not in f.name.lower() and f.is_file() and f.stat().st_size >= 4096]
            raw_webms = [f for f in vid_dir.glob("*.webm") if ".tmp." not in f.name.lower() and f.is_file() and f.stat().st_size >= 4096]
            videos = sorted(raw_mp4s, key=lambda f: f.stat().st_size, reverse=True) + sorted(raw_webms, key=lambda f: f.stat().st_size, reverse=True)
        shots = sorted([f.name for f in d.glob("*.png")])
        report = None
        bugs_hit = 0
        fails = 0
        steps_done = 0
        target_type = "unity" if (unity_trace.exists() or "-unity" in d.name) else "web"
        if report_p.exists():
            try:
                report = json.loads(report_p.read_text(encoding="utf-8-sig"))
                if report.get("target_type"):
                    target_type = report["target_type"]
                res = report.get("results", [])
                steps_done = len(res)
                bugs_hit = sum(1 for r in res if r.get("status") == "BUG_REPRODUCED")
                fails = sum(1 for r in res if r.get("status") == "FAIL")
            except Exception:
                pass
        vid_name = f"video/{videos[0].name}" if videos else None
        vid_ext = videos[0].suffix.lstrip(".") if videos else "mp4"
        vid_bytes = videos[0].stat().st_size if videos else 0
        vid_mb = round(vid_bytes / (1024 * 1024), 2) if vid_bytes else 0
        rep_bug_id = str(report.get("bug_id", "") if report else "").strip()
        matched_bugs = [
            b for b in all_bugs
            if b.get("run_id") == d.name
            or (d.name and d.name in str(b.get("screenshot", "")))
            or (rep_bug_id and b.get("id") == rep_bug_id)
        ]
        run_bugs_cnt = len(matched_bugs)
        case_title = report.get("case", d.name) if report else d.name
        # Backfill real step count & readable case title from matching cases/*.json for solo runs
        dn_low = d.name.lower()
        m_ts_slug = re.match(r"^(\d{8}-\d{6})-(.+)$", dn_low)
        matched_meta = None
        if m_ts_slug:
            ts_part, rest_slug = m_ts_slug.group(1), m_ts_slug.group(2)
            exact_key = f"{rest_slug}-{ts_part}"
            matched_meta = cases_meta_map.get(exact_key) or cases_meta_map.get(rest_slug)
            if not matched_meta:
                for ck, cv in cases_meta_map.items():
                    if ts_part in ck or (len(rest_slug) >= 6 and rest_slug in ck):
                        matched_meta = cv
                        break
        if isinstance(matched_meta, dict):
            if steps_done == 0 and matched_meta.get("steps"):
                steps_done = int(matched_meta["steps"])
            if case_title == d.name and matched_meta.get("name"):
                case_title = matched_meta["name"]
        project_name, login_url = _infer_run_context(d.name, case_title, report, matched_bugs, cases_url_map)
        if case_title == d.name and project_name and project_name != d.name:
            m_t = re.match(r"^\d{4}(\d{2})(\d{2})-(\d{2})(\d{2})", d.name)
            ts_lbl = f"{m_t.group(1)}-{m_t.group(2)} {m_t.group(3)}:{m_t.group(4)} · " if m_t else ""
            case_title = f"{ts_lbl}{project_name}"
        linked_bugs = [
            {"id": b.get("id", ""), "title": b.get("title", ""), "status": b.get("status", "OPEN")}
            for b in matched_bugs[:8]
        ]
        items.append({
            "id": d.name,
            "case": case_title,
            "project": project_name,
            "login_url": login_url,
            "linked_bugs": linked_bugs,
            "target_type": target_type,
            "bug_id": rep_bug_id,
            "fixed": report.get("fixed") if report else None,
            "has_trace": trace.exists(),
            "has_unity_trace": unity_trace.exists() and unity_trace.stat().st_size > 0,
            "video": vid_name,
            "video_ext": vid_ext,
            "video_size_bytes": vid_bytes,
            "video_size_mb": vid_mb,
            "favorite": d.name in run_favs,
            "shots": shots,
            "steps_done": steps_done,
            "bugs_hit": bugs_hit,
            "run_bugs_count": run_bugs_cnt,
            "fails": fails,
        })
    if TERM_SESSIONS_JSON.exists():
        try:
            term_sessions = json.loads(TERM_SESSIONS_JSON.read_text(encoding="utf-8-sig"))
            for s in term_sessions[:50]:
                sid = s.get("session_id", "")
                rec_p = s.get("recording_path", "")
                log_p = s.get("log_path", "")
                shots_raw = s.get("screenshots") or []
                rec_rel = _term_path_to_rel(rec_p)
                log_rel = _term_path_to_rel(log_p)
                shots_rel = [_term_path_to_rel(x) for x in shots_raw if _term_path_to_rel(x)]
                vid_bytes = Path(rec_p).stat().st_size if rec_p and Path(rec_p).exists() else 0
                vid_mb = round(vid_bytes / (1024 * 1024), 2) if vid_bytes else 0
                run_bugs_cnt = sum(
                    1 for b in all_bugs
                    if sid and (b.get("run_id") == sid or sid in str(b.get("screenshot", "")) or sid in str(b.get("log_path", "")))
                )
                items.append({
                    "id": sid,
                    "case": f"终端任务：{s.get('case_name', sid)}",
                    "target_type": "terminal",
                    "bug_id": "",
                    "fixed": None,
                    "has_trace": False,
                    "has_unity_trace": False,
                    "video": rec_rel,
                    "video_ext": Path(rec_p).suffix.lstrip(".") if rec_p else "webp",
                    "video_size_bytes": vid_bytes,
                    "video_size_mb": vid_mb,
                    "favorite": sid in run_favs,
                    "term_log": log_rel,
                    "shots": shots_rel,
                    "steps_done": s.get("commands_count", 0),
                    "bugs_hit": s.get("alerts_count", 0),
                    "run_bugs_count": run_bugs_cnt,
                    "fails": 1 if s.get("status") == "FAILED" else 0,
                })
        except Exception:
            pass
    items.sort(key=lambda x: 0 if x.get("favorite") else 1)
    _RUNS_CACHE["ts"] = time.time()
    _RUNS_CACHE["data"] = items
    return items


def _spawn_job(label: str, cmd: list, kind: str = "browser", on_done=None, cwd: str | None = None, env: dict | None = None, stdin_text: str | None = None):
    global JOB_SEQ
    with JOB_LOCK:
        JOB_SEQ += 1
        jid = f"job-{JOB_SEQ}"
        if kind == "cli":
            start_msg = f"正在后台启动命令行任务: {label} ..."
        elif kind == "unity":
            start_msg = f"正在启动 Unity 游戏内核与录屏引擎: {label} ..."
        else:
            start_msg = f"正在启动独立浏览器: {label} ..."
        JOBS[jid] = {"id": jid, "kind": kind, "running": True, "case": label, "pid": None, "logs": [start_msg], "exit_code": None}

    done_ev = threading.Event()

    def runner():
        proc = subprocess.Popen(
            cmd,
            cwd=cwd or None,
            env=env,
            stdin=subprocess.PIPE if stdin_text is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        with JOB_LOCK:
            JOBS[jid]["pid"] = proc.pid
        if stdin_text is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_text.encode("utf-8"))
                proc.stdin.flush()
            except Exception:
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
        assert proc.stdout is not None

        def drain():
            try:
                for raw_line in iter(proc.stdout.readline, b""):
                    line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    with JOB_LOCK:
                        LOGS = JOBS[jid]["logs"]
                        LOGS.append(line)
                        if len(LOGS) > 250:
                            JOBS[jid]["logs"] = LOGS[-250:]
            except Exception:
                pass

        dt = threading.Thread(target=drain, daemon=True)
        dt.start()
        rc = proc.wait()
        dt.join(timeout=1.5)
        try:
            proc.stdout.close()
        except Exception:
            pass
        with JOB_LOCK:
            JOBS[jid]["running"] = False
            JOBS[jid]["exit_code"] = rc
            JOBS[jid]["logs"].append(f"=== 任务结束 (exit_code={rc}) ===")
        done_ev.set()
        if on_done:
            try:
                on_done(rc, jid)
            except Exception:
                pass

    threading.Thread(target=runner, daemon=True).start()
    verb = {"cli": "已在后台拉起命令行任务", "unity": "已拉起 Unity 录屏测试任务"}.get(kind, "已拉起独立浏览器")
    return True, f"{verb}「{label}」({jid})", done_ev


def _spawn_unity_slot_job(label: str, source_exe: str, build_cmd_fn, attach: bool = False):
    """Allocate a lightweight junctioned sandbox slot (or bypass when attach=True),
    sync latest DLLs, assign non-overlapping bridge ports, run the Unity job, and release slot on exit."""
    if attach:
        cmd = build_cmd_fn(None)
        ok, msg, _ = _spawn_job(label, cmd, kind="unity")
        return ok, msg

    global JOB_SEQ
    with JOB_LOCK:
        JOB_SEQ += 1
        jid = f"job-{JOB_SEQ}"
        JOBS[jid] = {
            "id": jid,
            "kind": "unity",
            "running": True,
            "case": label,
            "pid": None,
            "slot_id": None,
            "logs": [f"正在为「{label}」分配空闲 Unity 沙盒槽位并同步最新 DLL..."],
            "exit_code": None,
        }

    def runner():
        slot = None
        try:
            slot = UNITY_POOL.acquire(source_exe, label=label, job_id=jid, timeout=1800.0)
            if not slot:
                with JOB_LOCK:
                    JOBS[jid]["running"] = False
                    JOBS[jid]["exit_code"] = -1
                    JOBS[jid]["logs"].append("=== 等待空闲沙盒槽位超时 ===")
                return

            with JOB_LOCK:
                JOBS[jid]["slot_id"] = slot["id"]
                JOBS[jid]["case"] = f"[槽位{slot['id']}] {label}"
                JOBS[jid]["logs"].append(
                    f"已分配槽位 #{slot['id']} ({slot['slot_dir']}) | 端口={slot['emergent_port']}/{slot['dev_port']}/{slot['cli_port']}"
                )

            cmd = build_cmd_fn(slot)
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
            )
            with JOB_LOCK:
                JOBS[jid]["pid"] = proc.pid
            assert proc.stdout is not None

            def drain():
                try:
                    for raw_line in iter(proc.stdout.readline, b""):
                        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                        with JOB_LOCK:
                            LOGS = JOBS[jid]["logs"]
                            LOGS.append(line)
                            if len(LOGS) > 250:
                                JOBS[jid]["logs"] = LOGS[-250:]
                except Exception:
                    pass

            dt = threading.Thread(target=drain, daemon=True)
            dt.start()
            rc = proc.wait()
            dt.join(timeout=1.5)
            try:
                proc.stdout.close()
            except Exception:
                pass
            with JOB_LOCK:
                JOBS[jid]["running"] = False
                JOBS[jid]["exit_code"] = rc
                JOBS[jid]["logs"].append(f"=== 槽位 #{slot['id']} 任务结束 (exit_code={rc}) ===")
        except Exception as exc:
            with JOB_LOCK:
                JOBS[jid]["running"] = False
                JOBS[jid]["exit_code"] = -1
                JOBS[jid]["logs"].append(f"=== 槽位启动异常: {exc} ===")
        finally:
            if slot is not None:
                UNITY_POOL.release(slot["id"])

    threading.Thread(target=runner, daemon=True, name=f"unity-slot-{jid}").start()
    return True, f"已提交多窗口 Unity 任务「{label}」({jid})，自动分配独立沙盒槽位与端口"


def start_replay(case_file: str, slow: int, headless: bool, exe_override: str = ""):
    target = CASES_DIR / Path(case_file).name
    if not target.exists():
        return False, f"用例不存在: {case_file}"
    try:
        meta = json.loads(target.read_text(encoding="utf-8-sig"))
    except Exception:
        meta = {}
    if meta.get("target_type") == "unity":
        src_exe = exe_override or meta.get("exe") or os.environ.get("QUESTPOOL_UNITY_EXE", "")

        def _build_replay_cmd(slot):
            cmd = [sys.executable, str(UNITY_REPLAY_PY), str(target), "--slow", str(slow)]
            if slot:
                cmd.extend([
                    "--exe", slot["exe_path"],
                    "--emergent-port", str(slot["emergent_port"]),
                    "--dev-port", str(slot["dev_port"]),
                    "--cli-port", str(slot["cli_port"]),
                    "--slot-id", str(slot["id"]),
                ])
            elif exe_override:
                cmd.extend(["--exe", exe_override])
            if headless:
                cmd.append("--headless")
            return cmd

        return _spawn_unity_slot_job(f"Unity回放 {target.name}", src_exe, _build_replay_cmd, attach=False)

    cmd = [sys.executable, str(REPLAY_PY), str(target), "--slow", str(slow), "--keep-open", "4"]
    if headless:
        cmd.append("--headless")
    ok, msg, _ = _spawn_job(target.name, cmd, kind="browser")
    return ok, msg


def _term_path_to_rel(p_str: str) -> str:
    if not p_str:
        return ""
    try:
        p = Path(p_str).resolve()
        root = TERM_RUNTIME_DIR.resolve()
        if str(p).lower().startswith(str(root).lower()):
            return p.relative_to(root).as_posix()
    except Exception:
        pass
    return ""


def start_term_run(case_name: str, shell: str, cmd_text: str, cwd: str = "", stall_seconds: int = 60):
    if not TERM_CTL_PY.exists():
        return False, f"未找到 questpool-term 技能脚本: {TERM_CTL_PY}"
    case_name = re.sub(r"[^a-zA-Z0-9_-]+", "-", (case_name or "term-job").strip()) or "term-job"
    shell = (shell or "powershell").strip()
    cmd_text = (cmd_text or "").strip()
    if not cmd_text:
        return False, "请先填写要执行的终端命令"
    port = 39892
    runner = (
        f"import subprocess, sys, time; "
        f"ctl={str(TERM_CTL_PY)!r}; "
        f"subprocess.run([sys.executable, ctl, 'start', '--port', '{port}', '--case-name', {case_name!r}, '--stall-seconds', '{int(stall_seconds)}'] + (['--cwd', {cwd!r}] if {bool(cwd.strip())} else []), check=True); "
        f"time.sleep(1.0); "
        f"r = subprocess.run([sys.executable, ctl, 'run', '--port', '{port}', '--shell', {shell!r}, '--cmd', {cmd_text!r}]); "
        f"subprocess.run([sys.executable, ctl, 'close', '--port', '{port}']); "
        f"sys.exit(r.returncode)"
    )
    ok, msg, _ = _spawn_job(f"终端录屏 {case_name}", [sys.executable, "-c", runner], kind="cli")
    return ok, msg


def start_term_replay(case_file: str):
    if not TERM_REPLAY_PY.exists():
        return False, f"未找到 term_replay.py: {TERM_REPLAY_PY}"
    target = (TERM_RUNTIME_DIR / "cases" / Path(case_file).name).resolve()
    if not target.exists():
        return False, f"终端用例不存在: {target.name}"
    ok, msg, _ = _spawn_job(f"终端回放 {target.name}", [sys.executable, str(TERM_REPLAY_PY), str(target)], kind="cli")
    return ok, msg


def load_all_bugs_merged():
    merged = list(load_bugs())
    if TERM_BUGS_STORE.exists():
        try:
            tbugs = json.loads(TERM_BUGS_STORE.read_text(encoding="utf-8-sig"))
            for tb in tbugs:
                item = dict(tb)
                item.setdefault("target_type", "terminal")
                if not item.get("url") and item.get("cmd"):
                    item["url"] = item["cmd"]
                merged.append(item)
        except Exception:
            pass
    return merged


def delete_bug_by_id(bug_id: str) -> tuple[bool, str]:
    bid = (bug_id or "").strip()
    if not bid:
        return False, "缺少工单 ID"
    items = load_bugs()
    kept = [b for b in items if b.get("id") != bid]
    if len(kept) < len(items):
        save_bugs(kept)
        return True, f"已删除工单 {bid}"
    if TERM_BUGS_STORE.exists():
        try:
            titems = json.loads(TERM_BUGS_STORE.read_text(encoding="utf-8-sig"))
            tkept = [b for b in titems if b.get("id") != bid]
            if len(tkept) < len(titems):
                TERM_BUGS_STORE.write_text(json.dumps(tkept, ensure_ascii=False, indent=2), encoding="utf-8")
                return True, f"已删除终端工单 {bid}"
        except Exception as e:
            return False, f"删除终端工单失败: {e}"
    return False, f"未找到工单 {bid}"


def load_bugs():
    with BUGS_LOCK:
        if BUGS_STORE.exists():
            try:
                return json.loads(BUGS_STORE.read_text(encoding="utf-8-sig"))
            except Exception:
                return []
        return []


def normalize_bug_level(raw_level: str, title: str = "") -> str:
    raw = str(raw_level or "").strip().lower()
    txt = f"{raw} {str(title or '').lower()}"
    if re.search(r"\bp0\b|阻塞|崩溃|白屏|死锁|卡死|无法下单|无法结账|权限不足|403|500|blocker|crash", raw) or re.search(r"\bp0\b|阻塞|崩溃", txt):
        return "P0"
    if re.search(r"\bp1\b|功能|核心|失效|404|接口|异常|报错|数据|数值|终端|major|broken", raw):
        return "P1"
    if re.search(r"\bp2\b|界面|ui|布局|遮挡|截断|裁切|排版|显示|交互|视觉|状态|体验|minor", raw):
        return "P2"
    if re.search(r"\bp3\b|文案|建议|优化|拼写|trivial", raw):
        return "P3"
    return "P1"


def create_bug_ticket(body: dict):
    """Thread-safe REST ticket creation (POST /api/bugs) with dedup, P0-P3 normalization, and optional base64 screenshot."""
    title = str(body.get("title") or "").strip()
    if not title:
        return False, "缺少必填字段 title", None
    url = str(body.get("url") or "").strip()
    level = normalize_bug_level(body.get("level", ""), title)
    run_id = str(body.get("run_id") or "").strip()
    shot_path = str(body.get("screenshot") or "").strip()
    shot_b64 = str(body.get("screenshot_b64") or "").strip()
    if shot_b64 and not shot_path:
        try:
            import base64
            if "," in shot_b64:
                shot_b64 = shot_b64.split(",", 1)[1]
            raw_img = base64.b64decode(shot_b64)
            target_dir = RUNS_DIR / (run_id or f"{time.strftime('%Y%m%d-%H%M%S')}-api-bugs")
            target_dir.mkdir(parents=True, exist_ok=True)
            img_file = target_dir / f"bug_{time.strftime('%H%M%S')}.png"
            img_file.write_bytes(raw_img)
            shot_path = str(img_file)
            if not run_id:
                run_id = target_dir.name
        except Exception:
            pass

    with BUGS_LOCK:
        items = []
        if BUGS_STORE.exists():
            try:
                items = json.loads(BUGS_STORE.read_text(encoding="utf-8-sig"))
            except Exception:
                items = []
        # Deduplicate active ticket with same title & url
        for existing in items:
            if (
                str(existing.get("title") or "").strip() == title
                and str(existing.get("url") or "").strip() == url
                and existing.get("status") not in ("FIXED", "DISMISSED")
            ):
                return True, f"已存在相同活跃工单（自动去重）：{existing.get('id')}", existing
        bug_id = str(body.get("id") or "").strip() or f"BUG-{time.strftime('%m%d%H%M%S')}-{len(items) + 1}"
        rec = {
            "id": bug_id,
            "run_id": run_id,
            "target_type": str(body.get("target_type") or "web").strip() or "web",
            "title": title,
            "level": level,
            "url": url,
            "source": str(body.get("source") or "RPT REST API (/api/bugs)").strip(),
            "expected": str(body.get("expected") or "功能与页面表现符合预期").strip(),
            "actual": str(body.get("actual") or title).strip(),
            "fix_idea": str(body.get("fix_idea") or "").strip(),
            "screenshot": shot_path,
            "status": "OPEN",
            "round": 0,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "history": [f"通过 POST /api/bugs 自动登记入池（级别 {level}）"],
        }
        items.insert(0, rec)
        BUGS_STORE.parent.mkdir(parents=True, exist_ok=True)
        BUGS_STORE.write_text(json.dumps(items[:300], ensure_ascii=False, indent=2), encoding="utf-8")
        return True, f"已登记缺陷工单：{bug_id}", rec


def save_bugs(items):
    with BUGS_LOCK:
        BUGS_STORE.parent.mkdir(parents=True, exist_ok=True)
        BUGS_STORE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def claim_next_bug(req_repo: str = "", worker_name: str = "desktop"):
    """Atomically claim the next OPEN/STILL_BROKEN bug under BUGS_LOCK so concurrent sessions never double-claim."""
    with BUGS_LOCK:
        items = []
        if BUGS_STORE.exists():
            try:
                items = json.loads(BUGS_STORE.read_text(encoding="utf-8-sig"))
            except Exception:
                items = []
        picked = None
        for b in items:
            st = b.get("status", "")
            if st in ("OPEN", "STILL_BROKEN") and int(b.get("round", 0)) < MAX_FIX_ROUNDS:
                if req_repo:
                    resolved = resolve_repo_dir(b.get("url", ""), req_repo)
                    if resolved.lower() != req_repo.lower():
                        continue
                picked = b
                break
        if not picked:
            return None
        picked["round"] = int(picked.get("round", 0)) + 1
        picked["fixer"] = worker_name or "desktop"
        picked["repo_dir"] = req_repo or picked.get("repo_dir") or LIVE_FIXER_CFG["repo_dir"]
        picked["status"] = f"FIXING_R{picked['round']}"
        picked.setdefault("history", []).append(f"第 {picked['round']} 轮：已由桌面端 Agent ({picked['fixer']}) 原子领单修复")
        BUGS_STORE.parent.mkdir(parents=True, exist_ok=True)
        BUGS_STORE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        return dict(picked)


def _ensure_repo_worker(repo_dir: str) -> queue.Queue:
    key = str(Path(repo_dir).resolve()).lower() if repo_dir else "default"
    with QUEUE_LOCK:
        if key not in REPO_QUEUES:
            q: queue.Queue = queue.Queue()
            REPO_QUEUES[key] = q

            def worker():
                while True:
                    task = q.get()
                    try:
                        _run_fix_task_now(task)
                    except Exception as e:
                        print(f"[repo-worker] error: {e}", flush=True)
                        try:
                            bid = task.get("bug_id", "")
                            if bid:
                                items_err = load_bugs()
                                b_err = next((x for x in items_err if x.get("id") == bid), None)
                                if b_err and str(b_err.get("status", "")).startswith(("QUEUED_", "FIXING_")):
                                    r_cur = int(b_err.get("round", 1))
                                    b_err["status"] = "OPEN" if r_cur <= 1 else "STILL_BROKEN"
                                    b_err["round"] = max(0, r_cur - 1)
                                    b_err.setdefault("history", []).append(f"派发执行异常已回滚待处理：{e}")
                                    save_bugs(items_err)
                        except Exception:
                            pass
                    finally:
                        q.task_done()

            threading.Thread(target=worker, daemon=True, name=f"fix-worker-{key[-12:]}").start()
        return REPO_QUEUES[key]


def _run_fix_task_now(task: dict):
    bug_id = task["bug_id"]
    fixer = task["fixer"]
    repo_dir = task["repo_dir"]
    extra_feedback = task.get("extra_feedback", "")

    items = load_bugs()
    bug = next((b for b in items if b.get("id") == bug_id), None)
    if not bug:
        return
    rnd = int(bug.get("round", 1))
    bug["status"] = f"FIXING_R{rnd}"
    bug.setdefault("history", []).append(f"第 {rnd} 轮：{fixer} 正在仓库 {repo_dir} 执行修复")
    save_bugs(items)

    callback_cmd = (
        f"Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:39899/api/bugs/notify-fixed' "
        f"-ContentType 'application/json; charset=utf-8' "
        f"-Body (@{{id='{bug_id}'; summary='已完成修复并部署'}} | ConvertTo-Json)"
    )

    if bug.get("target_type") == "unity":
        exe_path = bug.get("exe_path", "")
        sandbox_plugins = str(Path(exe_path).parent / "BepInEx" / "plugins") if exe_path else ""
        prompt = (
            f"请你修复下面这条 Unity 游戏实机测试发现的缺陷（第 {rnd} 轮）：\n"
            f"- 缺陷编号：{bug['id']}\n"
            f"- 标题：{bug['title']}\n"
            f"- 游戏场景/阶段：{bug.get('scene', bug.get('url', ''))} ({bug.get('phase', '')})\n"
            f"- 触发坐标：{bug.get('coords', '')}\n"
            f"- 判定依据：{bug.get('source', '')}\n"
            f"- 预期效果：{bug.get('expected', '')}\n"
            f"- 实际现象：{bug.get('actual', '')}\n"
            f"- 改进建议：{bug.get('fix_idea', '')}\n"
            f"- 遥测轨迹文件：{bug.get('trace_path', '')}\n"
            f"- 诊断截图：{bug.get('screenshot', '')}\n"
            + (f"- 上一轮自动验收打回原因：{extra_feedback}\n" if extra_feedback else "")
            + "\n请在当前 Unity Mod 仓库定位并修复 C# 源码（例如 ModSource/**），使用 `dotnet build <proj> -c Release --nologo -v minimal` 编译确认 0 errors，"
            + "将编译产物 DLL 部署到主目录 `BepInEx\\plugins\\`"
            + (f" 以及测试沙盒 `{sandbox_plugins}`（如文件被占用先重命名为 `.old_<HHmmss>` 再拷贝）" if sandbox_plugins else "")
            + f"。完成后务必执行下面命令通知 QA 工具自动拉起 Unity 游戏复测并录屏验收：\n{callback_cmd}"
        )
    else:
        ctx = bug.get("context") or {}
        ctx_lines = []
        if ctx:
            ctx_lines.append("## 环境与项目上下文（已自动注入，无需重复摸排）")
            for k, v in ctx.items():
                if v:
                    ctx_lines.append(f"- {k}：{v}")
        ctx_block = ("\n".join(ctx_lines) + "\n\n") if ctx_lines else ""
        prompt = (
            f"请你作为修复工程师，直接处理下面这条 RPT 工单（第 {rnd} 轮）：\n\n"
            f"## 工单信息\n"
            f"- 缺陷编号：{bug['id']}\n"
            f"- 类型：{bug.get('target_type', 'web')}\n"
            f"- 标题：{bug['title']}\n"
            f"- 执行命令 / 页面地址：{bug.get('cmd') or bug.get('url','')}\n"
            f"- 关联仓库：{repo_dir}\n"
            f"- 判定依据：{bug.get('source','')}\n"
            f"- 预期效果：{bug.get('expected','')}\n"
            f"- 实际现象：{bug.get('actual','')}\n"
            f"- 改进建议：{bug.get('fix_idea','')}\n"
            + (f"- 实拍截图：{bug.get('screenshot','')}（请先用 glance.cmd 查看截图确认现场）\n" if bug.get("screenshot") else "")
            + (f"- 完整日志：{bug.get('log_path','')}\n" if bug.get("log_path") else "")
            + (f"- 上一轮自动验收打回原因：{extra_feedback}\n" if extra_feedback else "")
            + "\n"
            + ctx_block
            + f"## 执行要求\n"
            + f"1. 根据上述上下文直接定位根因并修复（Web 缺陷修代码构建部署，终端/环境缺陷直接登录目标主机排查修复并复测原命令退出码=0）。\n"
            + f"2. 完成后务必执行下面命令通知 RPT 看板进入复测验收：\n{callback_cmd}"
        )

    if fixer == "desktop":
        # Wait for any local desktop Agent session (Antigravity / Claude / Codex / DSH) to claim via GET /api/bugs/next
        bug["status"] = "OPEN" if rnd <= 1 else "STILL_BROKEN"
        bug["round"] = max(0, rnd - 1)
        bug.setdefault("history", []).append("已放入待领单队列（等待桌面端 Agent 轮询 GET /api/bugs/next 领单修复）")
        save_bugs(items)
        return

    if fixer in ("antigravity", "antigravity-auto"):
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        proj_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
        if not ls_addr or not csrf:
            bug["status"] = "OPEN" if rnd <= 1 else "STILL_BROKEN"
            bug["round"] = max(0, rnd - 1)
            bug.setdefault("history", []).append("未检测到 ANTIGRAVITY_LS_ADDRESS，已转为等待反重力会话主动领单")
            save_bugs(items)
            return
        payload = {
            "title": f"QA修复 {bug_id} R{rnd}: {bug['title'][:28]}",
            "tags": ["emergent-qa", bug.get("target_type") or "web"],
            "prompt": [{"text": prompt}],
        }
        if proj_id:
            payload["projectId"] = proj_id
        try:
            req = urllib.request.Request(
                f"http://{ls_addr}/product.v1.ConversationService/CreateConversation",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Connect-Protocol-Version": "1",
                    "x-antigravity-csrf-token": csrf,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as r:
                resp = json.loads(r.read().decode("utf-8", errors="replace"))
            cid = (resp.get("conversation") or {}).get("id", "")
            bug["status"] = f"FIXING_R{rnd}"
            bug["conversation_id"] = cid
            bug.setdefault("history", []).append(f"已自动创建反重力修复会话 ({cid or 'ok'})，等待修复后回调 /api/bugs/notify-fixed")
            save_bugs(items)
        except Exception as ex:
            bug["status"] = "OPEN" if rnd <= 1 else "STILL_BROKEN"
            bug["round"] = max(0, rnd - 1)
            bug.setdefault("history", []).append(f"自动创建反重力会话失败 ({ex})，已放回待领单队列")
            save_bugs(items)
        return

    pfile = SKILL_ROOT / "memory" / f"fix_prompt_{bug_id}.txt"
    pfile.write_text(prompt, encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if env.get("QA_API_KEY") and not env.get("OPENAI_API_KEY"):
        env["OPENAI_API_KEY"] = env["QA_API_KEY"]
    if fixer == "claude":
        exe = "claude.cmd" if os.name == "nt" else "claude"
        cmd = [exe, "-p"]
    elif fixer == "codex":
        exe = "codex.cmd" if os.name == "nt" else "codex"
        cmd = [exe, "exec", "-"]
    else:
        exe = "dsh.cmd" if os.name == "nt" else "dsh"
        cmd = [exe, "--profile", "headless", "--approval-policy", "never", "-"]

    _, _, done_ev = _spawn_job(f"AI修复[{fixer}] {bug_id} R{rnd}", cmd, kind="cli", cwd=repo_dir, env=env, stdin_text=prompt)
    done_ev.wait()
    time.sleep(1.5)
    # Fallback auto-verify: if fixer exited cleanly without calling /api/bugs/notify-fixed, trigger verification automatically!
    items_after = load_bugs()
    b_after = next((b for b in items_after if b.get("id") == bug_id), None)
    if b_after and b_after.get("status") == f"FIXING_R{rnd}":
        vcfg = b_after.get("verify_cfg") or {}
        trigger_bug_verify(
            bug_id,
            fix_summary=f"{fixer} 第 {rnd} 轮执行结束，自动触发复测验收",
            model=vcfg.get("model", os.environ.get("QA_MODEL", "gpt-4o-mini")),
            username=vcfg.get("username", ""),
            password=vcfg.get("password", ""),
            exe=vcfg.get("exe", ""),
        )


def dispatch_bugs_batch(ids: list[str], fixer: str, repo_dir: str, verify_cfg: dict | None = None):
    """Merge multiple selected tickets into 1 coordinated fixing session per repo (prevents spawning N separate conversations)."""
    clean_ids = [str(x or "").strip() for x in ids if str(x or "").strip()]
    if not clean_ids:
        return False, [], ["未选择任何工单"], "未选择任何工单"
    if len(clean_ids) == 1:
        ok, msg = dispatch_bug_to_fixer(clean_ids[0], fixer, repo_dir, verify_cfg=verify_cfg)
        return ok, ([clean_ids[0]] if ok else []), ([] if ok else [msg]), msg

    items = load_bugs()
    by_repo: dict[str, list[dict]] = {}
    fail_msgs: list[str] = []
    for bid in clean_ids:
        bug = next((b for b in items if b.get("id") == bid), None)
        if not bug:
            fail_msgs.append(f"{bid}: 未找到缺陷")
            continue
        cur_st = str(bug.get("status") or "")
        if cur_st.startswith("FIXING_") or cur_st.startswith("QUEUED_"):
            fail_msgs.append(f"{bid}: 已在处理中 ({cur_st})")
            continue
        resolved = resolve_repo_dir(bug.get("url", ""), repo_dir)
        by_repo.setdefault(resolved, []).append(bug)

    if not by_repo:
        return False, [], fail_msgs, f"批量派发未执行：{'; '.join(fail_msgs[:3])}"

    ok_ids: list[str] = []
    session_notes: list[str] = []

    for r_dir, group in by_repo.items():
        # Prepare all tickets in this repo group
        ticket_blocks = []
        for idx, bug in enumerate(group, 1):
            bid = bug["id"]
            bug["round"] = int(bug.get("round", 0)) + 1
            bug["fixer"] = fixer
            bug["repo_dir"] = r_dir
            if verify_cfg:
                bug["verify_cfg"] = verify_cfg
            rnd = bug["round"]
            cb_cmd = (
                f"Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:39899/api/bugs/notify-fixed' "
                f"-ContentType 'application/json; charset=utf-8' "
                f"-Body (@{{id='{bid}'; summary='已完成修复并部署'}} | ConvertTo-Json)"
            )
            ticket_blocks.append(
                f"### [{idx}/{len(group)}] {bid}（第 {rnd} 轮）\n"
                f"- 标题：{bug.get('title', '')}\n"
                f"- 页面/命令：{bug.get('cmd') or bug.get('url', '')}\n"
                f"- 预期：{bug.get('expected', '')}\n"
                f"- 实际现象：{bug.get('actual', '')}\n"
                + (f"- 建议：{bug.get('fix_idea', '')}\n" if bug.get("fix_idea") else "")
                + (f"- 实拍截图：{bug.get('screenshot', '')}\n" if bug.get("screenshot") else "")
                + f"- 修完单条后立即回调：`{cb_cmd}`\n"
            )

        batch_prompt = (
            f"请你作为修复工程师，在同一个会话中统筹修复下面 {len(group)} 条同仓库 RPT 缺陷工单"
            f"（关联仓库：{r_dir}）。\n"
            f"要求：\n"
            f"1. 统一在当前仓库排查、修复、构建并部署，避免多会话并发改代码冲突。\n"
            f"2. 每修完并验证好一条工单，立即执行该条下方的 `/api/bugs/notify-fixed` 回调通知看板进入独立盲测。\n\n"
            + "\n".join(ticket_blocks)
        )

        if fixer in ("antigravity", "antigravity-auto"):
            ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
            csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
            proj_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
            if not ls_addr or not csrf:
                for bug in group:
                    bug["status"] = "OPEN" if bug["round"] <= 1 else "STILL_BROKEN"
                    bug["round"] = max(0, bug["round"] - 1)
                    bug.setdefault("history", []).append("未检测到 ANTIGRAVITY_LS_ADDRESS，已放回待领单队列")
                fail_msgs.append(f"{r_dir}: 未检测到 ANTIGRAVITY_LS_ADDRESS")
                continue
            first_t = str(group[0].get("title") or "")[:20]
            payload = {
                "title": f"QA批量修复 {len(group)}条: {first_t}",
                "tags": ["emergent-qa", "batch-fix"],
                "prompt": [{"text": batch_prompt}],
            }
            if proj_id:
                payload["projectId"] = proj_id
            try:
                req = urllib.request.Request(
                    f"http://{ls_addr}/product.v1.ConversationService/CreateConversation",
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Connect-Protocol-Version": "1",
                        "x-antigravity-csrf-token": csrf,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15) as r:
                    resp = json.loads(r.read().decode("utf-8", errors="replace"))
                cid = (resp.get("conversation") or {}).get("id", "")
                for bug in group:
                    bug["status"] = f"FIXING_R{bug['round']}"
                    bug["conversation_id"] = cid
                    bug.setdefault("history", []).append(f"已合并入批量修复会话 ({cid or 'ok'}，共 {len(group)} 条)")
                    ok_ids.append(bug["id"])
                session_notes.append(f"1 个反重力会话承接 {len(group)} 条")
            except Exception as ex:
                for bug in group:
                    bug["status"] = "OPEN" if bug["round"] <= 1 else "STILL_BROKEN"
                    bug["round"] = max(0, bug["round"] - 1)
                fail_msgs.append(f"创建批量会话失败: {ex}")
        elif fixer == "desktop":
            for bug in group:
                bug["status"] = "OPEN" if bug["round"] <= 1 else "STILL_BROKEN"
                bug["round"] = max(0, bug["round"] - 1)
                bug.setdefault("history", []).append(f"已批量加入待领单队列（共 {len(group)} 条）")
                ok_ids.append(bug["id"])
            session_notes.append(f"已放入待领单队列 {len(group)} 条")
        else:
            # CLI fixers (claude / codex / dsh): run 1 single merged CLI job for the whole repo group
            for bug in group:
                bug["status"] = f"FIXING_R{bug['round']}"
                bug.setdefault("history", []).append(f"已合并入 {fixer} 批量修复任务（共 {len(group)} 条）")
                ok_ids.append(bug["id"])
            env = dict(os.environ)
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            if env.get("QA_API_KEY") and not env.get("OPENAI_API_KEY"):
                env["OPENAI_API_KEY"] = env["QA_API_KEY"]
            if fixer == "claude":
                cmd = ["claude.cmd" if os.name == "nt" else "claude", "-p"]
            elif fixer == "codex":
                cmd = ["codex.cmd" if os.name == "nt" else "codex", "exec", "-"]
            else:
                cmd = ["dsh.cmd" if os.name == "nt" else "dsh", "--profile", "headless", "--approval-policy", "never", "-"]
            _spawn_job(f"AI批量修复[{fixer}] {len(group)}条", cmd, kind="cli", cwd=r_dir, env=env, stdin_text=batch_prompt)
            session_notes.append(f"1 个 {fixer} 任务承接 {len(group)} 条")

    save_bugs(items)
    summary = (
        f"批量派发完成：已合并派发 {len(ok_ids)} 条（{'；'.join(session_notes)}）"
        + (f"，跳过/失败 {len(fail_msgs)} 条（{'; '.join(fail_msgs[:3])}）" if fail_msgs else "")
    )
    return len(ok_ids) > 0, ok_ids, fail_msgs, summary


def dispatch_bug_to_fixer(bug_id: str, fixer: str, repo_dir: str, extra_feedback: str = "", verify_cfg: dict | None = None):
    items = load_bugs()
    bug = next((b for b in items if b.get("id") == bug_id), None)
    if not bug:
        return False, f"未找到缺陷 {bug_id}"
    cur_st = str(bug.get("status") or "")
    if cur_st.startswith("FIXING_") or cur_st.startswith("QUEUED_"):
        return False, f"工单 {bug_id} 当前已在处理中（{cur_st}），已防重拦截，避免重复拉起并发会话"
    bug["round"] = int(bug.get("round", 0)) + 1
    bug["fixer"] = fixer
    resolved_repo = resolve_repo_dir(bug.get("url", ""), repo_dir)
    bug["repo_dir"] = resolved_repo
    if verify_cfg:
        bug["verify_cfg"] = verify_cfg
    bug["status"] = f"QUEUED_R{bug['round']}"
    bug.setdefault("history", []).append(f"第 {bug['round']} 轮：已进入 {fixer} 修复队列 ({resolved_repo})")
    save_bugs(items)

    q = _ensure_repo_worker(resolved_repo)
    q.put({"bug_id": bug_id, "fixer": fixer, "repo_dir": resolved_repo, "extra_feedback": extra_feedback})
    return True, f"已将 {bug_id} 加入 {fixer} 串行修复队列（{resolved_repo}，第 {bug['round']} 轮，当前排队 {q.qsize()} 个）"


def cancel_bug_dispatch(bug_id: str):
    items = load_bugs()
    bug = next((b for b in items if b.get("id") == bug_id), None)
    if not bug:
        return False, f"未找到缺陷 {bug_id}"
    cur_st = str(bug.get("status") or "")
    if not (cur_st.startswith("QUEUED_") or cur_st.startswith("FIXING_") or cur_st == "VERIFYING"):
        return False, f"工单 {bug_id} 当前状态为 {cur_st}，无需取消"
    # Stop any running CLI job referencing this bug_id
    with JOB_LOCK:
        for j in JOBS.values():
            if j.get("running") and bug_id in str(j.get("name", "")):
                proc = j.get("proc")
                if proc and proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                j["running"] = False
                j.setdefault("logs", []).append(f"=== 用户手动取消工单 {bug_id} 派发 ===")
    # If dispatched to Antigravity, also terminate/remove that spawned conversation via ConversationService
    cid = str(bug.get("conversation_id") or "").strip()
    agy_note = ""
    if cid:
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        if ls_addr and csrf:
            try:
                req = urllib.request.Request(
                    f"http://{ls_addr}/product.v1.ConversationService/DeleteConversation",
                    data=json.dumps({"conversationId": cid}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Connect-Protocol-Version": "1",
                        "x-antigravity-csrf-token": csrf,
                    },
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=8).read()
                agy_note = f"，并已终止反重力会话 {cid[:8]}"
            except Exception as ex:
                agy_note = f"（终止反重力会话失败：{ex}）"
        bug["conversation_id"] = ""
    old_fixer = bug.get("fixer", "")
    bug["round"] = max(0, int(bug.get("round", 1)) - 1)
    bug["status"] = "OPEN" if bug["round"] == 0 else "STILL_BROKEN"
    bug.setdefault("history", []).append(f"用户手动取消派发（原状态 {cur_st} / {old_fixer}）{agy_note}，已退回 {bug['status']}")
    save_bugs(items)
    return True, f"已取消 {bug_id} 派发并退回 {bug['status']}{agy_note}"


def trigger_bug_verify(bug_id: str, fix_summary: str = "", model: str = "", username: str = "", password: str = "", exe: str = "", spawn_agent: bool = False):
    items = load_bugs()
    bug = next((b for b in items if b.get("id") == bug_id), None)
    if not bug:
        return False, f"未找到缺陷 {bug_id}"
    if bug.get("status") == "VERIFYING":
        return True, f"{bug_id} 正在验收中，跳过重复触发"
    vcfg = bug.get("verify_cfg") or {}
    use_model = model or vcfg.get("model") or os.environ.get("QA_MODEL", "gpt-4o-mini")
    cb_url = f"http://127.0.0.1:39899/api/bugs/verify-result?id={urllib.parse.quote(bug_id)}"

    if bug.get("target_type") == "unity":
        use_exe = exe or vcfg.get("exe") or bug.get("exe_path") or os.environ.get("QUESTPOOL_UNITY_EXE", "")
        bug["status"] = "VERIFYING"
        bug.setdefault("history", []).append(f"收到修复完成通知（{fix_summary or '手动触发'}），分配独立 Unity 沙盒槽位开始实机录屏复测")
        save_bugs(items)

        def _build_verify_cmd(slot):
            cmd = [
                sys.executable, str(UNITY_AGENT_PY),
                "--mode", "verify",
                "--bug-id", bug_id,
                "--fix-summary", fix_summary or "已完成修复",
                "--model", use_model,
                "--callback-url", cb_url,
                "--vision",
                "--headless",
            ]
            if slot:
                cmd.extend([
                    "--exe", slot["exe_path"],
                    "--exe-override",
                    "--emergent-port", str(slot["emergent_port"]),
                    "--dev-port", str(slot["dev_port"]),
                    "--cli-port", str(slot["cli_port"]),
                    "--slot-id", str(slot["id"]),
                ])
            elif use_exe:
                cmd.extend(["--exe", use_exe])
            if vcfg.get("width"):
                cmd.extend(["--width", str(vcfg["width"])])
            if vcfg.get("height"):
                cmd.extend(["--height", str(vcfg["height"])])
            if vcfg.get("timescale"):
                cmd.extend(["--timescale", str(vcfg["timescale"])])
            return cmd

        return _spawn_unity_slot_job(f"Unity自动验收 {bug_id}", use_exe, _build_verify_cmd, attach=False)

    use_user = username or vcfg.get("username") or ""
    use_pass = password or vcfg.get("password") or ""
    bug["status"] = "VERIFYING"
    if not spawn_agent:
        bug.setdefault("history", []).append(f"收到修复完成通知（{fix_summary or '研发回调'}），已进入 VERIFYING 待验队列，等待独立 QA Harness 复测")
        save_bugs(items)
        return True, f"{bug_id} 已进入 VERIFYING 待验队列，等待独立 QA 裁判复测（如需立即拉起内置 browser-use，请传 auto_verify=true）"
    bug.setdefault("history", []).append(f"收到修复完成通知（{fix_summary or '手动触发'}），开始 browser-use 自动复测验收")
    save_bugs(items)

    cmd = [
        sys.executable, str(BROWSER_USE_PY),
        "--mode", "verify",
        "--bug-id", bug_id,
        "--fix-summary", fix_summary or "已完成修复",
        "--model", use_model,
        "--username", use_user,
        "--password", use_pass,
        "--callback-url", cb_url,
    ]
    ok, msg, _ = _spawn_job(f"自动验收 {bug_id}", cmd, kind="browser")
    return ok, msg


def _extract_png_from_text(text: str) -> str:
    if not text:
        return ""
    m = re.search(r'([A-Za-z]:\\[^\s"\'<>|]+?\.png|/[^\s"\'<>|]+?\.png)', text, re.IGNORECASE)
    if m and Path(m.group(1)).is_file():
        return m.group(1)
    return ""


def handle_verify_result(
    bug_id: str,
    fixed: bool,
    evidence: str,
    remaining_issue: str,
    verify_screenshot: str = "",
    verify_url: str = "",
):
    items = load_bugs()
    bug = next((b for b in items if b.get("id") == bug_id), None)
    if not bug:
        return False, "bug not found"
    if fixed:
        # === 反摆烂 5 道服务端硬门禁（任一条不过直接拒绝 FIXED）===
        orig_shot = str(bug.get("screenshot") or "").strip()
        orig_url = str(bug.get("url") or "").strip()
        v_shot = (verify_screenshot or "").strip() or _extract_png_from_text(evidence)
        v_url = (verify_url or "").strip()

        # 门禁 1: 必须有真实存在的新实拍截图（>=15KB，且不能拿缺陷原图顶包）
        if not v_shot:
            msg = "⛔ 拒绝虚假验收：未提供验收后的新实拍截图（verify_screenshot）。严禁仅凭代码提交/构建/HTTP 200 直接通过，必须真机进入目标页面截图。"
            bug.setdefault("history", []).append(msg)
            save_bugs(items)
            return False, msg
        v_path = Path(v_shot)
        if not v_path.is_file() or v_path.stat().st_size < 15360:
            msg = f"⛔ 拒绝虚假验收：验收截图不存在或文件过小（{v_shot}），疑似空白图或伪造路径。"
            bug.setdefault("history", []).append(msg)
            save_bugs(items)
            return False, msg
        if orig_shot:
            try:
                if v_path.resolve() == Path(orig_shot).resolve():
                    msg = "⛔ 拒绝虚假验收：验收截图与缺陷原图是同一个文件，严禁拿旧图顶包。"
                    bug.setdefault("history", []).append(msg)
                    save_bugs(items)
                    return False, msg
            except Exception:
                pass
        # 校验新图修改时间不能早于工单创建时间（允许 60s 缓冲）
        try:
            c_str = str(bug.get("created_at") or "").strip()
            if c_str:
                from datetime import datetime as _dt
                c_ts = _dt.strptime(c_str, "%Y-%m-%d %H:%M:%S").timestamp()
                if v_path.stat().st_mtime + 60 < c_ts:
                    msg = f"⛔ 拒绝虚假验收：验收截图时间早于工单创建时间（{c_str}），严禁拿历史旧图顶包。"
                    bug.setdefault("history", []).append(msg)
                    save_bugs(items)
                    return False, msg
        except Exception:
            pass

        # 门禁 2: 禁止停在登录页过审
        orig_path = urllib.parse.urlparse(orig_url).path.rstrip("/").lower() if orig_url else ""
        v_path_url = urllib.parse.urlparse(v_url).path.rstrip("/").lower() if v_url else ""
        if v_url and any(k in v_path_url for k in ("/login", "/signin", "/auth")) and not any(k in orig_path for k in ("/login", "/signin", "/auth")):
            msg = f"⛔ 拒绝摆烂验收：验收页面仍停留在登录页（{v_url}），未进入目标业务页面（{orig_url}）。"
            bug.setdefault("history", []).append(msg)
            save_bugs(items)
            return False, msg

        # 门禁 3: 若原缺陷在具体业务子路由，禁止只停在根首页 '/' 过审
        if orig_path and orig_path not in ("", "/", "/home", "/dashboard") and v_url and v_path_url in ("", "/"):
            msg = f"⛔ 拒绝摆烂验收：验收页面停留在根首页（{v_url}），未进入缺陷复现路由（{orig_path}）。"
            bug.setdefault("history", []).append(msg)
            save_bugs(items)
            return False, msg

        # 门禁 4: 证据描述不得过短
        if len((evidence or "").strip()) < 10:
            msg = "⛔ 拒绝虚假验收：evidence 过短，请写清在目标页面的真实操作与视觉/DOM 核验结果。"
            bug.setdefault("history", []).append(msg)
            save_bugs(items)
            return False, msg

        bug["status"] = "FIXED"
        bug["verify_screenshot"] = str(v_path)
        if v_url:
            bug["verify_url"] = v_url
        bug["verified_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        bug.setdefault("history", []).append(f"✅ 第 {bug.get('round', 1)} 轮验收通过（实拍图：{v_path.name}）：{evidence}")
        save_bugs(items)
        return True, "已通过硬门禁校验并标记为已解决"
    else:
        bug["status"] = "STILL_BROKEN"
        msg = f"❌ 第 {bug.get('round', 1)} 轮验收未通过：{evidence} {remaining_issue}".strip()
        bug.setdefault("history", []).append(msg)
        save_bugs(items)
        if bug.get("fixer") in ("desktop", "antigravity", "antigravity-auto", "dsh-desktop"):
            return True, "验收未通过，已放回待修复队列，等待桌面端 Agent 认领下一轮修复"
        if int(bug.get("round", 0)) < MAX_FIX_ROUNDS and bug.get("fixer") and bug.get("repo_dir"):
            dispatch_bug_to_fixer(bug_id, bug["fixer"], bug["repo_dir"], extra_feedback=msg, verify_cfg=bug.get("verify_cfg"))
            return True, f"验收未通过，已自动打回给 {bug['fixer']} 重新排队修复（第 {int(bug.get('round',0))+1} 轮）"
        return True, "已打回为 STILL_BROKEN，工单已重新进入待修复队列（等待 Harness 领单或手动派发）"


def start_emergent(
    start_url: str,
    goal: str,
    model: str,
    max_steps: int,
    headless: bool,
    username: str = "",
    password: str = "",
    duration_minutes: float = 0.0,
    engine: str = "browser-use",
    vision: bool = True,
    auto_fix: bool = False,
    fixer: str = "dsh",
    repo_dir: str = "",
):
    mode_txt = f"限时 {duration_minutes:g} 分钟(无限步)" if duration_minutes > 0 else f"{max_steps} 步"
    loop_tag = f"·全自动→{fixer}" if auto_fix else ""
    auto_args = [
        "--auto-dispatch-url", "http://127.0.0.1:39899/api/bugs/auto-dispatch",
        "--fixer", fixer,
        "--repo-dir", repo_dir,
    ] if auto_fix else []

    if engine == "browser-use":
        cmd = [
            sys.executable, str(BROWSER_USE_PY),
            "--mode", "explore",
            "--model", model,
            "--start-url", start_url,
            "--goal", goal,
            "--max-steps", str(max(12, max_steps if max_steps < 100 else 25)),
            "--duration-minutes", str(duration_minutes),
            "--username", username,
            "--password", password,
        ] + auto_args
        if vision:
            cmd.append("--vision")
        if headless:
            cmd.append("--headless")
        ok, msg, _ = _spawn_job(f"魔改browser-use({model}·{mode_txt}{loop_tag})", cmd, kind="browser")
        return ok, msg

    cmd = [
        sys.executable, str(EMERGENT_PY),
        "--model", model,
        "--start-url", start_url,
        "--goal", goal,
        "--max-steps", str(max_steps),
        "--duration-minutes", str(duration_minutes),
        "--username", username,
        "--password", password,
    ] + auto_args
    if headless:
        cmd.append("--headless")
    ok, msg, _ = _spawn_job(f"自主涌现({model}·{mode_txt}{loop_tag})", cmd, kind="browser")
    return ok, msg


def start_unity_emergent(body: dict):
    exe = str(body.get("exe") or "").strip()
    scene = str(body.get("scene") or "park").strip()
    model = str(body.get("model") or os.environ.get("QA_MODEL", "gpt-4o-mini")).strip()
    goal = str(body.get("goal") or "按真实玩法规则自主探索，排查 3D 卡模、镜头遮挡、战斗判定与 C# 异常").strip()
    max_steps = int(body.get("max_steps", 15))
    duration_minutes = float(body.get("duration_minutes", 0.0))
    width = int(body.get("width", 960))
    height = int(body.get("height", 540))
    timescale = float(body.get("timescale", 1.5))
    emg_port = int(body.get("emergent_port", 18899))
    dev_port = int(body.get("dev_port", 18420))
    cli_port = int(body.get("cli_port", 18998))
    attach = bool(body.get("attach", False))
    enable_duty = bool(body.get("enable_duty", True))
    vision = bool(body.get("vision", True))
    headless = bool(body.get("headless", False))
    auto_fix = bool(body.get("auto_fix", False))
    fixer = str(body.get("fixer") or LIVE_FIXER_CFG["fixer"] or "claude")
    repo_dir = str(body.get("repo_dir") or LIVE_FIXER_CFG["repo_dir"] or "")

    mode_txt = f"限时 {duration_minutes:g} 分钟" if duration_minutes > 0 else f"{max_steps} 步"
    loop_tag = f"·全自动→{fixer}" if auto_fix else ""

    def _build_explore_cmd(slot):
        use_exe = slot["exe_path"] if slot else exe
        use_emg = slot["emergent_port"] if slot else emg_port
        use_dev = slot["dev_port"] if slot else dev_port
        use_cli = slot["cli_port"] if slot else cli_port
        cmd = [
            sys.executable, str(UNITY_AGENT_PY),
            "--mode", "explore",
            "--exe", use_exe,
            "--scene", scene,
            "--model", model,
            "--goal", goal,
            "--max-steps", str(max_steps),
            "--duration-minutes", str(duration_minutes),
            "--width", str(width),
            "--height", str(height),
            "--timescale", str(timescale),
            "--emergent-port", str(use_emg),
            "--dev-port", str(use_dev),
            "--cli-port", str(use_cli),
        ]
        if slot:
            cmd.extend(["--slot-id", str(slot["id"])])
        if attach:
            cmd.append("--attach")
        if not enable_duty:
            cmd.append("--no-duty")
        if vision:
            cmd.append("--vision")
        if headless:
            cmd.append("--headless")
        if auto_fix:
            cmd.extend([
                "--auto-dispatch-url", "http://127.0.0.1:39899/api/bugs/auto-dispatch",
                "--fixer", fixer,
                "--repo-dir", repo_dir,
            ])
        return cmd

    return _spawn_unity_slot_job(
        f"Unity探索({Path(exe).stem if exe else 'Game'}·{scene or 'default'}·{mode_txt}{loop_tag})",
        exe,
        _build_explore_cmd,
        attach=attach,
    )


def stop_active_job(job_id: str = ""):
    with JOB_LOCK:
        targets = [JOBS[job_id]] if (job_id and job_id in JOBS and JOBS[job_id]["running"]) else [j for j in JOBS.values() if j["running"]]
    if not targets:
        return False, "当前没有正在运行的任务"
    for j in targets:
        pid = j.get("pid")
        if pid:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    os.kill(pid, 9)
            except Exception:
                pass
        with JOB_LOCK:
            j["running"] = False
            j["logs"].append("=== 用户手动停止 ===")
    return True, f"已停止 {len(targets)} 个任务"


TERM_COACH_PY = Path(r"C:\Users\Lenovo\.agents\skills\questpool-term\scripts\term_coach.py")


def start_guide(case_file: str):
    p = CASES_DIR / Path(case_file).name
    if not p.exists():
        return False, f"找不到用例文件: {case_file}"
    try:
        case_data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        case_data = {}
    if (case_data.get("mode") == "terminal" or case_data.get("target_type") == "terminal") and TERM_COACH_PY.exists():
        cmd = [sys.executable, str(TERM_COACH_PY), "--case", str(p)]
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
            return True, f"已以独立进程启动终端人工向导 {p.name}（看板重启不会影响向导窗口）"
        ok, msg, _ = _spawn_job(f"终端人工向导 {p.name}", cmd, kind="browser")
        return ok, msg
    if not GUIDE_PY.exists():
        return False, "当前环境未安装 guide.py"
    cmd = [sys.executable, str(GUIDE_PY), "--case", str(p)]
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
        return True, f"已以独立进程启动人工测试向导 {p.name}（看板重启不会影响向导窗口）"
    ok, msg, _ = _spawn_job(f"人工测试向导 {p.name}", cmd, kind="browser")
    return ok, msg


def _build_generic_portable_py() -> str:
    return '''#!/usr/bin/env python3
"""RPT Exported Portable Step-by-Step Coach (Zero-RPT Standalone)."""
import json, os, shutil, subprocess, sys, tkinter as tk, webbrowser, zipfile
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, simpledialog

try:
    from PIL import ImageGrab
    HAS_PIL = True
except Exception:
    HAS_PIL = False

APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CASE_FILE = APP_DIR / "case.json"


def main():
    if not CASE_FILE.exists():
        messagebox.showerror("缺少用例文件", f"未找到 {CASE_FILE}")
        return
    data = json.loads(CASE_FILE.read_text(encoding="utf-8-sig"))
    steps = data.get("terminal_steps") or data.get("steps") or []
    if not steps:
        messagebox.showerror("空用例", "case.json 中没有可执行步骤")
        return
    base_url = data.get("base_url", "")
    ssh_host = data.get("ssh_host", "") or (data.get("env") or {}).get("ssh_host", "")
    if ssh_host and (data.get("mode") == "terminal" or data.get("target_type") == "terminal"):
        wt = shutil.which("wt.exe") or shutil.which("wt")
        if wt:
            subprocess.Popen([wt, "-w", "new", "--title", f"部署终端 ({ssh_host})", "ssh", "-o", "ServerAliveInterval=15", ssh_host])
        elif os.name == "nt":
            subprocess.Popen(["powershell.exe", "-NoExit", "-Command", f"ssh -o ServerAliveInterval=15 {ssh_host}"], creationflags=subprocess.CREATE_NEW_CONSOLE)

    idx = [0]
    root = tk.Tk()
    root.title(f"便携向导 — {data.get('name', 'RPT Case')}")
    root.attributes("-topmost", True)
    root.configure(bg="#0f172a")
    w, h = 660, 420
    sw = root.winfo_screenwidth()
    root.geometry(f"{w}x{h}+{max(20, sw - w - 28)}+28")

    lbl_phase = tk.Label(root, text="", bg="#1d4ed8", fg="#fff", font=("Microsoft YaHei UI", 10, "bold"), padx=10, pady=4)
    lbl_phase.pack(anchor="w", padx=14, pady=(12, 4))
    lbl_title = tk.Label(root, text="", bg="#0f172a", fg="#f8fafc", font=("Microsoft YaHei UI", 12, "bold"), wraplength=620, justify="left")
    lbl_title.pack(anchor="w", padx=14, pady=(2, 4))
    lbl_guide = tk.Label(root, text="", bg="#0f172a", fg="#cbd5e1", font=("Microsoft YaHei UI", 10), wraplength=620, justify="left")
    lbl_guide.pack(anchor="w", padx=14, pady=(0, 6))
    txt_cmd = tk.Text(root, height=3, bg="#020617", fg="#38bdf8", font=("Consolas", 10), relief="flat", wrap="word", padx=8, pady=6)
    txt_cmd.pack(fill="x", padx=14, pady=(0, 6))
    lbl_expect = tk.Label(root, text="", bg="#1e293b", fg="#86efac", font=("Microsoft YaHei UI", 9), wraplength=620, justify="left", padx=8, pady=5)
    lbl_expect.pack(fill="x", padx=14, pady=(0, 6))
    lbl_toast = tk.Label(root, text="", bg="#0f172a", fg="#fbbf24", font=("Microsoft YaHei UI", 9))
    lbl_toast.pack(anchor="w", padx=14)
    btns = tk.Frame(root, bg="#0f172a")
    btns.pack(fill="x", padx=14, pady=(8, 12))

    def step_cmd(st):
        return st.get("cmd") or st.get("url") or base_url or ""

    def do_action():
        st = steps[idx[0]]
        val = step_cmd(st)
        if val.startswith("http://") or val.startswith("https://"):
            webbrowser.open(val)
            root.clipboard_clear(); root.clipboard_append(val)
            lbl_toast.config(text=f"🌐 已打开 {val}")
        elif val:
            root.clipboard_clear(); root.clipboard_append(val)
            lbl_toast.config(text="✅ 已复制到剪贴板")

    def export_issue():
        st = steps[idx[0]]
        actual = simpledialog.askstring("标记异常打包", f"步骤：{st.get('title', '')}\\n请输入报错现象：", parent=root)
        if actual is None:
            return
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        out_dir = APP_DIR / "issue_report"
        out_dir.mkdir(parents=True, exist_ok=True)
        shot = out_dir / f"ISSUE-{ts}.png"
        if HAS_PIL:
            root.withdraw(); root.update()
            try:
                ImageGrab.grab().save(str(shot))
            finally:
                root.deiconify(); root.attributes("-topmost", True)
        zp = out_dir / f"ISSUE-{ts}.zip"
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("report.json", json.dumps({"step": idx[0] + 1, "title": st.get("title", ""), "cmd_or_url": step_cmd(st), "actual": actual}, ensure_ascii=False, indent=2))
            if shot.exists():
                zf.write(shot, arcname="screenshot.png")
                shot.unlink(missing_ok=True)
        messagebox.showinfo("已生成异常包", f"异常排查包已保存：\\n{zp}", parent=root)

    def render():
        st = steps[idx[0]]
        val = step_cmd(st)
        lbl_phase.config(text=f"第 {idx[0]+1} / {len(steps)} 步")
        lbl_title.config(text=st.get("title") or st.get("action") or f"步骤 {idx[0]+1}")
        lbl_guide.config(text=st.get("guide") or "按下方命令/网址操作并核对验收点。")
        txt_cmd.config(state="normal"); txt_cmd.delete("1.0", "end"); txt_cmd.insert("1.0", val); txt_cmd.config(state="disabled")
        lbl_expect.config(text="验收点：" + (st.get("expect") or "无报错且符合预期"))
        btn_act.config(text=("🌐 打开页面" if val.startswith("http") else "📋 复制命令"))
        btn_prev.config(state=("normal" if idx[0] > 0 else "disabled"))
        btn_next.config(text=("🎉 完成" if idx[0] == len(steps) - 1 else "下一步 →"))
        lbl_toast.config(text="")

    btn_prev = tk.Button(btns, text="← 上一步", command=lambda: (idx.__setitem__(0, max(0, idx[0]-1)), render()), bg="#334155", fg="#fff", relief="flat", padx=10, pady=5)
    btn_prev.pack(side="left")
    btn_act = tk.Button(btns, text="📋 复制命令", command=do_action, bg="#2563eb", fg="#fff", relief="flat", padx=10, pady=5)
    btn_act.pack(side="left", padx=6)
    tk.Button(btns, text="🐞 标记异常打包", command=export_issue, bg="#dc2626", fg="#fff", relief="flat", padx=10, pady=5).pack(side="left", padx=6)
    btn_next = tk.Button(btns, text="下一步 →", command=lambda: (idx.__setitem__(0, min(len(steps)-1, idx[0]+1)), render()), bg="#16a34a", fg="#fff", relief="flat", padx=12, pady=5)
    btn_next.pack(side="right")
    render()
    root.mainloop()


if __name__ == "__main__":
    main()
'''


def _find_case_screenshots(case_path: Path, case_data: dict) -> list[Path]:
    """Find the most relevant run directory screenshots for a given case so exported manuals include real visuals."""
    stem = case_path.stem.lower()
    # Extract core slug (e.g. 'solo-orangehrm-57-benchmark-20261224-121742' -> 'orangehrm-57-benchmark')
    slug = re.sub(r"^solo-", "", stem)
    slug = re.sub(r"-\d{8}-\d{6}$", "", slug).strip("-")
    matched_dir = None
    if RUNS_DIR.exists():
        dirs = sorted([d for d in RUNS_DIR.iterdir() if d.is_dir()], key=lambda x: x.stat().st_mtime, reverse=True)
        for d in dirs:
            dn = d.name.lower()
            if slug and slug in dn:
                pngs = sorted([f for f in d.glob("*.png") if f.name.lower() != "latest.png" and f.stat().st_size > 2048])
                if pngs:
                    matched_dir = d
                    break
    if matched_dir is None:
        return []
    pngs = sorted([f for f in matched_dir.glob("*.png") if f.name.lower() != "latest.png" and f.stat().st_size > 2048])
    return pngs


def _manual_step_info(step: dict) -> tuple[str, str, str, bool]:
    """Return (title, plain_instruction, expect, is_delete) for an operation manual step."""
    act = str(step.get("action") or "check").lower()
    title = str(step.get("title") or act).strip()
    url = str(step.get("url") or "").strip()
    raw_val = str(step.get("value") or "")
    val = "（测试账号密码）" if raw_val in ("${QA_PASS}", "${RPT_LOGIN_PASS}") else raw_val
    loc = step.get("locator") or {}
    friendly = str(
        loc.get("text") or loc.get("name") or loc.get("label") or loc.get("placeholder") or title or loc.get("css") or "目标区域"
    ).strip()
    custom = (step.get("guide") or step.get("instruction") or "").strip()
    if custom:
        instr = custom
    elif act == "goto":
        instr = f"在浏览器中打开页面：{url}，确认页面正常加载且无白屏或报错。"
    elif act == "ensure_login":
        instr = "使用测试账号登录系统（若已处于登录状态可直接跳过本步）。"
    elif act == "click":
        instr = f"在页面中找到并点击「{friendly}」。"
    elif act == "fill":
        instr = f"在「{friendly}」输入框中填写内容：{val}"
    elif act == "upload":
        instr = f"在「{friendly}」位置选择并上传测试文件：{val or step.get('file', '')}"
    elif act == "press":
        instr = f"按下键盘按键：{val or step.get('key', 'Enter')}"
    elif act in ("check", "highlight", "inspect", "note_bug"):
        instr = f"目视核查页面「{friendly}」的展示数据、状态与排版是否正常。"
    else:
        instr = f"按步骤「{title}」完成操作。"
    expect = str(step.get("expect") or "").strip()
    is_del = act in ("click", "press", "") and bool(
        re.search(r"删除|清空|移除|卸载|注销|销毁|delete|remove|destroy|purge|drop", f"{title} {instr} {friendly}", re.IGNORECASE)
    )
    return title, instr, expect, is_del


def _extract_video_frames_for_steps(case_path: Path, steps: list) -> dict[int, bytes]:
    """Extract per-step crisp PNG frames from the best matching run's recorded video (.mp4/.webm) using report.json timestamps."""
    import io

    stem = case_path.stem.lower()
    slug = re.sub(r"^solo-", "", stem)
    slug = re.sub(r"-\d{8}-\d{6}$", "", slug).strip("-")
    if not slug or not RUNS_DIR.exists():
        return {}

    def _find_video(d: Path):
        for pat in ("video/*.mp4", "video/*.webm", "*.mp4", "*.webm"):
            cands = sorted(d.glob(pat), key=lambda x: x.stat().st_size, reverse=True)
            for c in cands:
                if c.stat().st_size > 10000:
                    return c
        return None

    dirs = sorted([d for d in RUNS_DIR.iterdir() if d.is_dir() and slug in d.name.lower()], key=lambda x: x.stat().st_mtime, reverse=True)
    best_vid = None
    best_results = []
    for d in dirs:
        vid = _find_video(d)
        if not vid:
            continue
        rep = d / "report.json"
        results = []
        if rep.exists():
            try:
                rd = json.loads(rep.read_text(encoding="utf-8-sig"))
                results = rd.get("results") or []
            except Exception:
                results = []
        if results and len(results) >= len(steps) // 2:
            best_vid = vid
            best_results = results
            break
        if best_vid is None:
            best_vid = vid
            best_results = results

    if not best_vid:
        return {}

    try:
        import av
        from PIL import Image as PILImage
    except Exception:
        return {}

    out: dict[int, bytes] = {}
    try:
        container = av.open(str(best_vid))
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        tb = float(stream.time_base)
        dur = float(container.duration) / 1_000_000.0 if container.duration else 0.0
        if dur <= 0 and stream.duration:
            dur = float(stream.duration) * tb

        # Build step_num -> timestamp (seconds) from report.json results
        step_ts: dict[int, float] = {}
        cum = 0.0
        for r in best_results:
            el = float(r.get("elapsed_s") or 0.5)
            sn = int(r.get("step") or 0)
            if sn > 0:
                step_ts[sn] = cum + el * 0.78
            cum += el

        # Compute target timestamp for each manual step index
        targets: list[tuple[int, float]] = []
        if step_ts and cum > 0:
            scale = (dur / cum) if (dur > 1.0 and abs(dur - cum) / cum > 0.15) else 1.0
            for idx, s in enumerate(steps):
                orig = int(s.get("_orig_step") or (idx + 1))
                t = step_ts.get(orig)
                if t is None:
                    t = (idx + 0.5) / max(1, len(steps)) * (dur if dur > 0 else cum)
                else:
                    t = t * scale
                if dur > 0.5:
                    t = max(0.2, min(dur - 0.15, t))
                targets.append((idx, t))
        else:
            est_dur = dur if dur > 1.0 else max(5.0, len(steps) * 1.5)
            for idx in range(len(steps)):
                t = 0.3 + (idx / max(1, len(steps) - 1)) * max(0.5, est_dur - 0.6)
                targets.append((idx, t))

        # Single forward decode pass (handles webm/mp4 cleanly even without dense keyframes)
        targets.sort(key=lambda x: x[1])
        ti = 0
        last_img = None
        for frame in container.decode(stream):
            if frame.pts is None:
                continue
            ft = float(frame.pts) * tb
            while ti < len(targets) and ft >= targets[ti][1]:
                idx = targets[ti][0]
                im = frame.to_image().convert("RGB")
                if im.width > 1400:
                    nh = int(im.height * 1400 / im.width)
                    im = im.resize((1400, nh), PILImage.Resampling.LANCZOS)
                bio = io.BytesIO()
                im.save(bio, format="PNG", optimize=True)
                out[idx] = bio.getvalue()
                last_img = out[idx]
                ti += 1
            if ti >= len(targets):
                break
        # Fill any trailing target past last decoded pts with last frame
        while ti < len(targets) and last_img is not None:
            out[targets[ti][0]] = last_img
            ti += 1
        container.close()
    except Exception:
        return out
    return out


def _prepare_manual_steps(raw_steps: list) -> list:
    out = []
    for orig_i, s in enumerate(raw_steps, 1):
        act = str(s.get("action") or "").lower()
        title = str(s.get("title") or "").strip()
        if act == "screenshot" and not (s.get("guide") or s.get("instruction")):
            continue
        if act == "wait_ms":
            if re.search(r"核查|验证|检查|确认|巡检|check|verify|assert", title, re.IGNORECASE):
                cp = dict(s)
                cp["action"] = "check"
                cp["_orig_step"] = orig_i
                out.append(cp)
            continue
        cp = dict(s)
        cp["_orig_step"] = orig_i
        out.append(cp)
    return out or [dict(s, _orig_step=i) for i, s in enumerate(raw_steps, 1)]


def export_case_manual(case_file: str, fmt: str = "docx"):
    """Generate a step-by-step illustrated SOP manual in Word (.docx) or PDF (.pdf)."""
    import base64
    import html as html_mod
    import io

    p = CASES_DIR / Path(case_file).name
    if not p.exists():
        return None, "", f"找不到用例文件: {case_file}"
    try:
        case_data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return None, "", f"用例解析失败: {e}"

    case_name = str(case_data.get("name") or p.stem).strip()
    base_url = str(case_data.get("base_url") or next((s.get("url") for s in (case_data.get("steps") or []) if s.get("url")), "") or "").strip()
    steps = _prepare_manual_steps(case_data.get("steps") or [])
    if not steps:
        return None, "", "用例中没有可导出的步骤"

    run_shots = _find_case_screenshots(p, case_data)
    # Map screenshots cleanly across steps (explicit step filename first, then per-step video frames, then remaining run PNGs)
    step_shot_map: dict[int, object] = {}
    used_shots = set()
    for i, s in enumerate(steps):
        fn = str(s.get("filename") or s.get("screenshot") or "").strip()
        if fn:
            cand = Path(fn)
            if cand.is_file():
                step_shot_map[i] = cand
                used_shots.add(str(cand))
            else:
                for rs in run_shots:
                    if rs.name == Path(fn).name:
                        step_shot_map[i] = rs
                        used_shots.add(str(rs))
                        break
    if len(step_shot_map) < len(steps):
        vid_frames = _extract_video_frames_for_steps(p, steps)
        for idx, img_bytes in vid_frames.items():
            if idx not in step_shot_map and img_bytes:
                step_shot_map[idx] = img_bytes
    rem_shots = [rs for rs in run_shots if str(rs) not in used_shots]
    if rem_shots:
        unassigned = [i for i in range(len(steps)) if i not in step_shot_map]
        if unassigned:
            if len(rem_shots) >= len(unassigned):
                for pos, idx in enumerate(unassigned):
                    shot_i = min(len(rem_shots) - 1, int(pos * len(rem_shots) / max(1, len(unassigned))))
                    step_shot_map[idx] = rem_shots[shot_i]
            else:
                for pos, rs in enumerate(rem_shots):
                    idx = unassigned[min(len(unassigned) - 1, int(pos * len(unassigned) / max(1, len(rem_shots))))]
                    step_shot_map[idx] = rs

    def _load_shot_png_bytes(item) -> bytes | None:
        from PIL import Image as PILImage
        if isinstance(item, (bytes, bytearray)):
            return bytes(item)
        if isinstance(item, Path) and item.is_file():
            im = PILImage.open(item).convert("RGB")
            if im.width > 1400:
                nh = int(im.height * 1400 / im.width)
                im = im.resize((1400, nh), PILImage.Resampling.LANCZOS)
            bio = io.BytesIO()
            im.save(bio, format="PNG", optimize=True)
            return bio.getvalue()
        return None

    gen_time = time.strftime("%Y-%m-%d %H:%M")
    safe_stem = re.sub(r"[^a-zA-Z0-9._\-\u4e00-\u9fa5]+", "_", case_name).strip("_")[:48] or p.stem

    if fmt == "docx":
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Inches, Pt, RGBColor
        from PIL import Image as PILImage

        doc = Document()
        for sec in doc.sections:
            sec.top_margin = Inches(0.75)
            sec.bottom_margin = Inches(0.75)
            sec.left_margin = Inches(0.8)
            sec.right_margin = Inches(0.8)

        # Title & Subtitle
        h = doc.add_heading(f"{case_name} · 操作手册 (SOP)", level=0)
        h.alignment = WD_ALIGN_PARAGRAPH.LEFT
        meta_tbl = doc.add_table(rows=4, cols=2)
        meta_tbl.style = "Light Grid Accent 1"
        meta_rows = [
            ("目标系统入口", base_url or "见各步骤说明"),
            ("操作步骤总数", f"{len(steps)} 步（已自动过滤机器空等步骤）"),
            ("实拍附图数量", f"{len(step_shot_map)} 张高清实拍图"),
            ("手册生成时间", f"{gen_time} · 由 RPT 自动生成"),
        ]
        for r_i, (k, v) in enumerate(meta_rows):
            meta_tbl.cell(r_i, 0).text = k
            meta_tbl.cell(r_i, 1).text = v
        doc.add_paragraph("")

        for i, s in enumerate(steps):
            title, instr, expect, is_del = _manual_step_info(s)
            sh = doc.add_heading(f"第 {i + 1} 步：{title}", level=2)
            if is_del:
                warn_p = doc.add_paragraph()
                wr = warn_p.add_run("⚠️ 高危删除操作提示：执行前请务必核实目标对象无误，切勿误删业务原有数据。")
                wr.bold = True
                wr.font.color.rgb = RGBColor(0xDC, 0x26, 0x26)
                wr.font.size = Pt(10)
            p_ins = doc.add_paragraph()
            r_lbl = p_ins.add_run("操作步骤：")
            r_lbl.bold = True
            p_ins.add_run(instr)
            if expect:
                p_exp = doc.add_paragraph()
                r_el = p_exp.add_run("验收检查点：")
                r_el.bold = True
                r_el.font.color.rgb = RGBColor(0x15, 0x80, 0x3D)
                p_exp.add_run(expect)
            shot_item = step_shot_map.get(i)
            if shot_item is not None:
                try:
                    raw_png = _load_shot_png_bytes(shot_item)
                    if raw_png:
                        bio = io.BytesIO(raw_png)
                        doc.add_picture(bio, width=Inches(6.2))
                        cap = doc.add_paragraph(f"图 {i + 1}：{title}（实拍参考）")
                        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        if cap.runs:
                            cap.runs[0].font.size = Pt(9)
                            cap.runs[0].font.color.rgb = RGBColor(0x64, 0x74, 0x8B)
                except Exception:
                    pass

        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue(), f"{safe_stem}_操作手册.docx", ""

    # PDF generation via clean self-contained HTML + headless Edge/Chromium print-to-PDF
    from PIL import Image as PILImage
    from playwright.sync_api import sync_playwright

    step_blocks = []
    for i, s in enumerate(steps):
        title, instr, expect, is_del = _manual_step_info(s)
        img_html = ""
        shot_item = step_shot_map.get(i)
        if shot_item is not None:
            try:
                raw_png = _load_shot_png_bytes(shot_item)
                if raw_png:
                    b64 = base64.b64encode(raw_png).decode("ascii")
                    img_html = f'<div class="shot-box"><img src="data:image/png;base64,{b64}" /><div class="cap">图 {i + 1}：{html_mod.escape(title)}</div></div>'
            except Exception:
                pass
        warn_html = '<div class="warn">⚠️ 高危删除操作提示：执行前请务必核实目标对象无误，切勿误删业务原有数据。</div>' if is_del else ""
        exp_html = f'<div class="exp"><b>✅ 验收检查点：</b>{html_mod.escape(expect)}</div>' if expect else ""
        step_blocks.append(f"""
        <div class="step-card">
          <div class="st-hd"><span class="st-num">STEP {i + 1}</span><h3>{html_mod.escape(title)}</h3></div>
          {warn_html}
          <div class="st-ins"><b>操作步骤：</b>{html_mod.escape(instr)}</div>
          {exp_html}
          {img_html}
        </div>""")

    manual_html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>
      @page {{ size: A4; margin: 14mm 14mm 16mm 14mm; }}
      * {{ box-sizing: border-box; }}
      body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; color: #0f172a; margin: 0; line-height: 1.6; }}
      .cover {{ background: #0f172a; color: #f8fafc; border-radius: 10px; padding: 20px 24px; margin-bottom: 16px; }}
      .cover h1 {{ margin: 0 0 8px; font-size: 20px; font-weight: 800; }}
      .cover .meta {{ font-size: 12px; color: #cbd5e1; display: grid; grid-template-columns: 1fr 1fr; gap: 6px 16px; }}
      .step-card {{ border: 1px solid #cbd5e1; border-radius: 9px; padding: 14px 16px; margin-bottom: 14px; page-break-inside: avoid; background: #fff; }}
      .st-hd {{ display: flex; align-items: center; gap: 10px; margin-bottom: 8px; border-bottom: 1px solid #e2e8f0; padding-bottom: 6px; }}
      .st-num {{ background: #2563eb; color: #fff; font-size: 11px; font-weight: 800; padding: 2px 9px; border-radius: 999px; flex-shrink: 0; }}
      .st-hd h3 {{ margin: 0; font-size: 14.5px; color: #0f172a; }}
      .st-ins {{ font-size: 12.5px; color: #1e293b; margin-bottom: 6px; }}
      .exp {{ font-size: 12px; color: #166534; background: #f0fdf4; border-left: 3px solid #16a34a; padding: 6px 10px; border-radius: 5px; margin-bottom: 8px; }}
      .warn {{ font-size: 12px; color: #991b1b; background: #fef2f2; border-left: 3px solid #dc2626; padding: 6px 10px; border-radius: 5px; margin-bottom: 8px; font-weight: 700; }}
      .shot-box {{ margin-top: 8px; text-align: center; }}
      .shot-box img {{ max-width: 100%; max-height: 330px; border: 1px solid #cbd5e1; border-radius: 6px; object-fit: contain; }}
      .cap {{ font-size: 11px; color: #64748b; margin-top: 4px; }}
    </style></head><body>
      <div class="cover">
        <h1>{html_mod.escape(case_name)} · 标准操作手册 (SOP)</h1>
        <div class="meta">
          <div><b>系统入口：</b>{html_mod.escape(base_url or "见各步骤说明")}</div>
          <div><b>操作步骤：</b>共 {len(steps)} 步</div>
          <div><b>实拍附图：</b>{len(step_shot_map)} 张高清截图</div>
          <div><b>生成时间：</b>{gen_time} · RPT 自动生成</div>
        </div>
      </div>
      {''.join(step_blocks)}
    </body></html>"""

    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel="msedge", headless=True)
            except Exception:
                browser = pw.chromium.launch(headless=True)
            pg = browser.new_page(viewport={"width": 1200, "height": 900})
            pg.set_content(manual_html, wait_until="load")
            pdf_bytes = pg.pdf(format="A4", print_background=True)
            browser.close()
        return pdf_bytes, f"{safe_stem}_操作手册.pdf", ""
    except Exception as e:
        return None, "", f"PDF 生成失败: {e}"


def export_case_bundle(case_file: str, fmt: str = "portable"):
    """Export a case as either a standalone portable ZIP or an importable RPT bundle ZIP."""
    import io, zipfile
    fname = Path(case_file).name
    p = CASES_DIR / fname
    if not p.exists():
        alt = TERM_RUNTIME_DIR / "cases" / fname
        if alt.exists():
            p = alt
        else:
            return None, None, f"用例不存在: {fname}"

    try:
        case_data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return None, None, f"读取用例失败: {e}"

    sanitized = json.loads(json.dumps(case_data))
    if isinstance(sanitized.get("env"), dict):
        sanitized["env"]["repo_dir"] = ""

    stem = p.stem
    if fmt == "portable":
        # Prefer prebuilt zero-Python .exe portable zip if available for CALT RC10 all-in-one
        prebuilt = Path(r"C:\Users\Lenovo\pgfix-wt\dist\CALT-K8s-RC10-独立部署向导.zip")
        if fname == "calt-k8s-rc10-guided-all-in-one.json" and prebuilt.exists():
            return prebuilt.read_bytes(), "CALT-K8s-RC10-独立部署向导.zip", ""

        buf = io.BytesIO()
        bat = '@echo off\r\nchcp 65001 >nul\r\ncd /d "%~dp0"\r\nwhere py >nul 2>nul && (start "" py -3 "%~dp0coach_portable.py") || (start "" python "%~dp0coach_portable.py")\r\n'
        readme = (
            f"便携向导包：{case_data.get('name', stem)}\n"
            "====================================\n"
            "1. 解压本压缩包到任意目录。\n"
            "2. 双击「双击启动向导.bat」（或运行 python coach_portable.py）。\n"
            "3. 跟着置顶浮窗逐步操作；遇到异常点「标记异常打包」，把 issue_report/ 里的 ZIP 发给研发即可。\n"
        )
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("case.json", json.dumps(sanitized, ensure_ascii=False, indent=2))
            zf.writestr("coach_portable.py", _build_generic_portable_py())
            zf.writestr("双击启动向导.bat", bat)
            zf.writestr("使用说明.txt", readme)
        return buf.getvalue(), f"{stem}-便携向导包.zip", ""

    # fmt == "rpt"
    buf = io.BytesIO()
    is_term = (case_data.get("mode") == "terminal" or case_data.get("target_type") == "terminal")
    readme = (
        f"RPT 完整录屏向导包：{case_data.get('name', stem)}\n"
        "================================================\n"
        "导入方法（10 秒）：\n"
        "1. 打开对方电脑上的 RPT 看板（默认 http://127.0.0.1:39899）。\n"
        "2. 在「0-Token 回放用例」右上角点击「📥 导入向导」，直接选择本 ZIP 压缩包。\n"
        "3. 导入完成后点「人工向导」启动；如为终端部署向导，点右上角「⚙ 改现场参数」即可切换现场 IP。\n"
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"cases/{fname}", json.dumps(sanitized, ensure_ascii=False, indent=2))
        if is_term and TERM_COACH_PY.exists():
            zf.write(TERM_COACH_PY, arcname="scripts/term_coach.py")
        zf.writestr("导入与使用说明.txt", readme)
    return buf.getvalue(), f"{stem}-RPT录屏向导包.zip", ""


def import_case_bundle(filename: str, b64_content: str):
    """Import a .json case or .zip RPT bundle directly into RPT cases/ (and scripts/term_coach.py if included)."""
    import base64, io, zipfile
    if not filename or not b64_content:
        return False, "缺少文件名或文件内容", []
    try:
        raw = base64.b64decode(b64_content)
    except Exception as e:
        return False, f"Base64 解码失败: {e}", []

    CASES_DIR.mkdir(parents=True, exist_ok=True)
    imported = []
    lower = filename.lower()
    if lower.endswith(".json"):
        try:
            data = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(data, dict):
                return False, "JSON 顶层必须是对象", []
        except Exception as e:
            return False, f"JSON 格式错误: {e}", []
        safe_name = re.sub(r"[^a-zA-Z0-9._\-\u4e00-\u9fa5]+", "-", Path(filename).name)
        if not safe_name.endswith(".json"):
            safe_name += ".json"
        (CASES_DIR / safe_name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        imported.append(safe_name)
        return True, f"已导入用例：{safe_name}", imported

    if lower.endswith(".zip"):
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw))
        except Exception as e:
            return False, f"ZIP 解析失败: {e}", []
        with zf:
            for member in zf.namelist():
                norm = member.replace("\\", "/")
                if norm.endswith("/") or ".." in norm:
                    continue
                if norm.endswith(".json") and (norm.startswith("cases/") or "/" not in norm):
                    content = zf.read(member)
                    try:
                        data = json.loads(content.decode("utf-8-sig"))
                    except Exception:
                        continue
                    safe_name = re.sub(r"[^a-zA-Z0-9._\-\u4e00-\u9fa5]+", "-", Path(norm).name)
                    (CASES_DIR / safe_name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    imported.append(safe_name)
                elif norm.endswith("term_coach.py") and TERM_COACH_PY.parent.exists():
                    TERM_COACH_PY.write_bytes(zf.read(member))
        if not imported:
            return False, "ZIP 包里没有找到可导入的 .json 用例文件", []
        return True, f"已成功导入 {len(imported)} 个向导用例：{', '.join(imported)}", imported

    return False, "仅支持导入 .json 用例文件或 .zip RPT 向导包", []


def open_trace_viewer(run_id: str):
    trace = RUNS_DIR / Path(run_id).name / "trace.zip"
    if not trace.exists():
        return False, "该记录没有 trace.zip"
    npx_cmd = "npx.cmd" if os.name == "nt" else "npx"
    subprocess.Popen(
        [npx_cmd, "playwright", "show-trace", str(trace)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    return True, "已拉起 Playwright 可视化时间轴窗口"


FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0%" stop-color="#3b82f6"/><stop offset="100%" stop-color="#1d4ed8"/>'
    '</linearGradient></defs>'
    '<rect width="64" height="64" rx="15" fill="url(#g)"/>'
    '<path d="M46 32a14 14 0 1 1-4.1-9.9" fill="none" stroke="#ffffff" stroke-width="5" stroke-linecap="round"/>'
    '<polygon points="43,14 48,24 37,24" fill="#ffffff"/>'
    '<polygon points="27,25 40,32 27,39" fill="#ffffff"/>'
    '<circle cx="49" cy="49" r="7" fill="#22c55e" stroke="#1d4ed8" stroke-width="2.5"/>'
    '</svg>'
)


HTML_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
<meta name="theme-color" content="#0f172a" />
<title>RPT · 视觉实证 QA 控制台</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg" />
<link rel="shortcut icon" href="/favicon.svg" />
<style>
  :root {
    --bg: #f8fafc;
    --surface: #ffffff;
    --sidebar: #0f172a;
    --sidebar-hover: #1e293b;
    --sidebar-active: rgba(37, 99, 235, 0.22);
    --text: #0f172a;
    --text-sec: #475569;
    --muted: #64748b;
    --border: #e2e8f0;
    --border-strong: #cbd5e1;
    --primary: #2563eb;
    --primary-hover: #1d4ed8;
    --danger: #dc2626;
    --ok: #15803d;
    --warn: #b45309;
    --radius: 8px;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    background: var(--bg);
    color: var(--text);
    font-size: 13px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }
  .app-shell { display: flex; min-height: 100vh; }

  /* Left Enterprise Sidebar */
  aside.sidebar {
    width: 228px;
    flex-shrink: 0;
    background: var(--sidebar);
    color: #e2e8f0;
    display: flex;
    flex-direction: column;
    border-right: 1px solid #1e293b;
    position: sticky;
    top: 0;
    height: 100vh;
  }
  .brand {
    height: 56px;
    padding: 0 18px;
    display: flex;
    align-items: center;
    gap: 10px;
    border-bottom: 1px solid rgba(148, 163, 184, 0.14);
  }
  .brand-mark {
    width: 30px;
    height: 26px;
    border-radius: 6px;
    background: #2563eb;
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 800;
    font-size: 11px;
    letter-spacing: 0.2px;
  }
  .brand-name { font-weight: 700; font-size: 14px; color: #f8fafc; letter-spacing: 0.2px; }
  .brand-tag { font-size: 10.5px; color: #94a3b8; display: block; margin-top: -2px; }
  .nav-group { padding: 14px 10px 4px; }
  .nav-label { font-size: 11px; font-weight: 600; color: #64748b; text-transform: uppercase; letter-spacing: 0.6px; padding: 0 10px 6px; }
  .nav-item {
    width: 100%;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 9px;
    padding: 8px 10px;
    margin-bottom: 2px;
    border: none;
    border-radius: 6px;
    background: transparent;
    color: #cbd5e1;
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    text-align: left;
    transition: background .12s, color .12s;
  }
  .nav-item:hover { background: var(--sidebar-hover); color: #fff; }
  .nav-item.active { background: var(--sidebar-active); color: #fff; font-weight: 600; box-shadow: inset 2px 0 0 #3b82f6; }
  .nav-item .nav-left { display: flex; align-items: center; gap: 9px; }
  .nav-item .nav-cnt { font-size: 11px; padding: 1px 6px; border-radius: 999px; background: rgba(148,163,184,.18); color: #cbd5e1; font-weight: 600; }
  .nav-item.active .nav-cnt { background: rgba(59,130,246,.35); color: #dbeafe; }
  .sidebar-footer {
    margin-top: auto;
    padding: 12px 16px;
    border-top: 1px solid rgba(148, 163, 184, 0.14);
    font-size: 11.5px;
    color: #64748b;
  }

  /* Main Area */
  .main-wrap { flex: 1; min-width: 0; display: flex; flex-direction: column; }
  header.topbar {
    height: 56px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 0 24px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    position: sticky;
    top: 0;
    z-index: 20;
  }
  .topbar-left { display: flex; align-items: center; gap: 12px; min-width: 0; }
  .topbar-title { margin: 0; font-size: 15px; font-weight: 700; color: var(--text); }
  .topbar-sub { font-size: 12px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .topbar-right { display: flex; align-items: center; gap: 10px; }
  .mode-tabs { display: inline-flex; background: #f1f5f9; padding: 3px; border-radius: 7px; border: 1px solid var(--border); }
  .mode-tabs button {
    background: transparent;
    color: var(--text-sec);
    border: none;
    padding: 4px 11px;
    border-radius: 5px;
    font-weight: 600;
    font-size: 12px;
    cursor: pointer;
  }
  .mode-tabs button.active, .mode-tabs button.active.web-active {
    background: #fff;
    color: var(--primary);
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
  }

  .content { padding: 20px 24px 40px; max-width: 1440px; width: 100%; }

  /* KPI Metric Strip */
  .kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-bottom: 20px; }
  .kpi-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 14px 16px;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
  }
  .kpi-label { font-size: 12px; color: var(--muted); font-weight: 500; }
  .kpi-val { font-size: 24px; font-weight: 700; color: var(--text); margin-top: 4px; letter-spacing: -0.5px; }
  .kpi-val.danger { color: var(--danger); }
  .kpi-val.ok { color: var(--ok); }
  .kpi-sub { font-size: 11.5px; color: var(--muted); margin-top: 2px; }

  /* Workspace Grid & Cards */
  .workspace-grid { display: grid; grid-template-columns: 1fr 1.2fr; gap: 18px; align-items: stretch; }
  .workspace-grid.single-col { grid-template-columns: 1fr; }
  #colLeft, #colRight { display: flex; flex-direction: column; min-width: 0; }
  #cardJobs { flex: 1; display: flex; flex-direction: column; margin-bottom: 0; }
  #cardJobs details.log-fold { flex: 1; display: flex; flex-direction: column; }
  #cardJobs pre.log { flex: 1; min-height: 220px; height: auto; }
  #cardBugs { flex: 1; display: flex; flex-direction: column; margin-bottom: 0; }
  #bugsList { flex: 1; display: flex; flex-direction: column; }
  #bugsList .pager { margin-top: auto; }
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 16px 18px;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
    margin-bottom: 16px;
  }
  .card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
    padding-bottom: 12px;
    margin-bottom: 14px;
    border-bottom: 1px solid #f1f5f9;
  }
  .card-title { margin: 0; font-size: 14px; font-weight: 700; color: var(--text); display: flex; align-items: center; gap: 8px; }
  .card-desc { font-size: 12px; color: var(--muted); margin-top: 2px; }

  /* Rows & Tables */
  .row {
    width: 100%;
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 12px 14px;
    margin-bottom: 10px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    background: #fff;
    transition: border-color .12s, box-shadow .12s;
  }
  .row:hover { border-color: var(--border-strong); box-shadow: 0 2px 6px rgba(15, 23, 42, 0.04); }
  .row-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
  .title { font-weight: 600; font-size: 13.5px; color: var(--text); }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11.5px; color: var(--muted); }
  .meta { font-size: 12px; color: var(--muted); display: flex; flex-wrap: wrap; gap: 12px; }
  .btns { display: flex; flex-wrap: wrap; gap: 7px; align-items: center; }

  /* Form Controls & Buttons */
  button, select, input.inp {
    font-family: inherit;
    font-size: 12.5px;
    border-radius: 6px;
    padding: 6px 11px;
    border: 1px solid var(--border-strong);
    background: #fff;
    color: var(--text);
    transition: background .12s, border-color .12s;
  }
  input.inp:focus, select:focus { outline: none; border-color: var(--primary); box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.12); }
  button { cursor: pointer; font-weight: 500; display: inline-flex; align-items: center; gap: 5px; }
  button:hover { background: #f8fafc; border-color: #94a3b8; }
  button.primary { background: var(--primary); color: #fff; border-color: var(--primary); font-weight: 600; }
  button.primary:hover { background: var(--primary-hover); border-color: var(--primary-hover); }
  button.trace { background: #f8fafc; color: var(--text); border-color: var(--border-strong); font-weight: 600; }
  button.trace:hover { background: #f1f5f9; border-color: #94a3b8; }
  button.danger { background: #fff; color: var(--danger); border-color: #fecaca; }
  button.danger:hover { background: #fef2f2; border-color: #f87171; }
  button:disabled { opacity: .5; cursor: not-allowed; }
  a { text-decoration: none; }

  /* Status Pills */
  .badge { display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; border: 1px solid transparent; }
  .b-bug { background: #fef2f2; color: #b91c1c; border-color: #fecaca; }
  .b-ok { background: #f0fdf4; color: #15803d; border-color: #bbf7d0; }
  .b-info { background: #eff6ff; color: #1d4ed8; border-color: #bfdbfe; }
  .b-unity { background: #f5f3ff; color: #6d28d9; border-color: #ddd6fe; }
  .b-warn { background: #fffbeb; color: #b45309; border-color: #fde68a; }

  /* Filter Pills */
  .filter-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 12px; }
  .pill-group { display: inline-flex; gap: 4px; background: #f1f5f9; padding: 3px; border-radius: 6px; }
  .pill-btn { border: none; background: transparent; padding: 4px 10px; border-radius: 4px; font-size: 12px; color: var(--text-sec); cursor: pointer; font-weight: 500; }
  .pill-btn.active { background: #fff; color: var(--text); font-weight: 600; box-shadow: 0 1px 2px rgba(15,23,42,.08); }

  /* Issue Card Layout */
  .issue-body { display: flex; gap: 14px; align-items: flex-start; }
  .issue-thumb {
    width: 176px;
    height: 106px;
    object-fit: cover;
    border-radius: 6px;
    border: 1px solid var(--border);
    flex-shrink: 0;
    cursor: zoom-in;
    background: #f1f5f9;
  }
  .issue-detail { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 5px; }
  .kv-line { font-size: 12px; color: var(--text-sec); word-break: break-all; }
  .kv-line b { color: var(--text); font-weight: 600; }

  /* Auto-loop Banner */
  .loop-box {
    font-size: 12px;
    display: flex;
    align-items: center;
    gap: 8px;
    background: #f8fafc;
    border: 1px solid var(--border);
    padding: 8px 11px;
    border-radius: 6px;
    color: var(--text-sec);
    font-weight: 500;
  }

  pre.log { background: #0f172a; color: #cbd5e1; padding: 12px 14px; border-radius: 6px; font-size: 11.5px; font-family: ui-monospace, Consolas, monospace; height: 220px; overflow: auto; margin: 8px 0 0; white-space: pre-wrap; border: 1px solid #1e293b; }
  .gallery { display: grid; grid-template-columns: repeat(auto-fill, minmax(168px, 1fr)); gap: 10px; margin-top: 10px; }
  .gallery a { display: block; border: 1px solid var(--border); border-radius: 6px; overflow: hidden; color: var(--text); background: #f8fafc; }
  .gallery img { width: 100%; height: 102px; object-fit: cover; display: block; }
  .gallery span { display: block; padding: 4px 7px; font-size: 11px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .toolbar { display: flex; gap: 8px; align-items: center; margin-bottom: 12px; }
  details.log-fold { margin-top: 10px; }
  details.log-fold summary { cursor: pointer; font-size: 12px; color: var(--muted); user-select: none; }

  /* Modals (Video & Image Lightbox) */
  .video-modal { position: fixed; inset: 0; background: rgba(2, 6, 23, .88); backdrop-filter: blur(4px); z-index: 9999; display: none; flex-direction: column; align-items: center; justify-content: center; padding: 20px; }
  .video-modal.open { display: flex; }
  .video-modal-bar { width: min(94vw, 1440px); display: flex; justify-content: space-between; align-items: center; color: #f8fafc; margin-bottom: 12px; font-size: 14px; font-weight: 600; }
  .video-modal video, .video-modal img.lightbox-img { width: min(94vw, 1440px); max-height: 84vh; border-radius: 8px; background: #000; object-fit: contain; box-shadow: 0 20px 50px rgba(0,0,0,.5); }
  .video-modal button { background: #1e293b; color: #f8fafc; border-color: #334155; }
  .video-modal button:hover { background: #334155; }
  .adv-fold { border: 1px solid var(--border); border-radius: 6px; padding: 7px 10px; background: #f8fafc; }
  .adv-fold summary { cursor: pointer; font-size: 12px; font-weight: 600; color: var(--text-sec); user-select: none; list-style: none; display: flex; align-items: center; justify-content: space-between; }
  .adv-fold summary::after { content: "展开"; font-size: 11px; color: var(--muted); font-weight: 500; }
  .adv-fold[open] summary::after { content: "收起"; }
  body.lang-en .adv-fold summary::after { content: "Expand"; }
  body.lang-en .adv-fold[open] summary::after { content: "Collapse"; }
  .adv-fold-body { margin-top: 10px; display: flex; flex-direction: column; gap: 8px; }
  .case-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 12px; border: 1px solid var(--border); border-radius: 6px; margin-bottom: 8px; background: #fff; }
  .case-row:hover { border-color: var(--border-strong); }
  .export-menu { position: relative; display: inline-block; }
  .export-pop { display: none; position: absolute; right: 0; top: 34px; background: #fff; border: 1px solid var(--border-strong); border-radius: 7px; box-shadow: 0 10px 24px rgba(15,23,42,.12); min-width: 152px; z-index: 50; padding: 4px; }
  .export-pop.open { display: flex; flex-direction: column; gap: 2px; }
  .export-pop a, .export-pop button { width: 100%; text-align: left; border: none; background: transparent; padding: 6px 10px; border-radius: 5px; font-size: 12px; color: var(--text); display: block; cursor: pointer; }
  .export-pop a:hover, .export-pop button:hover { background: #f1f5f9; }
  .issue-thumb { width: 132px; height: 82px; object-fit: cover; border-radius: 5px; border: 1px solid var(--border); flex-shrink: 0; cursor: zoom-in; background: #f1f5f9; }
  .kpi-bar { height: 6px; border-radius: 999px; background: #e2e8f0; overflow: hidden; margin-top: 8px; }
  .kpi-bar > i { display: block; height: 100%; background: var(--primary); border-radius: 999px; }
  .kpi-bar.ok > i { background: var(--ok); }
  .kpi-bar.warn > i { background: #d97706; }
  .kpi-bar.danger > i { background: var(--danger); }
  .ana-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 16px; }
  .bar-row { display: flex; align-items: center; gap: 10px; margin-bottom: 9px; font-size: 12.5px; }
  .bar-label { width: 128px; color: var(--text-sec); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex-shrink: 0; }
  .bar-track { flex: 1; height: 10px; background: #f1f5f9; border-radius: 999px; overflow: hidden; }
  .bar-fill { height: 100%; border-radius: 999px; background: var(--primary); }
  .bar-num { width: 54px; text-align: right; font-weight: 600; color: var(--text); font-variant-numeric: tabular-nums; }
  .donut-wrap { display: flex; align-items: center; gap: 22px; padding: 6px 0; }
  .legend-list { flex: 1; display: flex; flex-direction: column; gap: 8px; }
  .legend-item { display: flex; align-items: center; justify-content: space-between; font-size: 12.5px; }
  .legend-left { display: flex; align-items: center; gap: 8px; color: var(--text-sec); }
  .dot { width: 10px; height: 10px; border-radius: 3px; flex-shrink: 0; }
  table.ent-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  table.ent-table th { text-align: left; font-weight: 600; color: var(--muted); padding: 8px 10px; border-bottom: 1px solid var(--border); background: #f8fafc; font-size: 12px; }
  table.ent-table td { padding: 9px 10px; border-bottom: 1px solid #f1f5f9; color: var(--text); }
  table.ent-table tr:hover td { background: #f8fafc; }
  .flow-strip { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 12px 0; padding: 12px 14px; background: #f8fafc; border: 1px solid var(--border); border-radius: 8px; }
  .flow-node { background: #fff; border: 1px solid var(--border-strong); border-radius: 6px; padding: 7px 11px; font-size: 12px; line-height: 1.4; min-width: 124px; }
  .flow-node strong { display: block; color: var(--text); font-size: 12.5px; }
  .flow-node span { color: var(--muted); font-size: 11px; }
  .flow-node.hi { border-color: #93c5fd; background: #eff6ff; }
  .flow-node.ok { border-color: #86efac; background: #f0fdf4; }
  .flow-node.warn { border-color: #fcd34d; background: #fffbeb; }
  .flow-arrow { color: #94a3b8; font-weight: 700; font-size: 14px; user-select: none; }
  .prompt-box { background: #0f172a; color: #e2e8f0; border-radius: 6px; padding: 10px 12px; font-family: ui-monospace, Consolas, monospace; font-size: 12px; display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-top: 8px; }
  .prompt-box button { background: #1e293b; color: #f8fafc; border-color: #334155; flex-shrink: 0; }
  .prompt-box button:hover { background: #334155; }
  .run-bugs-box { margin-top: 10px; padding-top: 10px; border-top: 1px solid #f1f5f9; display: flex; flex-direction: column; gap: 8px; }
  .run-bug-item { display: flex; gap: 12px; align-items: flex-start; padding: 8px 10px; border: 1px solid var(--border); border-radius: 6px; background: #f8fafc; }
  .run-bug-item img { width: 120px; height: 74px; object-fit: cover; border-radius: 4px; border: 1px solid var(--border); flex-shrink: 0; cursor: zoom-in; background: #fff; }
  .pager { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 10px; padding-top: 10px; border-top: 1px solid #f1f5f9; font-size: 12px; color: var(--muted); }
  .pager .btns { gap: 6px; }
  .pager button { padding: 4px 10px; font-size: 12px; }
  .tour-stepper { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin-bottom: 14px; }
  .tour-pill { display: flex; align-items: center; gap: 8px; padding: 8px 10px; border: 1px solid var(--border); border-radius: 8px; background: #f8fafc; cursor: pointer; text-align: left; transition: all .15s; }
  .tour-pill:hover { border-color: #93c5fd; background: #eff6ff; }
  .tour-pill.active { border-color: var(--primary); background: #eff6ff; box-shadow: 0 0 0 1px rgba(37,99,235,.18); }
  .tour-pill.done { border-color: #bbf7d0; background: #f0fdf4; }
  .tour-num { width: 22px; height: 22px; border-radius: 999px; display: inline-flex; align-items: center; justify-content: center; font-size: 11px; font-weight: 700; flex-shrink: 0; background: #e2e8f0; color: #475569; }
  .tour-pill.active .tour-num { background: var(--primary); color: #fff; }
  .tour-pill.done .tour-num { background: var(--ok); color: #fff; }
  .tour-stage { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 18px; align-items: stretch; }
  .tour-media { background: #0f172a; border-radius: 10px; border: 1px solid var(--border); overflow: hidden; display: flex; align-items: center; justify-content: center; min-height: 290px; position: relative; }
  .tour-media img { width: 100%; height: auto; max-height: 360px; object-fit: contain; display: block; cursor: zoom-in; }
  .tour-media-tag { position: absolute; left: 10px; top: 10px; background: rgba(15,23,42,.82); color: #f8fafc; font-size: 11px; font-weight: 600; padding: 3px 9px; border-radius: 999px; border: 1px solid rgba(255,255,255,.16); }
  .tour-body { display: flex; flex-direction: column; justify-content: space-between; background: #f8fafc; border: 1px solid var(--border); border-radius: 10px; padding: 16px 18px; }
  .tour-body h3 { margin: 0 0 8px; font-size: 16px; color: var(--text); }
  .tour-body p { margin: 0 0 12px; font-size: 13px; color: var(--text-sec); line-height: 1.6; }
  .tour-bullets { margin: 0 0 14px; padding-left: 18px; font-size: 12.5px; color: var(--text); line-height: 1.7; }
  .tour-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding-top: 12px; border-top: 1px solid var(--border); }
  @media (max-width: 1100px) { .tour-stage { grid-template-columns: 1fr; } .tour-stepper { grid-template-columns: repeat(2, 1fr); } }
  .hidden-section { display: none !important; }

  /* Mobile Bottom Tab Bar (hidden on desktop) */
  nav.mobile-tabbar { display: none; }

  @media (max-width: 1100px) {
    .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .workspace-grid { grid-template-columns: 1fr; }
    aside.sidebar { width: 196px; }
  }

  @media (max-width: 768px) {
    html, body { overflow-x: hidden; -webkit-tap-highlight-color: transparent; }
    aside.sidebar { display: none !important; }
    .app-shell { display: block; min-height: 100vh; }
    .main-wrap { width: 100%; min-width: 0; }
    header.topbar {
      height: auto;
      min-height: 52px;
      padding: 10px 12px;
      flex-direction: column;
      align-items: stretch;
      gap: 8px;
    }
    .topbar-left { justify-content: space-between; }
    .topbar-title { font-size: 16px; }
    .topbar-sub { display: none; }
    .topbar-right {
      display: flex;
      flex-wrap: nowrap;
      overflow-x: auto;
      -webkit-overflow-scrolling: touch;
      gap: 6px;
      padding-bottom: 2px;
    }
    .topbar-right button, .topbar-right a { flex-shrink: 0; }
    .topbar-right button { padding: 6px 10px; font-size: 12px; min-height: 34px; }
    .content { padding: 12px 12px calc(76px + env(safe-area-inset-bottom, 0px)); max-width: 100%; }
    .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }
    .kpi-card { padding: 11px 12px; }
    .kpi-val { font-size: 20px; }
    .kpi-sub { font-size: 10.5px; }
    .ana-grid, .workspace-grid, .tour-stage, .tour-stepper { grid-template-columns: 1fr !important; gap: 12px; }
    .card { padding: 12px; border-radius: 10px; margin-bottom: 12px; }
    .card-hd { flex-wrap: wrap; gap: 8px; }
    .card-hd h2 { font-size: 14px; }
    .btns, .filter-bar { flex-wrap: wrap; gap: 6px; }
    input[type="text"], input[type="search"], select { max-width: 100%; min-width: 0; }
    #bugFilterBar2 select, #runFilterBar select { width: 100%; max-width: 100% !important; }
    #bugBatchBar .btns { width: 100%; margin-left: 0 !important; justify-content: flex-start; }
    button { min-height: 34px; }
    .gallery { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
    .run-bug-item, .case-row, .run-row { flex-direction: column; align-items: stretch !important; gap: 8px; }
    .run-bug-item img { width: 100%; height: auto; max-height: 200px; }
    video { width: 100% !important; max-height: 44vh; border-radius: 8px; }
    pre.log { font-size: 11px; max-height: 42vh; }
    .pager { flex-wrap: wrap; gap: 6px; }
    #exportModal > div, #importModal > div { width: 94vw !important; max-width: 94vw !important; max-height: 88vh; overflow-y: auto; padding: 16px !important; }
    nav.mobile-tabbar {
      display: flex;
      position: fixed;
      left: 0;
      right: 0;
      bottom: 0;
      z-index: 90;
      background: rgba(15, 23, 42, 0.96);
      backdrop-filter: blur(10px);
      -webkit-backdrop-filter: blur(10px);
      border-top: 1px solid rgba(148, 163, 184, 0.22);
      padding: 6px 4px calc(6px + env(safe-area-inset-bottom, 0px));
      justify-content: space-around;
      align-items: center;
    }
    .m-tab {
      position: relative;
      flex: 1;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 3px;
      background: transparent;
      border: none;
      color: #94a3b8;
      font-size: 10.5px;
      font-weight: 600;
      padding: 4px 2px;
      min-height: 44px;
      cursor: pointer;
    }
    .m-tab.active { color: #2563eb; background: #fff; border-radius: 8px; }
    .m-tab svg { width: 18px; height: 18px; }
    .m-badge {
      position: absolute;
      top: 1px;
      right: 12%;
      min-width: 16px;
      height: 16px;
      padding: 0 4px;
      border-radius: 999px;
      background: #ef4444;
      color: #fff;
      font-size: 10px;
      line-height: 16px;
      text-align: center;
      font-weight: 700;
      display: none;
    }
    .m-badge.show { display: inline-block; }
    .m-badge.blue { background: #3b82f6; }
  }
</style>
</head>
<body>
<div class="app-shell">
  <!-- Left Sidebar -->
  <aside class="sidebar">
    <div class="brand">
      <div class="brand-mark">RPT</div>
      <div>
        <div class="brand-name">RPT</div>
        <span class="brand-tag">Replay Proof Test</span>
      </div>
    </div>

    <div class="nav-group">
      <div class="nav-label">工作台</div>
      <button class="nav-item active" id="navAnalytics" onclick="switchView('analytics')">
        <span class="nav-left">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg>
          效能总览 (KPI)
        </span>
      </button>
      <button class="nav-item" id="navGuide" onclick="switchView('guide')">
        <span class="nav-left">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/></svg>
          快速开始
        </span>
      </button>
      <button class="nav-item" id="navIssues" onclick="switchView('issues')">
        <span class="nav-left">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
          缺陷工单池
        </span>
        <span class="nav-cnt" id="navCntBugs">0</span>
      </button>
      <button class="nav-item" id="navRuns" onclick="switchView('runs')">
        <span class="nav-left">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg>
          录屏与批次
        </span>
        <span class="nav-cnt" id="navCntRuns">0</span>
      </button>
      <button class="nav-item" id="navCases" onclick="switchView('cases')">
        <span class="nav-left">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 11 12 14 22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>
          0-Token 用例库
        </span>
        <span class="nav-cnt" id="navCntCases">0</span>
      </button>
    </div>

    <div class="sidebar-footer">
      <div>Playwright · Trace · F12</div>
      <div style="margin-top:2px;color:#475569;">Vision-Verified Closed Loop</div>
    </div>
  </aside>

  <!-- Main Workspace -->
  <div class="main-wrap">
    <header class="topbar">
      <div class="topbar-left">
        <h1 class="topbar-title" id="viewTitle">工作台总览</h1>
        <span class="topbar-sub">实机录屏取证 · 缺陷工单闭环 · 0-Token 确定性回归</span>
      </div>
      <div class="topbar-right">
        <button class="primary" onclick="copyDshDesktopPrompt()">复制 Harness 领单指令</button>
        <button id="storageBtn" onclick="runStorageCleanup()" title="保留所有工单截图与 MP4，自动清理超大 trace.zip、重复 WebM 和冗余过程截图">存储瘦身</button>
        <button onclick="openBugExportModal()" title="可指定某个项目/站点导出 Excel(含图)、CSV 或 JSON 工单">导出工单 (含图)</button>
        <button onclick="refreshAll()">刷新数据</button>
        <button id="langToggleBtn" onclick="toggleLang()" style="font-weight:700;min-width:54px;" title="Switch Chinese / English">EN</button>
      </div>
    </header>

    <div class="content">
      <!-- KPI Summary Strip -->
      <div class="kpi-grid" id="kpiStrip">
        <div class="kpi-card">
          <div class="kpi-label">待处理缺陷 (OPEN)</div>
          <div class="kpi-val danger" id="kpiOpen">0</div>
          <div class="kpi-sub">待修复或复测打回工单</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">已核销闭环 (FIXED)</div>
          <div class="kpi-val ok" id="kpiFixed">0</div>
          <div class="kpi-sub">独立盲测 + F12 零报错通过</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">录屏测试批次</div>
          <div class="kpi-val" id="kpiRuns">0</div>
          <div class="kpi-sub">支持 MP4 / MOV / Trace 溯源</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">0-Token 回放用例</div>
          <div class="kpi-val" id="kpiCases">0</div>
          <div class="kpi-sub">确定性回归脚本，零模型消耗</div>
        </div>
      </div>

      <!-- QUICK START GUIDE VIEW -->
      <div id="viewGuide" class="hidden-section">
        <div class="card" id="guideTourCard"></div>
        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">方式一：单兵全自动闭环（让 Harness 直接调 rpt 技能跑完整个循环）</h2>
              <div class="card-desc">适合单项目自测自修：给 Harness 发一句话，自动完成探索录屏、建单、修码、独立盲测验货，直到全部通过</div>
            </div>
            <span class="badge b-info">推荐 · 全自动</span>
          </div>
          <div class="flow-strip">
            <div class="flow-node hi"><strong>1. 发一句话</strong><span>调用 rpt 技能</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node"><strong>2. Scout 斥候</strong><span>MP4 录屏 + F12 建单</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node"><strong>3. Hunter 猎人</strong><span>看实拍图修码构建</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node warn"><strong>4. Inquisitor 裁判官</strong><span>独立盲测 · 假修打回</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node ok"><strong>5. FIXED 核销</strong><span>最多 3 轮防震荡</span></div>
          </div>
          <div class="prompt-box">
            <span id="promptMode1">用 rpt 对 http://localhost:3000 跑一轮深度测试，严禁写脚本批量循环点击代替真实看图与推理（必须单步操作 + 真实看图判断），发现真缺陷直接建单、在当前仓库修复并独立盲测验收。</span>
            <button onclick="copyTextById('promptMode1')">复制指令</button>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">方式二：分工流水线（测试入池，另一批 Harness 上看板领单修复）</h2>
              <div class="card-desc">适合测试与研发分离、或多编码 Agent 并发修 Bug：测试先扫完入池，研发 Agent 循环抢单并触发自动复测</div>
            </div>
            <span class="badge b-ok">并发领单</span>
          </div>
          <div class="flow-strip">
            <div class="flow-node hi"><strong>1. 测试侧跑 rpt</strong><span>录屏取证并写入工单池</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node"><strong>2. 原子领单</strong><span>GET /api/bugs/next</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node"><strong>3. 改码部署</strong><span>DSH / Claude / Codex</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node warn"><strong>4. 回调复测</strong><span>POST /notify-fixed</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node ok"><strong>5. 核销 / 打回</strong><span>未过自动退回队列</span></div>
          </div>
          <div class="btns" style="margin-top:10px;">
            <button class="primary" onclick="copyDshDesktopPrompt()">一键复制 Harness 领单指令</button>
            <button onclick="switchView('issues')">前往缺陷工单池</button>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">方式三：QA 轮询值守（只测不改 · 斥候探查 + 裁判验收 · 一键导出验收包）</h2>
              <div class="card-desc">不改被测平台源码，专门开一个 QA 侧 Harness：一边按文档/探索录屏建单，一边轮询待验工单（VERIFYING）独立盲测验货或打回，随时一键导出带实图 Excel 与 MP4</div>
            </div>
            <span class="badge b-warn">斥候 + 裁判 · 只测不改</span>
          </div>
          <div class="flow-strip">
            <div class="flow-node hi"><strong>1. 启动 QA Harness</strong><span>复制下方值守指令</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node"><strong>2. Scout 斥候探查</strong><span>1920×1080 录屏 + 建单入池</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node"><strong>3. 轮询待验工单</strong><span>GET /api/bugs 盯 VERIFYING</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node warn"><strong>4. Inquisitor 裁判</strong><span>目标页新图过门禁 / 打回</span></div>
            <span class="flow-arrow">→</span>
            <div class="flow-node ok"><strong>5. 一键导出交差</strong><span>Excel(嵌图) + MP4 + 0-Token</span></div>
          </div>
          <div class="prompt-box">
            <span id="promptMode3">使用 rpt 技能进入「只测不改」QA 轮询值守模式（严禁修改业务源码，且严禁写脚本批量循环点击代替真实看图与模型推理）：1) 对目标站点 http://localhost:3000 做 1920×1080 实机录屏探索（逐拍操作 + 看图思考，或按我给的验收文档逐项实测），发现真缺陷带红框实拍图写入 http://127.0.0.1:39899 工单池；2) 同时轮询 GET http://127.0.0.1:39899/api/bugs（每 2 分钟一次），一旦发现 VERIFYING 工单，立即作为独立裁判进入目标业务页实机复测，凭新实拍截图与目标页 URL 调 web_solo_ctl.py verify 裁决（通过或打回 STILL_BROKEN，严禁停在登录页或仅凭 commit 放行）。结束条件（满足任一条即收尾停机并汇报）：① 全部清单测完且本次工单全部进入终态（FIXED/DISMISSED/达 3 轮上限）；② 探索已扫完且连续 15 分钟无新 VERIFYING 回调（防空转）；③ 达到 60 分钟总时长上限或我手动喊停。</span>
            <button onclick="copyTextById('promptMode3')">复制 QA 值守指令</button>
          </div>
          <div class="btns" style="margin-top:10px;">
            <button class="primary" onclick="switchView('runs')">前往录屏与批次导出</button>
            <a href="/api/bugs/export?fmt=xlsx" download="bugs_report.xlsx"><button>直接下载全部工单 Excel(含图)</button></a>
          </div>
        </div>

        <div class="ana-grid">
          <div class="card" style="margin-bottom:0;">
            <div class="card-head"><h2 class="card-title">终端托管（SSH / 部署脚本）同样适用</h2></div>
            <div class="kv-line">直接对 Harness 说：<b>「用 rpt 托管终端跑一下我的部署脚本，全程录屏并抓报错/卡死」</b>。终端录屏（WebP）、完整 stdout/stderr 日志与 0-Token 回放会自动汇总到本控制台。</div>
          </div>
          <div class="card" style="margin-bottom:0;">
            <div class="card-head"><h2 class="card-title">防爆盘与人工兜底机制</h2></div>
            <div class="kv-line">默认关闭超大 <code>trace.zip</code>、结束自动转 H.264 MP4 并删原始 WebM；顶部 <b>「存储瘦身」</b> 可随时一键清理冗余文件（自动保护所有工单截图与 MP4）。若发现 AI 假修，工单卡片支持一键 <b>「打回」</b>。</div>
          </div>
        </div>
      </div>

      <!-- ANALYTICS / KPI VIEW -->
      <div id="viewAnalytics" class="hidden-section">
        <div class="kpi-grid" id="anaKpiStrip"></div>
        <div class="ana-grid">
          <div class="card" style="margin-bottom:0;">
            <div class="card-head">
              <h2 class="card-title">缺陷严重级别分布</h2>
              <span class="mono" id="anaLevelTotal">0 条</span>
            </div>
            <div id="anaLevelBars"></div>
          </div>
          <div class="card" style="margin-bottom:0;">
            <div class="card-head">
              <h2 class="card-title">端侧覆盖分布（Web / 终端）</h2>
              <span class="mono" id="anaPlatTotal">0 批次</span>
            </div>
            <div id="anaPlatDonut"></div>
          </div>
        </div>
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">近 7 天缺陷发现与闭环趋势</h2>
            <span class="meta"><span>蓝柱：新发现</span><span>绿柱：已核销</span></span>
          </div>
          <div id="anaTrendChart"></div>
        </div>
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">近期测试批次质量明细</h2>
            <span class="mono" id="anaRunsSub">最近 10 批</span>
          </div>
          <div id="anaRunsTable"></div>
        </div>
      </div>

      <div class="workspace-grid" id="workspaceGrid">
        <!-- Left Column: Cases + Jobs -->
        <section id="colLeft">
          <!-- 0-TOKEN REPLAY CASES (COMPACT) -->
          <div class="card" id="cardCases">
            <div class="card-head" style="flex-wrap:wrap;gap:8px;">
              <h2 class="card-title">0-Token 回放用例</h2>
              <div class="btns" style="flex-wrap:wrap;">
                <input id="caseSearch" class="inp" oninput="CASE_PAGE=1;renderCases()" style="width:180px;padding:4px 8px;font-size:12px;" placeholder="搜用例名 / 文件名..." />
                <button id="caseFavOnlyBtn" onclick="toggleCaseFavOnly()" style="padding:4px 9px;font-size:12px;" title="只看已收藏的常用用例">★ 收藏 (0)</button>
                <input type="file" id="importCaseInput" accept=".json,.zip" style="display:none;" onchange="handleImportCase(this)">
                <button onclick="document.getElementById('importCaseInput').click()" style="padding:4px 9px;font-size:12px;" title="导入他人分享的 .json 用例或 RPT .zip 向导包">📥 导入向导</button>
                <select id="slowMs" style="padding:4px 8px;font-size:12px;">
                  <option value="1100">慢速 (1.1s)</option>
                  <option value="600" selected>标准 (0.6s)</option>
                  <option value="200">极速 (0.2s)</option>
                </select>
                <button onclick="refreshAll()" style="padding:4px 9px;font-size:12px;">刷新</button>
              </div>
            </div>
            <div id="casesList">加载中...</div>
          </div>

          <!-- BACKGROUND JOBS & CONSOLE LOG -->
          <div class="card" id="cardJobs">
            <div class="card-head">
              <h2 class="card-title">运行日志</h2>
              <span id="jobBadge" class="badge b-info">空闲</span>
            </div>
            <div id="jobsList" style="margin-bottom:6px;"></div>
            <details class="log-fold" open>
              <summary>展开 / 折叠实时日志输出</summary>
              <pre id="liveLog" class="log">等待任务启动...</pre>
            </details>
          </div>
        </section>

        <!-- Right Column: Issues Pool + Runs -->
        <section id="colRight">
          <!-- BUGS / ISSUES POOL (MINIMALIST) -->
          <div class="card" id="cardBugs">
            <div class="card-head">
              <h2 class="card-title">缺陷工单</h2>
              <div class="btns">
                <div class="export-menu">
                  <button onclick="openBugExportModal()">导出工单 ▾</button>
                </div>
                <button onclick="document.getElementById('fixerPanel').open = !document.getElementById('fixerPanel').open">派单设置</button>
              </div>
            </div>

            <details class="adv-fold" id="fixerPanel" open style="margin-bottom:10px;">
              <summary>AI 自动修复派单配置</summary>
              <div class="adv-fold-body">
                <div class="btns">
                  <select id="fixerAgent" onchange="syncFixerCfg()">
                    <option value="antigravity-auto" selected>反重力 (Antigravity 自动领单)</option>
                    <option value="dsh">DSH</option>
                    <option value="codex">Codex</option>
                    <option value="claude">Claude Code</option>
                    <option value="desktop">桌面端手动领单</option>
                  </select>
                  <input id="fixerRepo" class="inp" onchange="syncFixerCfg()" value="" style="flex:1;" placeholder="关联代码仓库路径（可选）" />
                  <button onclick="copyDshDesktopPrompt()">复制领单指令</button>
                </div>
              </div>
            </details>

            <div class="filter-bar" style="flex-wrap:wrap;gap:8px;margin-bottom:8px;">
              <div class="pill-group" id="bugFilterPills">
                <button class="pill-btn active" data-filter="ALL" onclick="setBugFilter('ALL', this)">全部</button>
                <button class="pill-btn" data-filter="OPEN" onclick="setBugFilter('OPEN', this)">待处理</button>
                <button class="pill-btn" data-filter="IN_PROGRESS" onclick="setBugFilter('IN_PROGRESS', this)">处理中</button>
                <button class="pill-btn" data-filter="FIXED" onclick="setBugFilter('FIXED', this)">已核销</button>
                <button class="pill-btn" data-filter="STILL_BROKEN" onclick="setBugFilter('STILL_BROKEN', this)">已打回</button>
              </div>
              <div style="display:flex;align-items:center;gap:6px;flex:1;min-width:220px;justify-content:flex-end;">
                <input id="bugSearch" class="inp" oninput="BUG_PAGE=1;renderBugs()" style="flex:1;min-width:180px;max-width:300px;padding:4px 9px;" placeholder="搜标题 / 现象 / URL / 批次 / 单号..." />
              </div>
            </div>
            <div class="filter-bar" id="bugFilterBar2" style="justify-content:flex-start;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;padding:7px 10px;background:#f8fafc;border:1px solid var(--border);border-radius:8px;">
              <select id="bugSiteFilter" onchange="BUG_SITE=this.value;BUG_PAGE=1;renderBugs()" style="height:30px;padding:0 8px;font-size:12px;max-width:220px;" title="按项目/站点分组筛选">
                <option value="ALL">全部项目 / 站点</option>
              </select>
              <select id="bugRunFilter" onchange="BUG_RUN=this.value;BUG_PAGE=1;renderBugs()" style="height:30px;padding:0 8px;font-size:12px;max-width:380px;" title="按测试批次筛选（显示时间、数量、代表缺陷与单号）">
                <option value="ALL">全部测试批次</option>
              </select>
              <select id="bugSort" onchange="BUG_SORT=this.value;BUG_PAGE=1;renderBugs()" style="height:30px;padding:0 8px;font-size:12px;" title="排序方式">
                <option value="newest">最新创建</option>
                <option value="oldest">最早创建</option>
                <option value="severity">严重度优先 (P0→P3)</option>
                <option value="open_first">待处理优先</option>
              </select>
              <label style="display:inline-flex;align-items:center;gap:4px;height:30px;font-size:12px;color:#334155;cursor:pointer;user-select:none;padding:0 4px;">
                <input type="checkbox" id="bugHasVidOnly" onchange="BUG_HAS_VID=this.checked;BUG_PAGE=1;renderBugs()" /> 仅看有录屏
              </label>
              <button id="bugResetBtn" onclick="resetBugFilters()" style="height:30px;padding:0 10px;font-size:12px;margin-left:auto;display:none;">重置筛选</button>
            </div>
            <div class="filter-bar" id="bugBatchBar" style="justify-content:flex-start;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;padding:6px 10px;background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;">
              <label style="display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:600;color:#1e3a8a;cursor:pointer;user-select:none;">
                <input type="checkbox" id="bugSelectPageChk" onchange="toggleSelectBugPage(this.checked)" /> 全选本页
              </label>
              <button id="bugSelectAllOpenBtn" onclick="selectAllFilteredOpenBugs()" style="height:28px;padding:0 9px;font-size:12px;">全选筛选待修 (0)</button>
              <button id="bugClearSelBtn" onclick="clearBugSelection()" style="height:28px;padding:0 9px;font-size:12px;display:none;">清空选择</button>
              <span id="bugSelCount" style="font-size:12px;font-weight:600;color:#1d4ed8;">已选 0 条</span>
              <div class="btns" style="margin-left:auto;gap:6px;">
                <button id="bugBatchExportBtn" onclick="exportSelectedBugs('xlsx')" disabled style="height:28px;padding:0 10px;font-size:12px;">导出选中 Excel (0)</button>
                <button id="bugBatchCopyBtn" onclick="copySelectedBugsPrompt()" disabled style="height:28px;padding:0 10px;font-size:12px;">复制选中工单指令</button>
                <button id="bugBatchDispatchBtn" class="primary" onclick="batchDispatchSelected()" disabled style="height:28px;padding:0 12px;font-size:12px;">一键批量派发 (0)</button>
              </div>
            </div>

            <div id="bugsList">暂无缺陷工单</div>
          </div>

          <!-- TEST RUNS & RECORDINGS -->
          <div class="card" id="cardRuns">
            <div class="card-head" style="flex-wrap:wrap;gap:8px;">
              <h2 class="card-title">录屏与测试批次</h2>
              <div class="btns" style="flex-wrap:wrap;">
                <input id="runSearch" class="inp" oninput="RUN_PAGE=1;renderRuns()" style="width:220px;padding:4px 9px;font-size:12px;" placeholder="搜批次名 / 站点 / 关键词 (如 YOLO)..." />
                <button id="runFavOnlyBtn" onclick="toggleRunFavOnly()" style="padding:4px 9px;font-size:12px;" title="只看已收藏的录屏批次">★ 收藏 (0)</button>
                <button onclick="refreshAll()" style="padding:4px 9px;font-size:12px;">刷新</button>
              </div>
            </div>
            <div class="filter-bar" id="runFilterBar" style="justify-content:flex-start;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:10px;padding:7px 10px;background:#f8fafc;border:1px solid var(--border);border-radius:8px;">
              <select id="runTargetFilter" onchange="RUN_TARGET=this.value;RUN_PAGE=1;renderRuns()" style="height:30px;padding:0 8px;font-size:12px;">
                <option value="ALL">全部端侧</option>
                <option value="web">Web 浏览器</option>
                <option value="terminal">终端托管 (Terminal)</option>
              </select>
              <label style="display:inline-flex;align-items:center;gap:4px;height:30px;font-size:12px;color:#334155;cursor:pointer;user-select:none;padding:0 4px;">
                <input type="checkbox" id="runHasVidOnly" onchange="RUN_HAS_VID=this.checked;RUN_PAGE=1;renderRuns()" /> 仅看有视频
              </label>
              <label style="display:inline-flex;align-items:center;gap:4px;height:30px;font-size:12px;color:#334155;cursor:pointer;user-select:none;padding:0 4px;">
                <input type="checkbox" id="runHasBugsOnly" onchange="RUN_HAS_BUGS=this.checked;RUN_PAGE=1;renderRuns()" /> 仅看有缺陷
              </label>
              <button id="runResetBtn" onclick="resetRunFilters()" style="height:30px;padding:0 10px;font-size:12px;margin-left:auto;display:none;">重置筛选</button>
            </div>
            <div id="runsList">加载中...</div>
          </div>
        </section>
      </div>
    </div>
  </div>
</div>

<!-- Video Player Modal -->
<div id="videoModal" class="video-modal" onclick="if(event.target===this)closeVideo()">
  <div class="video-modal-bar">
    <span id="videoTitle">录像播放</span>
    <div class="btns">
      <a id="videoDownloadBtn" href="#" download="qa-replay.mp4"><button>下载 MP4</button></a>
      <a id="videoDownloadWebmBtn" href="#" download="qa-replay.webm"><button>原版 WebM</button></a>
      <button onclick="enterFullScreen()">全屏</button>
      <button onclick="closeVideo()">关闭 (ESC)</button>
    </div>
  </div>
  <video id="modalVideo" controls autoplay playsinline></video>
  <div id="videoMetaBar" style="width:min(1120px,94vw);margin-top:10px;background:rgba(15,23,42,0.88);border:1px solid rgba(148,163,184,0.3);border-radius:10px;padding:10px 14px;color:#e2e8f0;font-size:12.5px;line-height:1.6;"></div>
</div>

<!-- Screenshot Lightbox Modal -->
<div id="imgModal" class="video-modal" onclick="if(event.target===this)closeImgModal()">
  <div class="video-modal-bar">
    <span id="imgModalTitle">实拍取证截图</span>
    <div class="btns">
      <a id="imgModalOpenRaw" href="#" target="_blank"><button>新窗口打开原图</button></a>
      <button onclick="closeImgModal()">关闭 (ESC)</button>
    </div>
  </div>
  <img id="imgModalEl" class="lightbox-img" src="" alt="evidence" />
</div>

<div id="bugExportModal" style="display:none;position:fixed;inset:0;background:rgba(15,23,42,.62);z-index:9999;align-items:center;justify-content:center;" onclick="if(event.target===this)closeBugExportModal()">
  <div style="background:#fff;border-radius:14px;max-width:480px;width:92%;padding:20px 22px;box-shadow:0 20px 50px rgba(0,0,0,.28);">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
      <h3 style="margin:0;font-size:16px;color:#0f172a;">📊 按项目导出缺陷工单</h3>
      <button onclick="closeBugExportModal()" style="border:none;background:#f1f5f9;border-radius:8px;padding:4px 10px;cursor:pointer;">✕</button>
    </div>
    <div style="display:flex;flex-direction:column;gap:10px;margin-bottom:14px;">
      <div>
        <label style="display:block;font-size:12px;color:#475569;margin-bottom:4px;font-weight:600;">选择项目 / 站点</label>
        <select id="exportBugSiteSel" onchange="updateBugExportCount()" style="width:100%;padding:7px 10px;border:1px solid #cbd5e1;border-radius:8px;font-size:13px;"></select>
      </div>
      <div>
        <label style="display:block;font-size:12px;color:#475569;margin-bottom:4px;font-weight:600;">工单状态范围</label>
        <select id="exportBugStatusSel" onchange="updateBugExportCount()" style="width:100%;padding:7px 10px;border:1px solid #cbd5e1;border-radius:8px;font-size:13px;">
          <option value="ALL">全部状态</option>
          <option value="OPEN">仅待处理 (OPEN)</option>
          <option value="IN_PROGRESS">仅处理中</option>
          <option value="FIXED">仅已核销 (FIXED)</option>
          <option value="STILL_BROKEN">仅已打回 (STILL_BROKEN)</option>
        </select>
      </div>
      <div id="exportBugCountHint" style="padding:7px 10px;border-radius:8px;background:#f0fdf4;border:1px solid #bbf7d0;color:#166534;font-size:12.5px;font-weight:600;"></div>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end;">
      <button class="primary" style="padding:7px 14px;font-size:13px;" onclick="triggerBugExport('xlsx')">📊 导出 Excel（内嵌实图）</button>
      <button style="padding:7px 12px;font-size:13px;" onclick="triggerBugExport('csv')">CSV</button>
      <button style="padding:7px 12px;font-size:13px;" onclick="triggerBugExport('json')">JSON</button>
    </div>
  </div>
</div>

<div id="exportModal" style="display:none;position:fixed;inset:0;background:rgba(15,23,42,.62);z-index:9999;align-items:center;justify-content:center;" onclick="if(event.target===this)closeExportModal()">
  <div style="background:#fff;border-radius:14px;max-width:520px;width:92%;padding:22px 24px;box-shadow:0 20px 50px rgba(0,0,0,.28);">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
      <h3 style="margin:0;font-size:16px;color:#0f172a;">📤 导出向导分享给他人</h3>
      <button onclick="closeExportModal()" style="border:none;background:#f1f5f9;border-radius:8px;padding:4px 10px;cursor:pointer;">✕</button>
    </div>
    <div id="exportModalCaseName" style="font-size:13px;color:#475569;margin-bottom:14px;"></div>
    <div style="display:flex;flex-direction:column;gap:12px;">
      <div style="border:1px solid #cbd5e1;border-radius:10px;padding:12px 14px;background:#f8fafc;">
        <div style="font-weight:700;font-size:14px;color:#0f172a;margin-bottom:4px;">1. 独立便携版（发给客户 / 未装 RPT 的人）</div>
        <div style="font-size:12px;color:#64748b;margin-bottom:10px;">对方无需安装 RPT（RC10 用例内含免 Python .exe，双击即用），启动时填现场 IP 自动替换全部步骤，报错可一键截屏打包发回。</div>
        <button class="primary" style="padding:6px 14px;font-size:13px;" onclick="downloadExport('portable')">📦 下载独立便携版 (.zip)</button>
      </div>
      <div style="border:1px solid #cbd5e1;border-radius:10px;padding:12px 14px;background:#f8fafc;">
        <div style="font-weight:700;font-size:14px;color:#0f172a;margin-bottom:4px;">2. RPT 完整录屏包（发给已装 RPT 的同事）</div>
        <div style="font-size:12px;color:#64748b;margin-bottom:10px;">对方在自己 RPT 看板点「📥 导入向导」选中此包即可导入，支持浏览器红框指导、MP4 录屏留档、参数动态切换与工单闭环。</div>
        <button style="padding:6px 14px;font-size:13px;background:#059669;color:#fff;border:none;border-radius:8px;cursor:pointer;" onclick="downloadExport('rpt')">🎬 下载 RPT 完整录屏包 (.zip)</button>
      </div>
      <div style="border:1px solid #bfdbfe;border-radius:10px;padding:12px 14px;background:#eff6ff;">
        <div style="font-weight:700;font-size:14px;color:#0f172a;margin-bottom:4px;">3. 一键导出图文操作手册（Word / PDF 标准 SOP）</div>
        <div style="font-size:12px;color:#475569;margin-bottom:10px;">自动过滤机器空等步骤，把每一步大白话操作说明、验收检查点与高清实拍截图排版成图文并茂的操作手册，发给客户或新人直接照做。</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button class="primary" style="padding:6px 14px;font-size:13px;" onclick="downloadExport('manual_docx')">📘 导出 Word 手册 (.docx)</button>
          <button style="padding:6px 14px;font-size:13px;background:#dc2626;color:#fff;border:none;border-radius:8px;cursor:pointer;" onclick="downloadExport('manual_pdf')">📕 导出 PDF 手册 (.pdf)</button>
        </div>
      </div>
    </div>
  </div>
</div>

<script>
function openBugExportModal() {
  const modal = document.getElementById('bugExportModal');
  const siteSel = document.getElementById('exportBugSiteSel');
  const stSel = document.getElementById('exportBugStatusSel');
  if (!modal || !siteSel) return;
  const bugs = ALL_BUGS_CACHE || [];
  const siteMap = {};
  bugs.forEach(b => {
    const s = getBugSite(b);
    siteMap[s] = (siteMap[s] || 0) + 1;
  });
  const sites = Object.entries(siteMap).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  siteSel.innerHTML = `<option value="ALL">全部项目 / 站点 (${bugs.length} 条)</option>` +
    sites.map(([s, c]) => `<option value="${escHtml(s)}">${escHtml(s)} (${c} 条)</option>`).join('');
  if (typeof BUG_SITE !== 'undefined' && BUG_SITE && BUG_SITE !== 'ALL' && siteMap[BUG_SITE]) {
    siteSel.value = BUG_SITE;
  } else {
    siteSel.value = 'ALL';
  }
  if (stSel && typeof BUG_FILTER !== 'undefined' && BUG_FILTER) {
    stSel.value = BUG_FILTER;
  }
  updateBugExportCount();
  modal.style.display = 'flex';
}
function closeBugExportModal() {
  const modal = document.getElementById('bugExportModal');
  if (modal) modal.style.display = 'none';
}
function updateBugExportCount() {
  const site = document.getElementById('exportBugSiteSel')?.value || 'ALL';
  const st = document.getElementById('exportBugStatusSel')?.value || 'ALL';
  const hint = document.getElementById('exportBugCountHint');
  const matched = (ALL_BUGS_CACHE || []).filter(b => {
    if (site !== 'ALL' && getBugSite(b) !== site) return false;
    const bs = String(b.status || '');
    if (st === 'IN_PROGRESS') return bs.startsWith('FIXING_') || bs.startsWith('QUEUED_') || bs === 'VERIFYING';
    if (st !== 'ALL' && bs !== st) return false;
    return true;
  });
  if (hint) {
    hint.textContent = `当前筛选将导出 ${matched.length} 条工单` + (site !== 'ALL' ? `（项目：${site}）` : '（全部项目）');
  }
}
function triggerBugExport(fmt) {
  const site = document.getElementById('exportBugSiteSel')?.value || 'ALL';
  const st = document.getElementById('exportBugStatusSel')?.value || 'ALL';
  const qs = new URLSearchParams({ fmt: fmt || 'xlsx' });
  if (site && site !== 'ALL') qs.set('site', site);
  if (st && st !== 'ALL') qs.set('status', st);
  window.location.href = '/api/bugs/export?' + qs.toString();
  closeBugExportModal();
}

let EXPORT_TARGET_FILE = '';
function openExportModal(file, name) {
  EXPORT_TARGET_FILE = file;
  document.getElementById('exportModalCaseName').textContent = '当前用例：' + name + '（' + file + '）';
  document.getElementById('exportModal').style.display = 'flex';
}
function closeExportModal() {
  document.getElementById('exportModal').style.display = 'none';
}
function downloadExport(fmt) {
  if (!EXPORT_TARGET_FILE) return;
  const url = '/api/cases/export?file=' + encodeURIComponent(EXPORT_TARGET_FILE) + '&format=' + encodeURIComponent(fmt);
  window.location.href = url;
  closeExportModal();
}
async function handleImportCase(input) {
  const f = input.files && input.files[0];
  if (!f) return;
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const b64 = String(reader.result || '').split(',')[1] || '';
      const res = await api('/api/cases/import', { filename: f.name, content_b64: b64 });
      alert(res.message || (res.ok ? '导入成功' : '导入失败'));
      if (res.ok) refreshAll();
    } catch (e) {
      alert('导入失败：' + e);
    } finally {
      input.value = '';
    }
  };
  reader.readAsDataURL(f);
}
let CURRENT_MODE = localStorage.getItem('qa_mode_web') || 'web';
let CURRENT_VIEW = 'overview';
let ALL_BUGS_CACHE = [];
let ALL_RUNS_CACHE = [];
let ALL_CASES_CACHE = [];
let BUG_FILTER = 'ALL';
let BUG_SITE = 'ALL';
let BUG_RUN = 'ALL';
let BUG_SORT = 'newest';
const SELECTED_BUG_IDS = new Set();
let LAST_FILTERED_BUGS = [];
let LAST_PAGE_BUGS = [];
let BUG_HAS_VID = false;
let BUG_PAGE = 1;
let BUG_PAGE_SIZE = 8;
let RUN_PAGE = 1;
let RUN_PAGE_SIZE = 8;
let RUN_FAV_ONLY = false;
let RUN_HAS_VID = false;
let RUN_HAS_BUGS = false;
let RUN_TARGET = 'ALL';
let CASE_PAGE = 1;
let CASE_PAGE_SIZE = 8;
let CASE_FAV_ONLY = false;

function formatVideoSize(r) {
  if (!r || !r.video) return '';
  const b = Number(r.video_size_bytes || 0);
  if (b >= 1048576) return (b / 1048576).toFixed(b >= 10485760 ? 1 : 2) + ' MB';
  if (b >= 1024) return Math.round(b / 1024) + ' KB';
  if (r.video_size_mb > 0) return r.video_size_mb + ' MB';
  return '';
}

function escHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function setBugPage(p) { BUG_PAGE = Math.max(1, p); renderBugs(); }
function setBugPageSize(sz) { BUG_PAGE_SIZE = Number(sz) || 8; BUG_PAGE = 1; renderBugs(); }
function setRunPage(p) { RUN_PAGE = Math.max(1, p); renderRuns(); }
function setRunPageSize(sz) { RUN_PAGE_SIZE = Number(sz) || 8; RUN_PAGE = 1; renderRuns(); }
function setCasePage(p) { CASE_PAGE = Math.max(1, p); renderCases(); }

function copyTextById(id) {
  const txt = (document.getElementById(id)?.textContent || '').trim();
  if (!txt) return;
  navigator.clipboard.writeText(txt).then(() => alert('已复制，直接粘贴给 Harness 即可开跑！')).catch(() => window.prompt('请手动复制：', txt));
}

function switchView(view) {
  CURRENT_VIEW = view;
  ['navAnalytics','navIssues','navRuns','navCases','navGuide'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.remove('active');
  });
  const map = { analytics: 'navAnalytics', issues: 'navIssues', runs: 'navRuns', cases: 'navCases', guide: 'navGuide' };
  const mMap = { analytics: 'mNavAnalytics', issues: 'mNavIssues', runs: 'mNavRuns', cases: 'mNavCases', guide: 'mNavGuide' };
  Object.values(mMap).forEach(id => { const el = document.getElementById(id); if (el) el.classList.remove('active'); });
  const activeM = document.getElementById(mMap[view]);
  if (activeM) activeM.classList.add('active');
  if (window.innerWidth <= 768) window.scrollTo({ top: 0, behavior: 'smooth' });
  const titles = CURRENT_LANG === 'en'
    ? { analytics: 'QA Analytics (KPI)', issues: 'Defect Pool', runs: 'Runs & Video', cases: '0-Token Case Library', guide: 'Quick Start' }
    : { analytics: 'QA 效能总览 (KPI)', issues: '缺陷工单池', runs: '录屏与测试批次', cases: '0-Token 回放用例库', guide: '快速开始与使用流程' };
  const activeNav = document.getElementById(map[view]);
  if (activeNav) activeNav.classList.add('active');
  document.getElementById('viewTitle').textContent = titles[view] || 'QA 效能总览 (KPI)';

  const grid = document.getElementById('workspaceGrid');
  const anaView = document.getElementById('viewAnalytics');
  const guideView = document.getElementById('viewGuide');
  const kpiStrip = document.getElementById('kpiStrip');
  const colL = document.getElementById('colLeft');
  const colR = document.getElementById('colRight');
  const cardCases = document.getElementById('cardCases');
  const cardJobs = document.getElementById('cardJobs');
  const cardBugs = document.getElementById('cardBugs');
  const cardRuns = document.getElementById('cardRuns');

  [colL, colR, cardCases, cardJobs, cardBugs, cardRuns, grid, kpiStrip].forEach(el => el && el.classList.remove('hidden-section'));
  if (anaView) anaView.classList.add('hidden-section');
  if (guideView) guideView.classList.add('hidden-section');
  grid.classList.add('single-col');

  if (view === 'analytics') {
    grid.classList.add('hidden-section');
    kpiStrip.classList.add('hidden-section');
    if (anaView) anaView.classList.remove('hidden-section');
    renderAnalytics();
    return;
  } else if (view === 'guide') {
    grid.classList.add('hidden-section');
    kpiStrip.classList.add('hidden-section');
    if (guideView) guideView.classList.remove('hidden-section');
    if (typeof renderGuideTour === 'function') renderGuideTour();
    if (typeof applyI18n === 'function' && CURRENT_LANG === 'en') applyI18n();
    return;
  } else if (view === 'issues') {
    colL.classList.add('hidden-section');
    cardRuns.classList.add('hidden-section');
  } else if (view === 'runs') {
    colL.classList.add('hidden-section');
    cardBugs.classList.add('hidden-section');
  } else if (view === 'cases') {
    colR.classList.add('hidden-section');
  }
  if (typeof applyI18n === 'function' && CURRENT_LANG === 'en') applyI18n();
}

function setBugFilter(f, btn) {
  BUG_FILTER = f;
  BUG_PAGE = 1;
  document.querySelectorAll('#bugFilterPills .pill-btn').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  renderBugs();
  applyI18n();
}

function openImgModal(src, title) {
  document.getElementById('imgModalTitle').textContent = title || '实拍取证截图';
  document.getElementById('imgModalEl').src = src;
  document.getElementById('imgModalOpenRaw').href = src;
  document.getElementById('imgModal').classList.add('open');
}
function closeImgModal() {
  document.getElementById('imgModal').classList.remove('open');
  document.getElementById('imgModalEl').removeAttribute('src');
}
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    closeImgModal();
    ['bugExportModal', 'storageModal', 'exportModal', 'importModal'].forEach(id => {
      const el = document.getElementById(id);
      if (el && el.style.display && el.style.display !== 'none') el.style.display = 'none';
    });
  }
});

const DEFAULT_UNITY_PRESETS = [];

function switchMode(mode) {
  if (mode !== 'web' && mode !== 'term') mode = 'web';
  CURRENT_MODE = mode;
  localStorage.setItem('qa_mode_web', mode);
  document.getElementById('panelWeb').style.display = mode === 'web' ? 'block' : 'none';
  if (document.getElementById('panelTerm')) document.getElementById('panelTerm').style.display = mode === 'term' ? 'block' : 'none';
  const tw = document.getElementById('tabWeb');
  const tt = document.getElementById('tabTerm');
  if (tw) tw.className = mode === 'web' ? 'active web-active' : '';
  if (tt) tt.className = mode === 'term' ? 'active web-active' : '';
  if (CURRENT_VIEW !== 'overview') switchView('overview');
}

async function runTermJob() {
  const case_name = document.getElementById('tCaseName').value.trim() || 'term-job';
  const shell = document.getElementById('tShell').value;
  const cmd = document.getElementById('tCmd').value.trim();
  const cwd = document.getElementById('tCwd').value.trim();
  const stall_seconds = Number(document.getElementById('tStall').value || 60);
  if (!cmd) { alert('请先输入终端命令'); return; }
  const res = await api('/api/term/run', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ case_name, shell, cmd, cwd, stall_seconds })
  });
  if (!res.ok) alert(res.message);
  pollJob();
}

async function runTermCase(file) {
  const res = await api('/api/term/replay', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ file })
  });
  if (!res.ok) alert(res.message);
  pollJob();
}

async function api(url, opts) {
  const r = await fetch(url, opts);
  return await r.json();
}

async function stopJob(jobId) {
  const res = await api('/api/stop', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ id: jobId || '' }) });
  if (!res.ok) alert(res.message);
  pollJob();
}

function getUnityPresets() {
  try {
    const saved = JSON.parse(localStorage.getItem('qa_unity_presets') || '[]');
    return saved.length ? saved : DEFAULT_UNITY_PRESETS;
  } catch { return DEFAULT_UNITY_PRESETS; }
}
function renderUnityPresets() {
  const sel = document.getElementById('uPreset');
  if (!sel) return;
  const list = getUnityPresets();
  sel.innerHTML = '<option value="">🎮 选择已保存的 Unity 游戏预设 (' + list.length + ')...</option>' +
    list.map((p, i) => `<option value="${i}">${p.name} (${p.scene || '默认'})</option>`).join('');
}
function saveUnityPreset() {
  const exe = document.getElementById('uExe').value.trim();
  const repo = document.getElementById('fixerRepo').value.trim();
  const scene = document.getElementById('uScene').value;
  const ports = document.getElementById('uPorts').value.trim();
  if (!exe) return;
  const name = exe.split(/[\\/]/).pop().replace(/\.exe$/i, '') + ' · ' + (scene || 'default');
  const list = getUnityPresets().filter(p => !(p.exe === exe && p.scene === scene));
  list.unshift({ name, exe, repo, scene, ports });
  localStorage.setItem('qa_unity_presets', JSON.stringify(list.slice(0, 15)));
  renderUnityPresets();
}
function applyUnityPreset() {
  const idx = document.getElementById('uPreset').value;
  if (idx === '') return;
  const p = getUnityPresets()[Number(idx)];
  if (!p) return;
  document.getElementById('uExe').value = p.exe || '';
  document.getElementById('uScene').value = p.scene || 'park';
  document.getElementById('uPorts').value = p.ports || '18899,18420,18998';
  if (p.repo) {
    document.getElementById('fixerRepo').value = p.repo;
    syncFixerCfg();
  }
}

async function runUnityEmergent(headless) {
  const bVal = document.getElementById('uBudget').value || 'steps:12';
  const [bKind, bNum] = bVal.split(':');
  const [w, h] = (document.getElementById('uRes').value || '960x540').split('x').map(Number);
  const ports = (document.getElementById('uPorts').value || '18899,18420,18998').split(',').map(x => Number(x.trim()) || 0);
  const res = await api('/api/unity/emergent', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({
      exe: document.getElementById('uExe').value.trim(),
      scene: document.getElementById('uScene').value,
      model: document.getElementById('uModel').value.trim(),
      max_steps: bKind === 'steps' ? Number(bNum) : 999,
      duration_minutes: bKind === 'time' ? Number(bNum) : 0,
      width: w || 960,
      height: h || 540,
      timescale: Number(document.getElementById('uScale').value || 1.5),
      emergent_port: ports[0] || 18899,
      dev_port: ports[1] || 18420,
      cli_port: ports[2] || 18998,
      vision: document.getElementById('uVision').checked,
      enable_duty: document.getElementById('uDuty').checked,
      attach: document.getElementById('uAttach').checked,
      auto_fix: document.getElementById('uAutoFix').checked,
      fixer: document.getElementById('fixerAgent').value,
      repo_dir: document.getElementById('fixerRepo').value.trim(),
      goal: document.getElementById('uGoal').value.trim(),
      headless
    })
  });
  if (!res.ok) alert(res.message);
  pollJob();
}

function getPresets() {
  try { return JSON.parse(localStorage.getItem('qa_site_presets') || '[]'); } catch { return []; }
}
function renderPresets() {
  const sel = document.getElementById('emPreset');
  if (!sel) return;
  const list = getPresets();
  sel.innerHTML = '<option value="">📂 选择已保存的网站账号 (' + list.length + ')...</option>' +
    list.map((p, i) => `<option value="${i}">${p.url} (${p.user || '手动登录'})</option>`).join('');
}
function savePreset() {
  const url = document.getElementById('emUrl').value.trim();
  const user = document.getElementById('emUser').value.trim();
  const pass = document.getElementById('emPass').value;
  if (!url) return;
  const list = getPresets().filter(p => !(p.url === url && p.user === user));
  list.unshift({ url, user, pass });
  localStorage.setItem('qa_site_presets', JSON.stringify(list.slice(0, 20)));
  renderPresets();
}
function applyPreset() {
  const idx = document.getElementById('emPreset').value;
  if (idx === '') return;
  const p = getPresets()[Number(idx)];
  if (!p) return;
  document.getElementById('emUrl').value = p.url || '';
  document.getElementById('emUser').value = p.user || '';
  document.getElementById('emPass').value = p.pass || '';
}

async function runEmergent(headless) {
  savePreset();
  const bVal = document.getElementById('emBudget').value || 'time:5';
  const [bKind, bNum] = bVal.split(':');
  const res = await api('/api/emergent', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({
      engine: document.getElementById('emEngine').value,
      model: document.getElementById('emModel').value,
      max_steps: bKind === 'steps' ? Number(bNum) : 9999,
      duration_minutes: bKind === 'time' ? Number(bNum) : 0,
      start_url: document.getElementById('emUrl').value,
      username: document.getElementById('emUser').value,
      password: document.getElementById('emPass').value,
      goal: document.getElementById('emGoal').value,
      vision: document.getElementById('emVision').checked,
      auto_fix: document.getElementById('emAutoFix').checked,
      fixer: document.getElementById('fixerAgent').value,
      repo_dir: document.getElementById('fixerRepo').value,
      headless
    })
  });
  if (!res.ok) alert(res.message);
  pollJob();
}

async function runCase(file, headless) {
  const slow = Number(document.getElementById('slowMs').value || 600);
  const res = await api('/api/run', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ file, slow, headless })
  });
  if (!res.ok) alert(res.message);
  pollJob();
}

let _guideLaunchBusy = false;
function showToast(msg) {
  let t = document.getElementById('rptToast');
  if (!t) {
    t = document.createElement('div');
    t.id = 'rptToast';
    t.style.cssText = 'position:fixed;right:20px;bottom:20px;z-index:99999;background:#0f172a;color:#f8fafc;border:1px solid #38bdf8;border-radius:10px;padding:10px 16px;font-size:13px;font-weight:600;box-shadow:0 10px 28px rgba(15,23,42,.32);transition:opacity .2s;';
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.style.opacity = '1';
  clearTimeout(t._tm);
  t._tm = setTimeout(() => { t.style.opacity = '0'; }, 3600);
}

async function runGuide(file) {
  if (_guideLaunchBusy) return;
  _guideLaunchBusy = true;
  showToast(CURRENT_LANG === 'en' ? '🚀 Launching standalone Guided QA Coach browser...' : '🚀 正在弹出独立「人工测试向导」浏览器窗口，请切换查看...');
  try {
    const res = await api('/api/guide', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ file })
    });
    if (!res.ok) alert(res.message);
    else showToast('✅ ' + (res.message || '已弹出独立人工向导窗口'));
    pollJob();
  } finally {
    setTimeout(() => { _guideLaunchBusy = false; }, 2200);
  }
}

async function openTrace(id) {
  const res = await api('/api/trace', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ id })
  });
  if (!res.ok) alert(res.message);
}

function openVideo(src, title, fname, ext) {
  const modal = document.getElementById('videoModal');
  const v = document.getElementById('modalVideo');
  const dl = document.getElementById('videoDownloadBtn');
  const dlw = document.getElementById('videoDownloadWebmBtn');
  const titleEl = document.getElementById('videoTitle');
  titleEl.textContent = title;
  const metaBar = document.getElementById('videoMetaBar');
  if (metaBar) {
    const runObj = (ALL_RUNS_CACHE || []).find(x => x.id === fname);
    if (runObj) {
      const proj = escHtml(runObj.project || runObj.case || '-');
      const lurl = runObj.login_url || '';
      const urlHtml = lurl ? `<a href="${escHtml(lurl)}" target="_blank" style="color:#38bdf8;text-decoration:underline;">${escHtml(lurl)}</a>` : '<span style="color:#94a3b8;">未记录</span>';
      const lbugs = (runObj.linked_bugs && runObj.linked_bugs.length) ? runObj.linked_bugs : getBugsForRun(runObj.id);
      const bugsHtml = lbugs.length
        ? lbugs.slice(0, 5).map(b => {
            const ok = b.status === 'FIXED';
            const stTag = ok ? '<span style="background:#16a34a;color:#fff;padding:1px 6px;border-radius:4px;font-size:11px;margin-right:4px;">已修复</span>' : `<span style="background:#dc2626;color:#fff;padding:1px 6px;border-radius:4px;font-size:11px;margin-right:4px;">${escHtml(b.status || 'OPEN')}</span>`;
            return `<span style="display:inline-flex;align-items:center;margin:2px 10px 2px 0;">${stTag}<span style="color:#f8fafc;">${escHtml(b.id)} ${escHtml(b.title)}</span></span>`;
          }).join('')
        : '<span style="color:#94a3b8;">无关联缺陷工单（常规巡检/演示录屏）</span>';
      metaBar.innerHTML = `
        <div style="display:flex;flex-wrap:wrap;gap:16px;align-items:center;margin-bottom:4px;">
          <span><strong style="color:#94a3b8;">所属项目：</strong><span style="color:#f8fafc;font-weight:600;">${proj}</span></span>
          <span><strong style="color:#94a3b8;">登录/测试地址：</strong>${urlHtml}</span>
          ${runObj.bug_id ? `<span><strong style="color:#94a3b8;">复测工单：</strong><span style="color:#86efac;font-weight:600;">${escHtml(runObj.bug_id)}</span></span>` : ''}
        </div>
        <div><strong style="color:#94a3b8;">关联/修复工单：</strong>${bugsHtml}</div>`;
      metaBar.style.display = 'block';
    } else {
      metaBar.style.display = 'none';
    }
  }
  const mp4FallbackUrl = '/api/runs/download-video?run=' + encodeURIComponent(fname || '') + '&fmt=mp4';
  if (dl) {
    dl.href = mp4FallbackUrl;
    dl.download = (fname || 'qa-replay') + '.mp4';
  }
  if (dlw) {
    dlw.href = '/api/runs/download-video?run=' + encodeURIComponent(fname || '') + '&fmt=webm';
    dlw.download = (fname || 'qa-replay') + '.webm';
  }
  v.onerror = null;
  v.pause();
  v.removeAttribute('src');
  v.load();
  let triedFallback = false;
  v.onerror = () => {
    if (!triedFallback && fname && src !== mp4FallbackUrl) {
      triedFallback = true;
      titleEl.textContent = title + '（正在自动转码修复为标准 MP4...）';
      v.src = mp4FallbackUrl;
      v.load();
      v.play().catch(() => {});
    } else {
      titleEl.textContent = title + '（视频尚未录制完成或文件损坏，请稍后刷新重试）';
    }
  };
  v.onloadeddata = () => {
    titleEl.textContent = title;
  const metaBar = document.getElementById('videoMetaBar');
  if (metaBar) {
    const runObj = (ALL_RUNS_CACHE || []).find(x => x.id === fname);
    if (runObj) {
      const proj = escHtml(runObj.project || runObj.case || '-');
      const lurl = runObj.login_url || '';
      const urlHtml = lurl ? `<a href="${escHtml(lurl)}" target="_blank" style="color:#38bdf8;text-decoration:underline;">${escHtml(lurl)}</a>` : '<span style="color:#94a3b8;">未记录</span>';
      const lbugs = (runObj.linked_bugs && runObj.linked_bugs.length) ? runObj.linked_bugs : getBugsForRun(runObj.id);
      const bugsHtml = lbugs.length
        ? lbugs.slice(0, 5).map(b => {
            const ok = b.status === 'FIXED';
            const stTag = ok ? '<span style="background:#16a34a;color:#fff;padding:1px 6px;border-radius:4px;font-size:11px;margin-right:4px;">已修复</span>' : `<span style="background:#dc2626;color:#fff;padding:1px 6px;border-radius:4px;font-size:11px;margin-right:4px;">${escHtml(b.status || 'OPEN')}</span>`;
            return `<span style="display:inline-flex;align-items:center;margin:2px 10px 2px 0;">${stTag}<span style="color:#f8fafc;">${escHtml(b.id)} ${escHtml(b.title)}</span></span>`;
          }).join('')
        : '<span style="color:#94a3b8;">无关联缺陷工单（常规巡检/演示录屏）</span>';
      metaBar.innerHTML = `
        <div style="display:flex;flex-wrap:wrap;gap:16px;align-items:center;margin-bottom:4px;">
          <span><strong style="color:#94a3b8;">所属项目：</strong><span style="color:#f8fafc;font-weight:600;">${proj}</span></span>
          <span><strong style="color:#94a3b8;">登录/测试地址：</strong>${urlHtml}</span>
          ${runObj.bug_id ? `<span><strong style="color:#94a3b8;">复测工单：</strong><span style="color:#86efac;font-weight:600;">${escHtml(runObj.bug_id)}</span></span>` : ''}
        </div>
        <div><strong style="color:#94a3b8;">关联/修复工单：</strong>${bugsHtml}</div>`;
      metaBar.style.display = 'block';
    } else {
      metaBar.style.display = 'none';
    }
  }
  };
  const isRawWebm = fname && ((ext || '').toLowerCase() === 'webm' || String(src || '').toLowerCase().endsWith('.webm'));
  if (isRawWebm) {
    titleEl.textContent = title + '（首次播放自动去白屏转码 MP4，后续秒开...）';
    v.src = mp4FallbackUrl;
  } else {
    v.src = src;
  }
  v.load();
  modal.classList.add('open');
  v.play().catch(() => {});
}
function enterFullScreen() {
  const v = document.getElementById('modalVideo');
  if (v.requestFullscreen) v.requestFullscreen().catch(() => {});
}
function closeVideo() {
  const modal = document.getElementById('videoModal');
  const v = document.getElementById('modalVideo');
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  v.pause();
  v.removeAttribute('src');
  modal.classList.remove('open');
}
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeVideo(); });

function togglePreview(id, type) {
  const el = document.getElementById(type + '_' + id);
  if (el) el.style.display = el.style.display === 'none' ? 'block' : 'none';
}

async function syncFixerCfg() {
  const fixer = document.getElementById('fixerAgent').value;
  const repo_dir = document.getElementById('fixerRepo').value.trim();
  localStorage.setItem('qa_fixer_repo', repo_dir);
  localStorage.setItem('qa_fixer_agent_v2', fixer);
  await api('/api/config', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ fixer, repo_dir }) });
}
function restoreFixerCfg() {
  const r = localStorage.getItem('qa_fixer_repo');
  const f = localStorage.getItem('qa_fixer_agent_v2');
  if (r) document.getElementById('fixerRepo').value = r;
  document.getElementById('fixerAgent').value = f || 'antigravity-auto';
  syncFixerCfg();
}

async function copyDshDesktopPrompt() {
  const repo = document.getElementById('fixerRepo').value.trim();
  const prompt = `请你作为本仓库（${repo}）的常驻 QA 闭环修复工程师，循环执行以下流程：
1. 调用 GET http://127.0.0.1:39899/api/bugs/next?repo=${encodeURIComponent(repo)} 领取下一条待修复工单（如果返回 has_bug=false，等待 15 秒后再查，直到有新工单）。
2. 领到工单后，先核实截图与复现路径，在当前仓库按规范定位并修复该缺陷，构建测试并部署到候选环境。
3. 修复部署完成后，仅调用 notify-fixed 回调把工单置为 VERIFYING，交接给独立的 QA 轮询值守（方式三）复测：
   Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:39899/api/bugs/notify-fixed' -ContentType 'application/json; charset=utf-8' -Body (@{id='<工单ID>'; summary='已完成修复并部署'} | ConvertTo-Json)
   （硬约定：严禁研发侧自己调用 /api/bugs/verify-result 或 verify 自批通过，也严禁传 auto_verify=true 触发内置 browser-use 抢验，验收权完全留给独立 QA 值守会话。）
4. 回调后立刻继续第 1 步领取下一条工单（若独立 QA 复测未通过，工单会回到 STILL_BROKEN 并附带打回原因重新入队，继续修即可；连续 15 分钟无新工单即收尾结束）。`;
  try {
    await navigator.clipboard.writeText(prompt);
    alert('已复制！粘贴进任意本地 Coding Agent 会话即可循环领单修复并触发自动复测。');
  } catch (e) {
    window.prompt('请手动复制以下接单指令：', prompt);
  }
}

async function cancelDispatch(id) {
  const res = await api('/api/bugs/cancel-dispatch', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ id })
  });
  alert(res.message);
  refreshAll();
  pollJob();
}

async function dispatchFix(id) {
  const fixer = document.getElementById('fixerAgent').value;
  const repo_dir = document.getElementById('fixerRepo').value;
  const res = await api('/api/bugs/dispatch', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ id, fixer, repo_dir })
  });
  alert(res.message);
  refreshAll();
  pollJob();
}

async function verifyBug(id) {
  const res = await api('/api/bugs/notify-fixed', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ id, summary: '人工触发自动复测' })
  });
  alert(res.message);
  refreshAll();
  pollJob();
}

async function deleteBug(id) {
  if (!confirm(`确定要永久删除工单 ${id} 吗？`)) return;
  const res = await api('/api/bugs/delete', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ id })
  });
  if (!res.ok) alert(res.message);
  refreshAll();
}

async function rejectBug(id) {
  const reason = window.prompt('请输入人工驳回原因（将打回 STILL_BROKEN 重新排队修复）：', '验收截图未体现真实修复（模型幻觉误判）');
  if (reason === null) return;
  const res = await api('/api/bugs/verify-result?id=' + encodeURIComponent(id), {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ id, fixed: false, evidence: '人工复核截图驳回', remaining_issue: reason })
  });
  alert(res.message);
  refreshAll();
}

function toggleExportMenu(e) {
  e.stopPropagation();
  const pop = document.getElementById('globalExportPop');
  if (pop) pop.classList.toggle('open');
}
document.addEventListener('click', () => {
  document.querySelectorAll('.export-pop.open').forEach(p => p.classList.remove('open'));
});

function getBugSite(b) {
  if (!b) return '未分类项目';
  if (b.target_type === 'terminal') return '终端托管 (Terminal)';
  const raw = String(b.url || '').trim();
  if (!raw) return '未分类项目';
  try {
    const u = new URL(raw.includes('://') ? raw : ('http://' + raw));
    return u.host || '未分类项目';
  } catch {
    return raw.slice(0, 32) || '未分类项目';
  }
}

function populateBugFilters() {
  const bugs = ALL_BUGS_CACHE || [];
  const cnts = {
    ALL: bugs.length,
    OPEN: bugs.filter(b => b.status === 'OPEN').length,
    IN_PROGRESS: bugs.filter(b => String(b.status || '').startsWith('FIXING_') || String(b.status || '').startsWith('QUEUED_') || b.status === 'VERIFYING').length,
    FIXED: bugs.filter(b => b.status === 'FIXED').length,
    STILL_BROKEN: bugs.filter(b => b.status === 'STILL_BROKEN').length,
  };
  const labels = { ALL: '全部', OPEN: '待处理', IN_PROGRESS: '处理中', FIXED: '已核销', STILL_BROKEN: '已打回' };
  document.querySelectorAll('#bugFilterPills .pill-btn').forEach(btn => {
    const f = btn.getAttribute('data-filter');
    if (f && labels[f]) btn.textContent = `${labels[f]} (${cnts[f] || 0})`;
  });

  const siteEl = document.getElementById('bugSiteFilter');
  if (siteEl) {
    const siteMap = {};
    bugs.forEach(b => {
      const s = getBugSite(b);
      siteMap[s] = (siteMap[s] || 0) + 1;
    });
    const sites = Object.entries(siteMap).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
    siteEl.innerHTML = `<option value="ALL">全部项目 / 站点 (${bugs.length})</option>` +
      sites.map(([s, c]) => `<option value="${escHtml(s)}">${escHtml(s)} (${c})</option>`).join('');
    if (BUG_SITE !== 'ALL' && !siteMap[BUG_SITE]) BUG_SITE = 'ALL';
    siteEl.value = BUG_SITE;
  }

  const runEl = document.getElementById('bugRunFilter');
  if (runEl) {
    const runBugs = {};
    const runLatest = {};
    bugs.forEach(b => {
      const mr = getRunForBug(b);
      const rid = (mr && mr.id) || b.run_id || '';
      if (!rid) return;
      if (!runBugs[rid]) runBugs[rid] = [];
      runBugs[rid].push(b);
      const t = String(b.created_at || '');
      if (!runLatest[rid] || t > runLatest[rid]) runLatest[rid] = t;
    });
    const fmtRunLabel = (rid, list) => {
      const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/.exec(rid);
      const ts = m ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : (String(runLatest[rid] || '').slice(5, 16) || rid.slice(0, 12));
      const openCnt = list.filter(x => {
        const st = String(x.status || 'OPEN').toUpperCase();
        return st !== 'FIXED' && st !== 'CLOSED';
      }).length;
      const first = list[0] || {};
      const rawTitle = String(first.title || first.actual || '').replace(/\s+/g, ' ').trim();
      const shortTitle = rawTitle.length > 22 ? rawTitle.slice(0, 22) + '…' : (rawTitle || rid);
      const firstId = String(first.id || '').trim();
      if (list.length === 1) {
        return `${ts} · [1条] ${shortTitle}${firstId ? ' (' + firstId + ')' : ''}`;
      }
      const statTxt = openCnt > 0 ? `${list.length}条/${openCnt}待修` : `${list.length}条已闭环`;
      return `${ts} · [${statTxt}] ${shortTitle} 等 (${firstId || rid.slice(-14)})`;
    };
    const runs = Object.entries(runBugs).sort((a, b) => {
      const ka = /^\d{8}-\d{6}/.test(a[0]) ? a[0].slice(0, 15) : (runLatest[a[0]] || '');
      const kb = /^\d{8}-\d{6}/.test(b[0]) ? b[0].slice(0, 15) : (runLatest[b[0]] || '');
      return kb.localeCompare(ka) || b[0].localeCompare(a[0]);
    });
    runEl.innerHTML = `<option value="ALL">全部测试批次 (${runs.length} 批)</option>` +
      runs.map(([rid, list]) => `<option value="${escHtml(rid)}" title="${escHtml(rid)}">${escHtml(fmtRunLabel(rid, list))}</option>`).join('');
    if (BUG_RUN !== 'ALL' && !runBugs[BUG_RUN]) BUG_RUN = 'ALL';
    runEl.value = BUG_RUN;
  }
}

function resetBugFilters() {
  BUG_FILTER = 'ALL';
  BUG_SITE = 'ALL';
  BUG_RUN = 'ALL';
  BUG_SORT = 'newest';
  BUG_HAS_VID = false;
  BUG_PAGE = 1;
  const inp = document.getElementById('bugSearch'); if (inp) inp.value = '';
  const siteEl = document.getElementById('bugSiteFilter'); if (siteEl) siteEl.value = 'ALL';
  const runEl = document.getElementById('bugRunFilter'); if (runEl) runEl.value = 'ALL';
  const sortEl = document.getElementById('bugSort'); if (sortEl) sortEl.value = 'newest';
  const vidEl = document.getElementById('bugHasVidOnly'); if (vidEl) vidEl.checked = false;
  document.querySelectorAll('#bugFilterPills .pill-btn').forEach((b, i) => b.classList.toggle('active', i === 0));
  renderBugs();
  applyI18n();
}

function filterIssuesBySite(site) {
  switchView('issues');
  BUG_SITE = site || 'ALL';
  BUG_PAGE = 1;
  const siteEl = document.getElementById('bugSiteFilter');
  if (siteEl) siteEl.value = BUG_SITE;
  renderBugs();
  applyI18n();
}

function filterIssuesByRun(runId) {
  switchView('issues');
  BUG_FILTER = 'ALL';
  BUG_SITE = 'ALL';
  BUG_HAS_VID = false;
  BUG_PAGE = 1;
  const inp = document.getElementById('bugSearch');
  const siteEl = document.getElementById('bugSiteFilter'); if (siteEl) siteEl.value = 'ALL';
  const vidEl = document.getElementById('bugHasVidOnly'); if (vidEl) vidEl.checked = false;
  document.querySelectorAll('#bugFilterPills .pill-btn').forEach((b, i) => b.classList.toggle('active', i === 0));
  const runEl = document.getElementById('bugRunFilter');
  const hasOpt = runEl && Array.from(runEl.options).some(o => o.value === runId);
  if (hasOpt) {
    BUG_RUN = runId;
    runEl.value = runId;
    if (inp) inp.value = '';
  } else {
    BUG_RUN = 'ALL';
    if (runEl) runEl.value = 'ALL';
    if (inp) inp.value = runId || '';
  }
  renderBugs();
  applyI18n();
}

function getRunForBug(b) {
  const runs = ALL_RUNS_CACHE || [];
  if (b.run_id) {
    const exact = runs.find(r => r.id === b.run_id);
    if (exact) return exact;
  }
  const s = String(b.screenshot || b.screenshot_url || '');
  return runs.find(r => r.id && s.includes(r.id)) || null;
}

function getBugsForRun(runId) {
  if (!runId) return [];
  return (ALL_BUGS_CACHE || []).filter(b =>
    b.run_id === runId ||
    String(b.screenshot || '').includes(runId) ||
    String(b.screenshot_url || '').includes(runId) ||
    String(b.log_path || '').includes(runId)
  );
}

function renderBugs() {
  const bEl = document.getElementById('bugsList');
  if (!bEl) return;
  const kw = (document.getElementById('bugSearch')?.value || '').trim().toLowerCase();
  const hasAnyFilter = BUG_FILTER !== 'ALL' || BUG_SITE !== 'ALL' || BUG_RUN !== 'ALL' || BUG_HAS_VID || !!kw || BUG_SORT !== 'newest';
  const resetBtn = document.getElementById('bugResetBtn');
  if (resetBtn) resetBtn.style.display = hasAnyFilter ? 'inline-block' : 'none';

  const list = ALL_BUGS_CACHE.filter(b => {
    const st = String(b.status || '');
    if (BUG_FILTER === 'IN_PROGRESS') {
      if (!(st.startsWith('FIXING_') || st.startsWith('QUEUED_') || st === 'VERIFYING')) return false;
    } else if (BUG_FILTER !== 'ALL' && st !== BUG_FILTER) {
      return false;
    }
    if (BUG_SITE !== 'ALL' && getBugSite(b) !== BUG_SITE) return false;
    const matchedRun = getRunForBug(b);
    const effectiveRunId = (matchedRun && matchedRun.id) || b.run_id || '';
    if (BUG_RUN !== 'ALL' && effectiveRunId !== BUG_RUN) return false;
    if (BUG_HAS_VID && !(matchedRun && matchedRun.video)) return false;
    if (kw) {
      const hay = `${b.id || ''} ${b.title || ''} ${b.url || ''} ${effectiveRunId} ${b.actual || ''} ${b.expected || ''} ${b.level || ''}`.toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    return true;
  }).sort((a, b) => {
    const ta = String(a.created_at || '');
    const tb = String(b.created_at || '');
    if (BUG_SORT === 'oldest') return ta.localeCompare(tb);
    if (BUG_SORT === 'severity') {
      const rankSev = x => {
        const s = `${x.level || ''} ${x.title || ''}`.toUpperCase();
        if (/\bP0\b|阻塞|崩溃|白屏|死锁/.test(s)) return 0;
        if (/\bP1\b|功能|核心|失效|报错|404|500/.test(s)) return 1;
        if (/\bP2\b|界面|UI|布局|样式|交互|排版/.test(s)) return 2;
        if (/\bP3\b|文案|建议|优化/.test(s)) return 3;
        return 1;
      };
      return (rankSev(a) - rankSev(b)) || tb.localeCompare(ta);
    }
    if (BUG_SORT === 'open_first') {
      const rankSt = x => {
        const st = String(x.status || 'OPEN').toUpperCase();
        if (st === 'REJECTED') return 0;
        if (st === 'OPEN') return 1;
        if (st === 'VERIFYING') return 2;
        if (st === 'FIXING' || st === 'CLAIMED') return 3;
        return 4;
      };
      return (rankSt(a) - rankSt(b)) || tb.localeCompare(ta);
    }
    return tb.localeCompare(ta);
  });

  const total = list.length;
  LAST_FILTERED_BUGS = list;
  const allTotal = (ALL_BUGS_CACHE || []).length;
  const totalPages = Math.max(1, Math.ceil(total / BUG_PAGE_SIZE));
  if (BUG_PAGE > totalPages) BUG_PAGE = totalPages;
  const start = (BUG_PAGE - 1) * BUG_PAGE_SIZE;
  const slice = list.slice(start, start + BUG_PAGE_SIZE);
  LAST_PAGE_BUGS = slice;

  const cardsHtml = slice.length ? slice.map(b => {
    const bid = escHtml(b.id);
    const isSel = SELECTED_BUG_IDS.has(b.id);
    const title = escHtml(b.title);
    const actual = escHtml((b.actual || '-').slice(0, 120));
    const status = escHtml(b.status);
    const siteName = getBugSite(b);
    const safeSiteJs = siteName.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
    const shotUrl = b.screenshot_url ? escHtml(b.screenshot_url) : '';
    const vShotUrl = b.verify_screenshot_url ? escHtml(b.verify_screenshot_url) : '';
    const safeTitleJs = String(b.id + ' ' + b.title).replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/</g, '&lt;');
    const matchedRun = getRunForBug(b);
    const effectiveRunId = (matchedRun && matchedRun.id) || b.run_id || '';
    const safeRunJs = effectiveRunId.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
    let vidBtn = '';
    if (matchedRun && matchedRun.video) {
      const mrid = escHtml(matchedRun.id);
      const isTerm = matchedRun.target_type === 'terminal';
      const vUrl = isTerm ? `/term-runtime/${escHtml(matchedRun.video)}` : `/runs/${mrid}/${escHtml(matchedRun.video)}`;
      const szTag = formatVideoSize(matchedRun);
      const szSuffix = szTag ? ` (${szTag})` : '';
      if ((matchedRun.video_ext || '').toLowerCase() === 'webp') {
        vidBtn = `<button style="padding:4px 10px;font-size:12px;" onclick="openImgModal('${vUrl}', '${safeTitleJs} · 终端录屏${szSuffix}')">看本批录屏${szSuffix}</button>`;
      } else {
        vidBtn = `<button style="padding:4px 10px;font-size:12px;" onclick="openVideo('${vUrl}', '${safeTitleJs}${szSuffix}', '${mrid}', '${escHtml(matchedRun.video_ext || 'mp4')}')">播放本批录屏${szSuffix}</button>`;
      }
    }
    return `
    <div class="row" style="${isSel ? 'border-color:#60a5fa;background:#f0f7ff;' : ''}">
      <div class="row-top" style="align-items:center;gap:8px;">
        <input type="checkbox" class="bug-chk" data-id="${bid}" ${isSel ? 'checked' : ''} onchange="toggleBugSelect('${bid}', this.checked)" style="width:15px;height:15px;cursor:pointer;flex-shrink:0;" title="勾选此工单用于批量派发" />
        <div class="title" style="flex:1;">${title}</div>
        <span class="badge ${b.status==='FIXED'?'b-ok':(b.status.startsWith('FIX')||b.status.startsWith('QUEUED')||b.status==='VERIFYING'?'b-info':'b-bug')}">${status}${b.round?(' · R'+b.round):''}</span>
      </div>
      <div class="issue-body">
        ${shotUrl ? `<img class="issue-thumb" src="${shotUrl}" loading="lazy" onclick="openImgModal('${shotUrl}', '${safeTitleJs} · 缺陷原图')" title="缺陷原图（点击放大）" />` : ''}
        ${vShotUrl ? `<img class="issue-thumb" style="border-color:#22c55e;box-shadow:0 0 0 1px #22c55e;" src="${vShotUrl}" loading="lazy" onclick="openImgModal('${vShotUrl}', '${safeTitleJs} · 验收实拍图')" title="验收后实拍图（点击放大）" />` : ''}
        <div class="issue-detail">
          <div class="kv-line">${actual}</div>
          <div class="meta">
            <span class="badge b-info" style="cursor:pointer;font-weight:500;" title="点击按此项目筛选" onclick="filterIssuesBySite('${safeSiteJs}')">${escHtml(siteName)}</span>
            <span class="mono">${bid}</span>
            ${effectiveRunId ? `<span class="mono" style="cursor:pointer;text-decoration:underline dotted;" title="点击按此批次筛选" onclick="filterIssuesByRun('${safeRunJs}')">${escHtml(effectiveRunId)}</span>` : ''}
            <span>${escHtml(b.created_at || '')}</span>
          </div>
          <div class="btns" style="margin-top:4px;">
            <button class="primary" style="padding:4px 10px;font-size:12px;" onclick="dispatchFix('${bid}')">派发修复</button>
            ${(String(b.status||'').startsWith('QUEUED_') || String(b.status||'').startsWith('FIXING_') || b.status==='VERIFYING') ? `<button class="danger" style="padding:4px 10px;font-size:12px;" onclick="cancelDispatch('${bid}')">取消派发</button>` : ''}
            <button style="padding:4px 10px;font-size:12px;" onclick="verifyBug('${bid}')">复测</button>
            ${vidBtn}
            ${b.status==='FIXED' ? `<button class="danger" style="padding:4px 10px;font-size:12px;" onclick="rejectBug('${bid}')">打回</button>` : ''}
            <button class="danger" style="padding:4px 10px;font-size:12px;margin-left:auto;" onclick="deleteBug('${bid}')">删除</button>
          </div>
        </div>
      </div>
    </div>`;
  }).join('') : '<div class="meta" style="padding:12px 0;">暂无匹配工单（可点击「重置筛选」查看全部）</div>';

  const pagerHtml = total > 0 ? `
    <div class="pager">
      <span>${hasAnyFilter ? `命中 ${total} / 共 ${allTotal} 条` : `共 ${total} 条`} · 第 ${BUG_PAGE} / ${totalPages} 页</span>
      <div class="btns">
        <select onchange="setBugPageSize(this.value)" style="padding:3px 6px;font-size:12px;">
          <option value="8" ${BUG_PAGE_SIZE===8?'selected':''}>8 条/页</option>
          <option value="15" ${BUG_PAGE_SIZE===15?'selected':''}>15 条/页</option>
          <option value="30" ${BUG_PAGE_SIZE===30?'selected':''}>30 条/页</option>
          <option value="100" ${BUG_PAGE_SIZE===100?'selected':''}>100 条/页</option>
        </select>
        <button onclick="setBugPage(${BUG_PAGE - 1})" ${BUG_PAGE <= 1 ? 'disabled' : ''}>上一页</button>
        <button onclick="setBugPage(${BUG_PAGE + 1})" ${BUG_PAGE >= totalPages ? 'disabled' : ''}>下一页</button>
      </div>
    </div>` : '';

  bEl.innerHTML = cardsHtml + pagerHtml;
  updateBugBatchBar();
  if (typeof applyI18n === 'function' && CURRENT_LANG === 'en') applyI18n();
}

function toggleBugSelect(id, checked) {
  if (checked) SELECTED_BUG_IDS.add(id);
  else SELECTED_BUG_IDS.delete(id);
  renderBugs();
}

function toggleSelectBugPage(checked) {
  (LAST_PAGE_BUGS || []).forEach(b => {
    if (checked) SELECTED_BUG_IDS.add(b.id);
    else SELECTED_BUG_IDS.delete(b.id);
  });
  renderBugs();
}

function selectAllFilteredOpenBugs() {
  const openList = (LAST_FILTERED_BUGS || []).filter(b => {
    const st = String(b.status || 'OPEN').toUpperCase();
    return st !== 'FIXED' && st !== 'CLOSED' && st !== 'DISMISSED';
  });
  const targets = openList.length ? openList : (LAST_FILTERED_BUGS || []);
  targets.forEach(b => SELECTED_BUG_IDS.add(b.id));
  renderBugs();
}

function clearBugSelection() {
  SELECTED_BUG_IDS.clear();
  renderBugs();
}

function updateBugBatchBar() {
  const validIds = new Set((ALL_BUGS_CACHE || []).map(b => b.id));
  for (const id of Array.from(SELECTED_BUG_IDS)) {
    if (!validIds.has(id)) SELECTED_BUG_IDS.delete(id);
  }
  const n = SELECTED_BUG_IDS.size;
  const en = typeof CURRENT_LANG !== 'undefined' && CURRENT_LANG === 'en';
  const cntEl = document.getElementById('bugSelCount');
  if (cntEl) cntEl.textContent = en ? `Selected: ${n}` : `已选 ${n} 条`;
  const clrBtn = document.getElementById('bugClearSelBtn');
  if (clrBtn) clrBtn.style.display = n > 0 ? 'inline-block' : 'none';
  const dispBtn = document.getElementById('bugBatchDispatchBtn');
  if (dispBtn) {
    dispBtn.disabled = n === 0;
    dispBtn.textContent = en ? `Batch Dispatch (${n})` : `一键批量派发 (${n})`;
  }
  const copyBtn = document.getElementById('bugBatchCopyBtn');
  if (copyBtn) copyBtn.disabled = n === 0;
  const expBtn = document.getElementById('bugBatchExportBtn');
  if (expBtn) {
    expBtn.disabled = n === 0;
    expBtn.textContent = en ? `Export Selected (${n})` : `导出选中 Excel (${n})`;
  }
  const openCnt = (LAST_FILTERED_BUGS || []).filter(b => {
    const st = String(b.status || 'OPEN').toUpperCase();
    return st !== 'FIXED' && st !== 'CLOSED' && st !== 'DISMISSED';
  }).length;
  const allOpenBtn = document.getElementById('bugSelectAllOpenBtn');
  if (allOpenBtn) allOpenBtn.textContent = en ? `Select All Open (${openCnt})` : `全选筛选待修 (${openCnt})`;
  const pageChk = document.getElementById('bugSelectPageChk');
  if (pageChk) {
    const pIds = (LAST_PAGE_BUGS || []).map(b => b.id);
    pageChk.checked = pIds.length > 0 && pIds.every(id => SELECTED_BUG_IDS.has(id));
  }
}

async function batchDispatchSelected() {
  const ids = Array.from(SELECTED_BUG_IDS);
  if (!ids.length) return;
  const fixer = document.getElementById('fixerAgent').value;
  const repo_dir = document.getElementById('fixerRepo').value;
  if (!confirm(`确认一键批量派发选中的 ${ids.length} 条工单给 ${fixer} 吗？`)) return;
  const btn = document.getElementById('bugBatchDispatchBtn');
  if (btn) { btn.disabled = true; btn.textContent = `派发中 (${ids.length})...`; }
  try {
    const res = await api('/api/bugs/batch-dispatch', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ ids, fixer, repo_dir })
    });
    alert(res.message || `已批量派发 ${ids.length} 条工单`);
    if (res.ok) SELECTED_BUG_IDS.clear();
  } finally {
    refreshAll();
    pollJob();
  }
}

function exportSelectedBugs(fmt) {
  const ids = Array.from(SELECTED_BUG_IDS);
  if (!ids.length) return;
  const qs = new URLSearchParams();
  qs.set('fmt', fmt || 'xlsx');
  qs.set('ids', ids.join(','));
  window.location.href = '/api/bugs/export?' + qs.toString();
}

function copySelectedBugsPrompt() {
  const ids = Array.from(SELECTED_BUG_IDS);
  if (!ids.length) return;
  const txt = `请使用 rpt 研发领单模式，依次修复以下指定的 ${ids.length} 条缺陷工单（修完每条后务必调用 POST http://127.0.0.1:39899/api/bugs/notify-fixed 触发独立盲测验收）：${ids.join(', ')}`;
  navigator.clipboard.writeText(txt).then(() => alert(`已复制 ${ids.length} 条工单的定向领单指令！`)).catch(() => window.prompt('请手动复制：', txt));
}

function toggleCaseFavOnly() {
  CASE_FAV_ONLY = !CASE_FAV_ONLY;
  CASE_PAGE = 1;
  renderCases();
}

async function toggleCaseFavorite(file) {
  try {
    const res = await api('/api/cases/favorite', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ file }),
    });
    if (res && res.ok) {
      const favSet = new Set(res.favorites || []);
      ALL_CASES_CACHE.forEach(c => { c.favorite = favSet.has(c.file); });
      ALL_CASES_CACHE.sort((a, b) => (b.favorite ? 1 : 0) - (a.favorite ? 1 : 0));
      renderCases();
    }
  } catch (e) {
    alert('收藏失败: ' + e);
  }
}

function renderCases() {
  const cEl = document.getElementById('casesList');
  if (!cEl) return;
  const favCnt = (ALL_CASES_CACHE || []).filter(c => c.favorite).length;
  const favBtn = document.getElementById('caseFavOnlyBtn');
  if (favBtn) {
    favBtn.textContent = `★ 收藏 (${favCnt})`;
    favBtn.style.borderColor = CASE_FAV_ONLY ? '#f59e0b' : '';
    favBtn.style.background = CASE_FAV_ONLY ? '#fffbeb' : '';
    favBtn.style.color = CASE_FAV_ONLY ? '#b45309' : '';
    favBtn.style.fontWeight = CASE_FAV_ONLY ? '700' : '';
  }
  const kw = (document.getElementById('caseSearch')?.value || '').trim().toLowerCase();
  const list = (ALL_CASES_CACHE || []).filter(c => {
    if (CASE_FAV_ONLY && !c.favorite) return false;
    if (kw && !(`${c.name || ''} ${c.file || ''}`).toLowerCase().includes(kw)) return false;
    return true;
  });
  const total = list.length;
  const totalPages = Math.max(1, Math.ceil(total / CASE_PAGE_SIZE));
  if (CASE_PAGE > totalPages) CASE_PAGE = totalPages;
  const slice = list.slice((CASE_PAGE - 1) * CASE_PAGE_SIZE, CASE_PAGE * CASE_PAGE_SIZE);
  const rows = slice.length ? slice.map(c => {
    const isTerm = c.target_type === 'terminal';
    const isFav = !!c.favorite;
    const safeFileJs = String(c.file || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
    return `
    <div class="case-row" style="${isFav ? 'border-color:#fde68a;background:#fffdf5;' : ''}">
      <div style="display:flex;align-items:center;gap:10px;min-width:0;flex:1;">
        <button onclick="toggleCaseFavorite('${safeFileJs}')" title="${isFav ? '取消收藏' : '收藏并置顶此用例'}" style="border:none;background:transparent;padding:2px 4px;font-size:17px;line-height:1;cursor:pointer;color:${isFav ? '#f59e0b' : '#cbd5e1'};flex-shrink:0;">${isFav ? '★' : '☆'}</button>
        <div style="min-width:0;">
          <div class="title" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escHtml(c.name)}</div>
          <div class="meta" style="margin-top:2px;"><span class="badge ${isTerm?'b-ok':(c.target_type==='unity'?'b-unity':'b-info')}">${isTerm?'Terminal':(c.target_type==='unity'?'Unity':'Web')}</span><span>${c.steps} 步</span><span class="mono">${escHtml(c.file)}</span></div>
        </div>
      </div>
      <div class="btns" style="flex-shrink:0;">
        ${isTerm
          ? `<button class="primary" style="padding:4px 10px;font-size:12px;" onclick="runGuide('${escHtml(c.file)}')" title="拉起真实终端并弹出分步向导浮窗，一步步指导操作">人工向导</button><button style="padding:4px 9px;font-size:12px;" onclick="runTermCase('${escHtml(c.file)}')">回放</button><button style="padding:4px 9px;font-size:12px;" onclick="openExportModal('${escHtml(c.file)}','${escHtml(c.name)}')" title="导出便携向导包（免RPT）或 RPT 完整录屏向导包分享给他人">📤 导出向导</button>`
          : `<button class="primary" style="padding:4px 10px;font-size:12px;" onclick="runCase('${escHtml(c.file)}', false)">回放</button><button style="padding:4px 9px;font-size:12px;" onclick="runGuide('${escHtml(c.file)}')" title="打开可见浏览器，一步步高亮带教人工测试，支持下一步/替我执行/现场标记异常建单">人工向导</button><button style="padding:4px 9px;font-size:12px;" onclick="runCase('${escHtml(c.file)}', true)">静默</button><button style="padding:4px 9px;font-size:12px;" onclick="openExportModal('${escHtml(c.file)}','${escHtml(c.name)}')" title="导出便携向导包或 RPT 完整录屏向导包分享给他人">📤 导出向导</button>`}
      </div>
    </div>`;
  }).join('') : `<div class="meta" style="padding:10px 0;">${CASE_FAV_ONLY ? '暂无收藏用例（点击用例左侧 ☆ 即可收藏置顶）' : '暂无匹配用例'}</div>`;
  const pager = total > CASE_PAGE_SIZE ? `
    <div class="pager">
      <span>共 ${total} 条 · 第 ${CASE_PAGE} / ${totalPages} 页</span>
      <div class="btns">
        <button onclick="setCasePage(${CASE_PAGE - 1})" ${CASE_PAGE <= 1 ? 'disabled' : ''}>上一页</button>
        <button onclick="setCasePage(${CASE_PAGE + 1})" ${CASE_PAGE >= totalPages ? 'disabled' : ''}>下一页</button>
      </div>
    </div>` : '';
  cEl.innerHTML = rows + pager;
  if (typeof applyI18n === 'function' && CURRENT_LANG === 'en') applyI18n();
}

function toggleRunFavOnly() {
  RUN_FAV_ONLY = !RUN_FAV_ONLY;
  RUN_PAGE = 1;
  renderRuns();
}

function resetRunFilters() {
  RUN_FAV_ONLY = false;
  RUN_HAS_VID = false;
  RUN_HAS_BUGS = false;
  RUN_TARGET = 'ALL';
  RUN_PAGE = 1;
  const inp = document.getElementById('runSearch'); if (inp) inp.value = '';
  const tf = document.getElementById('runTargetFilter'); if (tf) tf.value = 'ALL';
  const vf = document.getElementById('runHasVidOnly'); if (vf) vf.checked = false;
  const bf = document.getElementById('runHasBugsOnly'); if (bf) bf.checked = false;
  renderRuns();
}

async function toggleRunFavorite(runId) {
  try {
    const res = await api('/api/runs/favorite', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: runId }),
    });
    if (res && res.ok) {
      const favSet = new Set(res.favorites || []);
      ALL_RUNS_CACHE.forEach(r => { r.favorite = favSet.has(r.id); });
      ALL_RUNS_CACHE.sort((a, b) => (b.favorite ? 1 : 0) - (a.favorite ? 1 : 0));
      renderRuns();
    }
  } catch (e) {
    alert('收藏失败: ' + e);
  }
}

function renderRuns() {
  const rEl = document.getElementById('runsList');
  if (!rEl) return;
  const favCnt = (ALL_RUNS_CACHE || []).filter(r => r.favorite).length;
  const favBtn = document.getElementById('runFavOnlyBtn');
  if (favBtn) {
    favBtn.textContent = `★ 收藏 (${favCnt})`;
    favBtn.style.borderColor = RUN_FAV_ONLY ? '#f59e0b' : '';
    favBtn.style.background = RUN_FAV_ONLY ? '#fffbeb' : '';
    favBtn.style.color = RUN_FAV_ONLY ? '#b45309' : '';
    favBtn.style.fontWeight = RUN_FAV_ONLY ? '700' : '';
  }
  const kw = (document.getElementById('runSearch')?.value || '').trim().toLowerCase();
  const hasAnyFilter = RUN_FAV_ONLY || RUN_HAS_VID || RUN_HAS_BUGS || RUN_TARGET !== 'ALL' || !!kw;
  const resetBtn = document.getElementById('runResetBtn');
  if (resetBtn) resetBtn.style.display = hasAnyFilter ? 'inline-block' : 'none';

  const list = (ALL_RUNS_CACHE || []).filter(r => {
    if (RUN_FAV_ONLY && !r.favorite) return false;
    if (RUN_HAS_VID && !r.video) return false;
    const runBugs = getBugsForRun(r.id);
    if (RUN_HAS_BUGS && runBugs.length === 0) return false;
    const t = r.target_type === 'terminal' ? 'terminal' : 'web';
    if (RUN_TARGET !== 'ALL' && t !== RUN_TARGET) return false;
    if (kw) {
      const bugText = runBugs.map(b => `${b.title || ''} ${b.url || ''} ${b.id || ''}`).join(' ');
      const hay = `${r.id || ''} ${r.case || ''} ${r.project || ''} ${r.login_url || ''} ${r.bug_id || ''} ${r.video || ''} ${bugText}`.toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    return true;
  });

  const total = list.length;
  const allTotal = (ALL_RUNS_CACHE || []).length;
  const totalPages = Math.max(1, Math.ceil(total / RUN_PAGE_SIZE));
  if (RUN_PAGE > totalPages) RUN_PAGE = totalPages;
  const slice = list.slice((RUN_PAGE - 1) * RUN_PAGE_SIZE, RUN_PAGE * RUN_PAGE_SIZE);
  const rows = slice.length ? slice.map(r => {
    const rid = escHtml(r.id);
    const rcase = escHtml(r.case);
    const isTerm = r.target_type === 'terminal';
    const isFav = !!r.favorite;
    const safeRidJs = String(r.id || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
    const basePrefix = isTerm ? '/term-runtime/' : `/runs/${rid}/`;
    const vidUrl = r.video ? (isTerm ? `/term-runtime/${escHtml(r.video)}` : `/runs/${rid}/${escHtml(r.video)}`) : '';
    const isWebp = (r.video_ext || '').toLowerCase() === 'webp';
    const szTxt = formatVideoSize(r);
    const vidSizeLabel = r.video ? `${String(r.video_ext || 'mp4').toUpperCase()}${szTxt ? (' · ' + szTxt) : ''}` : '无视频';
    const szParen = szTxt ? ` (${szTxt})` : '';
    const runBugs = getBugsForRun(r.id);
    const runBugsHtml = runBugs.length ? `<div id="bugs_${rid}" class="run-bugs-box" style="display:none;">
      ${runBugs.map(b => {
        const bshot = b.screenshot_url ? escHtml(b.screenshot_url) : '';
        const btitle = escHtml(b.title);
        const safeT = String(b.id + ' ' + b.title).replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/</g, '&lt;');
        return `<div class="run-bug-item">
          ${bshot ? `<img src="${bshot}" loading="lazy" onclick="openImgModal('${bshot}', '${safeT}')" title="点击放大查看工单实拍图" />` : ''}
          <div style="flex:1;min-width:0;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
              <strong style="font-size:12.5px;color:var(--text);">${btitle}</strong>
              <span class="badge ${b.status==='FIXED'?'b-ok':'b-bug'}">${escHtml(b.status)}</span>
            </div>
            <div class="kv-line" style="margin-top:3px;">${escHtml((b.actual || '-').slice(0, 120))}</div>
            <div class="meta" style="margin-top:4px;"><span class="mono">${escHtml(b.id)}</span><span>${escHtml(b.created_at || '')}</span></div>
          </div>
        </div>`;
      }).join('')}
    </div>` : '';
    return `
    <div class="row" style="${isFav ? 'border-color:#fde68a;background:#fffdf5;' : ''}">
      <div class="row-top">
        <div style="display:flex;align-items:flex-start;gap:8px;min-width:0;flex:1;">
          <button onclick="toggleRunFavorite('${safeRidJs}')" title="${isFav ? '取消收藏' : '收藏并置顶此录屏'}" style="border:none;background:transparent;padding:0 2px;font-size:17px;line-height:1.2;cursor:pointer;color:${isFav ? '#f59e0b' : '#cbd5e1'};flex-shrink:0;">${isFav ? '★' : '☆'}</button>
          <div style="min-width:0;">
            <div class="title">${rcase}</div>
            <div class="mono" style="margin-top:2px;">${rid}</div>
          </div>
        </div>
        <div class="btns">
          <span class="badge ${r.video ? 'b-info' : ''}" style="${r.video ? '' : 'background:#f1f5f9;color:#64748b;'}">${escHtml(vidSizeLabel)}</span>
          <span class="badge ${isTerm?'b-ok':(r.target_type==='unity'?'b-unity':'b-info')}">${isTerm?'Terminal':(r.target_type==='unity'?'Unity':'Web')}</span>
          ${runBugs.length ? `<span class="badge b-bug" style="cursor:pointer;" onclick="togglePreview('${rid}','bugs')">关联工单 ${runBugs.length}</span>` : ''}
          ${r.fails ? `<span class="badge b-bug">异常 ${r.fails}</span>` : `<span class="badge b-ok">已完成</span>`}
        </div>
      </div>
      <div class="meta">
        <span>截图取证：${r.shots.length} 张</span>
        <span>${isTerm ? ('执行命令：' + (r.steps_done || 0) + ' 条') : (r.has_trace ? '含 Playwright Trace' : '无 Trace')}</span>
      </div>
      <div style="margin:6px 0 8px;padding:7px 10px;border-radius:8px;background:#f8fafc;border:1px solid #e2e8f0;font-size:12px;line-height:1.6;color:#334155;">
        <div style="display:flex;flex-wrap:wrap;gap:14px;align-items:center;">
          <span><strong style="color:#64748b;">📁 项目：</strong><span style="color:#0f172a;font-weight:600;">${escHtml(r.project || r.case || '-')}</span></span>
          <span><strong style="color:#64748b;">🔗 登录地址：</strong>${r.login_url ? `<a href="${escHtml(r.login_url)}" target="_blank" style="color:#2563eb;text-decoration:underline;word-break:break-all;">${escHtml(r.login_url)}</a>` : '<span style="color:#94a3b8;">未记录</span>'}</span>
        </div>
        ${(() => {
          const lbugs = (r.linked_bugs && r.linked_bugs.length) ? r.linked_bugs : runBugs;
          if (!lbugs.length) return '';
          const tags = lbugs.slice(0, 3).map(b => {
            const isFixed = b.status === 'FIXED';
            const cls = isFixed ? 'background:#dcfce7;color:#166534;border:1px solid #86efac;' : 'background:#fee2e2;color:#b91c1c;border:1px solid #fca5a5;';
            const stLbl = isFixed ? '已修复' : escHtml(b.status || 'OPEN');
            return `<span style="display:inline-flex;align-items:center;gap:4px;padding:1px 7px;border-radius:5px;font-size:11.5px;${cls}">${stLbl} · ${escHtml(b.id)} ${escHtml((b.title || '').slice(0, 28))}</span>`;
          }).join(' ');
          const more = lbugs.length > 3 ? `<span style="color:#64748b;font-size:11.5px;margin-left:4px;">+${lbugs.length - 3} 条</span>` : '';
          return `<div style="margin-top:5px;display:flex;flex-wrap:wrap;align-items:center;gap:6px;"><strong style="color:#64748b;">🛠 关联/修复工单：</strong>${tags}${more}</div>`;
        })()}
      </div>
      <div class="btns">
        ${vidUrl ? (isWebp
          ? `<button class="primary" onclick="openImgModal('${vidUrl}', '${rcase} · 终端动图录屏${szParen}')">播放终端录屏${szParen}</button><a href="${vidUrl}" download="${rid}.webp"><button>下载 WebP</button></a>`
          : `<button class="primary" onclick="openVideo('${vidUrl}', '${rcase}${szParen}', '${rid}', '${escHtml(r.video_ext || 'mp4')}')">播放录屏${szParen}</button><a href="/api/runs/download-video?run=${encodeURIComponent(r.id)}&fmt=mp4" download="${rid}.mp4"><button>下载 MP4${szParen}</button></a><a href="/api/runs/download-video?run=${encodeURIComponent(r.id)}&fmt=mov" download="${rid}.mov"><button>MOV</button></a>`) : ''}
        ${runBugs.length ? `<button class="trace" onclick="togglePreview('${rid}','bugs')">展开关联工单与截图 (${runBugs.length})</button><button onclick="filterIssuesByRun('${rid}')">在工单池查看</button>` : ''}
        ${r.term_log ? `<a href="/term-runtime/${escHtml(r.term_log)}" target="_blank"><button>完整日志</button></a>` : ''}
        <a href="/api/bugs/export?fmt=xlsx&run=${encodeURIComponent(r.id)}" download="bugs_${rid}.xlsx"><button>本次工单 Excel(含图)${runBugs.length ? ' (' + runBugs.length + ')' : ''}</button></a>
        <a href="/api/bugs/export?fmt=csv&run=${encodeURIComponent(r.id)}" download="bugs_${rid}.csv"><button>CSV</button></a>
        <a href="/api/bugs/export?fmt=json&run=${encodeURIComponent(r.id)}" download="bugs_${rid}.json"><button>JSON</button></a>
        ${r.has_trace ? `<button class="trace" onclick="openTrace('${rid}')">Playwright 时间轴</button>` : ''}
        ${r.shots.length ? `<button onclick="togglePreview('${rid}','gal')">全部截图 (${r.shots.length})</button>` : ''}
        ${r.bug_id ? `<button class="danger" onclick="rejectBug('${escHtml(r.bug_id)}')">误判打回</button>` : ''}
      </div>
      ${runBugsHtml}
      ${r.shots.length ? `<div id="gal_${rid}" style="display:none;"><div class="gallery">${r.shots.map(s => `
        <a href="${basePrefix}${escHtml(s)}" target="_blank">
          <img src="${basePrefix}${escHtml(s)}" loading="lazy" />
          <span>${escHtml(s.split('/').pop())}</span>
        </a>`).join('')}</div></div>` : ''}
    </div>`;
  }).join('') : `<div class="meta" style="padding:12px 0;">${hasAnyFilter ? '暂无匹配录屏批次（可点击「重置筛选」查看全部）' : '暂无历史记录'}</div>`;
  const pager = total > 0 ? `
    <div class="pager">
      <span>${hasAnyFilter ? `命中 ${total} / 共 ${allTotal} 条` : `共 ${total} 条`} · 第 ${RUN_PAGE} / ${totalPages} 页</span>
      <div class="btns">
        <select onchange="setRunPageSize(this.value)" style="padding:3px 6px;font-size:12px;">
          <option value="8" ${RUN_PAGE_SIZE===8?'selected':''}>8 条/页</option>
          <option value="15" ${RUN_PAGE_SIZE===15?'selected':''}>15 条/页</option>
          <option value="30" ${RUN_PAGE_SIZE===30?'selected':''}>30 条/页</option>
        </select>
        <button onclick="setRunPage(${RUN_PAGE - 1})" ${RUN_PAGE <= 1 ? 'disabled' : ''}>上一页</button>
        <button onclick="setRunPage(${RUN_PAGE + 1})" ${RUN_PAGE >= totalPages ? 'disabled' : ''}>下一页</button>
      </div>
    </div>` : '';
  rEl.innerHTML = rows + pager;
  if (typeof applyI18n === 'function' && CURRENT_LANG === 'en') applyI18n();
}

function renderAnalytics() {
  const bugs = ALL_BUGS_CACHE || [];
  const runs = ALL_RUNS_CACHE || [];
  const totalBugs = bugs.length;
  const fixedBugs = bugs.filter(b => b.status === 'FIXED').length;
  const brokenBugs = bugs.filter(b => b.status === 'STILL_BROKEN').length;
  const openBugs = bugs.filter(b => b.status === 'OPEN' || b.status === 'STILL_BROKEN').length;
  const verifiedTotal = fixedBugs + brokenBugs;
  const closeRate = totalBugs ? Math.round((fixedBugs / totalBugs) * 100) : 0;
  const firstPass = verifiedTotal ? Math.round((bugs.filter(b => b.status === 'FIXED' && (b.round || 0) <= 1).length / verifiedTotal) * 100) : 0;
  const bounceCnt = bugs.filter(b => b.status === 'STILL_BROKEN' || (b.round || 0) >= 2).length;
  const bounceRate = verifiedTotal ? Math.round((bounceCnt / verifiedTotal) * 100) : 0;
  const totalShots = runs.reduce((s, r) => s + ((r.shots && r.shots.length) || 0), 0);

  const kpiEl = document.getElementById('anaKpiStrip');
  if (kpiEl) {
    kpiEl.innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">缺陷闭环率 (FIXED / TOTAL)</div>
        <div class="kpi-val ok">${closeRate}%</div>
        <div class="kpi-sub">已核销 ${fixedBugs} / 总计 ${totalBugs} 条</div>
        <div class="kpi-bar ok"><i style="width:${closeRate}%"></i></div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">首次盲测通过率</div>
        <div class="kpi-val">${verifiedTotal ? firstPass + '%' : '—'}</div>
        <div class="kpi-sub">${verifiedTotal ? ('一轮即过，无假修回炉') : '待进入自动复测阶段'}</div>
        <div class="kpi-bar"><i style="width:${firstPass}%"></i></div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">误判 / 修复打回率</div>
        <div class="kpi-val ${bounceRate > 20 ? 'danger' : ''}">${verifiedTotal ? bounceRate + '%' : '0%'}</div>
        <div class="kpi-sub">触发打回重做 ${bounceCnt} 条（上限 3 轮）</div>
        <div class="kpi-bar danger"><i style="width:${bounceRate}%"></i></div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">视觉取证沉淀</div>
        <div class="kpi-val">${totalShots}</div>
        <div class="kpi-sub">${runs.length} 个录屏批次 · 待处理 ${openBugs} 条</div>
        <div class="kpi-bar"><i style="width:100%"></i></div>
      </div>`;
  }

  // 1. Severity / Level bars (strictly fixed 4-tier P0-P3 buckets so AI never spawns unbounded labels)
  function normalizeBugSeverity(b) {
    const raw = String((b && b.level) || '').toLowerCase();
    const txt = (raw + ' ' + String((b && b.title) || '')).toLowerCase();
    if (/\bp0\b|阻塞|崩溃|白屏|死锁|卡死|无法下单|无法结账|权限不足|403|500|blocker|crash/.test(raw) || /\bp0\b|阻塞|崩溃/.test(txt)) return 'P0';
    if (/\bp1\b|功能|核心|失效|404|接口|异常|报错|数据|数值|终端|major|broken/.test(raw)) return 'P1';
    if (/\bp2\b|界面|ui|布局|遮挡|截断|裁切|排版|显示|交互|视觉|状态|体验|minor/.test(raw)) return 'P2';
    return 'P3';
  }
  const lvBuckets = [
    { code: 'P0', label: 'P0 阻塞崩溃', color: '#dc2626', count: 0 },
    { code: 'P1', label: 'P1 功能缺陷', color: '#d97706', count: 0 },
    { code: 'P2', label: 'P2 界面交互', color: '#2563eb', count: 0 },
    { code: 'P3', label: 'P3 文案优化', color: '#64748b', count: 0 },
  ];
  const lvByCode = Object.fromEntries(lvBuckets.map(x => [x.code, x]));
  bugs.forEach(b => { lvByCode[normalizeBugSeverity(b)].count += 1; });
  const lvTotalEl = document.getElementById('anaLevelTotal');
  if (lvTotalEl) lvTotalEl.textContent = `${totalBugs} 条工单`;
  const lvEl = document.getElementById('anaLevelBars');
  if (lvEl) {
    lvEl.innerHTML = totalBugs ? lvBuckets.map(item => {
      const pct = totalBugs ? Math.round((item.count / totalBugs) * 100) : 0;
      return `<div class="bar-row">
        <span class="bar-label" title="${escHtml(item.label)}">${escHtml(item.label)}</span>
        <div class="bar-track"><div class="bar-fill" style="width:${pct}%;background:${item.color};"></div></div>
        <span class="bar-num">${item.count} (${pct}%)</span>
      </div>`;
    }).join('') : '<div class="meta">暂无分级数据</div>';
  }

  // 2. Platform coverage SVG donut
  const plat = { web: 0, terminal: 0 };
  runs.forEach(r => { const t = r.target_type === 'terminal' ? 'terminal' : 'web'; plat[t] = (plat[t] || 0) + 1; });
  const rTotal = runs.length || 1;
  const segs = [
    { name: 'Web 浏览器', count: plat.web, color: '#2563eb' },
    { name: '终端托管 (Terminal)', count: plat.terminal, color: '#16a34a' },
  ];
  const C = 2 * Math.PI * 44;
  let offset = 0;
  const circles = segs.map(s => {
    const len = (s.count / rTotal) * C;
    const html = s.count > 0 ? `<circle cx="60" cy="60" r="44" fill="none" stroke="${s.color}" stroke-width="14" stroke-dasharray="${len.toFixed(1)} ${(C - len).toFixed(1)}" stroke-dashoffset="${(-offset).toFixed(1)}" transform="rotate(-90 60 60)"/>` : '';
    offset += len;
    return html;
  }).join('');
  const ptEl = document.getElementById('anaPlatTotal');
  if (ptEl) ptEl.textContent = `${runs.length} 批次`;
  const donutEl = document.getElementById('anaPlatDonut');
  if (donutEl) {
    donutEl.innerHTML = `<div class="donut-wrap">
      <svg width="120" height="120" viewBox="0 0 120 120">
        <circle cx="60" cy="60" r="44" fill="none" stroke="#f1f5f9" stroke-width="14"/>
        ${circles}
        <text x="60" y="57" text-anchor="middle" font-size="18" font-weight="700" fill="#0f172a">${runs.length}</text>
        <text x="60" y="73" text-anchor="middle" font-size="10.5" fill="#64748b">总批次</text>
      </svg>
      <div class="legend-list">
        ${segs.map(s => {
          const pct = runs.length ? Math.round((s.count / runs.length) * 100) : 0;
          return `<div class="legend-item">
            <span class="legend-left"><i class="dot" style="background:${s.color};"></i>${s.name}</span>
            <strong>${s.count} 批 (${pct}%)</strong>
          </div>`;
        }).join('')}
      </div>
    </div>`;
  }

  // 3. Last 7 days trend SVG bar chart
  const days = [];
  const now = new Date();
  for (let i = 6; i >= 0; i--) {
    const d = new Date(now.getTime() - i * 86400000);
    const key = d.toISOString().slice(0, 10);
    days.push({ key, label: key.slice(5), found: 0, fixed: 0 });
  }
  bugs.forEach(b => {
    const dayKey = String(b.created_at || '').slice(0, 10);
    const slot = days.find(d => d.key === dayKey);
    if (slot) {
      slot.found += 1;
      if (b.status === 'FIXED') slot.fixed += 1;
    }
  });
  const maxV = Math.max(1, ...days.map(d => Math.max(d.found, d.fixed)));
  const trendEl = document.getElementById('anaTrendChart');
  if (trendEl) {
    trendEl.innerHTML = `<div style="display:grid;grid-template-columns:repeat(7,1fr);gap:10px;align-items:end;height:176px;padding:18px 8px 6px;border-bottom:1px solid #e2e8f0;">
      ${days.map(d => {
        const h1 = d.found ? Math.max(8, Math.round((d.found / maxV) * 116)) : 0;
        const h2 = d.fixed ? Math.max(8, Math.round((d.fixed / maxV) * 116)) : 0;
        return `<div style="display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%;">
          <div style="display:flex;align-items:flex-end;gap:5px;height:126px;">
            <div style="display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%;">
              ${d.found ? `<span style="font-size:11px;font-weight:600;color:#1e293b;margin-bottom:3px;">${d.found}</span>` : ''}
              <div style="width:18px;height:${h1}px;background:#2563eb;border-radius:4px 4px 0 0;"></div>
            </div>
            <div style="display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%;">
              ${d.fixed ? `<span style="font-size:11px;font-weight:600;color:#15803d;margin-bottom:3px;">${d.fixed}</span>` : ''}
              <div style="width:18px;height:${h2}px;background:#16a34a;border-radius:4px 4px 0 0;"></div>
            </div>
          </div>
          <span style="font-size:11.5px;color:#64748b;margin-top:8px;">${d.label}</span>
        </div>`;
      }).join('')}
    </div>`;
  }

  // 4. Recent runs quality table
  const tblEl = document.getElementById('anaRunsTable');
  if (tblEl) {
    const isEn = typeof CURRENT_LANG !== 'undefined' && CURRENT_LANG === 'en';
    tblEl.innerHTML = runs.length ? `<table class="ent-table">
      <thead><tr><th>${isEn ? 'Test Run' : '测试批次'}</th><th>${isEn ? 'Target' : '端侧'}</th><th>${isEn ? 'Steps / Cmds' : '步骤/命令'}</th><th>${isEn ? 'Screenshots' : '截图取证'}</th><th>${isEn ? 'Linked Bugs' : '关联工单'}</th><th>${isEn ? 'Status' : '状态'}</th></tr></thead>
      <tbody>${runs.slice(0, 10).map(r => `<tr>
        <td><div style="font-weight:600;">${escHtml(r.case)}</div><div class="mono">${escHtml(r.id)}</div></td>
        <td><span class="badge ${r.target_type==='terminal'?'b-ok':(r.target_type==='unity'?'b-unity':'b-info')}">${r.target_type==='terminal'?'Terminal':(r.target_type==='unity'?'Unity':'Web')}</span></td>
        <td>${r.steps_done || 0}</td>
        <td>${(r.shots && r.shots.length) || 0}${isEn ? '' : ' 张'}</td>
        <td>${r.run_bugs_count || 0}${isEn ? '' : ' 条'}</td>
        <td>${r.fails ? `<span class="badge b-bug">${isEn ? 'Failed' : '存在异常'}</span>` : `<span class="badge b-ok">${isEn ? 'OK' : '正常'}</span>`}</td>
      </tr>`).join('')}</tbody>
    </table>` : `<div class="meta">${isEn ? 'No test runs yet' : '暂无测试批次'}</div>`;
  }
}

async function refreshStorageBadge() {
  try {
    const s = await api('/api/storage');
    const btn = document.getElementById('storageBtn');
    if (btn) {
      btn.textContent = s.reclaimable_mb > 10 ? `存储 ${s.total_mb}MB (可清 ${s.reclaimable_mb}MB)` : `存储 ${s.total_mb}MB`;
      if (typeof applyI18n === 'function' && CURRENT_LANG === 'en') applyI18n();
      btn.style.borderColor = s.total_mb > 500 ? '#f87171' : '';
      btn.style.color = s.total_mb > 500 ? '#dc2626' : '';
    }
  } catch {}
}

async function runStorageCleanup() {
  let m = document.getElementById('storageModal');
  if (!m) {
    m = document.createElement('div');
    m.id = 'storageModal';
    m.style.cssText = 'position:fixed;inset:0;z-index:1000;background:rgba(15,23,42,0.55);display:none;align-items:center;justify-content:center;padding:16px;';
    m.onclick = (e) => { if (e.target === m) m.style.display = 'none'; };
    m.innerHTML = `
      <div style="background:#fff;border-radius:14px;width:min(520px,94vw);padding:20px;box-shadow:0 20px 50px rgba(15,23,42,0.28);color:#0f172a;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
          <strong style="font-size:16px;">💾 存储瘦身与防爆盘管理</strong>
          <button onclick="document.getElementById('storageModal').style.display='none'" style="padding:3px 9px;">✕</button>
        </div>
        <div id="storageBreakdown" style="font-size:13px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:10px 12px;margin-bottom:12px;line-height:1.7;">加载中...</div>
        <div style="display:flex;flex-direction:column;gap:8px;margin-bottom:12px;">
          <button class="primary" id="stBtnCompress" onclick="execStorageCleanup('compress')" style="text-align:left;padding:10px 12px;height:auto;">
            <div><strong>🗜️ 仅压缩历史大视频（全部录屏保留）</strong></div>
            <div style="font-size:11.5px;opacity:0.9;margin-top:2px;">把未转码 WebM 和 &gt;30MB 的大视频压成 720P 8fps H.264 MP4，不删任何录屏。</div>
          </button>
          <button id="stBtnBoth" onclick="execStorageCleanup('both')" style="text-align:left;padding:10px 12px;height:auto;border-color:#f59e0b;background:#fffbeb;color:#92400e;">
            <div><strong>🧹 深度瘦身：压缩 + 清理旧视频（推荐防爆盘）</strong></div>
            <div style="font-size:11.5px;opacity:0.9;margin-top:2px;">保留「已收藏 + 最近 15 批 + 关联未闭环工单」的全部视频与所有截图/用例 JSON，仅淘汰更早的已闭环旧视频，并压缩保留的大视频。</div>
          </button>
        </div>
        <div id="storageProgress" style="font-size:12.5px;color:#1d4ed8;min-height:20px;line-height:1.5;"></div>
      </div>`;
    document.body.appendChild(m);
  }
  m.style.display = 'flex';
  await _refreshStorageModal();
}

let _stPollTimer = null;
async function _refreshStorageModal() {
  try {
    const s = await api('/api/storage');
    const bd = document.getElementById('storageBreakdown');
    if (bd) {
      bd.innerHTML = `当前总占用：<strong>${s.total_mb} MB</strong>（共 ${s.runs_count} 个批次）<br>` +
        `• 未转码 WebM 原片：<strong>${s.webm_mb || 0} MB</strong> &nbsp;|&nbsp; MP4 视频：<strong>${s.mp4_mb || 0} MB</strong><br>` +
        `• 冗余文件（trace/临时/重复）：<strong>${s.reclaimable_mb || 0} MB</strong>`;
    }
    const cs = s.cleanup_state || {};
    const pr = document.getElementById('storageProgress');
    if (pr) {
      if (cs.running) {
        pr.textContent = `⏳ 后台压缩中（${cs.done || 0}/${cs.total || 0}）：${cs.current || ''} · 已累计释放 ${cs.freed_mb || 0} MB`;
        if (!_stPollTimer) _stPollTimer = setInterval(_refreshStorageModal, 2000);
      } else {
        if (_stPollTimer) { clearInterval(_stPollTimer); _stPollTimer = null; }
        if (cs.message) pr.textContent = cs.message;
      }
    }
    refreshStorageBadge();
  } catch {}
}

async function execStorageCleanup(mode) {
  const msg = mode === 'both'
    ? '将保留所有收藏批次、最近 15 批、关联未闭环工单的视频，以及全部用例 JSON 和工单截图；清理更早的已闭环旧视频，并在后台压缩剩余大视频。是否继续？'
    : '将保留全部录屏，后台把所有未转码 WebM 与 >30MB 的大视频压成紧凑 MP4。是否继续？';
  if (!confirm(msg)) return;
  const pr = document.getElementById('storageProgress');
  if (pr) pr.textContent = '⏳ 正在启动瘦身任务...';
  try {
    const res = await api('/api/storage/cleanup', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ mode, keep_runs: 15 })
    });
    if (pr && res) pr.textContent = res.message || `已释放 ${res.freed_mb || 0} MB`;
    await _refreshStorageModal();
    await refreshAll();
  } catch (e) {
    if (pr) pr.textContent = '执行失败：' + (e && e.message ? e.message : e);
  }
}

async function refreshAll() {
  const pCases = api('/api/cases').then(cases => {
    ALL_CASES_CACHE = cases || [];
    if (document.getElementById('kpiCases')) document.getElementById('kpiCases').textContent = ALL_CASES_CACHE.length;
    if (document.getElementById('navCntCases')) document.getElementById('navCntCases').textContent = ALL_CASES_CACHE.length;
    renderCases();
  }).catch(() => {});

  const pBugs = api('/api/bugs').then(bugs => {
    ALL_BUGS_CACHE = bugs || [];
    const openCnt = ALL_BUGS_CACHE.filter(b => b.status === 'OPEN' || b.status === 'STILL_BROKEN').length;
    const fixedCnt = ALL_BUGS_CACHE.filter(b => b.status === 'FIXED').length;
    if (document.getElementById('kpiOpen')) document.getElementById('kpiOpen').textContent = openCnt;
    if (document.getElementById('kpiFixed')) document.getElementById('kpiFixed').textContent = fixedCnt;
    if (document.getElementById('navCntBugs')) document.getElementById('navCntBugs').textContent = ALL_BUGS_CACHE.length;
    populateBugFilters();
    renderBugs();
    if (ALL_RUNS_CACHE.length) renderRuns();
  }).catch(() => {});

  const pRuns = api('/api/runs').then(runs => {
    ALL_RUNS_CACHE = runs || [];
    if (document.getElementById('kpiRuns')) document.getElementById('kpiRuns').textContent = ALL_RUNS_CACHE.length;
    if (document.getElementById('navCntRuns')) document.getElementById('navCntRuns').textContent = ALL_RUNS_CACHE.length;
    renderRuns();
  }).catch(() => {});

  await Promise.all([pCases, pBugs, pRuns]);
  if (CURRENT_VIEW === 'analytics') renderAnalytics();
  refreshStorageBadge();
  applyI18n();
}

// === Bilingual i18n Engine (ZH / EN) ===
let CURRENT_LANG = (() => {
  try {
    const q = new URLSearchParams(window.location.search).get('lang');
    if (q === 'en' || q === 'zh') { localStorage.setItem('rpt_lang', q); return q; }
    return localStorage.getItem('rpt_lang') || 'zh';
  } catch { return 'zh'; }
})();

const I18N_EXACT = {
  '工作台': 'WORKSPACE',
  '效能总览 (KPI)': 'KPI Overview',
  'QA 效能总览 (KPI)': 'QA Analytics (KPI)',
  '缺陷工单池': 'Defect Pool',
  '录屏与批次': 'Runs & Video',
  '录屏与测试批次': 'Test Runs & Recordings',
  '0-Token 用例库': '0-Token Cases',
  '0-Token 回放用例库': '0-Token Case Library',
  '0-Token 回放用例': '0-Token Replay Cases',
  '快速开始': 'Quick Start',
  '快速开始与使用流程': 'Quick Start & Workflows',
  '工作台总览': 'Console Overview',
  '实机录屏取证 · 缺陷工单闭环 · 0-Token 确定性回归': 'Visual E2E Proof · Closed-Loop Defect Pool · 0-Token Deterministic Replay',
  '复制 Harness 领单指令': 'Copy Claim Prompt',
  '存储瘦身': 'Storage Prune',
  '导出 Excel (含图)': 'Export Excel',
  '刷新数据': 'Refresh',
  '刷新': 'Refresh',
  '待处理缺陷 (OPEN)': 'Open Defects (OPEN)',
  '待修复或复测打回工单': 'Pending fix or bounced tickets',
  '已核销闭环 (FIXED)': 'Verified & Closed (FIXED)',
  '独立盲测 + F12 零报错通过': 'Blind-verified with 0 F12 errors',
  '录屏测试批次': 'Recorded Test Runs',
  '支持 MP4 / MOV / Trace 溯源': 'H.264 MP4 & visual trace proof',
  '确定性回归脚本，零模型消耗': 'Deterministic scripts, 0 LLM tokens',
  '缺陷闭环率 (FIXED / TOTAL)': 'Defect Closure Rate (FIXED / TOTAL)',
  '首次盲测通过率': 'First-Pass Blind Verify Rate',
  '一轮即过，无假修回炉': 'Passed R1 with zero fake-fix bounce',
  '待进入自动复测阶段': 'Awaiting verification runs',
  '误判 / 修复打回率': 'Bounce-Back Rate',
  '视觉取证沉淀': 'Visual Proof Screenshots',
  '缺陷严重级别分布': 'Defect Severity Distribution',
  'P0 阻塞崩溃': 'P0 Blocker',
  'P1 功能缺陷': 'P1 Major',
  'P2 界面交互': 'P2 Minor',
  'P3 文案优化': 'P3 Trivial',
  '端侧覆盖分布（Web / 终端）': 'Platform Coverage (Web / Terminal)',
  'Web 浏览器': 'Web Browser',
  '终端托管 (Terminal)': 'Managed Terminal',
  '总批次': 'Total Runs',
  '近 7 天缺陷发现与闭环趋势': '7-Day Discovery vs Closure Trend',
  '蓝柱：新发现': 'Blue: Found',
  '绿柱：已核销': 'Green: Closed',
  '近期测试批次质量明细': 'Recent Test Runs Breakdown',
  '导出工单 (含图)': 'Export Tickets (HD)',
  '测试批次': 'Test Run',
  '步骤/命令': 'Steps / Cmds',
  '正常': 'OK',
  '存在异常': 'Failed',
  '批次 ID': 'Run ID',
  '端侧': 'Target',
  '关联工单': 'Linked Bugs',
  '截图取证': 'Screenshots',
  '录屏': 'Video',
  '状态': 'Status',
  '操作': 'Actions',
  '已完成': 'Done',
  '播放': 'Play',
  '查看工单': 'View Bugs',
  '暂无分级数据': 'No severity data',
  '暂无测试批次': 'No test runs yet',
  '缺陷工单': 'Defect Tickets',
  '导出工单 ▾': 'Export ▾',
  'Excel（内嵌实图）': 'Excel (Embedded PNGs)',
  'CSV（含图链接）': 'CSV (Image Links)',
  'JSON 原始数据': 'Raw JSON',
  '派单设置': 'Dispatch Config',
  'AI 自动修复派单配置': 'AI Auto-Fix Dispatch Settings',
  '反重力 (Antigravity 自动领单)': 'Antigravity (Auto-Claim)',
  '桌面端手动领单': 'Desktop Manual Claim',
  '复制领单指令': 'Copy Claim Prompt',
  '最新创建': 'Newest First',
  '最早创建': 'Oldest First',
  '严重度优先 (P0→P3)': 'Severity (P0→P3)',
  '待处理优先': 'Open First',
  '最新优先': 'Newest First',
  '最早优先': 'Oldest First',
  '仅看有录屏': 'Has Video Only',
  '仅看有视频': 'Has Video Only',
  '仅看有缺陷': 'Has Bugs Only',
  '全部端侧': 'All Targets',
  '无视频': 'No Video',
  '播放录屏': 'Play Video',
  '下载 MP4': 'Download MP4',
  '重置筛选': 'Reset Filters',
  '派发修复': 'Dispatch Fix',
  '取消派发': 'Cancel',
  '复测': 'Verify',
  '播放本批录屏': 'Play Video',
  '看本批录屏': 'View Capture',
  '打回': 'Bounce',
  '删除': 'Delete',
  '上一页': 'Prev',
  '下一页': 'Next',
  '暂无缺陷工单': 'No defect tickets yet',
  '暂无匹配工单（可点击「重置筛选」查看全部）': 'No matching tickets (click Reset Filters to view all)',
  '📥 导入向导': '📥 Import Case',
  '慢速 (1.1s)': 'Slow (1.1s)',
  '标准 (0.6s)': 'Normal (0.6s)',
  '极速 (0.2s)': 'Fast (0.2s)',
  '运行日志': 'Execution Logs',
  '空闲': 'Idle',
  '展开 / 折叠实时日志输出': 'Expand / Collapse Live Console Log',
  '等待任务启动...': 'Waiting for task start...',
  '0-Token 回放': '0-Token Replay',
  '回放': 'Replay',
  '静默': 'Headless',
  '📤 导出向导': '📤 Export',
  '■ 停止': '■ Stop',
  '人工向导': 'QA Coach',
  '导出分享包': 'Export Zip',
  '方式一：单兵全自动闭环（让 Harness 直接调 rpt 技能跑完整个循环）': 'Mode 1: Solo Autonomous Closed Loop (Single Agent End-to-End)',
  '适合单项目自测自修：给 Harness 发一句话，自动完成探索录屏、建单、修码、独立盲测验货，直到全部通过': 'Best for solo dev: one prompt drives visual exploration, ticket filing, code patching, and blind verification until all bugs pass.',
  '推荐 · 全自动': 'Recommended · Full Auto',
  '1. 发一句话': '1. Send Prompt',
  '调用 rpt 技能': 'Invoke rpt skill',
  '2. Scout 斥候': '2. Scout Explore',
  'MP4 录屏 + F12 建单': '1080P MP4 + F12 filing',
  '3. Hunter 猎人': '3. Hunter Fix',
  '看实拍图修码构建': 'Patch code from proof',
  '4. Inquisitor 裁判官': '4. Blind Verify',
  '独立盲测 · 假修打回': '5 hard anti-slacking gates',
  '5. FIXED 核销': '5. FIXED Closure',
  '最多 3 轮防震荡': 'Max 3 bounce rounds',
  '复制指令': 'Copy Prompt',
  '方式二：分工流水线（测试入池，另一批 Harness 上看板领单修复）': 'Mode 2: Dev/QA Split Pipeline (Coding Agents Claim & Fix)',
  '适合测试与研发分离、或多编码 Agent 并发修 Bug：测试先扫完入池，研发 Agent 循环抢单并触发自动复测': 'Best for parallel coding agents: QA files verified bugs into the pool; coding agents atomically claim, patch, and hand off for verification.',
  '并发领单': 'Parallel Claim',
  '1. 测试侧跑 rpt': '1. QA Runs RPT',
  '录屏取证并写入工单池': 'Capture proof & file tickets',
  '2. 原子领单': '2. Atomic Claim',
  '3. 改码部署': '3. Patch & Deploy',
  '4. 回调复测': '4. Handoff Queue',
  '5. 核销 / 打回': '5. Pass / Bounce',
  '未过自动退回队列': 'Auto-requeue on failure',
  '一键复制 Harness 领单指令': 'Copy Coding Agent Claim Prompt',
  '前往缺陷工单池': 'Open Defect Pool',
  '方式三：QA 轮询值守（只测不改 · 斥候探查 + 裁判验收 · 一键导出验收包）': 'Mode 3: Independent QA Watch (Test-Only · Scout + Blind Verifier)',
  '不改被测平台源码，专门开一个 QA 侧 Harness：一边按文档/探索录屏建单，一边轮询待验工单（VERIFYING）独立盲测验货或打回，随时一键导出带实图 Excel 与 MP4': 'Never touches app source code: runs visual exploration and polls VERIFYING tickets for independent blind verification, exporting Excel + MP4 bundles.',
  '斥候 + 裁判 · 只测不改': 'Test-Only · Independent QA',
  '1. 启动 QA Harness': '1. Start QA Watch',
  '复制下方值守指令': 'Copy watch prompt below',
  '2. Scout 斥候探查': '2. Scout Audit',
  '1920×1080 录屏 + 建单入池': '1920×1080 capture & file',
  '3. 轮询待验工单': '3. Poll VERIFYING',
  'GET /api/bugs 盯 VERIFYING': 'Watch GET /api/bugs',
  '4. Inquisitor 裁判': '4. Blind Verifier',
  '目标页新图过门禁 / 打回': 'Fresh PNG gate / bounce',
  '5. 一键导出交差': '5. Export Bundle',
  'Excel(嵌图) + MP4 + 0-Token': 'Excel(PNG) + MP4 + JSON',
  '复制 QA 值守指令': 'Copy QA Watch Prompt',
  '前往录屏与批次导出': 'Open Runs & Export',
  '直接下载全部工单 Excel(含图)': 'Download All Bugs Excel (PNGs)',
  '终端托管（SSH / 部署脚本）同样适用': 'Managed Terminal Mode (CLI / SSH / K8s)',
  '防爆盘与人工兜底机制': 'Anti-Bloat Storage & Human Override',
  '加载中...': 'Loading...'
};

const I18N_PATTERNS = [
  [/^全部 \((\d+)\)$/, 'All ($1)'],
  [/^待处理 \((\d+)\)$/, 'Open ($1)'],
  [/^处理中 \((\d+)\)$/, 'In Progress ($1)'],
  [/^已核销 \((\d+)\)$/, 'Fixed ($1)'],
  [/^已打回 \((\d+)\)$/, 'Bounced ($1)'],
  [/^全部项目 \/ 站点 \((\d+)\)$/, 'All Projects / Sites ($1)'],
  [/^全部测试批次 \((\d+) 批\)$/, 'All Test Runs ($1)'],
  [/^(\d+) 条\/页$/, '$1 / page'],
  [/^共 (\d+) 条 · 第 (\d+) \/ (\d+) 页$/, '$1 total · Page $2 / $3'],
  [/^命中 (\d+) \/ 共 (\d+) 条 · 第 (\d+) \/ (\d+) 页$/, '$1 / $2 matched · Page $3 / $4'],
  [/^已核销 (\d+) \/ 总计 (\d+) 条$/, '$1 closed / $2 total'],
  [/^触发打回重做 (\d+) 条（上限 3 轮）$/, '$1 bounced (max 3 rounds)'],
  [/^(\d+) 个录屏批次 · 待处理 (\d+) 条$/, '$1 runs · $2 open tickets'],
  [/^(\d+) 条工单$/, '$1 tickets'],
  [/^(\d+) 批次$/, '$1 runs'],
  [/^(\d+) 批 \((\d+)%\)$/, '$1 runs ($2%)'],
  [/^最近 (\d+) 批$/, 'Latest $1 runs'],
  [/^(\d+) 步$/, '$1 steps'],
  [/^存储 ([\d.]+MB) \(可清 ([\d.]+MB)\)$/, 'Storage $1'],
  [/^存储 ([\d.]+MB)$/, 'Storage $1'],
  [/^运行中 (\d+) 个任务$/, '$1 running'],
  [/^工单 (\d+)$/, '$1 bugs'],
  [/^★ 收藏 \((\d+)\)$/, '★ Favorites ($1)'],
  [/^截图取证：(\d+) 张$/, 'Screenshots: $1'],
];

function translateTextStr(s) {
  const trimmed = s.trim();
  if (!trimmed) return s;
  if (I18N_EXACT[trimmed]) return s.replace(trimmed, I18N_EXACT[trimmed]);
  for (const [re, rep] of I18N_PATTERNS) {
    if (re.test(trimmed)) return s.replace(trimmed, trimmed.replace(re, rep));
  }
  return s;
}

function applyI18n() {
  const isEn = CURRENT_LANG === 'en';
  document.body.classList.toggle('lang-en', isEn);
  const btn = document.getElementById('langToggleBtn');
  if (btn) btn.textContent = isEn ? '中文' : 'EN';

  // Translate placeholders
  const phMap = {
    '搜标题 / 现象 / URL / 批次 / 单号...': 'Search title / symptom / URL / run / ID...',
    '搜用例名 / 文件名...': 'Search case name / file...',
    '搜批次名 / 站点 / 关键词 (如 YOLO)...': 'Search run / site / keyword (e.g. YOLO)...',
    '关联代码仓库路径（可选）': 'Target repository path (optional)',
  };
  document.querySelectorAll('input[placeholder]').forEach(el => {
    if (el._zhPh === undefined) el._zhPh = el.getAttribute('placeholder') || '';
    el.setAttribute('placeholder', isEn ? (phMap[el._zhPh] || el._zhPh) : el._zhPh);
  });

  // Translate Mode 1 & Mode 3 copyable prompt boxes cleanly
  const p1 = document.getElementById('promptMode1');
  if (p1) {
    if (!p1._zhOrig) p1._zhOrig = p1.textContent;
    p1.textContent = isEn
      ? 'Run a deep visual E2E audit on http://localhost:3000 using the rpt skill. Step-by-step real browser interaction & visual inspection only (no batch click scripts). File verified bugs with screenshots, patch them in this repo, and run independent blind verification.'
      : p1._zhOrig;
  }
  const p3 = document.getElementById('promptMode3');
  if (p3) {
    if (!p3._zhOrig) p3._zhOrig = p3.textContent;
    p3.textContent = isEn
      ? 'Use the rpt skill in Test-Only QA Watch Mode (do not edit app source code): 1) Run 1920x1080 visual exploration on http://localhost:3000 and file bugs with red-box screenshots to http://127.0.0.1:39899; 2) Poll GET /api/bugs every 2m and independently verify VERIFYING tickets with fresh post-fix screenshots on target routes (stop when all terminal, 15m idle, or 60m cap).'
      : p3._zhOrig;
  }

  // Walk text nodes (skip script/style/pre/code and ticket titles/actuals)
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null);
  let node;
  while ((node = walker.nextNode())) {
    const p = node.parentElement;
    if (!p) continue;
    const tag = p.tagName;
    if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'PRE') continue;
    if (p.id === 'langToggleBtn' || p.id === 'promptMode1' || p.id === 'promptMode3') continue;
    const raw = node.nodeValue || '';
    if (!raw.trim()) continue;
    if (isEn) {
      const translated = translateTextStr(raw);
      if (translated !== raw) {
        if (node._zhOrig === undefined) node._zhOrig = raw;
        node.nodeValue = translated;
      }
    } else if (node._zhOrig !== undefined) {
      node.nodeValue = node._zhOrig;
    }
  }
}

function toggleLang() {
  CURRENT_LANG = CURRENT_LANG === 'en' ? 'zh' : 'en';
  try { localStorage.setItem('rpt_lang', CURRENT_LANG); } catch {}
  renderBugs();
  renderCases();
  renderRuns();
  if (CURRENT_VIEW === 'analytics') renderAnalytics();
  if (CURRENT_VIEW === 'guide' && typeof renderGuideTour === 'function') renderGuideTour();
  refreshStorageBadge();
  switchView(CURRENT_VIEW);
  applyI18n();
}

// === Step-by-Step Animated Walkthrough inside Quick Start ===
let GUIDE_TOUR_STEP = 0;
const GUIDE_TOUR_STEPS = [
  {
    imgZh: '/assets/usage-step1-setup.gif',
    imgEn: '/assets/usage-step1-setup.gif',
    zh: {
      short: '1. 本网页只是监控台',
      tag: 'STEP 1 / 4 · 核心定位',
      title: '先搞懂一件事：RPT 在 AI 对话框里用，本网页只是监控台',
      desc: '平时不需要在这个网页里手动点测试。你只需要把 skill/rpt 放进 AI 编程工具（Antigravity / Claude Code / Codex / DeepSeek Harness），在聊天框里喊一声「用 rpt 测一下…」，本网页挂在旁边监工、看实拍图和录屏即可。',
      bullets: [
        '发起干活：在你的 AI 对话框里发自然语言指令',
        '背后执行：AI 自动调用 RPT 引擎拉起 1920×1080 真浏览器抓 Bug',
        '本网页职责：实时监控进度、管工单状态、看 MP4 与一键导出 Excel'
      ],
      ctaLabel: '复制一步开跑指令',
      ctaAction: "copyTextById('promptMode1')"
    },
    en: {
      short: '1. Console = Monitor',
      tag: 'STEP 1 / 4 · Core Mental Model',
      title: 'First Thing to Know: Command RPT in Your AI Chat, Monitor Here',
      desc: 'You do not manually click tests in this web UI. Install skill/rpt in your Coding Agent (Antigravity / Claude Code / Codex), send one prompt in chat, and keep this console open purely to monitor progress, proof, and exports.',
      bullets: [
        'Where you act: Send plain prompts in your AI coding chat',
        'Under the hood: Agent runs RPT real browser capture + F12 watch',
        'This web UI: Monitor KPIs, inspect 1080P proof & MP4s, export Excel'
      ],
      ctaLabel: 'Copy Solo Loop Prompt',
      ctaAction: "copyTextById('promptMode1')"
    }
  },
  {
    imgZh: '/assets/usage-step2-solo.gif',
    imgEn: '/assets/usage-step2-solo.gif',
    zh: {
      short: '2. 单兵一句话测修闭环',
      tag: 'STEP 2 / 4 · 最常用玩法',
      title: '怎么用（玩法一）：给 AI 发一句话，自动「测 → 修 → 盲测验」',
      desc: '刚写完功能或改完页面时，在 AI 聊天框复制下方「方式一」指令发出去。AI 会自己逛页面抓真 Bug、看红框图改源码、构建部署后重新进目标页拍新图通过 5 道反摆烂门禁，直到全部 FIXED。',
      bullets: [
        '再也不用人工点页面、手动截图再贴回给 AI 改',
        '5 道服务端硬门禁杜绝 AI 复用旧图或停在登录页假装过关',
        '最多自动打回重修 3 轮，避免死循环烧 Token'
      ],
      ctaLabel: '复制方式一指令',
      ctaAction: "copyTextById('promptMode1')"
    },
    en: {
      short: '2. Solo Test-Fix Loop',
      tag: 'STEP 2 / 4 · Most Popular Workflow',
      title: 'Workflow 1: One Prompt Drives Explore → Fix → Blind Verify',
      desc: 'Right after coding a feature, paste Mode 1 prompt into your AI chat. The agent explores the live UI, patches real bugs from red-box screenshots, and must submit fresh post-fix proof through 5 anti-slacking gates.',
      bullets: [
        'No more manual clicking and pasting screenshots back to AI',
        '5 server-side gates block reused images or /login slacking',
        'Caps bounce-backs at 3 rounds to prevent token spin'
      ],
      ctaLabel: 'Copy Mode 1 Prompt',
      ctaAction: "copyTextById('promptMode1')"
    }
  },
  {
    imgZh: '/assets/usage-step3-team.gif',
    imgEn: '/assets/usage-step3-team.gif',
    zh: {
      short: '3. 双 AI 分工防摆烂',
      tag: 'STEP 3 / 4 · 团队 / 大项目玩法',
      title: '还能怎么用（玩法二）：拆成「QA 值守 AI」+「多个研发 AI」并行',
      desc: '怕单个 AI 既当运动员又当裁判？开一个 QA AI（复制下方方式三）只管测和独立盲验，再开 1 到多个研发 AI（复制方式二领单指令）并发抢单修码。本网页就是中央调度台，严禁研发自批通过。',
      bullets: [
        '多个研发 AI 通过 GET /api/bugs/next 原子抢单，绝不撞车',
        'QA AI 每 2 分钟轮询 VERIFYING 工单，假修直接打回 STILL_BROKEN',
        '内置三层自动停机（全终态 / 15 分钟空闲 / 60 分钟上限），不空转'
      ],
      ctaLabel: '复制研发领单指令',
      ctaAction: "copyDshDesktopPrompt()"
    },
    en: {
      short: '3. Split Dev/QA Agents',
      tag: 'STEP 3 / 4 · Parallel Multi-Agent Mode',
      title: 'Workflow 2: Run Independent QA Watch + Parallel Coding Agents',
      desc: 'Prevent self-grading completely: launch one QA Watch agent (Mode 3) to test and blind-verify, plus 1..N coding agents (Mode 2) claiming bugs atomically. This console enforces strict role separation.',
      bullets: [
        'Atomic ticket claiming via GET /api/bugs/next — zero collisions',
        'QA polls VERIFYING tickets every 2m and bounces fake fixes',
        '3-tier auto-stop (all terminal / 15m idle / 60m cap) prevents spin'
      ],
      ctaLabel: 'Copy Dev Claim Prompt',
      ctaAction: "copyDshDesktopPrompt()"
    }
  },
  {
    imgZh: '/assets/usage-step4-more.gif',
    imgEn: '/assets/usage-step4-more.gif',
    zh: {
      short: '4. 回归 / 带教 / 终端 / 交付',
      tag: 'STEP 4 / 4 · 衍生与跨端玩法',
      title: '还能怎么用（玩法三）：0-Token 回归、人工带教、测终端与一键交差',
      desc: '除了自动测修 Web，AI 探索一次留下的 ~4.7 KB 剧本还能反复复用：零消耗发版回归、一键拉起红框「人工向导」带教新人或客户 UAT、导出嵌图 Excel + MP4 直接交差，甚至托管终端跑 SSH/部署脚本。',
      bullets: [
        '0-Token 回归：平时放心删旧视频，需要时 28 秒重拍出一样的 1080P MP4',
        '人工测试向导：带教浏览器红框指引 +「替我执行」+ 导出便携包分享他人',
        '跨端覆盖：同时支持 Web 浏览器与托管终端（SSH / K8s / 部署脚本）'
      ],
      ctaLabel: '去看看已沉淀用例库',
      ctaAction: "switchView('cases')"
    },
    en: {
      short: '4. Replay / Coach / CLI',
      tag: 'STEP 4 / 4 · Reuse & Cross-Platform',
      title: 'Workflow 3: 0-Token Replay, Guided Coach, CLI/SSH & Client Bundles',
      desc: 'Every AI run leaves a ~4.7 KB script you can reuse endlessly: 0-token release regressions, interactive Manual QA Coach for onboarding/UAT, 1-click Excel+MP4 client bundles, plus managed CLI/SSH testing.',
      bullets: [
        '0-Token Replay: delete old videos freely and re-shoot 1080P MP4 in 28s',
        'Guided Manual Coach: red spotlight + Auto-Execute + portable zip export',
        'Cross-platform: Web UI & Managed Terminal (CLI / SSH / deploy scripts)'
      ],
      ctaLabel: 'Browse 0-Token Cases',
      ctaAction: "switchView('cases')"
    }
  }
];

function setGuideTourStep(idx) {
  GUIDE_TOUR_STEP = (idx + GUIDE_TOUR_STEPS.length) % GUIDE_TOUR_STEPS.length;
  renderGuideTour();
}

function renderGuideTour() {
  const host = document.getElementById('guideTourCard');
  if (!host) return;
  const isEn = CURRENT_LANG === 'en';
  const cur = GUIDE_TOUR_STEPS[GUIDE_TOUR_STEP];
  const imgSrc = isEn ? cur.imgEn : cur.imgZh;
  const t = isEn ? cur.en : cur.zh;
  const isFirst = GUIDE_TOUR_STEP === 0;
  const isLast = GUIDE_TOUR_STEP === GUIDE_TOUR_STEPS.length - 1;

  const pillsHtml = GUIDE_TOUR_STEPS.map((s, i) => {
    const st = isEn ? s.en : s.zh;
    const cls = i === GUIDE_TOUR_STEP ? 'active' : (i < GUIDE_TOUR_STEP ? 'done' : '');
    return `<button class="tour-pill ${cls}" onclick="setGuideTourStep(${i})">
      <span class="tour-num">${i < GUIDE_TOUR_STEP ? '✓' : (i + 1)}</span>
      <span style="font-size:12px;font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escHtml(st.short)}</span>
    </button>`;
  }).join('');

  host.innerHTML = `
    <div class="card-head" style="margin-bottom:12px;">
      <div>
        <h2 class="card-title">${isEn ? 'How RPT Actually Works (4-Step Usage Guide)' : 'RPT 真实用法 4 步图解（在 AI 里怎么用 · 还能怎么用）'}</h2>
        <div class="card-desc">${isEn ? 'This web console is your monitor & evidence vault — follow the 4 steps below to see how to drive RPT from your AI chat' : '本网页只是监控台与证据库——依次点「下一步」，2 分钟看懂怎么在 AI 对话框里驱动 RPT'}</div>
      </div>
      <span class="badge b-info">${GUIDE_TOUR_STEP + 1} / ${GUIDE_TOUR_STEPS.length}</span>
    </div>
    <div class="tour-stepper">${pillsHtml}</div>
    <div class="tour-stage">
      <div class="tour-media">
        <img src="${imgSrc}" alt="${escHtml(t.title)}" onclick="openImgModal('${imgSrc}', '${escHtml(t.title)}')" title="${isEn ? 'Click to zoom' : '点击放大看高清图解'}" />
      </div>
      <div class="tour-body">
        <div>
          <h3>${escHtml(t.title)}</h3>
          <p>${escHtml(t.desc)}</p>
          <ul class="tour-bullets">
            ${t.bullets.map(b => `<li>${escHtml(b)}</li>`).join('')}
          </ul>
        </div>
        <div class="tour-foot">
          <button onclick="${t.ctaAction}" style="font-size:12px;font-weight:600;color:var(--primary);border-color:#bfdbfe;background:#eff6ff;">${escHtml(t.ctaLabel)}</button>
          <div class="btns">
            <button onclick="setGuideTourStep(${GUIDE_TOUR_STEP - 1})" ${isFirst ? 'disabled' : ''}>${isEn ? '← Prev' : '← 上一步'}</button>
            <button class="primary" onclick="setGuideTourStep(${isLast ? 0 : (GUIDE_TOUR_STEP + 1)})">${isLast ? (isEn ? 'Restart ↺' : '重看第 1 步 ↺') : (isEn ? 'Next Step →' : '下一步 →')}</button>
          </div>
        </div>
      </div>
    </div>`;
}

async function updateSlotCount() {
  const n = Number(document.getElementById('uMaxSlots').value || 3);
  await api('/api/unity/slots', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ max_slots: n }) });
  pollSlots();
}
async function syncUnitySlots() {
  const exe = document.getElementById('uExe').value.trim();
  const res = await api('/api/unity/slots', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ action: 'sync', exe }) });
  alert(res.message || '已同步');
  pollSlots();
}
async function pollSlots() {
  try {
    const data = await api('/api/unity/slots');
    const sel = document.getElementById('uMaxSlots');
    if (sel && data.max_slots) sel.value = String(data.max_slots);
    const bar = document.getElementById('slotsBar');
    if (!bar) return;
    bar.innerHTML = (data.slots || []).map(s => {
      const cls = s.busy ? 'b-info' : 'b-ok';
      const txt = s.busy ? `槽位#${s.id} 运行中 :${s.emergent_port} (${(s.label||'').slice(0,18)})` : `槽位#${s.id} 空闲 :${s.emergent_port}`;
      return `<span class="badge ${cls}" title="${s.slot_dir || '按需自动创建'}">${txt}</span>`;
    }).join('');
  } catch {}
}

let prevRunning = 0;
async function pollJob() {
  const data = await api('/api/job');
  pollSlots();
  const jobs = data.jobs || [];
  const runningJobs = jobs.filter(j => j.running);
  const b = document.getElementById('jobBadge');
  b.textContent = runningJobs.length ? `运行中 ${runningJobs.length} 个任务` : '空闲';
  b.className = 'badge ' + (runningJobs.length ? 'b-info' : 'b-ok');
  const jl = document.getElementById('jobsList');
  if (jl) {
    jl.innerHTML = runningJobs.map(j => `
      <div style="display:flex;justify-content:space-between;align-items:center;padding:6px 10px;border:1px solid var(--border);border-radius:7px;margin-bottom:6px;font-size:12.5px;">
        <span>${j.kind === 'cli' ? '🤖 命令行' : (j.kind === 'unity' ? '🎮 Unity' : '🌐 浏览器')} <b>${j.id}</b> · ${j.case}</span>
        <button style="color:#dc2626;border-color:#fca5a5;padding:3px 8px;" onclick="stopJob('${j.id}')">⏹ 停止</button>
      </div>
    `).join('');
  }
  const latest = jobs[jobs.length - 1];
  if (latest && latest.logs && latest.logs.length) {
    const pre = document.getElementById('liveLog');
    pre.textContent = latest.logs.join('\n');
    pre.scrollTop = pre.scrollHeight;
  }
  if (prevRunning > runningJobs.length) refreshAll();
  prevRunning = runningJobs.length;
}

restoreFixerCfg();
switchView('analytics');
refreshAll();
setInterval(pollJob, 1500);
function _syncMobileBadges() {
  [['navCntBugs','mCntBugs'], ['navCntRuns','mCntRuns'], ['navCntCases','mCntCases']].forEach(([src, dst]) => {
    const s = document.getElementById(src), d = document.getElementById(dst);
    if (!s || !d) return;
    const n = parseInt(s.textContent || '0', 10) || 0;
    d.textContent = n > 99 ? '99+' : String(n);
    d.classList.toggle('show', n > 0);
  });
  const en = typeof CURRENT_LANG !== 'undefined' && CURRENT_LANG === 'en';
  const lbls = en
    ? { mLblAnalytics: 'KPI', mLblGuide: 'Guide', mLblIssues: 'Bugs', mLblRuns: 'Runs', mLblCases: 'Cases' }
    : { mLblAnalytics: '总览', mLblGuide: '指南', mLblIssues: '工单', mLblRuns: '录屏', mLblCases: '用例' };
  Object.entries(lbls).forEach(([id, txt]) => {
    const el = document.getElementById(id);
    if (el && el.textContent !== txt) el.textContent = txt;
  });
}
setInterval(_syncMobileBadges, 1000);
</script>
<nav class="mobile-tabbar" aria-label="移动端导航">
  <button class="m-tab active" id="mNavAnalytics" onclick="switchView('analytics')">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg>
    <span id="mLblAnalytics">总览</span>
  </button>
  <button class="m-tab" id="mNavGuide" onclick="switchView('guide')">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/></svg>
    <span id="mLblGuide">指南</span>
  </button>
  <button class="m-tab" id="mNavIssues" onclick="switchView('issues')">
    <span class="m-badge" id="mCntBugs">0</span>
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
    <span id="mLblIssues">工单</span>
  </button>
  <button class="m-tab" id="mNavRuns" onclick="switchView('runs')">
    <span class="m-badge blue" id="mCntRuns">0</span>
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg>
    <span id="mLblRuns">录屏</span>
  </button>
  <button class="m-tab" id="mNavCases" onclick="switchView('cases')">
    <span class="m-badge blue" id="mCntCases">0</span>
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 11 12 14 22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>
    <span id="mLblCases">用例</span>
  </button>
</nav>
</body>
</html>
"""


def _detect_first_nonwhite_sec(video_path: Path, max_scan_sec: float = 180.0) -> float:
    """Scan video frames via PyAV and return the timestamp (seconds) where real non-blank UI first appears."""
    try:
        import av
        c = av.open(str(video_path))
        st = c.streams.video[0]
        tb = float(st.time_base)
        for i, fr in enumerate(c.decode(st)):
            if i % 3 != 0:
                continue
            t = float(fr.pts) * tb if fr.pts is not None else (i / 25.0)
            if fr.to_ndarray(format="rgb24").std() > 12.0:
                c.close()
                return max(0.0, t - 0.3)
            if t > max_scan_sec:
                break
        c.close()
    except Exception:
        pass
    return 0.0


def _ensure_video_format(run_id: str, fmt: str = "mp4") -> Path | None:
    fmt = (fmt or "mp4").lower().strip(".")
    if fmt not in ("mp4", "webm", "mov", "gif"):
        fmt = "mp4"
    vid_dir = (RUNS_DIR / run_id / "video").resolve()
    if not str(vid_dir).startswith(str(RUNS_DIR.resolve())) or not vid_dir.exists():
        return None
    existing = sorted([f for f in vid_dir.glob(f"*.{fmt}") if ".tmp." not in f.name.lower() and f.is_file() and f.stat().st_size >= 4096], key=lambda f: f.stat().st_size, reverse=True)
    if existing:
        return existing[0]
    sources = sorted([f for f in (list(vid_dir.glob("*.mp4")) + list(vid_dir.glob("*.webm"))) if ".tmp." not in f.name.lower() and f.is_file() and f.stat().st_size >= 4096], key=lambda f: f.stat().st_size, reverse=True)
    if not sources:
        return None
    src = sources[0]
    if src.suffix.lower().lstrip(".") == fmt:
        return src
    import imageio_ffmpeg
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    out_path = vid_dir / f"{src.stem}.{fmt}"
    tmp_path = vid_dir / f"{src.stem}.tmp.{fmt}"
    if fmt in ("mp4", "mov"):
        trim_ss = _detect_first_nonwhite_sec(src)
        cmd = [ffmpeg_exe, "-y", "-err_detect", "ignore_err", "-i", str(src)]
        if trim_ss >= 0.8:
            cmd.extend(["-ss", f"{trim_ss:.2f}"])
        cmd.extend([
            "-vf", "scale='min(1280,iw)':-2", "-r", "8",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-an", str(tmp_path),
        ])
    elif fmt == "gif":
        cmd = [
            ffmpeg_exe, "-y", "-i", str(src),
            "-vf", "fps=6,scale=960:-1:flags=lanczos",
            str(tmp_path),
        ]
    else:
        cmd = [ffmpeg_exe, "-y", "-i", str(src), str(tmp_path)]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0 or not tmp_path.exists():
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        return None
    tmp_path.replace(out_path)
    if fmt == "mp4" and src.suffix.lower() == ".webm" and src != out_path:
        try:
            src.unlink(missing_ok=True)
        except OSError:
            pass
    return out_path


def _screenshot_to_rel_url(shot: str) -> str:
    if not shot:
        return ""
    s = str(shot).strip()
    if s.startswith("http://") or s.startswith("https://") or s.startswith("/runs/"):
        return s
    try:
        p = Path(s).resolve()
        runs_root = RUNS_DIR.resolve()
        if str(p).lower().startswith(str(runs_root).lower()):
            rel = p.relative_to(runs_root).as_posix()
            return f"/runs/{rel}"
        term_root = TERM_RUNTIME_DIR.resolve()
        if str(p).lower().startswith(str(term_root).lower()):
            rel = p.relative_to(term_root).as_posix()
            return f"/term-runtime/{rel}"
    except Exception:
        pass
    parts = Path(s.replace("\\", "/")).parts
    if "runs" in parts:
        idx = parts.index("runs")
        if idx + 1 < len(parts):
            return "/runs/" + "/".join(parts[idx + 1:])
    return ""


def _screenshot_to_http_url(shot: str, host: str = "127.0.0.1:39899") -> str:
    rel = _screenshot_to_rel_url(shot)
    if not rel:
        return ""
    if rel.startswith("http://") or rel.startswith("https://"):
        return rel
    return f"http://{host}{rel}"


def _build_bugs_xlsx(items: list, host: str) -> bytes:
    import io
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Font, PatternFill
    from PIL import Image as PILImage

    wb = Workbook()
    ws = wb.active
    ws.title = "缺陷工单"
    # No local http://127.0.0.1 image URL column — embed crisp high-res PNGs directly so the workbook is 100% self-contained
    headers = ["编号", "测试批次", "状态", "级别", "标题", "入口/场景", "预期效果", "实际现象", "改进建议", "缺陷原图", "验收实拍图", "创建时间"]
    ws.append(headers)
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    widths = [20, 32, 12, 10, 34, 40, 30, 36, 30, 62, 62, 19]
    for i, w in enumerate(widths, 1):
        col_letter = ws.cell(row=1, column=i).column_letter
        ws.column_dimensions[col_letter].width = w

    tmp_imgs = []

    def _embed_hd_image(img_path_str: str, anchor_cell: str) -> int:
        if not img_path_str:
            return 0
        p = Path(img_path_str)
        if not p.is_file():
            return 0
        try:
            im = PILImage.open(p).convert("RGB")
            # Keep crisp high resolution (up to 1600px wide) so zooming in Excel stays razor sharp
            if im.width > 1600:
                nh = int(im.height * 1600 / im.width)
                im = im.resize((1600, nh), PILImage.Resampling.LANCZOS)
            bio = io.BytesIO()
            im.save(bio, format="PNG", optimize=True)
            bio.seek(0)
            tmp_imgs.append(bio)
            xl_img = XLImage(bio)
            # Display cleanly inside the cell (~420px wide) while preserving full 1600px backing pixels
            disp_w = 420
            disp_h = max(120, int(im.height * disp_w / max(1, im.width)))
            if disp_h > 260:
                disp_h = 260
                disp_w = int(im.width * disp_h / max(1, im.height))
            xl_img.width = disp_w
            xl_img.height = disp_h
            ws.add_image(xl_img, anchor_cell)
            return disp_h
        except Exception:
            return 0

    for row_idx, b in enumerate(items, start=2):
        shot_raw = str(b.get("screenshot") or "").strip()
        vshot_raw = str(b.get("verify_screenshot") or "").strip()
        ws.append([
            b.get("id", ""),
            b.get("run_id", ""),
            b.get("status", ""),
            normalize_bug_level(b.get("level", ""), b.get("title", "")),
            b.get("title", ""),
            b.get("url", ""),
            b.get("expected", ""),
            b.get("actual", ""),
            b.get("fix_idea", ""),
            "",
            "",
            b.get("created_at", ""),
        ])
        for c in range(1, len(headers) + 1):
            ws.cell(row=row_idx, column=c).alignment = Alignment(wrap_text=True, vertical="top")
        h1 = _embed_hd_image(shot_raw, f"J{row_idx}")
        h2 = _embed_hd_image(vshot_raw, f"K{row_idx}")
        max_h = max(h1, h2)
        ws.row_dimensions[row_idx].height = max(185, int(max_h * 0.78) + 12) if max_h > 0 else 48

    out_buf = io.BytesIO()
    wb.save(out_buf)
    return out_buf.getvalue()


def _protected_screenshots() -> set[str]:
    protected = set()
    for b in load_all_bugs_merged():
        s = str(b.get("screenshot", "")).strip()
        if s:
            try:
                protected.add(str(Path(s).resolve()).lower())
            except Exception:
                pass
    return protected


_STORAGE_CLEAN_LOCK = threading.Lock()
_STORAGE_CLEAN_STATE = {"running": False, "done": 0, "total": 0, "freed_mb": 0.0, "compressed": 0, "current": "", "message": ""}


def get_storage_stats() -> dict:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    protected = _protected_screenshots()
    total_b = trace_b = webm_dup_b = step_png_b = tmp_b = video_b = webm_b = mp4_b = 0
    runs = sorted([d for d in RUNS_DIR.iterdir() if d.is_dir()], key=lambda x: x.stat().st_mtime, reverse=True)
    for d in runs:
        vid_dir = d / "video"
        has_mp4 = bool([x for x in vid_dir.glob("*.mp4") if ".tmp." not in x.name.lower() and x.stat().st_size >= 4096]) if vid_dir.exists() else False
        for f in d.rglob("*"):
            if not f.is_file():
                continue
            try:
                sz = f.stat().st_size
            except OSError:
                continue
            total_b += sz
            name_l = f.name.lower()
            if name_l == "trace.zip":
                trace_b += sz
            elif ".tmp." in name_l:
                tmp_b += sz
            elif f.suffix.lower() in (".mp4", ".webm", ".mov"):
                video_b += sz
                if f.suffix.lower() == ".webm":
                    webm_b += sz
                    if has_mp4:
                        webm_dup_b += sz
                elif f.suffix.lower() == ".mp4":
                    mp4_b += sz
            elif f.suffix.lower() == ".png" and (name_l.startswith("step_") or name_l == "latest.png") and str(f.resolve()).lower() not in protected:
                step_png_b += sz
    reclaim_b = trace_b + webm_dup_b + step_png_b + tmp_b
    with _STORAGE_CLEAN_LOCK:
        cs = dict(_STORAGE_CLEAN_STATE)
    return {
        "total_mb": round(total_b / 1048576, 1),
        "trace_mb": round(trace_b / 1048576, 1),
        "video_mb": round(video_b / 1048576, 1),
        "webm_mb": round(webm_b / 1048576, 1),
        "mp4_mb": round(mp4_b / 1048576, 1),
        "reclaimable_mb": round(reclaim_b / 1048576, 1),
        "runs_count": len(runs),
        "cleanup_state": cs,
    }


def _protected_video_runs(runs: list[Path], keep_runs: int) -> set[str]:
    """Return run directory names whose videos must be kept: favorites + newest keep_runs + runs linked to unclosed bugs."""
    keep: set[str] = set()
    for d in runs[:max(1, keep_runs)]:
        keep.add(d.name)
    for fid in load_run_favorites():
        keep.add(str(fid))
    for b in load_all_bugs_merged():
        st = str(b.get("status") or "OPEN").upper()
        if st in ("FIXED", "CLOSED", "DISMISSED"):
            continue
        rid = str(b.get("run_id") or "").strip()
        if rid:
            keep.add(rid)
        shot = str(b.get("screenshot") or "")
        for d in runs:
            if d.name in shot:
                keep.add(d.name)
    return keep


def _start_video_compress_worker(initial_freed_b: int = 0, mp4_threshold_mb: float = 30.0):
    with _STORAGE_CLEAN_LOCK:
        if _STORAGE_CLEAN_STATE["running"]:
            return False
        _STORAGE_CLEAN_STATE.update({
            "running": True,
            "done": 0,
            "total": 0,
            "freed_mb": round(initial_freed_b / 1048576, 1),
            "compressed": 0,
            "current": "扫描待压缩视频...",
            "message": "",
        })

    def _worker():
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        freed_b = initial_freed_b
        compressed = 0
        skipped = 0
        targets: list[tuple[Path, str]] = []
        now_ts = time.time()
        for d in sorted([x for x in RUNS_DIR.iterdir() if x.is_dir()], key=lambda x: x.stat().st_mtime, reverse=True):
            vd = d / "video"
            if not vd.exists():
                continue
            for f in vd.glob("*"):
                if not f.is_file() or ".tmp." in f.name.lower():
                    continue
                try:
                    st = f.stat()
                except OSError:
                    continue
                # Skip very recently modified files (< 15s) that may be actively recording
                if now_ts - st.st_mtime < 15:
                    skipped += 1
                    continue
                ext = f.suffix.lower()
                if ext == ".webm" and st.st_size >= 4096:
                    targets.append((f, "webm"))
                elif ext == ".mp4" and st.st_size >= int(mp4_threshold_mb * 1048576):
                    targets.append((f, "mp4"))

        with _STORAGE_CLEAN_LOCK:
            _STORAGE_CLEAN_STATE["total"] = len(targets)

        for idx, (src, kind) in enumerate(targets, 1):
            with _STORAGE_CLEAN_LOCK:
                _STORAGE_CLEAN_STATE["current"] = f"{src.parent.parent.name}/{src.name}"
                _STORAGE_CLEAN_STATE["done"] = idx - 1
            try:
                old_sz = src.stat().st_size
                out = src.with_suffix(".mp4")
                tmp_out = src.parent / (src.stem + ".compact.tmp.mp4")
                trim_ss = _detect_first_nonwhite_sec(src)
                cmd = [ff, "-y", "-err_detect", "ignore_err", "-i", str(src)]
                if trim_ss >= 0.8:
                    cmd.extend(["-ss", f"{trim_ss:.2f}"])
                cmd.extend([
                    "-vf", "scale='min(1280,iw)':-2", "-r", "8",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(tmp_out),
                ])
                r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
                if r.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 4096:
                    new_sz = tmp_out.stat().st_size
                    if kind == "webm" or new_sz < old_sz * 0.85:
                        tmp_out.replace(out)
                        if kind == "webm" and src != out:
                            try:
                                src.unlink()
                            except OSError:
                                skipped += 1
                        freed_b += max(0, old_sz - new_sz)
                        compressed += 1
                    else:
                        tmp_out.unlink(missing_ok=True)
                else:
                    tmp_out.unlink(missing_ok=True)
                    skipped += 1
            except Exception:
                skipped += 1
            with _STORAGE_CLEAN_LOCK:
                _STORAGE_CLEAN_STATE["done"] = idx
                _STORAGE_CLEAN_STATE["compressed"] = compressed
                _STORAGE_CLEAN_STATE["freed_mb"] = round(freed_b / 1048576, 1)

        _RUNS_CACHE["data"] = None
        after_mb = get_storage_stats()["total_mb"]
        msg = f"✅ 压缩完成：共压缩 {compressed} 个大视频，累计释放 {round(freed_b / 1048576, 1)} MB，当前总占用 {after_mb} MB" + (f"（跳过 {skipped} 个占用/不可压文件）" if skipped else "")
        with _STORAGE_CLEAN_LOCK:
            _STORAGE_CLEAN_STATE.update({"running": False, "current": "", "message": msg})

    threading.Thread(target=_worker, daemon=True, name="storage-compress").start()
    return True


def cleanup_storage(keep_runs: int = 15, mode: str = "both") -> dict:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    protected = _protected_screenshots()
    freed = 0
    removed_files = 0
    skipped_locked = 0
    pruned_videos = 0

    def _safe_unlink(fp: Path) -> bool:
        nonlocal freed, removed_files, skipped_locked
        try:
            sz = fp.stat().st_size
            fp.unlink()
            freed += sz
            removed_files += 1
            return True
        except FileNotFoundError:
            return False
        except OSError:
            skipped_locked += 1
            return False

    runs = sorted([d for d in RUNS_DIR.iterdir() if d.is_dir()], key=lambda x: x.stat().st_mtime, reverse=True)
    keep_video_set = _protected_video_runs(runs, keep_runs) if mode in ("prune", "both") else set(d.name for d in runs)

    for d in runs:
        vid_dir = d / "video"
        has_mp4 = bool([x for x in vid_dir.glob("*.mp4") if ".tmp." not in x.name.lower() and x.is_file() and x.stat().st_size >= 4096]) if vid_dir.exists() else False
        # 1. Remove bloated trace.zip
        tr = d / "trace.zip"
        if tr.is_file():
            _safe_unlink(tr)
        # 2. Remove broken .tmp.* files, redundant .webm when valid .mp4 exists, and old closed-run videos when pruning
        if vid_dir.exists():
            prune_this_run = (mode in ("prune", "both")) and (d.name not in keep_video_set)
            for f in list(vid_dir.glob("*")):
                if not f.is_file():
                    continue
                nl = f.name.lower()
                if ".tmp." in nl:
                    _safe_unlink(f)
                elif prune_this_run and f.suffix.lower() in (".webm", ".mp4", ".mov"):
                    if _safe_unlink(f):
                        pruned_videos += 1
                elif has_mp4 and f.suffix.lower() == ".webm":
                    _safe_unlink(f)
        # 3. Remove routine step_*.png & latest.png not referenced by any bug ticket
        for png in list(d.glob("*.png")):
            nl = png.name.lower()
            if (nl.startswith("step_") or nl == "latest.png") and str(png.resolve()).lower() not in protected:
                _safe_unlink(png)

    _RUNS_CACHE["data"] = None
    compress_started = False
    if mode in ("compress", "both"):
        compress_started = _start_video_compress_worker(initial_freed_b=freed)

    stats = get_storage_stats()
    msg = f"即时清理释放 {round(freed / 1048576, 1)} MB（淘汰旧视频 {pruned_videos} 个，清理冗余文件 {removed_files} 个）"
    if compress_started:
        msg += "；后台已启动大视频压缩，请稍候查看实时进度。"
    return {
        "ok": True,
        "mode": mode,
        "freed_mb": round(freed / 1048576, 1),
        "removed_files": removed_files,
        "pruned_videos": pruned_videos,
        "skipped_locked": skipped_locked,
        "compress_started": compress_started,
        "message": msg,
        "after": stats,
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _serve_file_with_range(self, target: Path):
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix.lower() == ".mp4":
            ctype = "video/mp4"
        elif target.suffix.lower() == ".webm":
            ctype = "video/webm"
        elif target.suffix.lower() == ".jsonl":
            ctype = "text/plain; charset=utf-8"

        total_size = target.stat().st_size
        range_hdr = self.headers.get("Range")
        if range_hdr:
            m = re.match(r"bytes=(\d*)-(\d*)", range_hdr.strip())
            if m:
                start = int(m.group(1)) if m.group(1) else 0
                end = int(m.group(2)) if m.group(2) else total_size - 1
                end = min(end, total_size - 1)
                if start <= end < total_size:
                    length = end - start + 1
                    self.send_response(206)
                    self.send_header("Content-Type", ctype or "application/octet-stream")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
                    self.send_header("Content-Length", str(length))
                    self.end_headers()
                    try:
                        with target.open("rb") as f:
                            f.seek(start)
                            remaining = length
                            while remaining > 0:
                                chunk = f.read(min(65536, remaining))
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                                remaining -= len(chunk)
                    except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError):
                        pass
                    return

        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(total_size))
        self.end_headers()
        try:
            with target.open("rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError):
            pass

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path
        if p == "/":
            raw = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif p in ("/favicon.svg", "/favicon.ico"):
            raw = FAVICON_SVG.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif p == "/unity-trace":
            if UNITY_TRACE_HTML.exists():
                raw = UNITY_TRACE_HTML.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                self.send_error(404)
        elif p == "/api/cases":
            self._json(list_cases())
        elif p == "/api/runs":
            self._json(list_runs())
        elif p == "/api/storage":
            self._json(get_storage_stats())
        elif p == "/api/runs/download-video":
            qs = urllib.parse.parse_qs(parsed.query)
            run_id = (qs.get("run") or [""])[0].strip()
            fmt = (qs.get("fmt") or ["mp4"])[0].strip().lower()
            target = _ensure_video_format(run_id, fmt)
            if not target or not target.exists():
                self.send_error(404, "Video not found or conversion failed")
                return
            ctype_map = {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm", "gif": "image/gif"}
            data_size = target.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", ctype_map.get(fmt, "application/octet-stream"))
            self.send_header("Content-Disposition", f'attachment; filename="{run_id}.{fmt}"')
            self.send_header("Content-Length", str(data_size))
            self.end_headers()
            with target.open("rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        elif p == "/api/bugs":
            host = self.headers.get("Host") or "127.0.0.1:39899"
            enriched = []
            for b in load_all_bugs_merged():
                item = dict(b)
                item["screenshot_url"] = _screenshot_to_http_url(b.get("screenshot", ""), host)
                item["verify_screenshot_url"] = _screenshot_to_http_url(b.get("verify_screenshot", ""), host)
                enriched.append(item)
            self._json(enriched)
        elif p == "/api/unity/slots":
            self._json(UNITY_POOL.list_slots())
        elif p == "/api/bugs/next":
            qs = urllib.parse.parse_qs(parsed.query)
            req_repo = (qs.get("repo") or [""])[0].strip()
            worker = (qs.get("worker") or ["desktop"])[0].strip()
            picked = claim_next_bug(req_repo=req_repo, worker_name=worker)
            if not picked:
                self._json({"has_bug": False, "message": "当前暂无待修复工单"})
            else:
                self._json({
                    "has_bug": True,
                    "bug": picked,
                    "notify_fixed_url": "http://127.0.0.1:39899/api/bugs/notify-fixed",
                    "dismiss_url": "http://127.0.0.1:39899/api/bugs/dismiss",
                    "notify_body_example": {"id": picked["id"], "summary": "已完成修复并部署"},
                })
        elif p == "/api/bugs/export":
            qs = urllib.parse.parse_qs(parsed.query)
            fmt = (qs.get("fmt") or ["csv"])[0].lower()
            run_filter = (qs.get("run") or [""])[0].strip()
            site_filter = (qs.get("site") or [""])[0].strip()
            status_filter = (qs.get("status") or [""])[0].strip()
            ids_raw = (qs.get("ids") or [""])[0].strip()
            id_set = {x.strip() for x in ids_raw.split(",") if x.strip()} if ids_raw else set()
            host = self.headers.get("Host") or "127.0.0.1:39899"

            def _bug_site_py(b):
                if not isinstance(b, dict):
                    return "未分类项目"
                if b.get("target_type") == "terminal":
                    return "终端托管 (Terminal)"
                raw_u = str(b.get("url") or "").strip()
                if not raw_u:
                    return "未分类项目"
                try:
                    pu = urllib.parse.urlparse(raw_u if "://" in raw_u else ("http://" + raw_u))
                    return pu.netloc or "未分类项目"
                except Exception:
                    return raw_u[:32] or "未分类项目"

            items = load_all_bugs_merged()
            if id_set:
                items = [b for b in items if str(b.get("id") or "") in id_set]
            if run_filter:
                items = [
                    b for b in items
                    if b.get("run_id") == run_filter or (run_filter in str(b.get("screenshot", "")))
                ]
            if site_filter and site_filter != "ALL":
                items = [b for b in items if _bug_site_py(b) == site_filter]
            if status_filter and status_filter != "ALL":
                if status_filter == "IN_PROGRESS":
                    items = [
                        b for b in items
                        if str(b.get("status") or "").startswith(("FIXING_", "QUEUED_")) or b.get("status") == "VERIFYING"
                    ]
                else:
                    items = [b for b in items if str(b.get("status") or "") == status_filter]

            if id_set:
                fname_base = f"bugs_selected_{len(items)}"
            elif run_filter:
                fname_base = f"bugs_{run_filter}"
            elif site_filter and site_filter != "ALL":
                safe_site = re.sub(r"[^a-zA-Z0-9._\-\u4e00-\u9fa5]+", "_", site_filter).strip("_") or "project"
                fname_base = f"bugs_{safe_site}"
            else:
                fname_base = "bugs_report"
            encoded_base = urllib.parse.quote(fname_base)
            ascii_base = re.sub(r"[^a-zA-Z0-9._\-]+", "_", fname_base).strip("_") or "bugs_report"

            if fmt == "xlsx":
                raw = _build_bugs_xlsx(items, host)
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Disposition", f"attachment; filename=\"{ascii_base}.xlsx\"; filename*=UTF-8''{encoded_base}.xlsx")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            elif fmt == "json":
                export_items = []
                for b in items:
                    row = dict(b)
                    row["screenshot"] = _screenshot_to_http_url(b.get("screenshot", ""), host) or b.get("screenshot", "")
                    export_items.append(row)
                raw = json.dumps(export_items, ensure_ascii=False, indent=2).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Disposition", f"attachment; filename=\"{ascii_base}.json\"; filename*=UTF-8''{encoded_base}.json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                import csv, io
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["编号", "测试批次", "类型", "状态", "级别", "标题", "入口/场景", "判定依据", "预期效果", "实际现象", "改进建议", "证据截图链接", "轮次", "创建时间"])
                for b in items:
                    shot_url = _screenshot_to_http_url(b.get("screenshot", ""), host)
                    w.writerow([
                        b.get("id", ""), b.get("run_id", run_filter), b.get("target_type", "web"), b.get("status", ""), b.get("level", ""),
                        b.get("title", ""), b.get("url", ""), b.get("source", ""), b.get("expected", ""),
                        b.get("actual", ""), b.get("fix_idea", ""), shot_url, b.get("round", 0), b.get("created_at", "")
                    ])
                raw = ("\ufeff" + buf.getvalue()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f"attachment; filename=\"{ascii_base}.csv\"; filename*=UTF-8''{encoded_base}.csv")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        elif p == "/api/cases/export":
            qs = urllib.parse.parse_qs(parsed.query)
            cf = (qs.get("file") or [""])[0]
            fmt = (qs.get("format") or ["portable"])[0].lower()
            if fmt in ("manual_docx", "manual_pdf"):
                m_fmt = "docx" if fmt == "manual_docx" else "pdf"
                raw, dl_name, err = export_case_manual(cf, m_fmt)
                if err or raw is None:
                    self._json({"ok": False, "message": err or "手册生成失败"}, 404)
                    return
                encoded_name = urllib.parse.quote(dl_name)
                ctype = (
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    if m_fmt == "docx" else "application/pdf"
                )
                fallback_name = "rpt-manual.docx" if m_fmt == "docx" else "rpt-manual.pdf"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f"attachment; filename=\"{fallback_name}\"; filename*=UTF-8''{encoded_name}")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            raw, dl_name, err = export_case_bundle(cf, fmt)
            if err or raw is None:
                self._json({"ok": False, "message": err or "导出失败"}, 404)
                return
            encoded_name = urllib.parse.quote(dl_name)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f"attachment; filename=\"rpt-guide.zip\"; filename*=UTF-8''{encoded_name}")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif p == "/api/job":
            with JOB_LOCK:
                self._json({"jobs": list(JOBS.values())[-10:]})
        elif p.startswith("/assets/"):
            rel = urllib.parse.unquote(p[len("/assets/"):])
            assets_root = (SKILL_ROOT / "assets").resolve()
            target = (assets_root / rel).resolve()
            if not str(target).startswith(str(assets_root)) or not target.is_file():
                self.send_error(404)
                return
            self._serve_file_with_range(target)
        elif p.startswith("/runs/"):
            rel = urllib.parse.unquote(p[len("/runs/"):])
            target = (RUNS_DIR / rel).resolve()
            if not str(target).startswith(str(RUNS_DIR.resolve())) or not target.is_file():
                self.send_error(404)
                return
            self._serve_file_with_range(target)
        elif p.startswith("/term-runtime/"):
            rel = urllib.parse.unquote(p[len("/term-runtime/"):])
            target = (TERM_RUNTIME_DIR / rel).resolve()
            if not str(target).startswith(str(TERM_RUNTIME_DIR.resolve())) or not target.is_file():
                self.send_error(404)
                return
            self._serve_file_with_range(target)
        else:
            self.send_error(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        if self.path == "/api/run":
            ok, msg = start_replay(body.get("file", ""), int(body.get("slow", 600)), bool(body.get("headless", False)), body.get("exe", ""))
            self._json({"ok": ok, "message": msg})
        elif self.path == "/api/guide":
            ok, msg = start_guide(body.get("file", ""))
            self._json({"ok": ok, "message": msg})
        elif self.path == "/api/cases/import":
            ok, msg, imported = import_case_bundle(body.get("filename", ""), body.get("content_b64", ""))
            self._json({"ok": ok, "message": msg, "imported": imported})
        elif self.path == "/api/cases/favorite":
            ok, is_fav, favs = toggle_case_favorite(body.get("file", ""))
            self._json({"ok": ok, "favorite": is_fav, "favorites": favs})
        elif self.path == "/api/runs/favorite":
            ok, is_fav, favs = toggle_run_favorite(body.get("id", ""))
            self._json({"ok": ok, "favorite": is_fav, "favorites": favs})
        elif self.path == "/api/emergent":
            ok, msg = start_emergent(
                body.get("start_url", "http://localhost:3000"),
                body.get("goal", "自由探索寻找平台缺陷"),
                body.get("model", os.environ.get("QA_MODEL", "gpt-4o-mini")),
                int(body.get("max_steps", 50)),
                bool(body.get("headless", False)),
                body.get("username", ""),
                body.get("password", ""),
                float(body.get("duration_minutes", 0)),
                body.get("engine", "browser-use"),
                bool(body.get("vision", True)),
                bool(body.get("auto_fix", False)),
                body.get("fixer", "dsh"),
                body.get("repo_dir", ""),
            )
            self._json({"ok": ok, "message": msg})
        elif self.path == "/api/unity/emergent":
            ok, msg = start_unity_emergent(body)
            self._json({"ok": ok, "message": msg})
        elif self.path == "/api/term/run":
            ok, msg = start_term_run(
                body.get("case_name", "deploy-check"),
                body.get("shell", "powershell"),
                body.get("cmd", ""),
                body.get("cwd", ""),
                int(body.get("stall_seconds", 60)),
            )
            self._json({"ok": ok, "message": msg})
        elif self.path == "/api/term/replay":
            ok, msg = start_term_replay(body.get("file", ""))
            self._json({"ok": ok, "message": msg})
        elif self.path == "/api/storage/cleanup":
            self._json(cleanup_storage(int(body.get("keep_runs", 15)), str(body.get("mode") or "both")))
        elif self.path in ("/api/bugs", "/api/bugs/create"):
            ok, msg, bug = create_bug_ticket(body)
            self._json({"ok": ok, "message": msg, "id": (bug or {}).get("id", ""), "bug": bug}, code=200 if ok else 400)
        elif self.path == "/api/bugs/delete":
            ok, msg = delete_bug_by_id(body.get("id", ""))
            self._json({"ok": ok, "message": msg})
        elif self.path == "/api/unity/slots":
            if body.get("max_slots"):
                n = UNITY_POOL.set_max_slots(int(body["max_slots"]))
                self._json({"ok": True, "message": f"并发槽位数已设为 {n}", **UNITY_POOL.list_slots()})
            elif body.get("action") == "sync":
                exe = str(body.get("exe") or os.environ.get("QUESTPOOL_UNITY_EXE", ""))
                synced = UNITY_POOL.sync_all_idle_slots(exe)
                self._json({"ok": True, "message": f"已预建并同步 {len(synced)} 个空闲槽位的最新 DLL", "synced": synced, **UNITY_POOL.list_slots()})
            else:
                self._json({"ok": True, **UNITY_POOL.list_slots()})
        elif self.path == "/api/config":
            if body.get("fixer"):
                LIVE_FIXER_CFG["fixer"] = body["fixer"]
            if body.get("repo_dir"):
                LIVE_FIXER_CFG["repo_dir"] = body["repo_dir"]
            self._json({"ok": True, "config": LIVE_FIXER_CFG})
        elif self.path == "/api/bugs/cancel-dispatch":
            ok, msg = cancel_bug_dispatch(body.get("id", ""))
            self._json({"ok": ok, "message": msg}, 200 if ok else 400)
        elif self.path == "/api/bugs/batch-dispatch":
            ids = body.get("ids") or []
            if not isinstance(ids, list) or not ids:
                self._json({"ok": False, "message": "未选择任何工单"}, 400)
                return
            vcfg = {
                "model": body.get("model", os.environ.get("QA_MODEL", "gpt-4o-mini")),
                "username": body.get("username", ""),
                "password": body.get("password", ""),
                "exe": body.get("exe", ""),
                "width": body.get("width", 0),
                "height": body.get("height", 0),
                "timescale": body.get("timescale", 0),
            }
            use_fixer = body.get("fixer", LIVE_FIXER_CFG["fixer"])
            use_repo = body.get("repo_dir", LIVE_FIXER_CFG["repo_dir"])
            ok, ok_ids, fail_msgs, summary = dispatch_bugs_batch(ids, use_fixer, use_repo, verify_cfg=vcfg)
            self._json({"ok": ok, "dispatched": ok_ids, "failed": fail_msgs, "message": summary})
        elif self.path in ("/api/bugs/dispatch", "/api/bugs/auto-dispatch"):
            vcfg = {
                "model": body.get("model", os.environ.get("QA_MODEL", "gpt-4o-mini")),
                "username": body.get("username", ""),
                "password": body.get("password", ""),
                "exe": body.get("exe", ""),
                "width": body.get("width", 0),
                "height": body.get("height", 0),
                "timescale": body.get("timescale", 0),
            }
            use_fixer = LIVE_FIXER_CFG["fixer"] if self.path == "/api/bugs/auto-dispatch" else body.get("fixer", LIVE_FIXER_CFG["fixer"])
            use_repo = LIVE_FIXER_CFG["repo_dir"] if self.path == "/api/bugs/auto-dispatch" else body.get("repo_dir", LIVE_FIXER_CFG["repo_dir"])
            ok, msg = dispatch_bug_to_fixer(
                body.get("id", ""),
                use_fixer,
                use_repo,
                verify_cfg=vcfg,
            )
            self._json({"ok": ok, "message": msg})
        elif self.path == "/api/bugs/notify-fixed":
            ok, msg = trigger_bug_verify(
                body.get("id", ""),
                body.get("summary", ""),
                body.get("model", os.environ.get("QA_MODEL", "gpt-4o-mini")),
                body.get("username", ""),
                body.get("password", ""),
                body.get("exe", ""),
                spawn_agent=bool(body.get("auto_verify", False)),
            )
            self._json({"ok": ok, "message": msg})
        elif self.path == "/api/bugs/dismiss":
            bid = body.get("id", "")
            reason = body.get("reason", "重复或误报")
            new_st = body.get("status", "DISMISSED").upper()
            if new_st not in ("DISMISSED", "DUPLICATE"):
                new_st = "DISMISSED"
            items = load_bugs()
            bug = next((b for b in items if b.get("id") == bid), None)
            if not bug:
                self._json({"ok": False, "message": f"未找到缺陷 {bid}"}, 404)
            else:
                bug["status"] = new_st
                bug.setdefault("history", []).append(f"已关闭 ({new_st})：{reason}")
                save_bugs(items)
                self._json({"ok": True, "message": f"{bid} 已标记为 {new_st}"})
        elif self.path.startswith("/api/bugs/verify-result"):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            bid = (qs.get("id") or [body.get("id", "")])[0]
            ok, msg = handle_verify_result(
                bid,
                bool(body.get("fixed")),
                body.get("evidence", ""),
                body.get("remaining_issue", ""),
                verify_screenshot=str(body.get("verify_screenshot") or body.get("screenshot") or ""),
                verify_url=str(body.get("verify_url") or body.get("url") or ""),
            )
            self._json({"ok": ok, "message": msg}, code=200 if ok else 400)
        elif self.path == "/api/stop":
            ok, msg = stop_active_job(body.get("id", ""))
            self._json({"ok": ok, "message": msg})
        elif self.path == "/api/trace":
            ok, msg = open_trace_viewer(body.get("id", ""))
            self._json({"ok": ok, "message": msg})
        else:
            self._json({"ok": False, "message": "Not found"}, 404)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=39899)
    args = ap.parse_args()
    class SinglePortThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = False
        daemon_threads = True

    server = SinglePortThreadingHTTPServer((args.host, args.port), Handler)
    print(f"QA_DASHBOARD_READY http://{args.host}:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
