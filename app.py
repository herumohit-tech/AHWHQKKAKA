#!/usr/bin/env python3
"""STAR OB56 — Compact Railway-Optimized Flask Web Panel (Zero Subfolders).

Features:
  - Compact Lovable-style dark cyber UI (mobile + desktop clean)
  - Multi-map add / edit / start / stop / remove (powered by star_runner OB56 engine)
  - Live per-map tracking: playing now, connecting, total joins, likes OK/fail, rounds, logs
  - Accounts upload (.json / .txt) + paste with strict zero-duplicate append
  - Built-in STAR OB56 Guest Generator (star_faah + star_zx_gen fallback) with STAR bio
  - Railway optimized: single-worker threaded Gunicorn, auto /data volume detection, /health
"""

from __future__ import annotations

import asyncio
import encodings.idna  # noqa: F401 - prevent Python 3.14 idna LookupError on cloud hosts
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Tuple

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from flask import Flask, Response, jsonify, request, send_file

import proxy_manager as pm
import star_gen
import star_protocol as proto
import star_runner as runner_mod

# Auto-use Railway persistent Volume (/data) if mounted, else local folder
_env_data = (os.environ.get("STAR_DATA_DIR") or "").strip()
if _env_data:
    DATA_DIR = Path(_env_data).resolve()
elif Path("/data").is_dir() and os.access("/data", os.W_OK):
    DATA_DIR = Path("/data")
else:
    DATA_DIR = BASE_DIR
DATA_DIR.mkdir(parents=True, exist_ok=True)

ACCOUNTS_FILE = DATA_DIR / "accounts.json"
MAPS_FILE = DATA_DIR / "maps.json"

# STAR Branding & Defaults
BRAND_NAME = "STAR"
OWNER_HANDLE = "@STAR_GMR"
TG_CHANNEL = "@STAR_METHODE"
YT_HANDLE = "@PVT_STAR"
DEFAULT_BIO = "[b]IG:[FF3333]@STAR__GAMER067.[00BFFF]TG:@STAR_GMR"
DEFAULT_MAP_CODE = "#FREEFIREB2E671A134D5CF0931B890B51889C3C4Q335"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB

_FILE_LOCK = threading.RLock()
_STATE_LOCK = threading.RLock()
_GLOBAL_LOGS: deque = deque(maxlen=180)


def _glog(level: str, msg: str) -> None:
    entry = {"ts": time.strftime("%H:%M:%S"), "level": level, "msg": str(msg)}
    with _STATE_LOCK:
        _GLOBAL_LOGS.append(entry)
    print(f"[{entry['ts']}] [STAR] [{level.upper()}] {msg}", flush=True)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


# ═══════════════════════════════════════════════════════════════════════
#  Accounts Store (Zero-Duplicate Merge / Upload / Paste / Delete)
# ═══════════════════════════════════════════════════════════════════════
def _extract_uid_pwd(entry: dict) -> Tuple[str, str]:
    uid = str(
        entry.get("uid")
        or entry.get("user")
        or entry.get("login_uid")
        or entry.get("game_uid")
        or entry.get("user_id")
        or ""
    ).strip()
    pwd = str(
        entry.get("password")
        or entry.get("pass")
        or entry.get("pwd")
        or ""
    ).strip()
    return uid, pwd


def load_accounts_list() -> List[Dict[str, Any]]:
    with _FILE_LOCK:
        if not ACCOUNTS_FILE.exists():
            return []
        try:
            data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8-sig") or "[]")
        except Exception:
            return []
        if isinstance(data, dict):
            data = data.get("accounts", [])
        if not isinstance(data, list):
            return []
        out: List[Dict[str, Any]] = []
        seen = set()
        for row in data:
            if not isinstance(row, dict):
                continue
            uid, pwd = _extract_uid_pwd(row)
            if not uid or not pwd or uid in seen:
                continue
            seen.add(uid)
            clean = dict(row)
            clean["uid"] = uid
            clean["password"] = pwd
            clean.setdefault("region", "IND")
            out.append(clean)
        return out


def parse_accounts_blob(raw_text: str, filename: str = "") -> Tuple[List[Dict[str, Any]], int]:
    text = (raw_text or "").strip()
    if not text:
        return [], 0
    parsed: List[Dict[str, Any]] = []
    invalid = 0

    looks_json = filename.lower().endswith(".json") or text.startswith("[") or text.startswith("{")
    if looks_json:
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                items = obj["accounts"] if isinstance(obj.get("accounts"), list) else ([obj] if _extract_uid_pwd(obj)[0] else [])
            elif isinstance(obj, list):
                items = obj
            else:
                items = []
            for item in items:
                if isinstance(item, dict):
                    uid, pwd = _extract_uid_pwd(item)
                    if uid and pwd:
                        rec = dict(item)
                        rec["uid"] = uid
                        rec["password"] = pwd
                        rec.setdefault("region", "IND")
                        rec.setdefault("created_at", time.strftime("%Y-%m-%d %H:%M:%S"))
                        parsed.append(rec)
                    else:
                        invalid += 1
                elif isinstance(item, str):
                    sp, si = parse_accounts_blob(item, "inline.txt")
                    parsed.extend(sp)
                    invalid += si
                else:
                    invalid += 1
            return parsed, invalid
        except Exception:
            if filename.lower().endswith(".json"):
                raise ValueError("Invalid JSON file format")

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[:|,\t]+", line) if p.strip()]
        if len(parts) < 2 and " " in line:
            parts = [p.strip() for p in line.split() if p.strip()]
        if len(parts) >= 2 and parts[0] and parts[1]:
            parsed.append({
                "uid": parts[0],
                "password": parts[1],
                "region": (parts[2].upper() if len(parts) >= 3 and len(parts[2]) <= 6 else "IND"),
                "nickname": parts[3] if len(parts) >= 4 else "",
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
        else:
            invalid += 1
    return parsed, invalid


def merge_accounts_unique(incoming: List[Dict[str, Any]], invalid_count: int = 0) -> Dict[str, int]:
    with _FILE_LOCK:
        existing = load_accounts_list()
        seen = {str(a["uid"]).strip() for a in existing}
        added = 0
        duplicates = 0
        for rec in incoming:
            uid, pwd = _extract_uid_pwd(rec)
            if not uid or not pwd:
                invalid_count += 1
                continue
            if uid in seen:
                duplicates += 1
                continue
            seen.add(uid)
            clean = dict(rec)
            clean["uid"] = uid
            clean["password"] = pwd
            clean.setdefault("region", "IND")
            clean.setdefault("created_at", time.strftime("%Y-%m-%d %H:%M:%S"))
            existing.append(clean)
            added += 1
        if added > 0 or not ACCOUNTS_FILE.exists():
            _atomic_write_json(ACCOUNTS_FILE, existing)
        return {"added": added, "duplicates": duplicates, "invalid": invalid_count, "total": len(existing)}


def delete_accounts_by_uids(uids: List[str], delete_all: bool = False) -> Dict[str, int]:
    with _FILE_LOCK:
        existing = load_accounts_list()
        if delete_all:
            removed = len(existing)
            _atomic_write_json(ACCOUNTS_FILE, [])
            return {"removed": removed, "total": 0}
        drop = {str(u).strip() for u in uids if str(u).strip()}
        keep = [a for a in existing if str(a["uid"]).strip() not in drop]
        _atomic_write_json(ACCOUNTS_FILE, keep)
        return {"removed": len(existing) - len(keep), "total": len(keep)}


# ═══════════════════════════════════════════════════════════════════════
#  Multi-Map Manager (Uses New OB56 star_runner.Runner)
# ═══════════════════════════════════════════════════════════════════════
class MapManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._maps: Dict[str, Dict[str, Any]] = {}
        self._runs: Dict[str, Dict[str, Any]] = {}
        self._load_maps()

    def _normalize(self, item: dict) -> dict:
        return {
            "id": str(item.get("id") or uuid.uuid4().hex[:8]),
            "label": str(item.get("label") or "").strip() or "CRAFTLAND MAP",
            "map_code": str(item.get("map_code") or "").strip(),
            "region": str(item.get("region") or "IND").upper().strip() or "IND",
            "map_time": max(10.0, float(item.get("map_time", 150.0))),
            "delay_match": max(0.0, float(item.get("delay_match", 2.0))),
            "rounds": max(1, int(item.get("rounds", 9999))),
            "bot_limit": max(0, int(item.get("bot_limit", 0))),
            "created_at": str(item.get("created_at") or time.strftime("%Y-%m-%d %H:%M:%S")),
            "hist_joins": int(item.get("hist_joins", 0)),
            "hist_likes_ok": int(item.get("hist_likes_ok", 0)),
            "hist_likes_fail": int(item.get("hist_likes_fail", 0)),
            "hist_rounds": int(item.get("hist_rounds", 0)),
        }

    def _load_maps(self) -> None:
        with self._lock:
            if MAPS_FILE.exists():
                try:
                    raw = json.loads(MAPS_FILE.read_text(encoding="utf-8") or "[]")
                    if isinstance(raw, list):
                        for item in raw:
                            if isinstance(item, dict) and item.get("id") and item.get("map_code"):
                                self._maps[str(item["id"])] = self._normalize(item)
                except Exception:
                    pass
            if not self._maps:
                mid = uuid.uuid4().hex[:8]
                self._maps[mid] = self._normalize({
                    "id": mid,
                    "label": "MAIN MAP",
                    "map_code": DEFAULT_MAP_CODE,
                    "region": "IND",
                    "map_time": 150.0,
                    "delay_match": 2.0,
                    "rounds": 9999,
                    "bot_limit": 0,
                })
                self._save_maps()

    def _save_maps(self) -> None:
        with self._lock:
            _atomic_write_json(MAPS_FILE, list(self._maps.values()))

    def add_map(self, data: dict) -> dict:
        code = str(data.get("map_code") or "").strip()
        if not code:
            raise ValueError("Map code required")
        proto.parse_map_code(code)
        cfg = self._normalize({
            "id": uuid.uuid4().hex[:8],
            "label": str(data.get("label") or "").strip() or f"MAP #{len(self._maps) + 1}",
            "map_code": code,
            "region": str(data.get("region") or "IND").upper().strip() or "IND",
            "map_time": float(data.get("map_time", 150) or 150),
            "delay_match": float(data.get("delay_match", 2) or 0),
            "rounds": int(data.get("rounds", 9999) or 9999),
            "bot_limit": int(data.get("bot_limit", 0) or 0),
        })
        with self._lock:
            self._maps[cfg["id"]] = cfg
            self._save_maps()
        _glog("ok", f"Map added: {cfg['label']} ({cfg['map_code']})")
        return cfg

    def update_map(self, map_id: str, data: dict) -> dict:
        with self._lock:
            if map_id not in self._maps:
                raise KeyError("Map not found")
            cfg = dict(self._maps[map_id])
            if data.get("map_code"):
                code = str(data["map_code"]).strip()
                proto.parse_map_code(code)
                cfg["map_code"] = code
            if data.get("label"):
                cfg["label"] = str(data["label"]).strip()
            if data.get("region"):
                cfg["region"] = str(data["region"]).upper().strip()
            if "map_time" in data:
                cfg["map_time"] = max(10.0, float(data["map_time"]))
            if "delay_match" in data:
                cfg["delay_match"] = max(0.0, float(data["delay_match"]))
            if "rounds" in data:
                cfg["rounds"] = max(1, int(data["rounds"]))
            if "bot_limit" in data:
                cfg["bot_limit"] = max(0, int(data["bot_limit"]))
            self._maps[map_id] = cfg
            self._save_maps()
        _glog("info", f"Map updated: {cfg['label']}")
        return cfg

    def _busy_uids_locked(self) -> set:
        busy = set()
        for run in self._runs.values():
            if run["status"] in ("running", "stopping"):
                busy.update(run.get("assigned_uids") or set())
        return busy

    def start_map(self, map_id: str) -> dict:
        with self._lock:
            if map_id not in self._maps:
                raise KeyError("Map not found")
            cur = self._runs.get(map_id)
            if cur and cur["status"] in ("running", "stopping"):
                raise RuntimeError("Map already running")

            cfg = dict(self._maps[map_id])
            all_accs = load_accounts_list()
            if not all_accs:
                raise RuntimeError("No accounts found — upload or generate accounts first")

            busy = self._busy_uids_locked()
            free = [a for a in all_accs if str(a["uid"]) not in busy]
            if not free:
                raise RuntimeError(f"All {len(all_accs)} accounts are busy on other maps")

            limit = int(cfg.get("bot_limit") or 0)
            chosen_raw = free[:limit] if limit > 0 else free
            chosen = []
            for idx, a in enumerate(chosen_raw, 1):
                row = dict(a)
                row.setdefault("id", idx)
                row.setdefault("fail_streak", 0)
                row.setdefault("banned", 0)
                row.setdefault("status", "idle")
                chosen.append(row)
            chosen_uids = {str(a["uid"]) for a in chosen}

            runner = runner_mod.Runner(
                run_id=1,
                user_id=1,
                accounts=chosen,
                map_code=cfg["map_code"],
                match_time=float(cfg["map_time"]),
                delay=float(cfg["delay_match"]),
                rounds=int(cfg["rounds"]),
                concurrency=max(1, len(chosen)),
                like_api_url="",
                job_id=map_id,
                points_target=0,
            )
            runner.region_override = cfg.get("region") or "IND"
            runner._start_writer = lambda: None

            def _on_stat(ev: str, mid: str = map_id):
                with self._lock:
                    m = self._maps.get(mid)
                    if not m:
                        return
                    if ev == "join":
                        m["hist_joins"] = int(m.get("hist_joins", 0)) + 1
                    elif ev == "like_ok":
                        m["hist_likes_ok"] = int(m.get("hist_likes_ok", 0)) + 1
                    elif ev == "like_fail":
                        m["hist_likes_fail"] = int(m.get("hist_likes_fail", 0)) + 1
                    elif ev == "round":
                        m["hist_rounds"] = int(m.get("hist_rounds", 0)) + 1
                    self._save_maps()

            runner.on_stat_change = _on_stat

            run_info = {
                "status": "running",
                "runner": runner,
                "assigned_uids": chosen_uids,
                "thread": None,
            }
            self._runs[map_id] = run_info

            def _worker():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    loop.run_until_complete(runner.run())
                except Exception as exc:
                    _glog("err", f"[{cfg['label']}] runner error: {exc}")
                finally:
                    try:
                        loop.close()
                    except Exception:
                        pass
                    with self._lock:
                        if self._runs.get(map_id) is run_info:
                            run_info["status"] = "idle"
                            run_info["assigned_uids"] = set()
                    _glog("info", f"Map stopped: {cfg['label']} (Joins={runner.total_joins}, Likes={runner.likes_sent})")

            th = threading.Thread(target=_worker, name=f"StarMap-{map_id}", daemon=True)
            run_info["thread"] = th
            th.start()

        _glog("ok", f"Map started: {cfg['label']} · {len(chosen)} bot(s) · {cfg['region']}")
        return {"started": True, "assigned_bots": len(chosen)}

    def stop_map(self, map_id: str) -> dict:
        with self._lock:
            run = self._runs.get(map_id)
            if not run or run["status"] == "idle":
                return {"stopped": True, "was_running": False}
            run["status"] = "stopping"
            run["runner"].request_stop()
            lbl = self._maps.get(map_id, {}).get("label", map_id)
        _glog("warn", f"Stopping map: {lbl}")
        return {"stopped": True, "was_running": True}

    def remove_map(self, map_id: str) -> dict:
        with self._lock:
            if map_id not in self._maps:
                raise KeyError("Map not found")
            run = self._runs.get(map_id)
            if run and run["status"] in ("running", "stopping"):
                run["status"] = "stopping"
                run["runner"].request_stop()
            removed = self._maps.pop(map_id)
            self._save_maps()
        _glog("warn", f"Map removed: {removed['label']}")
        return {"removed": True, "id": map_id}

    def start_all(self) -> dict:
        started, errors = 0, []
        with self._lock:
            ids = list(self._maps.keys())
        for mid in ids:
            try:
                self.start_map(mid)
                started += 1
            except Exception as e:
                errors.append(str(e))
        return {"started": started, "errors": errors}

    def stop_all(self) -> dict:
        stopped = 0
        with self._lock:
            ids = list(self._runs.keys())
        for mid in ids:
            if self.stop_map(mid).get("was_running"):
                stopped += 1
        return {"stopped": stopped}

    def snapshot_all(self) -> Tuple[List[dict], dict]:
        with self._lock:
            busy = self._busy_uids_locked()
            maps_out = []
            totals = {
                "maps_total": len(self._maps),
                "maps_running": 0,
                "playing_now": 0,
                "connecting_now": 0,
                "assigned_bots": len(busy),
                "session_joins": 0,
                "session_likes_ok": 0,
                "session_likes_fail": 0,
                "hist_joins": 0,
                "hist_likes_ok": 0,
                "hist_likes_fail": 0,
            }
            for mid, cfg in self._maps.items():
                run = self._runs.get(mid)
                status = run["status"] if run else "idle"
                live = run["runner"].snapshot() if (run and run.get("runner")) else {
                    "assigned_bots": 0, "playing_now": 0, "connecting_now": 0,
                    "total_joins": 0, "unique_joined": 0, "likes_ok": 0,
                    "likes_fail": 0, "rounds_done": 0, "uptime_sec": 0,
                    "bots": [], "logs": [],
                }
                if status in ("running", "stopping"):
                    totals["maps_running"] += 1
                totals["playing_now"] += live["playing_now"]
                totals["connecting_now"] += live["connecting_now"]
                totals["session_joins"] += live["total_joins"]
                totals["session_likes_ok"] += live["likes_ok"]
                totals["session_likes_fail"] += live["likes_fail"]
                totals["hist_joins"] += int(cfg.get("hist_joins", 0))
                totals["hist_likes_ok"] += int(cfg.get("hist_likes_ok", 0))
                totals["hist_likes_fail"] += int(cfg.get("hist_likes_fail", 0))
                maps_out.append({**cfg, "status": status, "live": live})
            return maps_out, totals


MAP_MGR = MapManager()


# ═══════════════════════════════════════════════════════════════════════
#  Background Guest Generator Manager (STAR OB56)
# ═══════════════════════════════════════════════════════════════════════
_GEN_STATE: Dict[str, Any] = {
    "running": False,
    "region": "IND",
    "target": 0,
    "created": 0,
    "stop_evt": None,
    "logs": deque(maxlen=100),
}


def _start_guest_gen(count: int, region: str, prefix: str = "STAR", bio_text: str = DEFAULT_BIO) -> dict:
    with _STATE_LOCK:
        if _GEN_STATE["running"]:
            raise RuntimeError("Generator already running")
        stop_evt = threading.Event()
        _GEN_STATE.update({
            "running": True,
            "region": region,
            "target": count,
            "created": 0,
            "stop_evt": stop_evt,
        })
        _GEN_STATE["logs"].clear()

    def _cb(msg: str):
        with _STATE_LOCK:
            _GEN_STATE["logs"].append({"ts": time.strftime("%H:%M:%S"), "msg": str(msg)})
            if str(msg).startswith("[OK #"):
                _GEN_STATE["created"] += 1

    def _worker():
        try:
            _glog("info", f"STAR Gen started: {count}x {region} (prefix={prefix})")
            res = star_gen.generate_accounts(
                count=count,
                region=region,
                name_prefix=prefix,
                bio_text=bio_text or DEFAULT_BIO,
                output_filename=str(ACCOUNTS_FILE),
                stop_evt=stop_evt,
                callback=_cb,
            )
            with _STATE_LOCK:
                _GEN_STATE["created"] = len(res)
            _glog("ok", f"STAR Gen finished: {len(res)}/{count} created")
        except Exception as e:
            _cb(f"[ERR] {e}")
            _glog("err", f"STAR Gen error: {e}")
        finally:
            with _STATE_LOCK:
                _GEN_STATE["running"] = False

    threading.Thread(target=_worker, name="StarWebGen", daemon=True).start()
    return {"started": True, "count": count, "region": region}


# Non-blocking GitHub proxy warm-up on boot (keeps Railway /health instant)
def _warmup_proxies() -> None:
    if pm.USE_PROXIES:
        try:
            pm.load_proxies(log_fn=lambda m: _glog("info", m))
        except Exception as exc:
            _glog("warn", f"Proxy warmup note: {exc}")


threading.Thread(target=_warmup_proxies, name="StarProxyWarmup", daemon=True).start()


# ═══════════════════════════════════════════════════════════════════════
#  Flat API Routes (Same Root — Zero Subfolders)
# ═══════════════════════════════════════════════════════════════════════
@app.get("/health")
def health():
    return jsonify({"ok": True, "service": "STAR OB56", "ts": int(time.time())})


@app.get("/api/state")
def api_state():
    accounts = load_accounts_list()
    maps_list, totals = MAP_MGR.snapshot_all()
    with _STATE_LOCK:
        gen_snap = {
            "running": _GEN_STATE["running"],
            "region": _GEN_STATE["region"],
            "target": _GEN_STATE["target"],
            "created": _GEN_STATE["created"],
            "logs": list(_GEN_STATE["logs"])[-50:],
        }
        glogs = list(_GLOBAL_LOGS)[-80:]

    return jsonify({
        "ok": True,
        "accounts_total": len(accounts),
        "accounts_free": max(0, len(accounts) - totals["assigned_bots"]),
        "totals": totals,
        "maps": maps_list,
        "proxy": {
            **pm.proxy_stats(),
            "enabled": pm.USE_PROXIES,
            "url": pm.PROXY_LIST_URL,
            "has_socks": pm.HAS_SOCKS,
        },
        "generator": gen_snap,
        "logs": glogs,
        "default_bio": DEFAULT_BIO,
    })


@app.post("/api/maps/add")
def api_maps_add():
    data = request.get_json(silent=True) or {}
    try:
        cfg = MAP_MGR.add_map(data)
        if data.get("auto_start"):
            try:
                MAP_MGR.start_map(cfg["id"])
            except Exception as e:
                return jsonify({"ok": True, "map": cfg, "warning": str(e)})
        return jsonify({"ok": True, "map": cfg})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/maps/<map_id>/update")
def api_maps_update(map_id: str):
    data = request.get_json(silent=True) or {}
    try:
        return jsonify({"ok": True, "map": MAP_MGR.update_map(map_id, data)})
    except KeyError:
        return jsonify({"ok": False, "error": "Map not found"}), 404
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/maps/<map_id>/start")
def api_maps_start(map_id: str):
    try:
        return jsonify({"ok": True, **MAP_MGR.start_map(map_id)})
    except KeyError:
        return jsonify({"ok": False, "error": "Map not found"}), 404
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/maps/<map_id>/stop")
def api_maps_stop(map_id: str):
    return jsonify({"ok": True, **MAP_MGR.stop_map(map_id)})


@app.post("/api/maps/<map_id>/remove")
def api_maps_remove(map_id: str):
    try:
        return jsonify({"ok": True, **MAP_MGR.remove_map(map_id)})
    except KeyError:
        return jsonify({"ok": False, "error": "Map not found"}), 404


@app.post("/api/maps/start-all")
def api_maps_start_all():
    return jsonify({"ok": True, **MAP_MGR.start_all()})


@app.post("/api/maps/stop-all")
def api_maps_stop_all():
    return jsonify({"ok": True, **MAP_MGR.stop_all()})


@app.get("/api/accounts")
def api_accounts_list():
    q = (request.args.get("q") or "").strip().lower()
    page = max(1, int(request.args.get("page", 1) or 1))
    per = max(10, min(100, int(request.args.get("per", 30) or 30)))
    all_acc = load_accounts_list()
    filtered = [
        a for a in all_acc
        if not q
        or q in str(a.get("uid", "")).lower()
        or q in str(a.get("nickname") or a.get("name") or a.get("ingame_name") or "").lower()
        or q in str(a.get("region", "")).lower()
    ]
    start = (page - 1) * per
    rows = [{
        "uid": a.get("uid", ""),
        "nickname": a.get("nickname") or a.get("name") or a.get("ingame_name") or "-",
        "region": a.get("region") or "IND",
        "account_id": a.get("account_id") or "-",
    } for a in filtered[start:start + per]]
    return jsonify({
        "ok": True,
        "total": len(all_acc),
        "filtered": len(filtered),
        "page": page,
        "pages": max(1, (len(filtered) + per - 1) // per),
        "accounts": rows,
    })


@app.post("/api/accounts/upload")
def api_accounts_upload():
    files = request.files.getlist("file")
    if not files:
        return jsonify({"ok": False, "error": "No file selected"}), 400
    incoming, total_inv = [], 0
    try:
        for f in files:
            text = f.read().decode("utf-8-sig", errors="replace")
            p, inv = parse_accounts_blob(text, f.filename or "")
            incoming.extend(p)
            total_inv += inv
        stats = merge_accounts_unique(incoming, total_inv)
        _glog("ok", f"Upload: +{stats['added']} added, {stats['duplicates']} dupes skipped (Total {stats['total']})")
        return jsonify({"ok": True, **stats})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/accounts/paste")
def api_accounts_paste():
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "Paste uid:pass or JSON"}), 400
    try:
        p, inv = parse_accounts_blob(text)
        stats = merge_accounts_unique(p, inv)
        _glog("ok", f"Paste: +{stats['added']} added, {stats['duplicates']} dupes skipped (Total {stats['total']})")
        return jsonify({"ok": True, **stats})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/accounts/delete")
def api_accounts_delete():
    data = request.get_json(silent=True) or {}
    res = delete_accounts_by_uids(data.get("uids") or [], delete_all=bool(data.get("all")))
    _glog("warn", f"Accounts deleted: {res['removed']} removed (Total {res['total']})")
    return jsonify({"ok": True, **res})


@app.get("/api/accounts/download")
def api_accounts_download():
    buf = io.BytesIO(json.dumps(load_accounts_list(), indent=2, ensure_ascii=False).encode("utf-8"))
    buf.seek(0)
    return send_file(buf, mimetype="application/json", as_attachment=True, download_name="accounts.json")


@app.post("/api/accounts/generate")
def api_accounts_generate():
    data = request.get_json(silent=True) or {}
    count = max(1, min(500, int(data.get("count", 5) or 5)))
    region = str(data.get("region") or "IND").upper().strip() or "IND"
    prefix = str(data.get("prefix") or "STAR").strip() or "STAR"
    bio = str(data.get("bio") or DEFAULT_BIO).strip() or DEFAULT_BIO
    try:
        return jsonify({"ok": True, **_start_guest_gen(count, region, prefix, bio)})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/accounts/generate/stop")
def api_accounts_generate_stop():
    with _STATE_LOCK:
        evt = _GEN_STATE.get("stop_evt")
        if evt is not None:
            evt.set()
    _glog("warn", "Guest generator stop requested")
    return jsonify({"ok": True})


@app.post("/api/proxies/refresh")
def api_proxies_refresh():
    data = request.get_json(silent=True) or {}
    new_url = str(data.get("url") or "").strip()
    if new_url:
        pm.set_proxy_url(new_url)
    try:
        proxies = pm.download_proxies(url=pm.PROXY_LIST_URL, log_fn=lambda m: _glog("info", m))
        return jsonify({"ok": True, "count": len(proxies), "stats": pm.proxy_stats(), "url": pm.PROXY_LIST_URL})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/proxies/toggle")
def api_proxies_toggle():
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    pm.set_use_proxies(enabled)
    _glog("info", f"Proxy Mode {'ENABLED' if enabled else 'DISABLED'}")
    return jsonify({"ok": True, "enabled": enabled})


# ═══════════════════════════════════════════════════════════════════════
#  Compact Lovable-Style Dark Cyber UI (Embedded Single-File)
# ═══════════════════════════════════════════════════════════════════════
HTML_UI = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>STAR · OB56 Cloud Panel</title>
<style>
  :root {
    --bg: #09090b;
    --surface: #11131a;
    --surface2: #161923;
    --border: rgba(255, 255, 255, 0.08);
    --border-hi: rgba(0, 229, 255, 0.35);
    --cyan: #00e5ff;
    --blue: #3b82f6;
    --green: #10b981;
    --amber: #f59e0b;
    --rose: #f43f5e;
    --text: #f4f4f5;
    --muted: #a1a1aa;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: Inter, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: var(--sans);
    background:
      radial-gradient(600px 260px at 50% -40px, rgba(0, 229, 255, 0.14), transparent 70%),
      var(--bg);
    color: var(--text);
    min-height: 100vh;
    font-size: 13px;
    line-height: 1.45;
  }
  .shell { max-width: 780px; margin: 0 auto; padding: 14px 12px 48px; }

  /* Compact Lovable Header */
  .hdr {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 10px 14px; border-radius: 12px;
    background: var(--surface); border: 1px solid var(--border);
    margin-bottom: 10px; flex-wrap: wrap;
  }
  .brand { display: flex; align-items: center; gap: 10px; }
  .mark {
    width: 32px; height: 32px; border-radius: 9px; display: grid; place-items: center;
    background: linear-gradient(135deg, var(--cyan), var(--blue));
    color: #040710; font-weight: 900; font-size: 15px;
    box-shadow: 0 0 14px rgba(0, 229, 255, 0.35);
  }
  .b-title { font-size: 14px; font-weight: 800; letter-spacing: 0.4px; display: flex; align-items: center; gap: 6px; }
  .b-title span { color: var(--cyan); }
  .b-sub { font-size: 11px; color: var(--muted); }
  .dot {
    width: 7px; height: 7px; border-radius: 50%; background: var(--green);
    display: inline-block; box-shadow: 0 0 8px var(--green);
  }
  .hdr-r { display: flex; align-items: center; gap: 6px; }

  /* Compact 4-stat bar */
  .stats {
    display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px;
    margin-bottom: 10px;
  }
  .st {
    background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
    padding: 9px 10px;
  }
  .st .k { font-size: 10px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.6px; }
  .st .v { font-size: 18px; font-weight: 800; font-family: var(--mono); margin-top: 2px; color: #fff; }
  .st .v.g { color: #34d399; }
  .st .v.c { color: var(--cyan); }
  .st .v.p { color: #fb7185; }
  .st .s { font-size: 10.5px; color: var(--muted); margin-top: 1px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

  /* Segmented Lovable Tabs */
  .seg {
    display: grid; grid-template-columns: repeat(5, 1fr); gap: 4px;
    background: var(--surface); border: 1px solid var(--border);
    padding: 4px; border-radius: 10px; margin-bottom: 10px;
  }
  .seg button {
    border: 0; background: transparent; color: var(--muted); font-weight: 700;
    font-size: 12px; padding: 7px 6px; border-radius: 7px; cursor: pointer; transition: 0.15s;
  }
  .seg button:hover { color: #fff; }
  .seg button.active {
    background: rgba(0, 229, 255, 0.14); color: var(--cyan);
    box-shadow: inset 0 0 0 1px rgba(0, 229, 255, 0.35);
  }
  .pane { display: none; }
  .pane.active { display: block; }

  /* Cards & Compact Inputs */
  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 12px; padding: 12px; margin-bottom: 10px;
  }
  .ch {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    margin-bottom: 10px;
  }
  .ct { font-size: 12.5px; font-weight: 700; color: #fff; display: flex; align-items: center; gap: 6px; }
  .ct small { color: var(--muted); font-weight: 500; font-size: 11px; }

  .row { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 7px; }
  .f label { display: block; font-size: 10px; color: var(--muted); margin-bottom: 3px; text-transform: uppercase; font-weight: 600; }
  .f input, .f select, .f textarea {
    width: 100%; background: #0a0c12; border: 1px solid var(--border); color: #fff;
    border-radius: 8px; padding: 7px 9px; font-size: 12px; outline: none; font-family: var(--sans);
  }
  .f input.m, .f textarea.m { font-family: var(--mono); font-size: 11.5px; }
  .f input:focus, .f select:focus, .f textarea:focus { border-color: var(--cyan); }

  /* Buttons */
  .btn {
    border: 1px solid var(--border); background: var(--surface2); color: var(--text);
    padding: 6px 11px; border-radius: 8px; font-size: 11.5px; font-weight: 700;
    cursor: pointer; display: inline-flex; align-items: center; gap: 5px;
    text-decoration: none; transition: 0.15s;
  }
  .btn:hover { border-color: var(--border-hi); color: #fff; }
  .btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .btn-c { background: linear-gradient(135deg, var(--cyan), var(--blue)); color: #040710; border: 0; }
  .btn-c:hover { filter: brightness(1.08); color: #040710; }
  .btn-g { background: rgba(16, 185, 129, 0.14); border-color: rgba(16, 185, 129, 0.45); color: #34d399; }
  .btn-r { background: rgba(244, 63, 94, 0.14); border-color: rgba(244, 63, 94, 0.45); color: #fb7185; }
  .btn-xs { padding: 4px 8px; font-size: 11px; border-radius: 6px; }

  /* Compact Map Item */
  .map-list { display: flex; flex-direction: column; gap: 8px; }
  .mitem {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 11px; padding: 10px 12px;
  }
  .mitem.live { border-color: rgba(16, 185, 129, 0.55); }
  .mhead { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
  .mname { font-weight: 800; font-size: 13px; color: #fff; }
  .mcode {
    font-family: var(--mono); font-size: 11px; color: var(--cyan);
    background: rgba(0, 229, 255, 0.08); padding: 2px 7px; border-radius: 6px;
    cursor: pointer; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    display: inline-block; margin-top: 4px;
  }
  .pill {
    font-size: 10px; font-weight: 800; padding: 2px 8px; border-radius: 999px;
    text-transform: uppercase; letter-spacing: 0.5px;
  }
  .p-live { background: rgba(16, 185, 129, 0.16); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.45); }
  .p-stop { background: rgba(245, 158, 11, 0.16); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.45); }
  .p-idle { background: rgba(255,255,255,0.05); color: var(--muted); border: 1px solid var(--border); }

  .mchips {
    display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0;
    font-family: var(--mono); font-size: 11px;
  }
  .chip {
    background: #0a0c12; border: 1px solid var(--border); border-radius: 6px;
    padding: 3px 7px; color: var(--muted);
  }
  .chip b { color: #fff; }
  .chip.g b { color: #34d399; }
  .chip.p b { color: #fb7185; }
  .chip.c b { color: var(--cyan); }
  .macts { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }

  /* Upload Bar */
  .drop {
    border: 1px dashed rgba(0, 229, 255, 0.45); border-radius: 10px;
    background: rgba(0, 229, 255, 0.04); padding: 14px; text-align: center;
    cursor: pointer; margin-bottom: 10px;
  }
  .drop:hover, .drop.drag { background: rgba(0, 229, 255, 0.1); }
  .drop b { color: #fff; font-size: 12.5px; }
  .drop div { color: var(--muted); font-size: 11px; margin-top: 2px; }

  /* Compact Table */
  .tw { overflow-x: auto; border: 1px solid var(--border); border-radius: 9px; }
  table { width: 100%; border-collapse: collapse; font-size: 11.5px; }
  th, td { padding: 6px 8px; text-align: left; border-bottom: 1px solid rgba(255,255,255,0.05); }
  th { background: #0a0c12; color: var(--muted); font-size: 10px; text-transform: uppercase; }
  td.m { font-family: var(--mono); }

  /* Compact Terminal */
  .term {
    background: #06080d; border: 1px solid var(--border); border-radius: 9px;
    padding: 8px 10px; height: 220px; overflow-y: auto;
    font-family: var(--mono); font-size: 11px; line-height: 1.5;
  }
  .l-ok { color: #34d399; }
  .l-warn { color: #fbbf24; }
  .l-err { color: #fb7185; }
  .l-info { color: #93c5fd; }

  /* Compact Modal */
  .mbg {
    position: fixed; inset: 0; background: rgba(0,0,0,0.75);
    display: none; align-items: center; justify-content: center; z-index: 40; padding: 12px;
  }
  .mbg.open { display: flex; }
  .mdl {
    width: 100%; max-width: 600px; max-height: 84vh; overflow-y: auto;
    background: var(--surface); border: 1px solid var(--border-hi);
    border-radius: 12px; padding: 14px;
  }
  #toast {
    position: fixed; bottom: 14px; right: 14px; z-index: 99;
    background: #111625; border: 1px solid var(--cyan); color: #fff;
    padding: 8px 12px; border-radius: 8px; font-size: 12px; font-weight: 600;
    display: none;
  }
  @media (max-width: 560px) {
    .stats { grid-template-columns: repeat(2, 1fr); }
  }
</style>
</head>
<body>
<div class="shell">
  <!-- HEADER -->
  <div class="hdr">
    <div class="brand">
      <div class="mark">★</div>
      <div>
        <div class="b-title"><span>STAR</span> OB56 PANEL <span class="pill p-live"><span class="dot"></span> LIVE</span></div>
        <div class="b-sub">__OWNER__ · __TG__ · __YT__</div>
      </div>
    </div>
    <div class="hdr-r">
      <span id="pxPill" class="pill p-live" style="cursor:pointer;" onclick="tab('px', document.getElementById('t-px'))">PX: ...</span>
      <button class="btn btn-g btn-xs" onclick="startAll()">▶ All</button>
      <button class="btn btn-r btn-xs" onclick="stopAll()">■ Stop</button>
    </div>
  </div>

  <!-- 4-STAT BAR -->
  <div class="stats">
    <div class="st">
      <div class="k">Accounts</div>
      <div class="v c" id="sAcc">0</div>
      <div class="s" id="sAccSub">0 free</div>
    </div>
    <div class="st">
      <div class="k">Playing Now</div>
      <div class="v g" id="sPlay">0</div>
      <div class="s" id="sPlaySub">0 maps live</div>
    </div>
    <div class="st">
      <div class="k">Likes Sent</div>
      <div class="v p" id="sLikes">0</div>
      <div class="s" id="sLikesSub">Now: 0</div>
    </div>
    <div class="st">
      <div class="k">Total Joins</div>
      <div class="v" id="sJoins">0</div>
      <div class="s" id="sJoinsSub">Now: 0</div>
    </div>
  </div>

  <!-- SEGMENTED TABS -->
  <div class="seg">
    <button class="active" onclick="tab('maps', this)">Maps</button>
    <button onclick="tab('accs', this)">Accounts</button>
    <button onclick="tab('gen', this)">Gen</button>
    <button id="t-px" onclick="tab('px', this)">Proxy</button>
    <button onclick="tab('logs', this)">Console</button>
  </div>

  <!-- TAB 1: MAPS -->
  <div id="p-maps" class="pane active">
    <div class="card">
      <div class="ch">
        <div class="ct">Add Map <small>Craftland #FREEFIRE... or 6-char BR</small></div>
      </div>
      <div class="row">
        <div class="f"><label>Name</label><input id="mLbl" placeholder="Map 1" /></div>
        <div class="f" style="grid-column: span 2;"><label>Map Code *</label><input id="mCode" class="m" placeholder="#FREEFIRE..." /></div>
        <div class="f"><label>Region</label>
          <select id="mReg">
            <option value="IND">IND</option><option value="BD">BD</option><option value="BR">BR</option>
            <option value="US">US</option><option value="SAC">SAC</option><option value="SG">SG</option>
            <option value="ID">ID</option><option value="TH">TH</option><option value="VN">VN</option>
            <option value="ME">ME</option><option value="PK">PK</option>
          </select>
        </div>
        <div class="f"><label>Bots (0=All)</label><input id="mBots" type="number" min="0" value="0" /></div>
        <div class="f"><label>Time (s)</label><input id="mTime" type="number" min="10" value="150" /></div>
        <div class="f"><label>Delay (s)</label><input id="mDel" type="number" min="0" value="2" /></div>
        <div class="f"><label>Rounds</label><input id="mRnd" type="number" min="1" value="9999" /></div>
      </div>
      <div style="margin-top:9px;display:flex;gap:6px;flex-wrap:wrap;">
        <button class="btn btn-c" onclick="addMap(false)">+ Add Map</button>
        <button class="btn btn-g" onclick="addMap(true)">⚡ Add & Start</button>
      </div>
    </div>
    <div id="mapList" class="map-list"></div>
  </div>

  <!-- TAB 2: ACCOUNTS -->
  <div id="p-accs" class="pane">
    <div class="card">
      <div class="ch">
        <div class="ct">Upload / Add Accounts <small>Zero-duplicate auto-merge</small></div>
        <div style="display:flex;gap:6px;">
          <a class="btn btn-xs" href="/api/accounts/download">⬇ JSON</a>
          <button class="btn btn-r btn-xs" onclick="clearAccs()">Clear All</button>
        </div>
      </div>
      <div id="drop" class="drop" onclick="document.getElementById('fIn').click()">
        <input id="fIn" type="file" accept=".json,.txt" multiple style="display:none" onchange="uploadFiles(this.files)" />
        <b>Click or Drop .JSON / .TXT file</b>
        <div>Duplicate UIDs skip honge · Naye accounts append honge</div>
      </div>
      <div class="f">
        <label>Quick Paste (uid:password per line or JSON)</label>
        <textarea id="pasteIn" class="m" rows="3" placeholder="123456789:PASS123"></textarea>
      </div>
      <div style="margin-top:8px;">
        <button class="btn btn-c" onclick="pasteAccs()">+ Merge Accounts</button>
      </div>
    </div>

    <div class="card">
      <div class="ch">
        <div class="ct">Saved Accounts (<span id="accHdr">0</span>)</div>
        <div style="display:flex;gap:6px;">
          <input id="accQ" placeholder="Search UID / Nick..." style="background:#0a0c12;border:1px solid var(--border);color:#fff;padding:4px 8px;border-radius:6px;font-size:11.5px;width:155px;" oninput="loadAccs(1)" />
          <button class="btn btn-xs" onclick="loadAccs()">↻</button>
        </div>
      </div>
      <div class="tw">
        <table>
          <thead><tr><th>#</th><th>UID</th><th>Nick</th><th>Reg</th><th></th></tr></thead>
          <tbody id="accBody"></tbody>
        </table>
      </div>
      <div id="accPg" style="margin-top:8px;display:flex;gap:6px;align-items:center;font-size:11px;color:var(--muted);"></div>
    </div>
  </div>

  <!-- TAB 3: GENERATOR -->
  <div id="p-gen" class="pane">
    <div class="card">
      <div class="ch">
        <div class="ct">STAR OB56 Guest Generator <small>FAAH + Bio + 7-Step Equip</small></div>
        <span id="genPill" class="pill p-idle">IDLE</span>
      </div>
      <div class="row">
        <div class="f"><label>Region</label>
          <select id="gReg">
            <option value="IND">IND</option><option value="BD">BD</option><option value="BR">BR</option>
            <option value="USA">USA</option><option value="SG">SG</option><option value="ID">ID</option>
            <option value="TH">TH</option><option value="VN">VN</option><option value="ME">ME</option>
            <option value="PK">PK</option><option value="SAC">SAC</option><option value="TW">TW</option>
          </select>
        </div>
        <div class="f"><label>Count</label><input id="gCnt" type="number" min="1" max="500" value="10" /></div>
        <div class="f"><label>Prefix</label><input id="gPfx" value="STAR" /></div>
      </div>
      <div class="f" style="margin-top:7px;">
        <label>In-Game Bio</label>
        <input id="gBio" class="m" value="__BIO__" />
      </div>
      <div style="margin-top:9px;display:flex;gap:6px;">
        <button class="btn btn-g" onclick="startGen()">▶ Generate</button>
        <button class="btn btn-r" onclick="stopGen()">■ Stop</button>
      </div>
      <div id="genTerm" class="term" style="margin-top:9px;height:180px;"></div>
    </div>
  </div>

  <!-- TAB 4: PROXIES -->
  <div id="p-px" class="pane">
    <div class="card">
      <div class="ch">
        <div class="ct">GitHub Proxy Pool <small>1 ID = 1 Device = 1 Proxy (Auto-Rotate)</small></div>
        <span id="pxBadge" class="pill p-live">ON</span>
      </div>
      <div class="f">
        <label>GitHub Raw Proxy URL (saved to proxies.json)</label>
        <input id="pxUrl" class="m" />
      </div>
      <div class="mchips" style="margin-top:9px;">
        <span class="chip c">Total <b id="pTot">0</b></span>
        <span class="chip g">Usable <b id="pUse">0</b></span>
        <span class="chip">Active <b id="pAct">0</b></span>
        <span class="chip p">Cooldown <b id="pBad">0</b></span>
      </div>
      <div style="margin-top:9px;display:flex;gap:6px;flex-wrap:wrap;">
        <button class="btn btn-c" onclick="refreshPx()">↻ Download from GitHub</button>
        <button class="btn" onclick="togglePx()">Toggle Proxy ON/OFF</button>
      </div>
    </div>
  </div>

  <!-- TAB 5: LOGS -->
  <div id="p-logs" class="pane">
    <div class="card">
      <div class="ch">
        <div class="ct">Live Console</div>
        <small style="color:var(--muted);font-size:11px;">Auto-refresh 2s</small>
      </div>
      <div id="gTerm" class="term" style="height:340px;"></div>
    </div>
  </div>
</div>

<!-- INSPECT MODAL -->
<div id="insM" class="mbg" onclick="if(event.target===this) closeM('insM')">
  <div class="mdl">
    <div class="ch">
      <div>
        <div class="ct" id="insT">Map Live</div>
        <div id="insC" style="font-family:var(--mono);font-size:11px;color:var(--cyan);"></div>
      </div>
      <button class="btn btn-xs" onclick="closeM('insM')">✕</button>
    </div>
    <div id="insChips" class="mchips"></div>
    <div class="tw" style="max-height:160px;overflow-y:auto;margin-bottom:9px;">
      <table>
        <thead><tr><th>UID</th><th>Status</th><th>R</th><th>Device</th><th>Proxy</th></tr></thead>
        <tbody id="insBots"></tbody>
      </table>
    </div>
    <div id="insTerm" class="term" style="height:170px;"></div>
  </div>
</div>

<!-- EDIT MODAL -->
<div id="edM" class="mbg" onclick="if(event.target===this) closeM('edM')">
  <div class="mdl" style="max-width:440px;">
    <div class="ch"><div class="ct">Edit Map</div><button class="btn btn-xs" onclick="closeM('edM')">✕</button></div>
    <input type="hidden" id="eId" />
    <div class="row">
      <div class="f" style="grid-column:span 2;"><label>Name</label><input id="eLbl" /></div>
      <div class="f" style="grid-column:span 2;"><label>Map Code</label><input id="eCode" class="m" /></div>
      <div class="f"><label>Region</label><input id="eReg" /></div>
      <div class="f"><label>Bots (0=All)</label><input id="eBots" type="number" min="0" /></div>
      <div class="f"><label>Time (s)</label><input id="eTime" type="number" min="10" /></div>
      <div class="f"><label>Delay (s)</label><input id="eDel" type="number" min="0" /></div>
      <div class="f"><label>Rounds</label><input id="eRnd" type="number" min="1" /></div>
    </div>
    <div style="margin-top:10px;display:flex;justify-content:flex-end;gap:6px;">
      <button class="btn" onclick="closeM('edM')">Cancel</button>
      <button class="btn btn-c" onclick="saveEdit()">Save</button>
    </div>
  </div>
</div>

<div id="toast"></div>

<script>
let ST = null, INS_ID = null, PAGE = 1, PX_URL_SET = false;
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function toast(msg, err=false) {
  const t = $('toast');
  t.textContent = msg;
  t.style.borderColor = err ? '#f43f5e' : '#00e5ff';
  t.style.display = 'block';
  clearTimeout(window._tt);
  window._tt = setTimeout(() => t.style.display = 'none', 2800);
}
function copy(txt) {
  navigator.clipboard?.writeText(txt).then(() => toast('Copied!')).catch(() => {});
}
function closeM(id) { $(id).classList.remove('open'); if (id === 'insM') INS_ID = null; }
function tab(name, btn) {
  document.querySelectorAll('.pane').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.seg button').forEach(b => b.classList.remove('active'));
  $('p-' + name).classList.add('active');
  if (btn) btn.classList.add('active');
  if (name === 'accs') loadAccs(PAGE);
}
async function api(url, opts={}) {
  const r = await fetch(url, opts);
  const d = await r.json().catch(() => ({ok:false, error:'Bad response'}));
  if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status));
  return d;
}

async function poll() {
  try {
    ST = await api('/api/state');
    render(ST);
  } catch (e) {}
}

function render(st) {
  const t = st.totals;
  $('sAcc').textContent = st.accounts_total;
  $('sAccSub').textContent = `${st.accounts_free} free · ${t.assigned_bots} busy`;
  $('accHdr').textContent = st.accounts_total;

  $('sPlay').textContent = t.playing_now;
  $('sPlaySub').textContent = `${t.connecting_now} queue · ${t.maps_running}/${t.maps_total} live`;

  $('sLikes').textContent = t.hist_likes_ok;
  $('sLikesSub').textContent = `Now: ${t.session_likes_ok} OK`;

  $('sJoins').textContent = t.hist_joins;
  $('sJoinsSub').textContent = `Now: ${t.session_joins}`;

  if (st.proxy) {
    const p = st.proxy;
    $('pxPill').className = 'pill ' + (p.enabled ? 'p-live' : 'p-idle');
    $('pxPill').textContent = p.enabled ? `PX: ${p.usable}` : 'PX: OFF';
    $('pxBadge').className = 'pill ' + (p.enabled ? 'p-live' : 'p-idle');
    $('pxBadge').textContent = p.enabled ? 'ON' : 'OFF';
    $('pTot').textContent = p.total;
    $('pUse').textContent = p.usable;
    $('pAct').textContent = p.active;
    $('pBad').textContent = p.bad;
    if (!PX_URL_SET && p.url) { $('pxUrl').value = p.url; PX_URL_SET = true; }
  }

  // Maps
  const ml = $('mapList');
  if (!st.maps.length) {
    ml.innerHTML = '<div class="card" style="text-align:center;color:var(--muted);">No maps added yet.</div>';
  } else {
    ml.innerHTML = st.maps.map(m => {
      const lv = m.live;
      const run = m.status === 'running', stp = m.status === 'stopping';
      const pCls = run ? 'p-live' : (stp ? 'p-stop' : 'p-idle');
      const pTxt = run ? 'LIVE' : (stp ? 'STOPPING' : 'IDLE');
      const playTxt = run ? `${lv.playing_now}/${lv.assigned_bots}` : `0/${m.bot_limit || 'ALL'}`;
      return `
        <div class="mitem ${run ? 'live' : ''}">
          <div class="mhead">
            <div style="min-width:0;flex:1;">
              <div class="mname">${esc(m.label)} <span style="font-size:10px;color:var(--muted);font-weight:600;">[${esc(m.region)}]</span></div>
              <div class="mcode" onclick="copy('${esc(m.map_code)}')" title="Click to copy">${esc(m.map_code)}</div>
            </div>
            <span class="pill ${pCls}">${pTxt}</span>
          </div>
          <div class="mchips">
            <span class="chip g">Playing <b>${playTxt}</b></span>
            <span class="chip">Queue <b>${lv.connecting_now}</b></span>
            <span class="chip p">Likes <b>♥ ${m.hist_likes_ok}</b> (${lv.likes_ok})</span>
            <span class="chip c">Joins <b>${m.hist_joins}</b> (${lv.total_joins})</span>
            <span class="chip">${m.map_time}s · R ${lv.rounds_done}/${m.rounds}</span>
          </div>
          <div class="macts">
            ${run || stp
              ? `<button class="btn btn-r btn-xs" onclick="stopMap('${m.id}')">■ Stop</button>`
              : `<button class="btn btn-g btn-xs" onclick="startMap('${m.id}')">▶ Start</button>`}
            <button class="btn btn-xs" onclick="openIns('${m.id}')">Logs</button>
            <button class="btn btn-xs" onclick="openEd('${m.id}')">Edit</button>
            <button class="btn btn-r btn-xs" onclick="rmMap('${m.id}')">Remove</button>
          </div>
        </div>`;
    }).join('');
  }

  if (INS_ID) {
    const fm = st.maps.find(x => x.id === INS_ID);
    if (fm) renderIns(fm);
  }

  // Generator
  const g = st.generator;
  $('genPill').className = 'pill ' + (g.running ? 'p-live' : 'p-idle');
  $('genPill').textContent = g.running ? `GEN ${g.created}/${g.target}` : 'IDLE';
  $('genTerm').innerHTML = g.logs.map(l =>
    `<div class="${l.msg.includes('[OK') ? 'l-ok' : (l.msg.includes('[ERR') ? 'l-err' : 'l-info')}">[${esc(l.ts)}] ${esc(l.msg)}</div>`
  ).join('') || '<div class="l-info">Ready · STAR OB56 Generator</div>';

  // Global console
  $('gTerm').innerHTML = st.logs.map(l =>
    `<div class="l-${esc(l.level)}">[${esc(l.ts)}] ${esc(l.msg)}</div>`
  ).join('') || '<div class="l-info">STAR Panel Online</div>';
}

function openIns(id) {
  INS_ID = id;
  const fm = ST?.maps?.find(x => x.id === id);
  if (fm) renderIns(fm);
  $('insM').classList.add('open');
}
function renderIns(m) {
  const lv = m.live;
  $('insT').textContent = `${m.label} (${m.status.toUpperCase()})`;
  $('insC').textContent = m.map_code;
  $('insChips').innerHTML = `
    <span class="chip g">Playing <b>${lv.playing_now}/${lv.assigned_bots}</b></span>
    <span class="chip">Queue <b>${lv.connecting_now}</b></span>
    <span class="chip p">Likes <b>♥ ${lv.likes_ok} / ${m.hist_likes_ok}</b></span>
    <span class="chip c">Joins <b>${lv.total_joins} / ${m.hist_joins}</b></span>`;
  $('insBots').innerHTML = lv.bots?.length
    ? lv.bots.map(b => `<tr><td class="m">${esc(b.uid)}</td><td><span class="pill ${b.status==='playing'?'p-live':(b.status==='connecting'?'p-stop':'p-idle')}">${esc(b.status)}</span></td><td class="m">${esc(b.round)}</td><td>${esc(b.device||b.nick||'-')}</td><td class="m">${esc(b.proxy||'-')}</td></tr>`).join('')
    : '<tr><td colspan="5" style="text-align:center;color:var(--muted);">No active bots</td></tr>';
  const t = $('insTerm');
  t.innerHTML = lv.logs?.length
    ? lv.logs.map(l => `<div class="l-${esc(l.level)}">[${esc(l.ts)}] ${esc(l.msg)}</div>`).join('')
    : '<div class="l-info">Start map to see live logs...</div>';
  t.scrollTop = t.scrollHeight;
}

function openEd(id) {
  const m = ST?.maps?.find(x => x.id === id);
  if (!m) return;
  $('eId').value = m.id; $('eLbl').value = m.label; $('eCode').value = m.map_code;
  $('eReg').value = m.region; $('eBots').value = m.bot_limit;
  $('eTime').value = m.map_time; $('eDel').value = m.delay_match; $('eRnd').value = m.rounds;
  $('edM').classList.add('open');
}
async function saveEdit() {
  try {
    await api(`/api/maps/${$('eId').value}/update`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({
        label: $('eLbl').value, map_code: $('eCode').value, region: $('eReg').value,
        bot_limit: +$('eBots').value || 0, map_time: +$('eTime').value || 150,
        delay_match: +$('eDel').value || 0, rounds: +$('eRnd').value || 9999
      })
    });
    closeM('edM'); toast('Updated!'); poll();
  } catch (e) { toast(e.message, true); }
}

async function addMap(autoStart) {
  try {
    const r = await api('/api/maps/add', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({
        label: $('mLbl').value.trim(), map_code: $('mCode').value.trim(),
        region: $('mReg').value, bot_limit: +$('mBots').value || 0,
        map_time: +$('mTime').value || 150, delay_match: +$('mDel').value || 0,
        rounds: +$('mRnd').value || 9999, auto_start: autoStart
      })
    });
    $('mLbl').value = ''; $('mCode').value = '';
    toast(r.warning ? ('Added: ' + r.warning) : (autoStart ? 'Added & Started!' : 'Map Added!'));
    poll();
  } catch (e) { toast(e.message, true); }
}
async function startMap(id) { try { const r = await api(`/api/maps/${id}/start`, {method:'POST'}); toast(`Started (${r.assigned_bots} bots)`); poll(); } catch (e) { toast(e.message, true); } }
async function stopMap(id) { try { await api(`/api/maps/${id}/stop`, {method:'POST'}); toast('Stopping...'); poll(); } catch (e) { toast(e.message, true); } }
async function rmMap(id) { if (!confirm('Remove this map?')) return; try { await api(`/api/maps/${id}/remove`, {method:'POST'}); toast('Removed'); poll(); } catch (e) { toast(e.message, true); } }
async function startAll() { try { const r = await api('/api/maps/start-all', {method:'POST'}); toast(`Started ${r.started} map(s)`); poll(); } catch (e) { toast(e.message, true); } }
async function stopAll() { try { const r = await api('/api/maps/stop-all', {method:'POST'}); toast(`Stopping ${r.stopped} map(s)`); poll(); } catch (e) { toast(e.message, true); } }

async function uploadFiles(files) {
  if (!files?.length) return;
  const fd = new FormData();
  for (const f of files) fd.append('file', f);
  try {
    const r = await api('/api/accounts/upload', {method:'POST', body: fd});
    toast(`+${r.added} added · ${r.duplicates} dupes skipped · Total ${r.total}`);
    $('fIn').value = ''; loadAccs(1); poll();
  } catch (e) { toast(e.message, true); }
}
async function pasteAccs() {
  const text = $('pasteIn').value.trim();
  if (!text) return toast('Paste accounts first', true);
  try {
    const r = await api('/api/accounts/paste', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({text})});
    $('pasteIn').value = '';
    toast(`+${r.added} added · ${r.duplicates} dupes skipped · Total ${r.total}`);
    loadAccs(1); poll();
  } catch (e) { toast(e.message, true); }
}
async function loadAccs(pg) {
  if (pg) PAGE = pg;
  try {
    const r = await api(`/api/accounts?page=${PAGE}&per=30&q=${encodeURIComponent($('accQ').value||'')}`);
    $('accBody').innerHTML = r.accounts.length
      ? r.accounts.map((a, i) => `<tr><td class="m">${(r.page-1)*30+i+1}</td><td class="m" style="color:var(--cyan);cursor:pointer;" onclick="copy('${esc(a.uid)}')">${esc(a.uid)}</td><td>${esc(a.nickname)}</td><td>${esc(a.region)}</td><td><button class="btn btn-r btn-xs" onclick="delAcc('${esc(a.uid)}')">✕</button></td></tr>`).join('')
      : '<tr><td colspan="5" style="text-align:center;color:var(--muted);">No accounts</td></tr>';
    $('accPg').innerHTML = `
      <button class="btn btn-xs" ${r.page<=1?'disabled':''} onclick="loadAccs(${r.page-1})">◀</button>
      <span>${r.page}/${r.pages} (${r.filtered} shown)</span>
      <button class="btn btn-xs" ${r.page>=r.pages?'disabled':''} onclick="loadAccs(${r.page+1})">▶</button>`;
  } catch (e) {}
}
async function delAcc(uid) {
  try { await api('/api/accounts/delete', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({uids:[uid]})}); loadAccs(PAGE); poll(); } catch (e) { toast(e.message, true); }
}
async function clearAccs() {
  if (!confirm('Delete ALL accounts?')) return;
  try { const r = await api('/api/accounts/delete', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({all:true})}); toast(`Deleted ${r.removed}`); loadAccs(1); poll(); } catch (e) { toast(e.message, true); }
}
async function startGen() {
  try {
    await api('/api/accounts/generate', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({region: $('gReg').value, count: +$('gCnt').value || 5, prefix: $('gPfx').value.trim() || 'STAR', bio: $('gBio').value.trim()})
    });
    toast('Generator started!'); poll();
  } catch (e) { toast(e.message, true); }
}
async function stopGen() { await api('/api/accounts/generate/stop', {method:'POST'}); toast('Stopping generator...'); }
async function refreshPx() {
  toast('Downloading GitHub proxies...');
  try {
    const r = await api('/api/proxies/refresh', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({url: $('pxUrl').value.trim()})
    });
    toast(`Loaded ${r.count} proxies!`); poll();
  } catch (e) { toast(e.message, true); }
}
async function togglePx() {
  const next = !(ST?.proxy?.enabled);
  try {
    await api('/api/proxies/toggle', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({enabled: next})
    });
    toast('Proxy ' + (next ? 'ON' : 'OFF')); poll();
  } catch (e) { toast(e.message, true); }
}

const dz = $('drop');
dz.addEventListener('dragover', e => { e.preventDefault(); dz.classList.add('drag'); });
dz.addEventListener('dragleave', () => dz.classList.remove('drag'));
dz.addEventListener('drop', e => { e.preventDefault(); dz.classList.remove('drag'); if (e.dataTransfer.files?.length) uploadFiles(e.dataTransfer.files); });

poll();
setInterval(poll, 2000);
</script>
</body>
</html>
"""

HTML_UI = (
    HTML_UI
    .replace("__OWNER__", OWNER_HANDLE)
    .replace("__TG__", TG_CHANNEL)
    .replace("__YT__", YT_HANDLE)
    .replace("__BIO__", DEFAULT_BIO)
)


@app.get("/")
def index():
    return Response(HTML_UI, mimetype="text/html; charset=utf-8")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    _glog("ok", f"STAR OB56 Cloud Panel listening on http://0.0.0.0:{port}")
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
