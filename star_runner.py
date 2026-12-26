"""STAR CRAFTS match runner.

Each signed-in member gets an independent runner thread with its own asyncio
loop and its own SQLite connection. Accounts are played concurrently up to a
configurable limit; every account is tracked individually:

    idle -> online (joined a match) -> idle ...
    login failures -> offline, retried with backoff (never auto-banned)
    one MajorLogin session is reused across matches until it expires/fails

The module reuses the CRAFTLAND wire protocol (parent folder) so the exact
same login / MATCH-START / UDP join flow is used as the CLI tools.
"""

import asyncio
import os
import queue
import socket
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from collections import deque
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PARENT_DIR = BASE_DIR.parent
if str(PARENT_DIR) not in sys.path:
    sys.path.insert(0, str(PARENT_DIR))

import proxy_manager as pm

from star_constants import (  # noqa: E402
    MATCH_OPCODE, PRELOAD_HEX, CONNECT_TIMEOUT, PRELOAD_WAIT, MATCH_WAIT,
    TCP_HEARTBEAT, ENTITY_WAIT, PING_INTERVAL, IDLE_INTERVAL,
    ACK_FORCE_AFTER, DEFAULT_MASK, PING_TICK_BASE,
)
from star_protocol import (  # noqa: E402
    login, tcp_frame, tcp_heartbeat, aes_enc, region_byte, FrameReader,
    parse_proto, _first, to_int, to_str, _resolve_mask, find_udp_server,
    pkt_hello, pkt_ack, pkt_auth3043, pkt_prepare447, pkt_join448, pkt_join_extra, pkt_ping, pkt_idle,
    decode_header, udp_dec, strip_tea_pad, parse_player_sync, resolve_host,
    _fv, _fb, _fs, send_workshop_api,
    build_match_start, parse_map_code,
)

class _Circuit:
    def retry_after(self): return 0
    def record_failure(self, *a, **k): pass
    def record_success(self, *a, **k): pass
LOGIN_CIRCUIT = _Circuit()


DB_PATH = BASE_DIR / "starcrafts.db"
MAX_ACCOUNTS = 5000
# Never auto-ban an uploaded ID. A temporary Garena block must not remove an
# account from every future session. Dead IDs are skipped only for the current
# session (see MAX_FAILS_PER_RUN below) and are retried on the next Start.
BAN_AFTER = 1000000
LOG_KEEP = 5000
# OAuth throttling (HTTP 429 error_too_many_requests): pace login starts and
# back off exponentially, shared by every bot of a runner. The pace starts
# fast and slows down automatically when Garena complains, so a fresh VPS IP
# can log in thousands of IDs instead of being stuck at 4 logins/second.
# Every value can be tuned from the .env file.
def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return int(default)


LOGIN_MIN_INTERVAL = max(0.0, _env_float("STAR_LOGIN_MIN_INTERVAL", 0.05))
LOGIN_START_INTERVAL = max(LOGIN_MIN_INTERVAL,
                           _env_float("STAR_LOGIN_START_INTERVAL", 0.10))
LOGIN_MAX_INTERVAL = max(LOGIN_START_INTERVAL,
                         _env_float("STAR_LOGIN_MAX_INTERVAL", 2.0))
# Cap parallel logins / UDP joins independently of the bot count.
LOGIN_CONCURRENCY = max(1, _env_int("STAR_LOGIN_CONCURRENCY", 64))
JOIN_CONCURRENCY = max(1, _env_int("STAR_JOIN_CONCURRENCY", 100000))
LOGIN_SPEEDUP_EVERY = 25
LOGIN_BACKOFF_BASE = 4.0
LOGIN_BACKOFF_MAX = 30.0
LOGIN_RATE_RETRIES = max(1, _env_int("STAR_LOGIN_RATE_RETRIES", 10000))
# Reuse one MajorLogin session for multiple matches. Garena invalidates it
# eventually, so refresh after this many seconds or immediately on failure.
SESSION_TTL = 1800.0


class _GlobalLoginGate:
    """Process-wide OAuth budget shared by every Runner (all maps).

    Without this, N parallel map runs each pace their own logins and open
    N x STAR_LOGIN_CONCURRENCY OAuth requests, which triggers Garena 429s and
    stalls every map through the shared login circuit.  The gate caps the
    in-flight logins and the start rate across all runners and applies one
    shared 429 backoff.
    """

    def __init__(self, limit: int, min_interval: float, start_interval: float,
                 max_interval: float, backoff_base: float,
                 backoff_max: float):
        self._lock = threading.Lock()
        self._limit = max(1, int(limit))
        self._min_interval = max(0.0, float(min_interval))
        self._max_interval = max(self._min_interval, float(max_interval))
        self._interval = max(self._min_interval, float(start_interval))
        self._backoff_base = max(0.1, float(backoff_base))
        self._backoff_max = max(self._backoff_base, float(backoff_max))
        self._in_flight = 0
        self._next_start = 0.0
        self._penalty_until = 0.0
        self._penalty = 0.0
        self._last_note = 0.0
        self._ok = 0

    async def acquire(self) -> None:
        while True:
            wait = 0.05
            with self._lock:
                now = time.monotonic()
                if self._in_flight < self._limit:
                    start_at = max(now, self._next_start, self._penalty_until)
                    if start_at <= now:
                        self._in_flight += 1
                        self._next_start = now + self._interval
                        return
                    wait = start_at - now
            await asyncio.sleep(min(max(wait, 0.01), 0.5))

    def release(self) -> None:
        with self._lock:
            if self._in_flight > 0:
                self._in_flight -= 1

    def is_throttled(self) -> bool:
        return time.monotonic() < self._penalty_until

    def note_rate_limit(self) -> float:
        """Record one 429 and return the shared pause in seconds (0 = muted)."""
        now = time.monotonic()
        with self._lock:
            if now - self._last_note < 2.0:
                return 0.0
            self._last_note = now
            self._penalty = min(self._backoff_max,
                                max(self._backoff_base, self._penalty * 2.0))
            self._penalty_until = max(self._penalty_until, now + self._penalty)
            self._next_start = max(self._next_start, self._penalty_until)
            self._interval = min(self._max_interval,
                                 max(self._min_interval, self._interval * 2.0))
            return self._penalty

    def note_success(self) -> None:
        with self._lock:
            self._ok += 1
            if self._ok % LOGIN_SPEEDUP_EVERY == 0:
                self._interval = max(self._min_interval, self._interval * 0.85)
            if self._penalty:
                self._penalty = (self._penalty / 2
                                 if self._penalty > 2 else 0.0)


GLOBAL_LOGIN_GATE = _GlobalLoginGate(
    LOGIN_CONCURRENCY, LOGIN_MIN_INTERVAL, LOGIN_START_INTERVAL,
    LOGIN_MAX_INTERVAL, LOGIN_BACKOFF_BASE, LOGIN_BACKOFF_MAX)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class _DummyConn:
    def execute(self,*a,**k): return self
    def executemany(self,*a,**k): return self
    def commit(self): pass
    def close(self): pass
    def fetchone(self): return None
    def fetchall(self): return []
    def __enter__(self): return self
    def __exit__(self,*a): pass

def _open_db():
    return _DummyConn()


class StopRequested(Exception):
    pass


class LoginFailed(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        low = message.lower()
        self.ban_worthy = ("jwt" in low) or ("major" in low)


class RateLimited(LoginFailed):
    """OAuth is throttling this IP (HTTP 429 too_many_requests)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.ban_worthy = False


def _is_rate_limit(message: str) -> bool:
    low = (message or "").lower()
    return ("429" in low or "too_many_requests" in low
            or "too many requests" in low)


_UPSTREAM_HINTS = (
    "http 500", "http 502", "http 503", "http 504", "internal server error",
    "bad gateway", "service unavailable", "gateway timeout",
    "timeout", "timed out", "connection reset", "connection aborted",
    "connection refused", "connection error", "remote end closed",
    "broken pipe", "temporarily unavailable",
)


def _is_upstream_error(message: str) -> bool:
    """True only for gateway/network outages - never for account-level
    failures (wrong password, JWT missing, account banned)."""
    low = (message or "").lower()
    if _is_rate_limit(low):
        return True
    return any(hint in low for hint in _UPSTREAM_HINTS)


class Runner:
    def __init__(self, run_id: int, user_id: int, accounts: list, map_code: str,
                 match_time: float, delay: float, rounds: int, concurrency: int,
                 like_api_url: str = "", job_id: str | None = None,
                 points_target: int = 0):
        self.run_id = run_id
        self.user_id = user_id
        self.accounts = accounts
        self.map_code = map_code
        self.match_time = match_time
        self.delay = delay
        self.rounds = rounds
        self.concurrency = max(1, min(100000, concurrency))
        self.like_api_url = (like_api_url or "").strip()
        self._like_refresh_at = 0.0
        # Per-run task: stop after this many successful joins (0 = no target).
        self.points_target = max(0, int(points_target or 0))
        self.total_joins = 0
        self.completed_by_points = False
        # When the job came from the durable queue, terminal match_runs status
        # transitions are owned by the worker (fenced by worker_id+attempt).
        self.job_id = (job_id or "").strip() or None
        self._run_error = None
        self.likes_sent = 0
        self.likes_fail = 0
        self.rounds_done = 0
        self.started_at = time.time()
        self.playing_uids = set()
        self.connecting_uids = set()
        self.bot_states = {}
        self.logs = deque(maxlen=140)
        self.on_stat_change = None
        self.region_override = None
        self.raw_match_start = b""

        self.thread_stop = threading.Event()
        self.joined_uids = set()
        self._joined_once = set()
        self._first_match_logged = False
        self._login_fails = 0
        self.finished = 0
        self._log_count = 0
        self._conn = None
        self._lock = threading.Lock()
        self._executor = None
        self._like_executor = None
        self._like_tasks = set()
        # Reused across rounds: uid -> login session dict.
        self._sessions = {}
        # OAuth logins go through GLOBAL_LOGIN_GATE (one budget for all maps);
        # the join semaphore stays per run.
        self._log_throttle = {}
        self._join_sem = asyncio.Semaphore(
            max(1, min(self.concurrency, JOIN_CONCURRENCY)))
        # Non-blocking SQLite writer. The old engine wrote every join/status
        # from the asyncio thread; at 10k bots those commits blocked the event
        # loop for minutes and most UDP joins timed out.
        self._write_queue = queue.Queue(maxsize=100000)
        self._writer_stop = threading.Event()
        self._writer_thread = None
        # Per-session retry budget: every ID keeps retrying with progressive
        # backoff, so a 429/5xx wave never drops a bot from the run and a full
        # 600/600 can actually stay in matches.
        self._max_fails = max(20, min(50, int(rounds)))

    def _delete_account_now(self, acc: dict, uid: str, reason: str) -> None:
        try:
            acc["_dead"] = True
            self.log("error", f"Account auth failed: {reason[:120]}", uid)
        except Exception:
            pass

    async def _drop_if_dead(self, acc: dict, uid: str) -> bool:
        return False

    def request_stop(self):
        self.thread_stop.set()

    def _emit_stat(self, ev: str):
        cb = self.on_stat_change
        if cb:
            try:
                cb(ev)
            except Exception:
                pass

    def _set_bot_state(self, uid: str, status: str, round_no: int = 0, nick: str = "",
                       region: str = "", device: str = "", proxy: str = ""):
        uid_s = str(uid)
        with self._lock:
            if status == "playing":
                self.connecting_uids.discard(uid_s)
                self.playing_uids.add(uid_s)
            elif status in ("connecting", "login"):
                self.playing_uids.discard(uid_s)
                self.connecting_uids.add(uid_s)
            else:
                self.playing_uids.discard(uid_s)
                self.connecting_uids.discard(uid_s)
            prev = self.bot_states.get(uid_s, {})
            self.bot_states[uid_s] = {
                "uid": uid_s,
                "status": status,
                "round": round_no or prev.get("round", 0),
                "nick": nick or prev.get("nick", ""),
                "region": region or prev.get("region", ""),
                "device": device or prev.get("device", ""),
                "proxy": proxy or prev.get("proxy", ""),
                "ts": time.strftime("%H:%M:%S"),
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "assigned_bots": len(self.accounts),
                "playing_now": len(self.playing_uids),
                "connecting_now": len(self.connecting_uids),
                "total_joins": self.total_joins,
                "unique_joined": len(self.joined_uids),
                "likes_ok": self.likes_sent,
                "likes_fail": self.likes_fail,
                "rounds_done": self.rounds_done,
                "uptime_sec": int(max(0, time.time() - self.started_at)),
                "bots": list(self.bot_states.values())[:60],
                "logs": list(self.logs),
            }

    def _count_join(self, uid: str):
        try:
            with self._lock:
                self.joined_uids.add(str(uid))
                self.total_joins = getattr(self, 'total_joins', 0) + 1
            self._emit_stat("join")
        except Exception:
            pass

    @property
    def stopped(self) -> bool:
        return self.thread_stop.is_set()

    async def _sleep(self, seconds: float):
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            if self.stopped:
                raise StopRequested()
            await asyncio.sleep(min(0.25, end - time.monotonic()))

    async def _login_gate(self):
        """Take one slot from the shared OAuth budget for a login attempt."""
        while True:
            if self.stopped:
                raise StopRequested()
            retry = LOGIN_CIRCUIT.retry_after()
            if retry > 0:
                await asyncio.sleep(min(retry, 1.0))
                continue
            await GLOBAL_LOGIN_GATE.acquire()
            if self.stopped:
                GLOBAL_LOGIN_GATE.release()
                raise StopRequested()
            if LOGIN_CIRCUIT.retry_after() > 0:
                # The circuit opened while we waited for a slot - give it back
                # and wait outside so other maps are not starved of slots.
                GLOBAL_LOGIN_GATE.release()
                continue
            return

    def _note_rate_limit(self, uid: str):
        pause = GLOBAL_LOGIN_GATE.note_rate_limit()
        if pause:
            self.log("warn", f"OAuth rate limit (429) - pausing all logins "
                             f"for {pause:.0f}s", uid)

    def _note_login_ok(self):
        GLOBAL_LOGIN_GATE.note_success()

    # ── DB helpers ──────────────────────────────────────────────
    # Writes are queued to a dedicated thread and committed in batches. Doing
    # them inline from the asyncio loop was the main reason big runs stalled:
    # 10k joins = 30k synchronous commits, so UDP replies arrived after the
    # join timeout. This writer keeps the event loop free.
    def _db(self):
        if self._conn is None:
            self._conn = _open_db()
        return self._conn

    def _writer_alive(self) -> bool:
        return (self._writer_thread is not None
                and self._writer_thread.is_alive())


    def _stop_writer(self):
        return

    def _set_account(self, *a, **k):
        return

    def _bump_matches(self, *a, **k):
        return
    def _enqueue(self, item):
        return


    def _set_account(self, account_id: int, **fields):
        if not fields:
            return
        fields["updated_at"] = _now()
        if self._writer_alive():
            self._enqueue(("account", account_id, fields))
            return
        cols = ", ".join(f"{key} = ?" for key in fields)
        with self._lock:
            try:
                self._db().execute(
                    f"UPDATE bot_accounts SET {cols} WHERE id = ? AND user_id = ?",
                    list(fields.values()) + [account_id, self.user_id])
                self._db().commit()
            except sqlite3.Error:
                pass

    _tag_colors = ["\033[1;95m","\033[1;96m","\033[1;93m","\033[1;92m","\033[1;94m","\033[1;91m"]
    _tag_i = 0
    def log(self, level: str, message: str, uid: str = ""):
        prefix = f"[{uid}] " if uid else ""
        lvl = (level or "INFO").upper()
        if lvl in ("ERROR", "ERR"):
            c = "\033[38;5;196m"
        elif lvl in ("WARN", "WARNING"):
            c = "\033[38;5;226m"
        elif lvl in ("OK", "SUCCESS"):
            c = "\033[38;5;46m"
        else:
            c = "\033[1;97m"  # normal/no-color -> bright white
        reset = "\033[0m"
        Runner._tag_i = (getattr(Runner, "_tag_i", 0) + 1) % len(Runner._tag_colors)
        tc = Runner._tag_colors[Runner._tag_i]
        tag = f"{tc}[STAR LIVE]{reset}"
        norm_lvl = "err" if lvl in ("ERROR", "ERR") else ("warn" if lvl in ("WARN", "WARNING") else ("ok" if lvl in ("OK", "SUCCESS") else "info"))
        with self._lock:
            self.logs.append({"ts": time.strftime("%H:%M:%S"), "level": norm_lvl, "msg": f"{prefix}{message}"})
        line = f"{tag} {c}[{lvl}] {prefix}{message}{reset}"
        print(line, flush=True)

    def _bump_likes(self, n: int = 1):
        """likes_total += n in the DB, immediately (survives stop/restart)."""
        if self._writer_alive():
            self._enqueue(("like", n))
            return
        with self._lock:
            try:
                self._db().execute(
                    "UPDATE entitlements SET likes_total = likes_total + ?"
                    " WHERE user_id = ? AND status = 'active'", (n, self.user_id))
                self._db().commit()
            except sqlite3.Error:
                pass

    def _bump_matches(self, account_id: int):
        """matches_joined += 1 in the DB (atomic, never clobbered)."""
        if self._writer_alive():
            self._enqueue(("inc", account_id))
            return
        with self._lock:
            try:
                self._db().execute(
                    "UPDATE bot_accounts SET matches_joined = matches_joined + 1"
                    " WHERE id = ? AND user_id = ?", (account_id, self.user_id))
                self._db().commit()
            except sqlite3.Error:
                pass

    def _update_run(self, **fields):
        fields = {k: v for k, v in fields.items() if k != "id"}
        if not fields:
            return
        if self._writer_alive():
            self._enqueue(("run", fields))
            return
        cols = ", ".join(f"{key} = ?" for key in fields)
        with self._lock:
            try:
                self._db().execute(
                    f"UPDATE match_runs SET {cols} WHERE id = ? AND user_id = ?",
                    list(fields.values()) + [self.run_id, self.user_id])
                self._db().commit()
            except sqlite3.Error:
                pass

    def _start_writer(self):
        return

    def _writer_loop(self):
        return

    def _flush_batch(self, conn, batch) -> int:
        logs = []
        accounts = {}
        matches_inc = {}
        likes_inc = 0
        run_fields = {}
        for item in batch:
            kind = item[0]
            if kind == "log":
                logs.append(item[1:])
            elif kind == "account":
                _, account_id, fields = item
                accounts.setdefault(account_id, {}).update(fields)
            elif kind == "inc":
                matches_inc[item[1]] = matches_inc.get(item[1], 0) + 1
            elif kind == "like":
                likes_inc += int(item[1])
            elif kind == "run":
                run_fields.update(item[1])
        for attempt in range(2):
            try:
                for account_id, fields in accounts.items():
                    cols = ", ".join(f"{key} = ?" for key in fields)
                    conn.execute(
                        f"UPDATE bot_accounts SET {cols} WHERE id = ? AND user_id = ?",
                        list(fields.values()) + [account_id, self.user_id])
                for account_id, inc in matches_inc.items():
                    conn.execute(
                        "UPDATE bot_accounts SET matches_joined = matches_joined + ?"
                        " WHERE id = ? AND user_id = ?",
                        (inc, account_id, self.user_id))
                if likes_inc:
                    conn.execute(
                        "UPDATE entitlements SET likes_total = likes_total + ?"
                        " WHERE user_id = ? AND status = 'active'",
                        (likes_inc, self.user_id))
                if run_fields:
                    cols = ", ".join(f"{key} = ?" for key in run_fields)
                    conn.execute(
                        f"UPDATE match_runs SET {cols} WHERE id = ? AND user_id = ?",
                        list(run_fields.values()) + [self.run_id, self.user_id])
                if logs:
                    conn.executemany(
                        "INSERT INTO bot_logs (user_id, job_id, level, message, created_at)"
                        " VALUES (?, ?, ?, ?, ?)",
                        [(self.user_id, self.job_id, level, message, stamp)
                         for level, message, stamp in logs])
                conn.commit()
                return len(logs)
            except sqlite3.Error as exc:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                low = str(exc).lower()
                if attempt == 0 and ("locked" in low or "busy" in low):
                    time.sleep(0.1)
                    continue
                return 0
        return 0

    # ── main entry ──────────────────────────────────────────────
    async def _watch_stop(self, tasks: list, monitor):
        """Cancel every in-flight bot as soon as stop is requested.

        Without this, bots blocked in login / TCP connect / UDP joins would
        finish their current step before noticing the stop flag, which made
        Stop feel unresponsive.
        """
        while not self.stopped:
            await asyncio.sleep(0.1)
        if not monitor.done():
            monitor.cancel()
        for task in tasks:
            if not task.done():
                task.cancel()

    async def run(self):
        try:
            self._start_writer()
            loop = asyncio.get_running_loop()
            self._executor = ThreadPoolExecutor(
                max_workers=max(1, min(self.concurrency, LOGIN_CONCURRENCY)),
                thread_name_prefix=f"star-login-{self.user_id}")
            self._like_executor = ThreadPoolExecutor(
                max_workers=16,
                thread_name_prefix=f"star-like-{self.user_id}")
            if pm.USE_PROXIES:
                await asyncio.to_thread(pm.load_proxies, False, lambda m: self.log("info", m))
                pst = pm.proxy_stats()
                if pst["usable"] > 0:
                    self.log("ok", f"PROXY ON: {pst['usable']} usable (1 ID = 1 Device = 1 Proxy, rotates every play)")
                else:
                    self.log("warn", "PROXY pool empty — falling back to direct network")
            map_id, is_craftland = parse_map_code(self.map_code)
            self.raw_match_start = build_match_start(self.map_code)
            kind = "CRAFTLAND" if is_craftland else "BR"
            self.log("info", f"[STAR] BOT START · MAP {map_id} ({kind}) · "
                             f"{len(self.accounts)} accounts · "
                             f"concurrency {self.concurrency} · "
                             f"{self.rounds} round(s)")
            self._update_run(status="running", started_at=_now())

            sem = asyncio.Semaphore(self.concurrency)
            tasks = [asyncio.create_task(self._bot_loop(acc, sem))
                     for acc in self.accounts]
            monitor = asyncio.create_task(self._monitor())
            watcher = asyncio.create_task(self._watch_stop(tasks, monitor))
            results = None
            try:
                results = await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                if not monitor.done():
                    monitor.cancel()
                if not watcher.done():
                    watcher.cancel()
                await asyncio.gather(monitor, watcher, return_exceptions=True)

            for res in results or ():
                if isinstance(res, asyncio.CancelledError):
                    continue
                if isinstance(res, BaseException):
                    self.log("error", f"Bot task crashed: {res!r}")

            if self.stopped:
                done = self.completed_by_points
                if self.job_id is None:
                    self._update_run(status="completed" if done else "stopped",
                                     stopped_at=_now(),
                                     joined=len(self.joined_uids),
                                     points=self.total_joins // 3)
                self.log("warn", "Runner stopped: points target reached"
                         if done else "Runner stopped by user")
            else:
                if self.job_id is None:
                    self._update_run(status="completed", stopped_at=_now(),
                                     joined=len(self.joined_uids),
                                     points=self.total_joins // 3)
                self.log("info", f"Runner completed · "
                                 f"{len(self.joined_uids)} account(s) joined")
        except StopRequested:
            if self.job_id is None:
                self._update_run(status="completed" if self.completed_by_points
                                 else "stopped", stopped_at=_now(),
                                 joined=len(self.joined_uids),
                                 points=self.total_joins // 3)
            self.log("warn", "Runner stopped by user")
        except asyncio.CancelledError:
            if self.job_id is None:
                self._update_run(status="completed" if self.completed_by_points
                                 else "stopped", stopped_at=_now(),
                                 joined=len(self.joined_uids),
                                 points=self.total_joins // 3)
            self.log("warn", "Runner stopped by user")
        except Exception as exc:
            if self.job_id is not None:
                # Queue-owned jobs: the worker records the failure and decides
                # whether to retry with backoff (fenced by worker_id+attempt).
                self._run_error = exc
                self.log("error", f"Runner crashed: {exc}")
                raise
            self._update_run(status="failed", stopped_at=_now())
            self.log("error", f"Runner crashed: {exc}")
        finally:
            if self._like_tasks:
                try:
                    await asyncio.wait(list(self._like_tasks), timeout=5.0)
                except Exception:
                    pass
                for task in list(self._like_tasks):
                    if not task.done():
                        task.cancel()
            if self._like_executor is not None:
                try:
                    self._like_executor.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                self._like_executor = None
            if self._executor is not None:
                try:
                    self._executor.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                self._executor = None
            with self._lock:
                for _u in list(self.playing_uids | self.connecting_uids):
                    if _u in self.bot_states:
                        self.bot_states[_u]["status"] = "stopped"
                self.playing_uids.clear()
                self.connecting_uids.clear()
            self._stop_writer()
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    async def _monitor(self):
        while True:
            await asyncio.sleep(3)
            try:
                self._update_run(joined=len(self.joined_uids),
                                 total_bots=len(self.accounts),
                                 points=self.total_joins // 3)
            except Exception:
                pass

    # ── per-account loop ────────────────────────────────────────
    async def _bot_loop(self, acc: dict, sem: asyncio.Semaphore):
        # Never skip an account because a previous session marked it banned.
        # The app resets statuses on Start; even an old row is retried here.
        streak = int(acc.get("fail_streak") or 0)
        uid = acc["uid"]
        round_no = 1
        fail_count = 0
        rate_hits = 0
        max_fails = self._max_fails

        while round_no <= self.rounds:
            if self.stopped:
                return
            wait = self.delay
            async with sem:
                if self.stopped:
                    return
                try:
                    await self._play_round(acc, uid, round_no)
                except asyncio.CancelledError:
                    self._set_account(acc["id"], status="idle")
                    raise
                except StopRequested:
                    self._set_account(acc["id"], status="idle")
                    return
                except RateLimited as exc:
                    # OAuth is throttling us. The global login gate pauses all
                    # logins; this account retries the same round after a
                    # longer wait. Rounds are never burned and the account is
                    # never marked banned for a 429.
                    rate_hits += 1
                    self._set_account(acc["id"], status="offline",
                                      last_error=str(exc))
                    if rate_hits > LOGIN_RATE_RETRIES:
                        self.log("warn",
                                 f"OAuth rate limit {rate_hits}x - skipping"
                                 " this session (not banned)", uid)
                        return
                    wait = min(LOGIN_BACKOFF_MAX, max(
                        self.delay,
                        LOGIN_BACKOFF_BASE * (2 ** min(rate_hits - 1, 5))))
                except LoginFailed as exc:
                    _low = str(exc).lower()
                    if acc.get("_dead") or "jwt/keys" in _low or "jwt not found" in _low:
                        # Deleted on the first JWT failure - no retry and no
                        # 'Login failed' noise, only the banned/refill line.
                        return
                    # No permanent ban. Back off and retry the same round so
                    # a fresh account is not dropped for the whole session
                    # after one temporary MajorLogin/JWT refusal.
                    fail_count += 1
                    streak += 1
                    self._set_account(acc["id"], status="offline",
                                      fail_streak=streak,
                                      last_error=str(exc))
                    if fail_count <= 3 or fail_count % 5 == 0:
                        self.log("warn",
                                 f"Login failed ({fail_count}/{max_fails}): {exc}",
                                 uid)
                    self._login_fails += 1
                    if self._login_fails % 100 == 0:
                        self.log("info",
                                 f"{self._login_fails} login failures so far - "
                                 "Garena is throttling us, bots keep retrying "
                                 "automatically", uid)
                    if fail_count >= max_fails:
                        # Never drop the ID from the run: cool down and retry.
                        self.log("warn",
                                 f"{fail_count}x login fail - cooling down"
                                 " and retrying (not banned)", uid)
                        fail_count = 0
                        wait = 30.0
                    else:
                        wait = min(25.0,
                                   max(2.0, 2.0 * (2 ** min(fail_count - 1, 4))))
                except Exception as exc:
                    fail_count += 1
                    self._set_account(acc["id"], status="offline",
                                      last_error=str(exc))
                    if fail_count <= 3 or fail_count % 5 == 0:
                        self.log("warn",
                                 f"Round error ({fail_count}/{max_fails}): {exc}",
                                 uid)
                    if fail_count >= max_fails:
                        # Keep the ID in the run instead of skipping it.
                        self.log("warn",
                                 f"{fail_count}x round fail - cooling down"
                                 " and retrying", uid)
                        fail_count = 0
                        wait = 30.0
                    else:
                        wait = min(25.0,
                                   max(2.0, 2.0 * (2 ** min(fail_count - 1, 4))))
                else:
                    streak = 0
                    fail_count = 0
                    rate_hits = 0
                    # Atomic DB-side increment: never overwrite the matches a
                    # previous run/rotation already recorded for this ID.
                    self._bump_matches(acc["id"])
                    acc["matches_joined"] = int(acc.get("matches_joined") or 0) + 1
                    self._set_account(acc["id"], status="idle",
                                      fail_streak=0, last_error=None)
                    self.finished += 1
                    self.rounds_done += 1
                    self._emit_stat("round")
                    self._set_bot_state(uid, "cooldown" if round_no < self.rounds else "done", round_no=round_no)
                    done_round = round_no
                    round_no += 1
                    wait = self.delay
                    self.log("info", f"Round {done_round}: MATCH FINISHED ✅", uid)
            if round_no <= self.rounds and not self.stopped:
                try:
                    self.log("info", f"WAIT {int(wait)}s ... RESTART NEXT ROUND", uid)
                    await self._sleep(wait)
                except StopRequested:
                    return

    # ── one full match: TCP login chain + UDP join + keepalive ──
    async def _login_account(self, acc: dict, uid: str, proxy=None, device=None) -> dict:
        # One process-wide OAuth budget across every map (see _GlobalLoginGate).
        await self._login_gate()
        try:
            return await self._login_account_impl(acc, uid, proxy=proxy, device=device)
        finally:
            GLOBAL_LOGIN_GATE.release()

    async def _login_account_impl(self, acc: dict, uid: str, proxy=None, device=None) -> dict:
        try:
            loop = asyncio.get_running_loop()
            region = (acc.get("country") or acc.get("region") or self.region_override or "").strip().upper() or None
            s = await loop.run_in_executor(
                self._executor,
                partial(login, uid, acc["password"], region=region, proxy=proxy, device=device))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            msg = str(exc)
            if _is_upstream_error(msg):
                # Only upstream outages open the shared circuit - one bad
                # account must never pause every other bot.
                LOGIN_CIRCUIT.record_failure(msg)
            low = msg.lower()
            if "jwt/keys" in low or "jwt not found" in low:
                # Strict owner rule: the FIRST JWT failure deletes the ID
                # immediately (no API round-trip, no throttle wait).
                self._delete_account_now(acc, uid, msg)
            else:
                await self._drop_if_dead(acc, uid)
            if _is_rate_limit(msg):
                self._note_rate_limit(uid)
                raise RateLimited(msg) from exc
            raise LoginFailed(msg) from exc
        LOGIN_CIRCUIT.record_success()
        self._note_login_ok()
        s["_login_ts"] = time.time()
        self._sessions[uid] = s
        return s

    async def _tcp_with_retries(self, s: dict):
        last_exc = None
        for attempt in range(2):
            try:
                match = await self._tcp_phase(s)
            except StopRequested:
                raise
            except Exception as exc:
                last_exc = exc
                match = None
            if match is not None:
                return match, None
            if attempt == 0 and not self.stopped:
                await self._sleep(1.5)
        return None, last_exc

    async def _play_round(self, acc: dict, uid: str, round_no: int):
        reg_lbl = str(acc.get("country") or acc.get("region") or self.region_override or "IND").upper()
        play_device = pm.generate_device_profile(uid, reg_lbl)
        play_proxy = pm.acquire_proxy(uid) if pm.USE_PROXIES else None
        px_masked = pm.mask_proxy(play_proxy)
        self._set_bot_state(uid, "connecting", round_no=round_no, region=reg_lbl,
                            device=play_device["model"], proxy=px_masked)
        self.log("info", f"Round {round_no}: START · dev={play_device['model']} · px={px_masked}", uid)

        try:
            # In Proxy Mode: fresh login with new unique device + new unique proxy every round!
            s = None if pm.USE_PROXIES else self._sessions.get(uid)
            fresh = False
            if (s is None
                    or time.time() - float(s.get("_login_ts") or 0) > SESSION_TTL):
                s = await self._login_account(acc, uid, proxy=play_proxy, device=play_device)
                fresh = True
                active_px_m = pm.mask_proxy(s.get("proxy"))
                active_dev = (s.get("device") or play_device).get("model", "")
                self._set_bot_state(uid, "connecting", round_no=round_no,
                                    nick=str(s.get("nickname") or ""),
                                    region=str(s.get("region") or reg_lbl),
                                    device=active_dev, proxy=active_px_m)
                self.log("info", f"Round {round_no}: LOGIN OK · nick={s.get('nickname')!r} · {active_dev} · {active_px_m}", uid)

            match, last_tcp_exc = await self._tcp_with_retries(s)
            if match is None and not fresh and not self.stopped:
                self._sessions.pop(uid, None)
                s = await self._login_account(acc, uid, proxy=play_proxy, device=play_device)
                fresh = True
                self.log("info", f"Round {round_no}: FRESH LOGIN · nick={s.get('nickname')!r}", uid)
                match, last_tcp_exc = await self._tcp_with_retries(s)
            if match is None:
                self._sessions.pop(uid, None)
                detail = f" ({last_tcp_exc})" if last_tcp_exc else ""
                raise RuntimeError(f"no UDP server received{detail}")
            if not self._first_match_logged:
                self._first_match_logged = True
                self.log("info", f"Round {round_no}: match server found - bots joining", uid)
            if self.stopped:
                raise StopRequested()

            join_sem = self._join_sem
            await join_sem.acquire()
            released = [False]

            def _release_join():
                if not released[0]:
                    released[0] = True
                    join_sem.release()

            try:
                joined = await self._udp_phase(match, uid, s, acc,
                                               on_joined=_release_join)
            except Exception:
                self._sessions.pop(uid, None)
                raise
            finally:
                _release_join()
            if not joined:
                self._sessions.pop(uid, None)
                raise RuntimeError("join timeout (no cmd=176)")
            self._count_join(uid)
            # Send workshop like using this play's proxy + device
            task = asyncio.create_task(self._send_workshop_like(s, uid))
            self._like_tasks.add(task)
            task.add_done_callback(self._like_tasks.discard)
        finally:
            # Release proxy lock so next play rotates to a brand new proxy & device
            pm.release_proxy(uid)

    def _like_url_now(self) -> str:
        """Pick up a Likes upgrade instantly - no Stop/Start needed."""
        now = time.monotonic()
        if now - self._like_refresh_at < 30:
            return self.like_api_url
        self._like_refresh_at = now
        try:
            conn = self._db()
            row = conn.execute(
                "SELECT has_like FROM entitlements WHERE user_id = ?"
                " AND status = 'active' ORDER BY id DESC LIMIT 1",
                (self.user_id,)).fetchone()
            cfg = conn.execute(
                "SELECT value FROM settings WHERE key = 'like_api_url'"
            ).fetchone()
            if row is not None and int(row[0] or 0) and cfg is not None and cfg[0]:
                if not self.like_api_url:
                    self.log("info", "Likes enabled on this plan - sending likes now")
                self.like_api_url = cfg[0]
        except Exception:
            pass
        return self.like_api_url

    async def _send_workshop_like(self, s: dict, uid: str):
        loop = asyncio.get_running_loop()
        executor = self._like_executor or self._executor
        try:
            s_proxy = s.get("proxy")
            s_dev = s.get("device")
            s_reg = s.get("region") or self.region_override
            if self.like_api_url:
                fn = partial(send_workshop_api, s["jwt"], self.map_code,
                             self.like_api_url, proxy=s_proxy, device=s_dev)
            else:
                from star_protocol import send_workshop_like as _swl
                fn = partial(_swl, s["jwt"], self.map_code,
                             region=s_reg, proxy=s_proxy, device=s_dev)
            if executor is not None:
                await loop.run_in_executor(executor, fn)
            else:
                await asyncio.to_thread(fn)
        except Exception as exc:
            self.likes_fail += 1
            self._emit_stat("like_fail")
            self.log("warn", f"WORKSHOP LIKE FAILED: {exc}", uid)
            return
        self.likes_sent += 1
        self._bump_likes(1)
        self._emit_stat("like_ok")
        self.log("ok", "LIKE SENT ✅", uid)

    async def _tcp_phase(self, s: dict):
        reader, writer, _via_px = await pm.open_tcp_connection(
            s["host"], s["port"], proxy=s.get("proxy"), timeout=CONNECT_TIMEOUT)
        fr = FrameReader(reader)
        hb_stop = asyncio.Event()
        hb_task = None
        try:
            enc = aes_enc(s["jwt"].encode(), s["key"], s["iv"])
            auth = (bytes([0x8d, region_byte(s["region"])])
                    + int(s["acc_id"]).to_bytes(8, "big")
                    + int(s["kts"]).to_bytes(4, "big")
                    + bytes(4)
                    + int(s["kts"]).to_bytes(4, "big")
                    + len(enc).to_bytes(4, "big") + enc)
            writer.write(auth)
            await writer.drain()

            # drain AUTH response window
            end = time.time() + 2.5
            while time.time() < end:
                if self.stopped:
                    raise StopRequested()
                frame = await fr.next_frame(timeout=0.4)
                if frame is None and reader.at_eof():
                    raise RuntimeError("server closed after AUTH")

            c = (_fv(1, 6) + _fb(2, _fv(1, 3) + _fs(2, "2019121269")
                                 + _fv(3, 2) + _fv(4, 1)))
            writer.write(tcp_frame("1d14", c, s["key"], s["iv"]))
            await writer.drain()
            await self._sleep(0.4)

            writer.write(tcp_frame(MATCH_OPCODE, bytes.fromhex(PRELOAD_HEX),
                                   s["key"], s["iv"]))
            await writer.drain()

            end = time.time() + PRELOAD_WAIT
            while time.time() < end:
                if self.stopped:
                    raise StopRequested()
                frame = await fr.next_frame(timeout=0.4)
                if frame is None:
                    if reader.at_eof():
                        raise RuntimeError("server closed during preload")
                    continue
                op, payload = frame
                if op.hex() != "0e00":
                    continue
                tree = parse_proto(payload)
                if to_int(_first(tree, 4)) == 32:
                    break

            writer.write(tcp_frame(MATCH_OPCODE, self.raw_match_start,
                                   s["key"], s["iv"]))
            await writer.drain()
            hb_task = asyncio.create_task(
                tcp_heartbeat(writer, hb_stop, s, TCP_HEARTBEAT))

            end = time.time() + MATCH_WAIT
            while time.time() < end:
                if self.stopped:
                    raise StopRequested()
                frame = await fr.next_frame(timeout=0.5)
                if frame is None:
                    if reader.at_eof():
                        raise RuntimeError("server closed before match response")
                    continue
                op, payload = frame
                if op.hex() != "0e00":
                    continue
                tree = parse_proto(payload)
                if to_int(_first(tree, 4)) != 16:
                    continue
                inner = _first(tree, 5)
                if isinstance(inner, (bytes, bytearray)):
                    inner = parse_proto(bytes(inner))
                if not isinstance(inner, dict):
                    continue
                udp = to_str(_first(inner, 2))
                if not udp or ":" not in udp:
                    udp = find_udp_server(inner) or ""
                if not udp or ":" not in udp:
                    continue
                return {
                    "udp_server": udp,
                    "udp_key": to_str(_first(inner, 3)),
                    "match_id": to_int(_first(inner, 1)),
                    "room_code": to_str(_first(inner, 19)),
                    "room_name": to_str(_first(inner, 20)),
                    "mask": _resolve_mask(to_str(_first(inner, 42))),
                    "account_id": int(s["acc_id"]),
                }
            return None
        finally:
            hb_stop.set()
            if hb_task is not None:
                try:
                    await asyncio.wait_for(hb_task, timeout=1.0)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    hb_task.cancel()
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except Exception:
                pass

    async def _udp_phase(self, match: dict, uid: str, s: dict, acc: dict,
                         on_joined=None) -> bool:
        try:
            key = bytes.fromhex(match["udp_key"])
        except Exception:
            raise RuntimeError("bad udp_key")
        if len(key) != 16:
            raise RuntimeError("udp_key not 16 bytes")
        mask = match["mask"] or DEFAULT_MASK
        if not (isinstance(mask, str) and len(mask) == 5
                and sorted(mask) == list("01234")):
            mask = DEFAULT_MASK
        try:
            host, port = match["udp_server"].rsplit(":", 1)
            port = int(port)
        except Exception:
            raise RuntimeError("invalid UDP server")

        ip = await resolve_host(host)
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        try:
            sock.connect((ip, port))
        except OSError as exc:
            sock.close()
            raise RuntimeError(f"UDP connect: {exc}")

        recv_orders = set()
        ack_next = [0]
        ack_sent = [0]
        last_ack = [time.time()]
        last_force = [0.0]
        stop_udp = asyncio.Event()
        t_ping = [time.time()]
        cmd176 = [False]
        was_online = [False]
        ping_task = None
        idle_task = None

        async def tx(pkt):
            try:
                await loop.sock_sendall(sock, pkt)
            except OSError as exc:
                raise RuntimeError(f"UDP send: {exc}")

        async def rx(timeout=1.0):
            try:
                return await asyncio.wait_for(
                    loop.sock_recv(sock, 65536), timeout=timeout)
            except asyncio.TimeoutError:
                return None
            except OSError:
                return b""

        async def send_ack(n, force=False):
            ack_sent[0] = n
            last_ack[0] = time.time()
            await tx(pkt_ack(n, key, mask, msg_key=0x68))

        def body_plain(h, pkt):
            off = h["header_len"] + h.get("extra", 0)
            b = pkt[off:off + h["length"]]
            pl = udp_dec(b, key) if h["flags"] & 1 else b
            if h["flags"] & 1:
                pl = strip_tea_pad(pl)
            return pl

        async def handle(data):
            h = decode_header(data, key, mask)
            if not h:
                return None
            if h["cmd"] == 176 and not cmd176[0]:
                # cmd=176 itself confirms the join; mark online before parsing
                # the body so a malformed layout cannot lose the join.
                cmd176[0] = True
                was_online[0] = True
                if on_joined is not None:
                    on_joined()
                self.joined_uids.add(uid)
                self._set_bot_state(uid, "playing", nick=str(s.get("nickname") or ""),
                                    region=str(s.get("region") or ""),
                                    device=str((s.get("device") or {}).get("model") or ""),
                                    proxy=pm.mask_proxy(s.get("proxy")))
                self._set_account(acc["id"], status="online", fail_streak=0,
                                  last_error=None)
                try:
                    eid, _aid, _pos = parse_player_sync(body_plain(h, data))
                except Exception:
                    eid = 0
                if uid not in self._joined_once:
                    self._joined_once.add(uid)
                    detail = f" · entity id {eid}" if eid else ""
                    self.log("ok", f"JOINED match{detail}", uid)
                    total = len(self.joined_uids)
                    if total % 100 == 0:
                        self.log("info", f"JOINED total: {total} accounts")
            oid = h.get("orderId")
            if oid is not None and h["cmd"] != 2:
                # Only reliable (ordered) packets are acknowledged.
                recv_orders.add(oid)
                while ack_next[0] in recv_orders:
                    ack_next[0] += 1
                if oid >= ack_next[0]:
                    ack_next[0] = oid + 1
                await send_ack(max(1, ack_next[0]))
            return h

        async def wait_for(pred, timeout):
            end = time.time() + timeout
            while time.time() < end:
                if self.stopped:
                    raise StopRequested()
                data = await rx(0.5)
                if data is None:
                    continue
                if data == b"":
                    return False
                h = await handle(data)
                if h and pred(h):
                    return True
            return False

        async def ping_loop():
            while not stop_udp.is_set():
                tick = (PING_TICK_BASE - 2 * int(
                    (time.time() - t_ping[0]) * 1000)) & 0xFFFFFFFF
                try:
                    await loop.sock_sendall(sock, pkt_ping(tick, key, mask))
                except OSError:
                    return
                try:
                    await asyncio.wait_for(stop_udp.wait(), timeout=PING_INTERVAL)
                    return
                except asyncio.TimeoutError:
                    pass

        async def idle_loop():
            while not stop_udp.is_set():
                try:
                    await loop.sock_sendall(sock, pkt_idle(key, mask))
                except OSError:
                    return
                try:
                    await asyncio.wait_for(stop_udp.wait(), timeout=IDLE_INTERVAL)
                    return
                except asyncio.TimeoutError:
                    pass

        async def force_ack():
            now = time.time()
            if (recv_orders and now - last_ack[0] > ACK_FORCE_AFTER
                    and now - last_force[0] > 0.2):
                last_force[0] = now
                highest = max(recv_orders) + 1
                if highest > ack_next[0]:
                    ack_next[0] = highest
                    await send_ack(highest, force=True)

        try:
            # pkt_hello with up to 3 tries before giving up on this server.
            hello_ok = False
            for _attempt in range(3):
                if self.stopped:
                    raise StopRequested()
                await tx(pkt_hello(str(match["account_id"]),
                                   str(1000 + int(time.time()) % 9000), key, mask))
                if await wait_for(lambda h: h["cmd"] == 1 and h["msg_key"] != 0x5E, 8.0):
                    hello_ok = True
                    break
            if not hello_ok:
                return False

            # Keepalive loops only run after the server confirmed pkt_hello.
            ping_task = asyncio.create_task(ping_loop())
            idle_task = asyncio.create_task(idle_loop())

            # pkt_auth3043 pair with up to 2 tries.
            auth_ok = False
            for _attempt in range(2):
                if self.stopped:
                    raise StopRequested()
                await tx(pkt_auth3043(1, match["account_id"], match["match_id"],
                                      key, mask, order_id=0, msg_key=0x60))
                await tx(pkt_auth3043(2, match["account_id"], match["match_id"],
                                      key, mask, order_id=1, msg_key=0x5E))
                if await wait_for(lambda h: h["cmd"] in (3044, 3045), 8.0):
                    auth_ok = True
                    break
            if not auth_ok:
                return False

            await self._sleep(1.0)
            join_packets = [
                pkt_prepare447(key, mask, order_id=2, msg_key=0x5E),
                pkt_join448(match["account_id"], match["match_id"],
                            s.get("nickname") or "",
                            self.map_code, match["room_name"],
                            match["udp_server"].rsplit(":", 1)[0],
                            key, mask, order_id=3, msg_key=0x60),
            ] + list(pkt_join_extra(key, mask, first_order_id=4))
            for pkt in join_packets[:2]:
                await tx(pkt)
            for extra in join_packets[2:]:
                await tx(extra)
                await asyncio.sleep(0.2)

            end = time.time() + ENTITY_WAIT
            seen_cmds = []
            burst_at = time.time() + 15.0
            resent = False
            while time.time() < end and not cmd176[0]:
                if self.stopped:
                    raise StopRequested()
                data = await rx(0.4)
                if data is None:
                    await force_ack()
                    if not resent and time.time() >= burst_at:
                        # One extra join burst if 176 has not arrived in 15s.
                        resent = True
                        for pkt in join_packets:
                            await tx(pkt)
                            await asyncio.sleep(0.1)
                    continue
                if data == b"":
                    break
                h = await handle(data)
                if h is not None and len(seen_cmds) < 30:
                    seen_cmds.append(h["cmd"])
            if not cmd176[0]:
                self.log("warn", f"cmd=176 nahi aaya · server cmds: {seen_cmds}", uid)
                return False

            end = time.time() + self.match_time
            while time.time() < end:
                if self.stopped:
                    raise StopRequested()
                data = await rx(0.5)
                if data is None:
                    await force_ack()
                    continue
                if data == b"":
                    break
                await handle(data)
            self._set_account(acc["id"], status="idle")
            return True
        finally:
            if was_online[0]:
                self._set_bot_state(uid, "idle")
                self._set_account(acc["id"], status="idle")
            stop_udp.set()
            for task in (ping_task, idle_task):
                if task is not None and not task.done():
                    task.cancel()
            for task in (ping_task, idle_task):
                if task is not None:
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass
            try:
                sock.close()
            except Exception:
                pass


class RunnerHandle:
    def __init__(self, runner: Runner, on_finished=None):
        self.runner = runner
        # Optional bound callback supplied by the queue worker.  It runs after
        # the runner loop finished and BEFORE the handle is removed from
        # ``manager._runners`` so callers that observe is_running()==False also
        # observe the finalized DB state.
        self.on_finished = on_finished
        self.error = None
        self.thread = threading.Thread(
            target=self._main, name=f"star-runner-{runner.user_id}", daemon=True)

    def start(self):
        self.thread.start()

    def is_alive(self) -> bool:
        return self.thread.is_alive()

    def join(self, timeout: float) -> bool:
        self.thread.join(timeout)
        return not self.thread.is_alive()

    def _main(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self.runner.run())
        except BaseException as exc:  # noqa: BLE001 - recorded for the worker
            self.error = exc
        finally:
            try:
                loop.close()
            except Exception:
                pass
            if self.on_finished is not None:
                try:
                    self.on_finished(self)
                except Exception:
                    pass
            try:
                manager._finished(self.runner.user_id, self)
            except Exception:
                pass


class RunnerManager:
    """Registry of live runners.

    Keyed by ``user:job`` so one admin can drive several map runs at once.
    The public helpers still work per user (is_running/stop/activity) and act
    on every live handle of that user.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._runners = {}

    @staticmethod
    def _key(user_id, tag) -> str:
        return f"{int(user_id)}:{tag}"

    def _handles(self, user_id: int) -> list:
        with self._lock:
            return [h for h in self._runners.values()
                    if int(h.runner.user_id) == int(user_id)]

    def handles_for(self, user_id: int) -> list:
        return self._handles(user_id)

    def is_running(self, user_id: int) -> bool:
        return any(h.thread.is_alive() for h in self._handles(user_id))

    def running_ids(self) -> set:
        with self._lock:
            return {int(h.runner.user_id) for h in self._runners.values()
                    if h.thread.is_alive()}

    def is_stopping(self, user_id: int) -> bool:
        return any(h.thread.is_alive() and h.runner.stopped
                   for h in self._handles(user_id))

    def activity_counts(self, user_id: int) -> dict:
        handles = [h for h in self._handles(user_id) if h.thread.is_alive()]
        return {"likes": sum(int(getattr(h.runner, "likes_sent", 0))
                             for h in handles),
                "like_status": ""}

    def start(self, *, run_id: int, user_id: int, accounts: list,
              map_code: str, match_time: float, delay: float,
              rounds: int, concurrency: int,
              like_api_url: str = "", job_id: str | None = None,
              points_target: int = 0, allow_multiple: bool = False) -> None:
        if not allow_multiple and self.is_running(user_id):
            raise RuntimeError("A session is already running for this user")
        runner = Runner(run_id, user_id, accounts, map_code, match_time,
                        delay, rounds, concurrency, like_api_url=like_api_url,
                        job_id=job_id, points_target=points_target)
        handle = RunnerHandle(runner)
        with self._lock:
            self._runners[self._key(user_id, job_id or run_id)] = handle
        handle.start()

    def attach(self, handle: RunnerHandle) -> None:
        """Adopt a handle created by a queue worker and start it.

        The worker builds the Runner/handle itself (it owns job fencing and the
        terminal DB transitions), but the handle must live in the same registry
        as UI-started sessions so Stop, status endpoints and tests see it.
        """
        user_id = handle.runner.user_id
        tag = getattr(handle.runner, "job_id", None) or id(handle)
        with self._lock:
            self._runners[self._key(user_id, tag)] = handle
        handle.start()

    def stop(self, user_id: int, wait: float = 2.5) -> bool:
        """Request stop on every live runner of the user and wait briefly."""
        handles = [h for h in self._handles(user_id) if h.thread.is_alive()]
        if not handles:
            return False
        for handle in handles:
            handle.runner.request_stop()
        deadline = time.monotonic() + max(0.0, wait)
        for handle in handles:
            handle.join(max(0.0, deadline - time.monotonic()))
        return True

    def _finished(self, user_id: int, handle: RunnerHandle):
        with self._lock:
            for key, current in list(self._runners.items()):
                if current is handle:
                    self._runners.pop(key, None)
                    break


manager = RunnerManager()


Runner._run = Runner.run

async def run_termux(accounts, map_code, rounds=1, match_time=150.0, delay=5.0, region=None, concurrency=None):
    """Simple Termux runner using original runner play logic (no DB/web)."""
    norm = []
    for i, a in enumerate(accounts, 1):
        if isinstance(a, dict):
            b = dict(a)
            b.setdefault('id', i)
            b.setdefault('uid', str(a.get('uid') or a.get('user') or ''))
            b.setdefault('password', str(a.get('password') or a.get('pass') or ''))
            b.setdefault('fail_streak', 0)
            b.setdefault('banned', 0)
            b.setdefault('status', 'idle')
            norm.append(b)
    accounts = norm
    # apply region
    import star_protocol as _p
    if region:
        _p._OVERRIDE_REGION = str(region).upper().strip()
    else:
        _p._OVERRIDE_REGION = None

    if concurrency is None:
        concurrency = max(1, min(len(accounts), 100000))
    r = Runner(
        run_id=1, user_id=1, accounts=accounts, map_code=map_code,
        match_time=float(match_time), delay=float(delay), rounds=int(rounds),
        concurrency=int(concurrency), like_api_url="", job_id=None, points_target=0,
    )
    # run without DB writer thread
    r._start_writer = lambda: None
    try:
        await r.run()
    except StopRequested:
        pass
    except KeyboardInterrupt:
        r.request_stop()
        raise

Runner._db_safe = lambda self: _open_db()
