#!/usr/bin/env python3
"""STAR NEON WEB CONSOLE — Railway-Ready Single-Folder Flask App.

Features:
  - Multi-map add / edit / start / stop / remove (concurrent background runners)
  - Live per-map tracking: playing now, connecting, total joins, likes OK/fail, rounds, logs
  - Accounts upload (.json / .txt) & bulk paste with strict zero-duplicate append
  - Built-in Guest Account Generator (star_gen) with live logs
  - Auto-downloaded Proxy Pool (proxi.txt -> proxies.json): 1 ID = 1 Device = 1 Proxy per play
  - Guild Join tool
  - Zero subfolders (HTML/CSS/JS embedded directly in app.py)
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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

# Keep Railway stdout clean (disable per-packet UDP spam; important logs stay in Web UI)
os.environ.setdefault("STAR_PKT_LOGS", "0")

from flask import Flask, Response, jsonify, request, send_file

import console_compat
import engine
import protocol
import proxy_manager as pm
try:
    import star_gen
except ImportError:
    import xnf_gen as star_gen

DATA_DIR = Path(os.environ.get("STAR_DATA_DIR") or str(BASE_DIR)).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)

ACCOUNTS_FILE = DATA_DIR / "accounts.json"
MAPS_FILE = DATA_DIR / "maps.json"

DEFAULT_MAP_CODE = "#FREEFIREB2E671A134D5CF0931B890B51889C3C4Q335"
TELEGRAM_1 = "@STAR_GMR"
TELEGRAM_2 = "@STAR_METHODE"
TELEGRAM_YT = "@PVT_STAR"
OWNER_NAME = "@STAR_GMR"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB upload limit

_FILE_LOCK = threading.RLock()
_STATE_LOCK = threading.RLock()
_GLOBAL_LOGS: deque = deque(maxlen=250)


def _glog(level: str, msg: str) -> None:
    entry = {
        "ts": time.strftime("%H:%M:%S"),
        "level": level,
        "msg": str(msg),
    }
    with _STATE_LOCK:
        _GLOBAL_LOGS.append(entry)
    print(f"[{entry['ts']}] [{level.upper()}] {msg}", flush=True)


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
#  Accounts Store (Zero-Duplicate Merge / Upload / Delete)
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
            data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8-sig"))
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
            if not clean.get("region"):
                clean["region"] = "IND"
            out.append(clean)
        return out


def parse_accounts_blob(raw_text: str, filename: str = "") -> Tuple[List[Dict[str, Any]], int]:
    """Parse JSON or TXT (uid:pass / uid|pass / uid,pass / uid pass) into normalized records."""
    text = (raw_text or "").strip()
    if not text:
        return [], 0

    parsed: List[Dict[str, Any]] = []
    invalid = 0

    # Try JSON first if filename ends with .json or text starts with [ or {
    looks_json = filename.lower().endswith(".json") or text.startswith("[") or text.startswith("{")
    if looks_json:
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                if "accounts" in obj and isinstance(obj["accounts"], list):
                    items = obj["accounts"]
                elif _extract_uid_pwd(obj)[0]:
                    items = [obj]
                else:
                    items = []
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
                    sub_p, sub_inv = parse_accounts_blob(item, filename="inline.txt")
                    parsed.extend(sub_p)
                    invalid += sub_inv
                else:
                    invalid += 1
            return parsed, invalid
        except Exception:
            if filename.lower().endswith(".json"):
                raise ValueError("Invalid JSON file format")

    # Fallback: line-by-line text parser (uid:pass, uid|pass, uid,pass, uid pass)
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Handle optional region as 3rd token: uid:pass:IND
        parts = [p.strip() for p in re.split(r"[:|,\t]+", line) if p.strip()]
        if len(parts) < 2 and " " in line:
            parts = [p.strip() for p in line.split() if p.strip()]
        if len(parts) >= 2 and parts[0] and parts[1]:
            rec = {
                "uid": parts[0],
                "password": parts[1],
                "region": (parts[2].upper() if len(parts) >= 3 and len(parts[2]) <= 6 else "IND"),
                "nickname": parts[3] if len(parts) >= 4 else "",
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            parsed.append(rec)
        else:
            invalid += 1
    return parsed, invalid


def merge_accounts_unique(incoming: List[Dict[str, Any]], invalid_count: int = 0) -> Dict[str, int]:
    """Append only unique UIDs to accounts.json; existing accounts stay untouched."""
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
        return {
            "added": added,
            "duplicates": duplicates,
            "invalid": invalid_count,
            "total": len(existing),
        }


def delete_accounts_by_uids(uids: List[str], delete_all: bool = False) -> Dict[str, int]:
    with _FILE_LOCK:
        existing = load_accounts_list()
        if delete_all:
            removed = len(existing)
            _atomic_write_json(ACCOUNTS_FILE, [])
            return {"removed": removed, "total": 0}
        drop = {str(u).strip() for u in uids if str(u).strip()}
        keep = [a for a in existing if str(a["uid"]).strip() not in drop]
        removed = len(existing) - len(keep)
        _atomic_write_json(ACCOUNTS_FILE, keep)
        return {"removed": removed, "total": len(keep)}


# ═══════════════════════════════════════════════════════════════════════
#  Multi-Map Manager (Concurrent Per-Map Runners + Persisted maps.json)
# ═══════════════════════════════════════════════════════════════════════
class MapManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._maps: Dict[str, Dict[str, Any]] = {}
        self._runs: Dict[str, Dict[str, Any]] = {}  # map_id -> runtime handles
        self._load_maps()

    def _load_maps(self) -> None:
        with self._lock:
            if MAPS_FILE.exists():
                try:
                    raw = json.loads(MAPS_FILE.read_text(encoding="utf-8"))
                    if isinstance(raw, list):
                        for item in raw:
                            if isinstance(item, dict) and item.get("id") and item.get("map_code"):
                                self._maps[str(item["id"])] = self._normalize_map_cfg(item)
                except Exception:
                    pass
            if not self._maps:
                # Seed one default map so UI is ready right away
                mid = uuid.uuid4().hex[:8]
                self._maps[mid] = self._normalize_map_cfg({
                    "id": mid,
                    "label": "MAIN CRAFTLAND MAP",
                    "map_code": DEFAULT_MAP_CODE,
                    "map_time": 150.0,
                    "delay_match": 5.0,
                    "rounds": 9999,
                    "bot_limit": 0,
                })
                self._save_maps()

    def _normalize_map_cfg(self, item: dict) -> dict:
        return {
            "id": str(item.get("id") or uuid.uuid4().hex[:8]),
            "label": str(item.get("label") or "").strip() or "CRAFTLAND MAP",
            "map_code": str(item.get("map_code") or "").strip(),
            "map_time": max(1.0, float(item.get("map_time", 150.0))),
            "delay_match": max(0.0, float(item.get("delay_match", 5.0))),
            "rounds": max(1, int(item.get("rounds", 9999))),
            "bot_limit": max(0, int(item.get("bot_limit", 0))),  # 0 = all free accounts
            "created_at": str(item.get("created_at") or time.strftime("%Y-%m-%d %H:%M:%S")),
            "hist_joins": int(item.get("hist_joins", 0)),
            "hist_likes_ok": int(item.get("hist_likes_ok", 0)),
            "hist_likes_fail": int(item.get("hist_likes_fail", 0)),
            "hist_rounds": int(item.get("hist_rounds", 0)),
        }

    def _save_maps(self) -> None:
        with self._lock:
            _atomic_write_json(MAPS_FILE, list(self._maps.values()))

    def add_map(self, data: dict) -> dict:
        code = str(data.get("map_code") or "").strip()
        if not code:
            raise ValueError("Map code required hai")
        engine.parse_map_code(code)  # raises ValueError if invalid format

        label = str(data.get("label") or "").strip()
        if not label:
            label = f"MAP #{len(self._maps) + 1}"

        cfg = self._normalize_map_cfg({
            "id": uuid.uuid4().hex[:8],
            "label": label,
            "map_code": code,
            "map_time": float(data.get("map_time", 150) or 150),
            "delay_match": float(data.get("delay_match", 5) or 0),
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
            if "map_code" in data and str(data["map_code"]).strip():
                code = str(data["map_code"]).strip()
                engine.parse_map_code(code)
                cfg["map_code"] = code
            if "label" in data and str(data["label"]).strip():
                cfg["label"] = str(data["label"]).strip()
            if "map_time" in data:
                cfg["map_time"] = max(1.0, float(data["map_time"]))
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
            cur_run = self._runs.get(map_id)
            if cur_run and cur_run["status"] in ("running", "stopping"):
                raise RuntimeError("Ye map pehle se chal raha hai")

            cfg = dict(self._maps[map_id])
            all_accounts = load_accounts_list()
            if not all_accounts:
                raise RuntimeError("Koi account nahi mila — pehle accounts upload ya generate karo")

            busy = self._busy_uids_locked()
            free_accounts = [a for a in all_accounts if str(a["uid"]) not in busy]
            if not free_accounts:
                raise RuntimeError(f"Saare {len(all_accounts)} accounts dusre maps me busy hain")

            limit = int(cfg.get("bot_limit") or 0)
            chosen = free_accounts[:limit] if limit > 0 else free_accounts
            chosen_uids = {str(a["uid"]) for a in chosen}

            stop_evt = threading.Event()
            tracker = engine.MapTracker(map_id=map_id, map_code=cfg["map_code"], label=cfg["label"])
            tracker.assigned_bots = len(chosen)

            def _on_stat(ev_type: str, mid: str):
                with self._lock:
                    m = self._maps.get(mid)
                    if not m:
                        return
                    if ev_type == "join":
                        m["hist_joins"] = int(m.get("hist_joins", 0)) + 1
                    elif ev_type == "like_ok":
                        m["hist_likes_ok"] = int(m.get("hist_likes_ok", 0)) + 1
                    elif ev_type == "like_fail":
                        m["hist_likes_fail"] = int(m.get("hist_likes_fail", 0)) + 1
                    elif ev_type == "round":
                        m["hist_rounds"] = int(m.get("hist_rounds", 0)) + 1
                    self._save_maps()

            tracker.on_stat_change = _on_stat

            run_info = {
                "status": "running",
                "stop_evt": stop_evt,
                "tracker": tracker,
                "assigned_uids": chosen_uids,
                "started_at": time.time(),
                "thread": None,
            }
            self._runs[map_id] = run_info

            def _runner():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    loop.run_until_complete(
                        engine.main_async(
                            chosen,
                            cfg["map_code"],
                            rejoin_delay=cfg["delay_match"],
                            max_matches=len(chosen),
                            lifetime=cfg["map_time"],
                            rounds=cfg["rounds"],
                            tracker=tracker,
                            external_stop=stop_evt,
                            use_hidden_split=False,
                        )
                    )
                except Exception as exc:
                    tracker.log("err", f"Runner error: {type(exc).__name__}: {exc}")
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
                    _glog("info", f"Map stopped: {cfg['label']} (Joins={tracker.total_joins}, Likes={tracker.likes_ok})")

            th = threading.Thread(target=_runner, name=f"MapRunner-{map_id}", daemon=True)
            run_info["thread"] = th
            th.start()

        _glog("ok", f"Map started: {cfg['label']} with {len(chosen)} bot(s)")
        return {"started": True, "assigned_bots": len(chosen)}

    def stop_map(self, map_id: str) -> dict:
        with self._lock:
            run = self._runs.get(map_id)
            if not run or run["status"] == "idle":
                return {"stopped": True, "was_running": False}
            run["status"] = "stopping"
            run["stop_evt"].set()
            lbl = self._maps.get(map_id, {}).get("label", map_id)
        _glog("warn", f"Stopping map: {lbl} ...")
        return {"stopped": True, "was_running": True}

    def remove_map(self, map_id: str) -> dict:
        with self._lock:
            if map_id not in self._maps:
                raise KeyError("Map not found")
            run = self._runs.get(map_id)
            if run and run["status"] in ("running", "stopping"):
                run["status"] = "stopping"
                run["stop_evt"].set()
            removed = self._maps.pop(map_id)
            self._save_maps()
        _glog("warn", f"Map removed: {removed['label']}")
        return {"removed": True, "id": map_id}

    def start_all(self) -> dict:
        started = 0
        errors = []
        with self._lock:
            ids = list(self._maps.keys())
        for mid in ids:
            try:
                self.start_map(mid)
                started += 1
            except Exception as e:
                errors.append(f"{mid}: {e}")
        return {"started": started, "errors": errors}

    def stop_all(self) -> dict:
        stopped = 0
        with self._lock:
            ids = list(self._runs.keys())
        for mid in ids:
            res = self.stop_map(mid)
            if res.get("was_running"):
                stopped += 1
        return {"stopped": stopped}

    def snapshot_all(self) -> Tuple[List[dict], dict]:
        with self._lock:
            busy_uids = self._busy_uids_locked()
            maps_out = []
            totals = {
                "maps_total": len(self._maps),
                "maps_running": 0,
                "playing_now": 0,
                "connecting_now": 0,
                "assigned_bots": len(busy_uids),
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
                tracker = run["tracker"] if run else None
                live = tracker.snapshot() if tracker else {
                    "assigned_bots": 0,
                    "playing_now": 0,
                    "connecting_now": 0,
                    "total_joins": 0,
                    "likes_ok": 0,
                    "likes_fail": 0,
                    "rounds_done": 0,
                    "errors": 0,
                    "uptime_sec": 0,
                    "bots": [],
                    "logs": [],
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

                maps_out.append({
                    **cfg,
                    "status": status,
                    "live": live,
                })
            return maps_out, totals


MAP_MGR = MapManager()


# ═══════════════════════════════════════════════════════════════════════
#  Background Guest Generator & Guild Join Managers
# ═══════════════════════════════════════════════════════════════════════
_GEN_STATE: Dict[str, Any] = {
    "running": False,
    "region": "IND",
    "target": 0,
    "created": 0,
    "stop_evt": None,
    "logs": deque(maxlen=120),
}

_GUILD_STATE: Dict[str, Any] = {
    "running": False,
    "clan_id": "",
    "total": 0,
    "ok": 0,
    "fail": 0,
    "logs": deque(maxlen=120),
}


def _start_guest_gen(count: int, region: str, prefix: str = "STAR") -> dict:
    with _STATE_LOCK:
        if _GEN_STATE["running"]:
            raise RuntimeError("Generator pehle se chal raha hai")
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
            _glog("info", f"Guest Generator started: {count} acc(s) · {region}")
            res = star_gen.generate_batch(
                count=count,
                region=region,
                workers=max(1, int(getattr(star_gen, "WORKER_COUNT", 4) or 4)),
                stop_evt=stop_evt,
                prefix=prefix or "STAR",
                active_mode=True,
                bio_text=console_compat.DEFAULT_BIO,
                output_filename=str(ACCOUNTS_FILE),
                callback=_cb,
            )
            with _STATE_LOCK:
                _GEN_STATE["created"] = len(res)
            _glog("ok", f"Guest Generator done: {len(res)}/{count} created")
        except Exception as e:
            _cb(f"[ERR] {e}")
            _glog("err", f"Guest Generator error: {e}")
        finally:
            with _STATE_LOCK:
                _GEN_STATE["running"] = False

    threading.Thread(target=_worker, name="WebGuestGen", daemon=True).start()
    return {"started": True, "count": count, "region": region}


def _start_guild_join(clan_id: str) -> dict:
    if not str(clan_id).isdigit():
        raise ValueError("Guild ID sirf digits hona chahiye")
    accounts = load_accounts_list()
    if not accounts:
        raise RuntimeError("Koi account nahi mila")
    with _STATE_LOCK:
        if _GUILD_STATE["running"]:
            raise RuntimeError("Guild join pehle se chal raha hai")
        _GUILD_STATE.update({
            "running": True,
            "clan_id": str(clan_id),
            "total": len(accounts),
            "ok": 0,
            "fail": 0,
        })
        _GUILD_STATE["logs"].clear()

    def _log_g(msg: str):
        with _STATE_LOCK:
            _GUILD_STATE["logs"].append({"ts": time.strftime("%H:%M:%S"), "msg": msg})

    def _worker():
        try:
            if pm.USE_PROXIES:
                pm.load_proxies(log_fn=_log_g)
            _glog("info", f"Guild Join started: {len(accounts)} accounts -> clan {clan_id}")

            def _one(item):
                i, acc = item
                uid = str(acc["uid"])
                pwd = str(acc["password"])
                reg = str(acc.get("region") or "IND").upper()
                tag = f"[{i}/{len(accounts)}·{uid}]"
                dev = pm.generate_device_profile(uid, reg)
                px = pm.acquire_proxy(uid) if pm.USE_PROXIES else None
                try:
                    s = protocol.login(uid, pwd, region=reg, proxy=px, device=dev)
                    active_px = s.get("proxy") or px
                    code, txt = console_compat.send_clan_join(s["jwt"], clan_id, reg, proxy=active_px)
                    if code == 200:
                        with _STATE_LOCK:
                            _GUILD_STATE["ok"] += 1
                        _log_g(f"[OK] {tag} ♥ sent ({dev['model']} · {pm.mask_proxy(active_px)})")
                    else:
                        with _STATE_LOCK:
                            _GUILD_STATE["fail"] += 1
                        _log_g(f"[ERR] {tag} HTTP {code}: {str(txt)[:80]}")
                except Exception as e:
                    with _STATE_LOCK:
                        _GUILD_STATE["fail"] += 1
                    _log_g(f"[ERR] {tag} {str(e)[:100]}")
                finally:
                    pm.release_proxy(uid)

            with ThreadPoolExecutor(max_workers=max(1, min(8, len(accounts)))) as ex:
                list(ex.map(_one, list(enumerate(accounts, 1))))
            _glog("ok", f"Guild Join done: OK {_GUILD_STATE['ok']} · FAIL {_GUILD_STATE['fail']}")
        finally:
            with _STATE_LOCK:
                _GUILD_STATE["running"] = False

    threading.Thread(target=_worker, name="WebGuildJoin", daemon=True).start()
    return {"started": True, "total": len(accounts), "clan_id": str(clan_id)}


# ═══════════════════════════════════════════════════════════════════════
#  Background Proxy Warm-Up on Boot (Non-blocking for fast Railway healthcheck)
# ═══════════════════════════════════════════════════════════════════════
def _warmup_proxies():
    if pm.USE_PROXIES:
        try:
            pm.load_proxies(log_fn=lambda m: _glog("info", m))
        except Exception as e:
            _glog("warn", f"Initial proxy warmup note: {e}")


threading.Thread(target=_warmup_proxies, name="ProxyWarmup", daemon=True).start()


# ═══════════════════════════════════════════════════════════════════════
#  API Routes (All in Same Root — Zero Subfolders)
# ═══════════════════════════════════════════════════════════════════════
@app.get("/health")
def health():
    return jsonify({"ok": True, "service": "STAR NEON CONSOLE", "ts": int(time.time())})


@app.get("/api/state")
def api_state():
    accounts = load_accounts_list()
    maps_list, totals = MAP_MGR.snapshot_all()
    pstats = pm.proxy_stats()
    with _STATE_LOCK:
        gen_snap = {
            "running": _GEN_STATE["running"],
            "region": _GEN_STATE["region"],
            "target": _GEN_STATE["target"],
            "created": _GEN_STATE["created"],
            "logs": list(_GEN_STATE["logs"])[-60:],
        }
        guild_snap = {
            "running": _GUILD_STATE["running"],
            "clan_id": _GUILD_STATE["clan_id"],
            "total": _GUILD_STATE["total"],
            "ok": _GUILD_STATE["ok"],
            "fail": _GUILD_STATE["fail"],
            "logs": list(_GUILD_STATE["logs"])[-60:],
        }
        glogs = list(_GLOBAL_LOGS)[-100:]

    return jsonify({
        "ok": True,
        "accounts_total": len(accounts),
        "accounts_free": max(0, len(accounts) - totals["assigned_bots"]),
        "totals": totals,
        "maps": maps_list,
        "proxy": {
            **pstats,
            "enabled": pm.USE_PROXIES,
            "url": pm.PROXY_LIST_URL,
            "has_socks": pm.HAS_SOCKS,
        },
        "generator": gen_snap,
        "guild": guild_snap,
        "logs": glogs,
        "regions": getattr(star_gen, "ALL_SERVERS", ["IND", "BD", "BR", "USA", "SG", "ID", "TH", "VN", "ME", "PK"]),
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
        cfg = MAP_MGR.update_map(map_id, data)
        return jsonify({"ok": True, "map": cfg})
    except KeyError:
        return jsonify({"ok": False, "error": "Map not found"}), 404
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/maps/<map_id>/start")
def api_maps_start(map_id: str):
    try:
        res = MAP_MGR.start_map(map_id)
        return jsonify({"ok": True, **res})
    except KeyError:
        return jsonify({"ok": False, "error": "Map not found"}), 404
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/maps/<map_id>/stop")
def api_maps_stop(map_id: str):
    res = MAP_MGR.stop_map(map_id)
    return jsonify({"ok": True, **res})


@app.post("/api/maps/<map_id>/remove")
def api_maps_remove(map_id: str):
    try:
        res = MAP_MGR.remove_map(map_id)
        return jsonify({"ok": True, **res})
    except KeyError:
        return jsonify({"ok": False, "error": "Map not found"}), 404


@app.post("/api/maps/start-all")
def api_maps_start_all():
    res = MAP_MGR.start_all()
    return jsonify({"ok": True, **res})


@app.post("/api/maps/stop-all")
def api_maps_stop_all():
    res = MAP_MGR.stop_all()
    return jsonify({"ok": True, **res})


@app.get("/api/accounts")
def api_accounts_list():
    q = (request.args.get("q") or "").strip().lower()
    page = max(1, int(request.args.get("page", 1) or 1))
    per = max(10, min(200, int(request.args.get("per", 50) or 50)))
    all_acc = load_accounts_list()
    if q:
        filtered = [
            a for a in all_acc
            if q in str(a.get("uid", "")).lower()
            or q in str(a.get("nickname") or a.get("name") or a.get("ingame_name") or "").lower()
            or q in str(a.get("region", "")).lower()
        ]
    else:
        filtered = all_acc
    total = len(filtered)
    start = (page - 1) * per
    slice_items = filtered[start:start + per]
    rows = []
    for a in slice_items:
        rows.append({
            "uid": a.get("uid", ""),
            "nickname": a.get("nickname") or a.get("ingame_name") or a.get("name") or "-",
            "region": a.get("region") or "IND",
            "account_id": a.get("account_id") or a.get("ingame_uid") or "-",
            "created_at": a.get("created_at") or "-",
        })
    return jsonify({
        "ok": True,
        "total": len(all_acc),
        "filtered": total,
        "page": page,
        "pages": max(1, (total + per - 1) // per),
        "accounts": rows,
    })


@app.post("/api/accounts/upload")
def api_accounts_upload():
    files = request.files.getlist("file")
    if not files:
        return jsonify({"ok": False, "error": "Koi file select nahi ki gayi"}), 400
    all_incoming: List[Dict[str, Any]] = []
    total_invalid = 0
    try:
        for f in files:
            raw_bytes = f.read()
            text = raw_bytes.decode("utf-8-sig", errors="replace")
            parsed, inv = parse_accounts_blob(text, filename=f.filename or "")
            all_incoming.extend(parsed)
            total_invalid += inv
        stats = merge_accounts_unique(all_incoming, invalid_count=total_invalid)
        _glog(
            "ok",
            f"Accounts upload: +{stats['added']} added, {stats['duplicates']} duplicates skipped, "
            f"{stats['invalid']} invalid · Total={stats['total']}",
        )
        return jsonify({"ok": True, **stats})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/accounts/paste")
def api_accounts_paste():
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "Account text ya JSON paste karo"}), 400
    try:
        parsed, inv = parse_accounts_blob(text, filename="")
        stats = merge_accounts_unique(parsed, invalid_count=inv)
        _glog(
            "ok",
            f"Accounts paste: +{stats['added']} added, {stats['duplicates']} duplicates skipped · Total={stats['total']}",
        )
        return jsonify({"ok": True, **stats})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/accounts/delete")
def api_accounts_delete():
    data = request.get_json(silent=True) or {}
    delete_all = bool(data.get("all"))
    uids = data.get("uids") or []
    res = delete_accounts_by_uids(uids, delete_all=delete_all)
    _glog("warn", f"Accounts deleted: {res['removed']} removed · Remaining={res['total']}")
    return jsonify({"ok": True, **res})


@app.get("/api/accounts/download")
def api_accounts_download():
    accounts = load_accounts_list()
    buf = io.BytesIO(json.dumps(accounts, indent=2, ensure_ascii=False).encode("utf-8"))
    buf.seek(0)
    return send_file(buf, mimetype="application/json", as_attachment=True, download_name="accounts.json")


@app.post("/api/accounts/generate")
def api_accounts_generate():
    data = request.get_json(silent=True) or {}
    count = max(1, min(500, int(data.get("count", 5) or 5)))
    region = str(data.get("region") or "IND").upper().strip() or "IND"
    prefix = str(data.get("prefix") or "STAR").strip() or "STAR"
    try:
        res = _start_guest_gen(count=count, region=region, prefix=prefix)
        return jsonify({"ok": True, **res})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/accounts/generate/stop")
def api_accounts_generate_stop():
    with _STATE_LOCK:
        evt = _GEN_STATE.get("stop_evt")
        if evt is not None:
            evt.set()
    _glog("warn", "Guest Generator stop requested")
    return jsonify({"ok": True})


@app.post("/api/proxies/refresh")
def api_proxies_refresh():
    data = request.get_json(silent=True) or {}
    new_url = str(data.get("url") or "").strip()
    if new_url:
        pm.set_proxy_url(new_url)
        star_gen.Config.PROXY_LIST_URL = pm.PROXY_LIST_URL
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
    star_gen.Config.USE_PROXIES = enabled
    _glog("info", f"Proxy Mode {'ENABLED' if enabled else 'DISABLED'}")
    return jsonify({"ok": True, "enabled": enabled})


@app.post("/api/guild/join")
def api_guild_join():
    data = request.get_json(silent=True) or {}
    clan_id = str(data.get("clan_id") or "").strip()
    try:
        res = _start_guild_join(clan_id)
        return jsonify({"ok": True, **res})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


# ═══════════════════════════════════════════════════════════════════════
#  Embedded Dark Cyber Neon-Blue Web UI (Zero Subfolders)
# ═══════════════════════════════════════════════════════════════════════
HTML_UI = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>STAR · NEON CLOUD CONSOLE</title>
<style>
  :root {
    --bg: #040710;
    --bg2: #080f1e;
    --card: rgba(10, 18, 36, 0.86);
    --card-border: rgba(0, 229, 255, 0.22);
    --cyan: #00e5ff;
    --blue: #3b82f6;
    --indigo: #6366f1;
    --emerald: #10b981;
    --amber: #f59e0b;
    --rose: #f43f5e;
    --text: #e6f1ff;
    --muted: #8499b8;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: system-ui, -apple-system, Segoe UI, Roboto, Inter, sans-serif;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: var(--sans);
    background:
      radial-gradient(circle at 15% 0%, rgba(0, 229, 255, 0.13), transparent 42%),
      radial-gradient(circle at 85% 15%, rgba(59, 130, 246, 0.14), transparent 45%),
      linear-gradient(180deg, #03060e 0%, #060b18 100%);
    color: var(--text);
    min-height: 100vh;
    overflow-x: hidden;
  }
  body::before {
    content: "";
    position: fixed; inset: 0; pointer-events: none; z-index: 0;
    background-image:
      linear-gradient(rgba(0, 229, 255, 0.035) 1px, transparent 1px),
      linear-gradient(90deg, rgba(0, 229, 255, 0.035) 1px, transparent 1px);
    background-size: 36px 36px;
  }
  .wrap { position: relative; z-index: 1; max-width: 1280px; margin: 0 auto; padding: 18px 16px 60px; }

  /* Header */
  .topbar {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; padding: 14px 18px; border-radius: 16px;
    background: var(--card); border: 1px solid var(--card-border);
    box-shadow: 0 0 30px rgba(0, 229, 255, 0.08);
    backdrop-filter: blur(12px); margin-bottom: 18px;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .logo-badge {
    width: 44px; height: 44px; border-radius: 12px;
    display: grid; place-items: center; font-weight: 900; font-size: 18px;
    background: linear-gradient(135deg, #00e5ff, #2563eb);
    color: #020617; box-shadow: 0 0 18px rgba(0, 229, 255, 0.45);
    letter-spacing: 1px;
  }
  .brand h1 { font-size: 19px; font-weight: 800; letter-spacing: 1.2px; color: #fff; }
  .brand h1 span { color: var(--cyan); }
  .brand-sub { font-size: 12px; color: var(--muted); display: flex; gap: 10px; flex-wrap: wrap; margin-top: 2px; }
  .live-dot {
    display: inline-block; width: 8px; height: 8px; border-radius: 50%;
    background: var(--emerald); box-shadow: 0 0 10px var(--emerald); margin-right: 5px;
    animation: pulse 1.6s infinite;
  }
  @keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.35; } }
  .top-pills { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .pill {
    font-size: 12px; font-weight: 600; padding: 6px 11px; border-radius: 999px;
    background: rgba(59, 130, 246, 0.12); border: 1px solid rgba(0, 229, 255, 0.28);
    color: var(--cyan); text-decoration: none;
  }
  .pill.green { background: rgba(16, 185, 129, 0.14); border-color: rgba(16, 185, 129, 0.4); color: #34d399; }
  .pill.rose { background: rgba(244, 63, 94, 0.14); border-color: rgba(244, 63, 94, 0.4); color: #fb7185; }

  /* KPI Grid */
  .kpi-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr));
    gap: 12px; margin-bottom: 18px;
  }
  .kpi {
    background: var(--card); border: 1px solid var(--card-border); border-radius: 14px;
    padding: 14px 16px; position: relative; overflow: hidden;
  }
  .kpi::after {
    content: ""; position: absolute; left: 0; top: 0; width: 3px; height: 100%;
    background: linear-gradient(180deg, var(--cyan), var(--blue));
  }
  .kpi.green::after { background: linear-gradient(180deg, #34d399, #059669); }
  .kpi.amber::after { background: linear-gradient(180deg, #fbbf24, #d97706); }
  .kpi.rose::after { background: linear-gradient(180deg, #fb7185, #e11d48); }
  .kpi-lbl { font-size: 11px; text-transform: uppercase; letter-spacing: 0.9px; color: var(--muted); }
  .kpi-val { font-size: 26px; font-weight: 800; margin-top: 4px; color: #fff; font-family: var(--mono); }
  .kpi-sub { font-size: 11.5px; color: var(--muted); margin-top: 3px; }

  /* Tabs */
  .tabs { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; }
  .tab-btn {
    border: 1px solid rgba(59, 130, 246, 0.3); background: rgba(10, 18, 36, 0.75);
    color: var(--muted); padding: 9px 16px; border-radius: 10px; font-weight: 700;
    font-size: 13px; cursor: pointer; transition: 0.18s;
  }
  .tab-btn:hover { color: #fff; border-color: var(--cyan); }
  .tab-btn.active {
    background: linear-gradient(135deg, rgba(0, 229, 255, 0.2), rgba(59, 130, 246, 0.26));
    border-color: var(--cyan); color: #fff; box-shadow: 0 0 16px rgba(0, 229, 255, 0.2);
  }
  .pane { display: none; }
  .pane.active { display: block; }

  /* Cards & Forms */
  .card {
    background: var(--card); border: 1px solid var(--card-border);
    border-radius: 15px; padding: 16px; margin-bottom: 16px;
    backdrop-filter: blur(10px);
  }
  .card-head {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 10px; margin-bottom: 14px; padding-bottom: 10px;
    border-bottom: 1px solid rgba(255,255,255,0.07);
  }
  .card-title { font-size: 15px; font-weight: 800; letter-spacing: 0.5px; color: var(--cyan); }
  .form-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px;
  }
  .field label { display: block; font-size: 11px; color: var(--muted); margin-bottom: 5px; font-weight: 600; text-transform: uppercase; }
  .field input, .field select, .field textarea {
    width: 100%; background: #050a16; border: 1px solid rgba(59, 130, 246, 0.35);
    color: #fff; border-radius: 9px; padding: 9px 11px; font-size: 13px; outline: none;
    font-family: var(--sans);
  }
  .field input.mono, .field textarea.mono { font-family: var(--mono); font-size: 12.5px; }
  .field input:focus, .field select:focus, .field textarea:focus {
    border-color: var(--cyan); box-shadow: 0 0 0 3px rgba(0, 229, 255, 0.14);
  }

  /* Buttons */
  .btn {
    border: 1px solid transparent; border-radius: 9px; padding: 9px 14px;
    font-weight: 700; font-size: 12.5px; cursor: pointer; transition: 0.15s;
    display: inline-flex; align-items: center; gap: 6px; text-decoration: none;
  }
  .btn:disabled { opacity: 0.5; cursor: not-allowed; }
  .btn-primary {
    background: linear-gradient(135deg, #00e5ff, #2563eb); color: #020617;
    box-shadow: 0 0 14px rgba(0, 229, 255, 0.25);
  }
  .btn-primary:hover { filter: brightness(1.08); }
  .btn-green { background: rgba(16, 185, 129, 0.18); border-color: #10b981; color: #34d399; }
  .btn-green:hover { background: rgba(16, 185, 129, 0.3); }
  .btn-rose { background: rgba(244, 63, 94, 0.16); border-color: #f43f5e; color: #fb7185; }
  .btn-rose:hover { background: rgba(244, 63, 94, 0.28); }
  .btn-ghost { background: rgba(59, 130, 246, 0.12); border-color: rgba(59, 130, 246, 0.35); color: #93c5fd; }
  .btn-ghost:hover { border-color: var(--cyan); color: #fff; }
  .btn-sm { padding: 6px 10px; font-size: 11.5px; border-radius: 7px; }

  /* Maps Grid */
  .maps-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 14px;
  }
  .map-card {
    background: rgba(8, 15, 31, 0.92); border: 1px solid rgba(59, 130, 246, 0.3);
    border-radius: 14px; padding: 15px; display: flex; flex-direction: column; gap: 12px;
    transition: border-color 0.2s;
  }
  .map-card.running {
    border-color: rgba(16, 185, 129, 0.65);
    box-shadow: 0 0 22px rgba(16, 185, 129, 0.12);
  }
  .map-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
  .map-name { font-size: 15px; font-weight: 800; color: #fff; }
  .map-code {
    font-family: var(--mono); font-size: 11.5px; color: var(--cyan);
    background: rgba(0, 229, 255, 0.08); border: 1px dashed rgba(0, 229, 255, 0.35);
    padding: 5px 8px; border-radius: 7px; cursor: pointer; word-break: break-all;
    margin-top: 5px; display: inline-block;
  }
  .map-code:hover { background: rgba(0, 229, 255, 0.16); }
  .badge {
    font-size: 10.5px; font-weight: 800; padding: 4px 9px; border-radius: 999px;
    text-transform: uppercase; letter-spacing: 0.7px; white-space: nowrap;
  }
  .badge-live { background: rgba(16, 185, 129, 0.2); color: #34d399; border: 1px solid #10b981; }
  .badge-stop { background: rgba(245, 158, 11, 0.2); color: #fbbf24; border: 1px solid #f59e0b; }
  .badge-idle { background: rgba(148, 163, 184, 0.14); color: #94a3b8; border: 1px solid rgba(148,163,184,0.3); }

  .stat-row {
    display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px;
  }
  .mini-stat {
    background: #050a16; border: 1px solid rgba(255,255,255,0.06);
    border-radius: 9px; padding: 8px; text-align: center;
  }
  .mini-stat .v { font-family: var(--mono); font-size: 16px; font-weight: 800; color: #fff; }
  .mini-stat .v.green { color: #34d399; }
  .mini-stat .v.cyan { color: var(--cyan); }
  .mini-stat .v.pink { color: #fb7185; }
  .mini-stat .v.amber { color: #fbbf24; }
  .mini-stat .k { font-size: 10px; color: var(--muted); text-transform: uppercase; margin-top: 2px; }

  .meta-line {
    font-size: 11.5px; color: var(--muted); display: flex; flex-wrap: wrap; gap: 10px;
    font-family: var(--mono);
  }
  .map-actions { display: flex; flex-wrap: wrap; gap: 7px; }

  /* Upload Dropzone */
  .dropzone {
    border: 2px dashed rgba(0, 229, 255, 0.4); border-radius: 14px;
    background: rgba(0, 229, 255, 0.04); padding: 24px 16px; text-align: center;
    cursor: pointer; transition: 0.2s;
  }
  .dropzone:hover, .dropzone.drag { background: rgba(0, 229, 255, 0.1); border-color: var(--cyan); }
  .dropzone p { font-size: 13.5px; font-weight: 700; color: #fff; }
  .dropzone small { color: var(--muted); font-size: 12px; display: block; margin-top: 4px; }

  /* Table */
  .table-wrap { overflow-x: auto; border-radius: 10px; border: 1px solid rgba(255,255,255,0.08); }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  th, td { padding: 9px 11px; text-align: left; border-bottom: 1px solid rgba(255,255,255,0.06); }
  th { background: #050a16; color: var(--cyan); font-size: 11px; text-transform: uppercase; letter-spacing: 0.6px; }
  td.mono { font-family: var(--mono); }
  tr:hover td { background: rgba(0, 229, 255, 0.04); }

  /* Console Box */
  .console {
    background: #02050c; border: 1px solid rgba(0, 229, 255, 0.22);
    border-radius: 10px; padding: 10px 12px; height: 280px; overflow-y: auto;
    font-family: var(--mono); font-size: 11.5px; line-height: 1.55;
  }
  .log-ok { color: #34d399; }
  .log-warn { color: #fbbf24; }
  .log-err { color: #fb7185; }
  .log-info { color: #93c5fd; }

  /* Modal */
  .modal-bg {
    position: fixed; inset: 0; background: rgba(2, 6, 18, 0.8);
    display: none; align-items: center; justify-content: center; z-index: 50; padding: 16px;
  }
  .modal-bg.open { display: flex; }
  .modal {
    width: 100%; max-width: 780px; max-height: 88vh; overflow-y: auto;
    background: #081022; border: 1px solid var(--cyan); border-radius: 16px; padding: 18px;
    box-shadow: 0 0 40px rgba(0, 229, 255, 0.2);
  }

  /* Toast */
  #toast {
    position: fixed; bottom: 20px; right: 20px; z-index: 99;
    background: #0a162e; border: 1px solid var(--cyan); color: #fff;
    padding: 11px 16px; border-radius: 10px; font-size: 13px; font-weight: 600;
    box-shadow: 0 8px 30px rgba(0,0,0,0.5); display: none;
  }
  .two-col { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; }
  @media (max-width: 600px) {
    .maps-grid { grid-template-columns: 1fr; }
    .stat-row { grid-template-columns: repeat(2, 1fr); }
  }
</style>
</head>
<body>
<div class="wrap">
  <!-- TOPBAR -->
  <div class="topbar">
    <div class="brand">
      <div class="logo-badge">★</div>
      <div>
        <h1><span>STAR</span> NEON CLOUD CONSOLE</h1>
        <div class="brand-sub">
          <span><span class="live-dot"></span>Railway Live</span>
          <span>Owner: __OWNER__</span>
          <span>TG: __TG1__ · __TG2__</span>
          <span>YT: __YT__</span>
        </div>
      </div>
    </div>
    <div class="top-pills">
      <span id="proxyPill" class="pill green">PROXY: LOADING...</span>
      <button class="btn btn-green btn-sm" onclick="startAllMaps()">▶ Start All</button>
      <button class="btn btn-rose btn-sm" onclick="stopAllMaps()">■ Stop All</button>
    </div>
  </div>

  <!-- KPI ROW -->
  <div class="kpi-grid">
    <div class="kpi">
      <div class="kpi-lbl">Total Accounts</div>
      <div class="kpi-val" id="kAcc">0</div>
      <div class="kpi-sub" id="kAccSub">0 free · 0 busy</div>
    </div>
    <div class="kpi green">
      <div class="kpi-lbl">Playing Now (Live)</div>
      <div class="kpi-val" id="kPlaying">0</div>
      <div class="kpi-sub" id="kConnSub">0 connecting · 0 active maps</div>
    </div>
    <div class="kpi rose">
      <div class="kpi-lbl">Total Likes Sent</div>
      <div class="kpi-val" id="kLikes">0</div>
      <div class="kpi-sub" id="kLikesSub">Session: 0 OK · 0 Fail</div>
    </div>
    <div class="kpi amber">
      <div class="kpi-lbl">Total Joins</div>
      <div class="kpi-val" id="kJoins">0</div>
      <div class="kpi-sub" id="kJoinsSub">Session: 0 joins</div>
    </div>
    <div class="kpi">
      <div class="kpi-lbl">Proxy Pool</div>
      <div class="kpi-val" id="kProxies">0</div>
      <div class="kpi-sub" id="kProxySub">1 ID = 1 Device = 1 Proxy</div>
    </div>
  </div>

  <!-- TABS -->
  <div class="tabs">
    <button class="tab-btn active" onclick="switchTab('maps', this)">🗺 Maps & Live Monitor</button>
    <button class="tab-btn" onclick="switchTab('accounts', this)">👤 Accounts & Upload</button>
    <button class="tab-btn" onclick="switchTab('proxies', this)">🛡 Proxies & Guild</button>
    <button class="tab-btn" onclick="switchTab('logs', this)">📟 Live Console</button>
  </div>

  <!-- TAB 1: MAPS -->
  <div id="pane-maps" class="pane active">
    <div class="card">
      <div class="card-head">
        <div class="card-title">➕ Add New Map (Multi-Map Supported)</div>
        <span style="font-size:12px;color:var(--muted)">6-char BR, 36-char ID, ya #FREEFIRE...</span>
      </div>
      <div class="form-grid">
        <div class="field">
          <label>Map Name / Label</label>
          <input id="mLabel" placeholder="e.g. Map 1 / Glory Room" />
        </div>
        <div class="field" style="grid-column: span 2;">
          <label>Map Code *</label>
          <input id="mCode" class="mono" placeholder="#FREEFIRE..." />
        </div>
        <div class="field">
          <label>Bots (0 = All Free)</label>
          <input id="mBots" type="number" min="0" value="0" />
        </div>
        <div class="field">
          <label>Map Time (sec)</label>
          <input id="mTime" type="number" min="10" value="150" />
        </div>
        <div class="field">
          <label>Delay (sec)</label>
          <input id="mDelay" type="number" min="0" value="5" />
        </div>
        <div class="field">
          <label>Rounds</label>
          <input id="mRounds" type="number" min="1" value="9999" />
        </div>
      </div>
      <div style="margin-top:12px;display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
        <button class="btn btn-primary" onclick="addMap(false)">➕ Add Map</button>
        <button class="btn btn-green" onclick="addMap(true)">⚡ Add & Start Now</button>
      </div>
    </div>

    <div id="mapsGrid" class="maps-grid"></div>
  </div>

  <!-- TAB 2: ACCOUNTS -->
  <div id="pane-accounts" class="pane">
    <div class="two-col">
      <!-- Upload Card -->
      <div class="card">
        <div class="card-head">
          <div class="card-title">📤 Upload Accounts (Zero-Duplicate Merge)</div>
          <a class="btn btn-ghost btn-sm" href="/api/accounts/download">⬇ Download JSON</a>
        </div>
        <div id="dropzone" class="dropzone" onclick="document.getElementById('fileInput').click()">
          <input id="fileInput" type="file" accept=".json,.txt" multiple style="display:none" onchange="uploadFiles(this.files)" />
          <p>📁 Click ya Drag & Drop .JSON / .TXT file yahan</p>
          <small>Duplicate UIDs automatically skip honge · Purane accounts safe rahenge</small>
        </div>
        <div class="field" style="margin-top:12px;">
          <label>Ya Direct Paste Karein (uid:password per line ya JSON)</label>
          <textarea id="pasteBox" class="mono" rows="4" placeholder="123456789:PASS123&#10;987654321:PASS456"></textarea>
        </div>
        <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;">
          <button class="btn btn-primary" onclick="pasteAccounts()">➕ Add / Merge Accounts</button>
          <button class="btn btn-rose btn-sm" onclick="clearAllAccounts()">🗑 Delete All Accounts</button>
        </div>
      </div>

      <!-- Guest Generator Card -->
      <div class="card">
        <div class="card-head">
          <div class="card-title">⚡ Auto Guest Account Generator</div>
          <span id="genBadge" class="badge badge-idle">IDLE</span>
        </div>
        <div class="form-grid">
          <div class="field">
            <label>Region</label>
            <select id="genRegion">
              <option value="IND">IND</option>
              <option value="BD">BD</option>
              <option value="BR">BR</option>
              <option value="USA">USA</option>
              <option value="SG">SG</option>
              <option value="ID">ID</option>
              <option value="TH">TH</option>
              <option value="VN">VN</option>
              <option value="ME">ME</option>
              <option value="PK">PK</option>
              <option value="EUROPE">EUROPE</option>
              <option value="SAC">SAC</option>
            </select>
          </div>
          <div class="field">
            <label>Count</label>
            <input id="genCount" type="number" min="1" max="500" value="10" />
          </div>
          <div class="field">
            <label>Name Prefix</label>
            <input id="genPrefix" value="STAR" />
          </div>
        </div>
        <div style="margin-top:10px;display:flex;gap:8px;">
          <button class="btn btn-green" onclick="startGen()">▶ Generate Guests</button>
          <button class="btn btn-rose" onclick="stopGen()">■ Stop</button>
        </div>
        <div id="genConsole" class="console" style="height:145px;margin-top:10px;"></div>
      </div>
    </div>

    <!-- Accounts Table -->
    <div class="card">
      <div class="card-head">
        <div class="card-title">📋 Saved Accounts (<span id="accCountHdr">0</span>)</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
          <input id="accSearch" placeholder="Search UID / Nick / Region..." style="background:#050a16;border:1px solid rgba(59,130,246,0.35);color:#fff;padding:7px 10px;border-radius:8px;font-size:12.5px;" oninput="loadAccountsTable(1)" />
          <button class="btn btn-ghost btn-sm" onclick="loadAccountsTable()">↻ Refresh</button>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>UID (Click Copy)</th>
              <th>Nickname</th>
              <th>Region</th>
              <th>Account ID</th>
              <th>Added</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody id="accTbody"></tbody>
        </table>
      </div>
      <div id="accPager" style="margin-top:10px;display:flex;gap:8px;align-items:center;font-size:12px;color:var(--muted);"></div>
    </div>
  </div>

  <!-- TAB 3: PROXIES & GUILD -->
  <div id="pane-proxies" class="pane">
    <div class="two-col">
      <div class="card">
        <div class="card-head">
          <div class="card-title">🛡 Proxy Engine (1 ID = 1 Device = 1 Proxy)</div>
          <span id="proxyStatusBadge" class="badge badge-live">ON</span>
        </div>
        <div class="field">
          <label>GitHub Raw Proxy List URL</label>
          <input id="proxyUrlInput" class="mono" />
        </div>
        <div class="stat-row" style="margin-top:12px;">
          <div class="mini-stat"><div class="v cyan" id="pTotal">0</div><div class="k">Total</div></div>
          <div class="mini-stat"><div class="v green" id="pUsable">0</div><div class="k">Usable</div></div>
          <div class="mini-stat"><div class="v amber" id="pActive">0</div><div class="k">In Use</div></div>
          <div class="mini-stat"><div class="v pink" id="pBad">0</div><div class="k">Cooldown</div></div>
        </div>
        <div style="margin-top:12px;display:flex;gap:8px;flex-wrap:wrap;">
          <button class="btn btn-primary" onclick="refreshProxies()">↻ Download & Save proxies.json</button>
          <button id="proxyToggleBtn" class="btn btn-ghost" onclick="toggleProxies()">Toggle Proxy</button>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <div class="card-title">⚔ Bulk Guild / Clan Join</div>
          <span id="guildBadge" class="badge badge-idle">IDLE</span>
        </div>
        <div class="field">
          <label>Guild / Clan ID</label>
          <input id="clanIdInput" class="mono" placeholder="e.g. 3012345678" />
        </div>
        <div style="margin-top:10px;display:flex;gap:10px;align-items:center;">
          <button class="btn btn-primary" onclick="startGuildJoin()">🚀 Send Join Requests</button>
          <span id="guildStats" style="font-size:12px;color:var(--muted);font-family:var(--mono);"></span>
        </div>
        <div id="guildConsole" class="console" style="height:175px;margin-top:10px;"></div>
      </div>
    </div>
  </div>

  <!-- TAB 4: GLOBAL CONSOLE -->
  <div id="pane-logs" class="pane">
    <div class="card">
      <div class="card-head">
        <div class="card-title">📟 Global Live System Console</div>
        <span style="font-size:12px;color:var(--muted)">Auto-updates every 2s</span>
      </div>
      <div id="globalConsole" class="console" style="height:440px;"></div>
    </div>
  </div>
</div>

<!-- MAP INSPECT / LOGS MODAL -->
<div id="inspectModal" class="modal-bg" onclick="if(event.target===this) closeModal('inspectModal')">
  <div class="modal">
    <div class="card-head">
      <div>
        <div class="card-title" id="insTitle">Map Live Monitor</div>
        <div id="insCode" style="font-family:var(--mono);font-size:11.5px;color:var(--muted);margin-top:2px;"></div>
      </div>
      <button class="btn btn-ghost btn-sm" onclick="closeModal('inspectModal')">✕ Close</button>
    </div>
    <div class="stat-row" id="insStats" style="margin-bottom:12px;"></div>
    <div style="font-size:12px;font-weight:700;color:var(--cyan);margin-bottom:6px;">Active Bots (UID · Device · Proxy)</div>
    <div class="table-wrap" style="max-height:190px;overflow-y:auto;margin-bottom:12px;">
      <table>
        <thead><tr><th>UID</th><th>Status</th><th>Round</th><th>Device</th><th>Proxy</th></tr></thead>
        <tbody id="insBots"></tbody>
      </table>
    </div>
    <div style="font-size:12px;font-weight:700;color:var(--cyan);margin-bottom:6px;">Map Live Logs</div>
    <div id="insLogs" class="console" style="height:200px;"></div>
  </div>
</div>

<!-- EDIT MAP MODAL -->
<div id="editModal" class="modal-bg" onclick="if(event.target===this) closeModal('editModal')">
  <div class="modal" style="max-width:520px;">
    <div class="card-head">
      <div class="card-title">✏ Edit Map Config</div>
      <button class="btn btn-ghost btn-sm" onclick="closeModal('editModal')">✕ Close</button>
    </div>
    <input type="hidden" id="eId" />
    <div class="form-grid">
      <div class="field" style="grid-column: span 2;"><label>Label</label><input id="eLabel" /></div>
      <div class="field" style="grid-column: span 2;"><label>Map Code</label><input id="eCode" class="mono" /></div>
      <div class="field"><label>Bots (0 = All Free)</label><input id="eBots" type="number" min="0" /></div>
      <div class="field"><label>Map Time (sec)</label><input id="eTime" type="number" min="10" /></div>
      <div class="field"><label>Delay (sec)</label><input id="eDelay" type="number" min="0" /></div>
      <div class="field"><label>Rounds</label><input id="eRounds" type="number" min="1" /></div>
    </div>
    <div style="margin-top:14px;display:flex;justify-content:flex-end;gap:8px;">
      <button class="btn btn-ghost" onclick="closeModal('editModal')">Cancel</button>
      <button class="btn btn-primary" onclick="saveEditMap()">💾 Save Changes</button>
    </div>
  </div>
</div>

<div id="toast"></div>

<script>
let LAST_STATE = null;
let INSPECT_MAP_ID = null;
let ACC_PAGE = 1;
let PROXY_URL_INIT = false;

function toast(msg, isErr=false) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.borderColor = isErr ? '#f43f5e' : '#00e5ff';
  el.style.display = 'block';
  clearTimeout(window._tTmr);
  window._tTmr = setTimeout(() => el.style.display = 'none', 3200);
}

function copyText(txt) {
  navigator.clipboard?.writeText(txt).then(() => toast('Copied: ' + txt)).catch(() => toast('Copy failed', true));
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function fmtTime(sec) {
  sec = Math.max(0, parseInt(sec || 0, 10));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return h > 0 ? `${h}h ${m}m ${s}s` : (m > 0 ? `${m}m ${s}s` : `${s}s`);
}

function switchTab(name, btn) {
  document.querySelectorAll('.pane').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('pane-' + name).classList.add('active');
  if (btn) btn.classList.add('active');
  if (name === 'accounts') loadAccountsTable(ACC_PAGE);
}

function closeModal(id) {
  document.getElementById(id).classList.remove('open');
  if (id === 'inspectModal') INSPECT_MAP_ID = null;
}

async function api(url, opts={}) {
  const r = await fetch(url, opts);
  const d = await r.json().catch(() => ({ok:false, error:'Invalid response'}));
  if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status));
  return d;
}

async function pollState() {
  try {
    const st = await api('/api/state');
    LAST_STATE = st;
    renderState(st);
  } catch (e) {}
}

function renderState(st) {
  const t = st.totals;
  document.getElementById('kAcc').textContent = st.accounts_total;
  document.getElementById('kAccSub').textContent = `${st.accounts_free} free · ${t.assigned_bots} busy`;
  document.getElementById('accCountHdr').textContent = st.accounts_total;

  document.getElementById('kPlaying').textContent = t.playing_now;
  document.getElementById('kConnSub').textContent = `${t.connecting_now} connecting · ${t.maps_running}/${t.maps_total} maps live`;

  document.getElementById('kLikes').textContent = t.hist_likes_ok;
  document.getElementById('kLikesSub').textContent = `Session: ${t.session_likes_ok} OK · ${t.session_likes_fail} Fail`;

  document.getElementById('kJoins').textContent = t.hist_joins;
  document.getElementById('kJoinsSub').textContent = `Session: ${t.session_joins} joins`;

  const p = st.proxy;
  document.getElementById('kProxies').textContent = p.usable;
  document.getElementById('kProxySub').textContent = p.enabled ? `${p.active} active · ${p.good} verified` : 'Proxy Mode OFF (Direct)';

  const pill = document.getElementById('proxyPill');
  pill.className = 'pill ' + (p.enabled ? 'green' : 'rose');
  pill.textContent = p.enabled ? `PROXY ON · ${p.usable} LIVE` : 'PROXY OFF';

  document.getElementById('pTotal').textContent = p.total;
  document.getElementById('pUsable').textContent = p.usable;
  document.getElementById('pActive').textContent = p.active;
  document.getElementById('pBad').textContent = p.bad;
  const psb = document.getElementById('proxyStatusBadge');
  psb.className = 'badge ' + (p.enabled ? 'badge-live' : 'badge-idle');
  psb.textContent = p.enabled ? 'ON' : 'OFF';
  if (!PROXY_URL_INIT && p.url) {
    document.getElementById('proxyUrlInput').value = p.url;
    PROXY_URL_INIT = true;
  }

  // Render Maps
  const grid = document.getElementById('mapsGrid');
  if (!st.maps.length) {
    grid.innerHTML = '<div class="card" style="grid-column:1/-1;text-align:center;color:var(--muted);">Koi map add nahi hai — upar se apna pehla map add karein.</div>';
  } else {
    grid.innerHTML = st.maps.map(m => {
      const lv = m.live;
      const isRun = m.status === 'running';
      const isStop = m.status === 'stopping';
      const badgeCls = isRun ? 'badge-live' : (isStop ? 'badge-stop' : 'badge-idle');
      const badgeTxt = isRun ? '● LIVE' : (isStop ? 'STOPPING...' : 'IDLE');
      const assignedTxt = isRun ? `${lv.playing_now}/${lv.assigned_bots}` : `0/${m.bot_limit || 'ALL'}`;
      return `
        <div class="map-card ${isRun ? 'running' : ''}">
          <div class="map-top">
            <div style="min-width:0;flex:1;">
              <div class="map-name">${esc(m.label)}</div>
              <div class="map-code" title="Click to copy" onclick="copyText('${esc(m.map_code)}')">${esc(m.map_code)}</div>
            </div>
            <span class="badge ${badgeCls}">${badgeTxt}</span>
          </div>
          <div class="stat-row">
            <div class="mini-stat"><div class="v green">${assignedTxt}</div><div class="k">Playing</div></div>
            <div class="mini-stat"><div class="v amber">${lv.connecting_now}</div><div class="k">Login/Q</div></div>
            <div class="mini-stat"><div class="v pink">♥ ${m.hist_likes_ok}</div><div class="k">Likes (${lv.likes_ok} now)</div></div>
            <div class="mini-stat"><div class="v cyan">${m.hist_joins}</div><div class="k">Joins (${lv.total_joins} now)</div></div>
          </div>
          <div class="meta-line">
            <span>⏱ ${m.map_time}s</span>
            <span>⏳ Delay ${m.delay_match}s</span>
            <span>🔁 R:${lv.rounds_done}/${m.rounds}</span>
            <span>${isRun ? '🕒 ' + fmtTime(lv.uptime_sec) : '🤖 Bots: ' + (m.bot_limit || 'All Free')}</span>
          </div>
          <div class="map-actions">
            ${isRun || isStop
              ? `<button class="btn btn-rose btn-sm" onclick="stopMap('${m.id}')">■ Stop</button>`
              : `<button class="btn btn-green btn-sm" onclick="startMap('${m.id}')">▶ Start</button>`
            }
            <button class="btn btn-ghost btn-sm" onclick="openInspect('${m.id}')">📊 Live Bots & Logs</button>
            <button class="btn btn-ghost btn-sm" onclick="openEdit('${m.id}')">✏ Edit</button>
            <button class="btn btn-rose btn-sm" onclick="removeMap('${m.id}')">🗑 Remove</button>
          </div>
        </div>
      `;
    }).join('');
  }

  // Update Inspect modal if open
  if (INSPECT_MAP_ID) {
    const fm = st.maps.find(x => x.id === INSPECT_MAP_ID);
    if (fm) renderInspectModal(fm);
  }

  // Generator logs
  const g = st.generator;
  const gb = document.getElementById('genBadge');
  gb.className = 'badge ' + (g.running ? 'badge-live' : 'badge-idle');
  gb.textContent = g.running ? `RUNNING ${g.created}/${g.target}` : 'IDLE';
  document.getElementById('genConsole').innerHTML = g.logs.map(l =>
    `<div class="${l.msg.includes('[OK') ? 'log-ok' : (l.msg.includes('[ERR') ? 'log-err' : 'log-info')}">[${esc(l.ts)}] ${esc(l.msg)}</div>`
  ).join('') || '<div class="log-info">Ready to generate accounts...</div>';

  // Guild logs
  const gu = st.guild;
  const gub = document.getElementById('guildBadge');
  gub.className = 'badge ' + (gu.running ? 'badge-live' : 'badge-idle');
  gub.textContent = gu.running ? `RUNNING` : 'IDLE';
  document.getElementById('guildStats').textContent = gu.total ? `OK: ${gu.ok} · FAIL: ${gu.fail} / ${gu.total}` : '';
  document.getElementById('guildConsole').innerHTML = gu.logs.map(l =>
    `<div class="${l.msg.startsWith('[OK]') ? 'log-ok' : (l.msg.startsWith('[ERR]') ? 'log-err' : 'log-info')}">[${esc(l.ts)}] ${esc(l.msg)}</div>`
  ).join('') || '<div class="log-info">Enter Clan ID to join with all loaded accounts...</div>';

  // Global console
  const gc = document.getElementById('globalConsole');
  gc.innerHTML = st.logs.map(l =>
    `<div class="log-${esc(l.level)}">[${esc(l.ts)}] [${esc(l.level).toUpperCase()}] ${esc(l.msg)}</div>`
  ).join('') || '<div class="log-info">System online...</div>';
}

function openInspect(mapId) {
  INSPECT_MAP_ID = mapId;
  const fm = LAST_STATE?.maps?.find(x => x.id === mapId);
  if (fm) renderInspectModal(fm);
  document.getElementById('inspectModal').classList.add('open');
}

function renderInspectModal(m) {
  const lv = m.live;
  document.getElementById('insTitle').textContent = `${m.label} · ${m.status.toUpperCase()}`;
  document.getElementById('insCode').textContent = m.map_code;
  document.getElementById('insStats').innerHTML = `
    <div class="mini-stat"><div class="v green">${lv.playing_now}/${lv.assigned_bots}</div><div class="k">Playing Now</div></div>
    <div class="mini-stat"><div class="v amber">${lv.connecting_now}</div><div class="k">Connecting</div></div>
    <div class="mini-stat"><div class="v pink">♥ ${lv.likes_ok} / ${m.hist_likes_ok}</div><div class="k">Likes (Now/All)</div></div>
    <div class="mini-stat"><div class="v cyan">${lv.total_joins} / ${m.hist_joins}</div><div class="k">Joins (Now/All)</div></div>
  `;
  document.getElementById('insBots').innerHTML = (lv.bots && lv.bots.length)
    ? lv.bots.map(b => `
        <tr>
          <td class="mono">${esc(b.uid)}</td>
          <td><span class="badge ${b.status==='playing'?'badge-live':(b.status==='connecting'?'badge-stop':'badge-idle')}">${esc(b.status)}</span></td>
          <td class="mono">${esc(b.round)}</td>
          <td>${esc(b.device || '-')}</td>
          <td class="mono">${esc(b.proxy || '-')}</td>
        </tr>`).join('')
    : '<tr><td colspan="5" style="text-align:center;color:var(--muted);">No active bots on this map right now</td></tr>';
  const lg = document.getElementById('insLogs');
  lg.innerHTML = (lv.logs && lv.logs.length)
    ? lv.logs.map(l => `<div class="log-${esc(l.level)}">[${esc(l.ts)}] ${esc(l.msg)}</div>`).join('')
    : '<div class="log-info">No logs yet — Start this map to view live activity.</div>';
  lg.scrollTop = lg.scrollHeight;
}

function openEdit(mapId) {
  const m = LAST_STATE?.maps?.find(x => x.id === mapId);
  if (!m) return;
  document.getElementById('eId').value = m.id;
  document.getElementById('eLabel').value = m.label;
  document.getElementById('eCode').value = m.map_code;
  document.getElementById('eBots').value = m.bot_limit;
  document.getElementById('eTime').value = m.map_time;
  document.getElementById('eDelay').value = m.delay_match;
  document.getElementById('eRounds').value = m.rounds;
  document.getElementById('editModal').classList.add('open');
}

async function saveEditMap() {
  const id = document.getElementById('eId').value;
  try {
    await api(`/api/maps/${id}/update`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({
        label: document.getElementById('eLabel').value,
        map_code: document.getElementById('eCode').value,
        bot_limit: parseInt(document.getElementById('eBots').value || 0, 10),
        map_time: parseFloat(document.getElementById('eTime').value || 150),
        delay_match: parseFloat(document.getElementById('eDelay').value || 5),
        rounds: parseInt(document.getElementById('eRounds').value || 9999, 10),
      })
    });
    closeModal('editModal');
    toast('Map updated!');
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function addMap(autoStart) {
  const payload = {
    label: document.getElementById('mLabel').value.trim(),
    map_code: document.getElementById('mCode').value.trim(),
    bot_limit: parseInt(document.getElementById('mBots').value || 0, 10),
    map_time: parseFloat(document.getElementById('mTime').value || 150),
    delay_match: parseFloat(document.getElementById('mDelay').value || 5),
    rounds: parseInt(document.getElementById('mRounds').value || 9999, 10),
    auto_start: autoStart,
  };
  try {
    const res = await api('/api/maps/add', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    document.getElementById('mLabel').value = '';
    document.getElementById('mCode').value = '';
    toast(res.warning ? ('Added (warn: ' + res.warning + ')') : (autoStart ? 'Map added & started!' : 'Map added!'));
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function startMap(id) {
  try {
    const res = await api(`/api/maps/${id}/start`, {method:'POST'});
    toast(`Started with ${res.assigned_bots} bot(s)!`);
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function stopMap(id) {
  try {
    await api(`/api/maps/${id}/stop`, {method:'POST'});
    toast('Stopping map...');
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function removeMap(id) {
  if (!confirm('Is map ko remove karein? (Agar chal raha hoga to auto-stop ho jayega)')) return;
  try {
    await api(`/api/maps/${id}/remove`, {method:'POST'});
    toast('Map removed');
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function startAllMaps() {
  try {
    const r = await api('/api/maps/start-all', {method:'POST'});
    toast(`Started ${r.started} map(s)`);
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function stopAllMaps() {
  try {
    const r = await api('/api/maps/stop-all', {method:'POST'});
    toast(`Stopping ${r.stopped} map(s)`);
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function uploadFiles(files) {
  if (!files || !files.length) return;
  const fd = new FormData();
  for (const f of files) fd.append('file', f);
  try {
    const res = await api('/api/accounts/upload', {method:'POST', body: fd});
    toast(`+${res.added} added · ${res.duplicates} duplicates skipped · Total: ${res.total}`);
    document.getElementById('fileInput').value = '';
    loadAccountsTable(1);
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function pasteAccounts() {
  const text = document.getElementById('pasteBox').value.trim();
  if (!text) return toast('Pehle accounts paste karo', true);
  try {
    const res = await api('/api/accounts/paste', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({text})
    });
    document.getElementById('pasteBox').value = '';
    toast(`+${res.added} added · ${res.duplicates} duplicates skipped · Total: ${res.total}`);
    loadAccountsTable(1);
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function loadAccountsTable(page) {
  if (page) ACC_PAGE = page;
  const q = encodeURIComponent(document.getElementById('accSearch').value || '');
  try {
    const res = await api(`/api/accounts?page=${ACC_PAGE}&per=50&q=${q}`);
    const tb = document.getElementById('accTbody');
    if (!res.accounts.length) {
      tb.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--muted);">No accounts found</td></tr>';
    } else {
      tb.innerHTML = res.accounts.map((a, idx) => `
        <tr>
          <td class="mono">${(res.page - 1) * 50 + idx + 1}</td>
          <td class="mono" style="color:var(--cyan);cursor:pointer;" onclick="copyText('${esc(a.uid)}')">${esc(a.uid)}</td>
          <td>${esc(a.nickname)}</td>
          <td><span class="badge badge-idle">${esc(a.region)}</span></td>
          <td class="mono">${esc(a.account_id)}</td>
          <td class="mono" style="color:var(--muted);">${esc(a.created_at)}</td>
          <td><button class="btn btn-rose btn-sm" onclick="delOneAcc('${esc(a.uid)}')">Delete</button></td>
        </tr>`).join('');
    }
    const pg = document.getElementById('accPager');
    pg.innerHTML = `
      <button class="btn btn-ghost btn-sm" ${res.page<=1?'disabled':''} onclick="loadAccountsTable(${res.page-1})">◀ Prev</button>
      <span>Page ${res.page} / ${res.pages} (${res.filtered} shown · ${res.total} total)</span>
      <button class="btn btn-ghost btn-sm" ${res.page>=res.pages?'disabled':''} onclick="loadAccountsTable(${res.page+1})">Next ▶</button>
    `;
  } catch (e) {}
}

async function delOneAcc(uid) {
  try {
    await api('/api/accounts/delete', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({uids:[uid]})
    });
    toast('Deleted UID ' + uid);
    loadAccountsTable(ACC_PAGE);
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function clearAllAccounts() {
  if (!confirm('SAARE accounts delete karne hain?')) return;
  try {
    const r = await api('/api/accounts/delete', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({all:true})
    });
    toast(`Deleted ${r.removed} accounts`);
    loadAccountsTable(1);
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function startGen() {
  try {
    await api('/api/accounts/generate', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({
        region: document.getElementById('genRegion').value,
        count: parseInt(document.getElementById('genCount').value || 5, 10),
        prefix: document.getElementById('genPrefix').value.trim() || 'STAR',
      })
    });
    toast('Guest generator started!');
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function stopGen() {
  await api('/api/accounts/generate/stop', {method:'POST'});
  toast('Generator stop signal sent');
}

async function refreshProxies() {
  const url = document.getElementById('proxyUrlInput').value.trim();
  toast('Downloading proxies...');
  try {
    const r = await api('/api/proxies/refresh', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({url})
    });
    toast(`Loaded ${r.count} proxies!`);
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function toggleProxies() {
  const next = !(LAST_STATE?.proxy?.enabled);
  try {
    await api('/api/proxies/toggle', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({enabled: next})
    });
    toast('Proxy mode ' + (next ? 'ON' : 'OFF'));
    pollState();
  } catch (e) { toast(e.message, true); }
}

async function startGuildJoin() {
  const clan_id = document.getElementById('clanIdInput').value.trim();
  try {
    const r = await api('/api/guild/join', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({clan_id})
    });
    toast(`Guild join started for ${r.total} accounts!`);
    pollState();
  } catch (e) { toast(e.message, true); }
}

// Drag & Drop support
const dz = document.getElementById('dropzone');
dz.addEventListener('dragover', e => { e.preventDefault(); dz.classList.add('drag'); });
dz.addEventListener('dragleave', () => dz.classList.remove('drag'));
dz.addEventListener('drop', e => {
  e.preventDefault(); dz.classList.remove('drag');
  if (e.dataTransfer.files?.length) uploadFiles(e.dataTransfer.files);
});

pollState();
setInterval(pollState, 2000);
</script>
</body>
</html>
"""

HTML_UI = (
    HTML_UI
    .replace("__OWNER__", OWNER_NAME)
    .replace("__TG1__", TELEGRAM_1)
    .replace("__TG2__", TELEGRAM_2)
    .replace("__YT__", TELEGRAM_YT)
)


@app.get("/")
def index():
    return Response(HTML_UI, mimetype="text/html; charset=utf-8")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    _glog("ok", f"STAR NEON WEB CONSOLE running on http://0.0.0.0:{port}")
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
