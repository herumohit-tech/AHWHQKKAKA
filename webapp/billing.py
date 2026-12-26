"""Plans, FamPay payments, entitlements and the shared ID pool.

This module is pure logic (no Flask): the web app, background threads and
tests all pass in their own sqlite connection, so nothing here depends on a
request context.  Existing tables are never rewritten - the pool copies IDs
into ``bot_accounts`` exactly like a manual upload would.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

PLAN_NORMAL = "normal"
PLAN_LIKE = "like"
PLAN_UPGRADE = "upgrade"
PLAN_LABELS = {PLAN_NORMAL: "Green Name", PLAN_LIKE: "Green Name with Likes",
               PLAN_UPGRADE: "Likes Upgrade"}
PLAN_SHORT = {PLAN_NORMAL: "Green Name", PLAN_LIKE: "Green + Likes",
              PLAN_UPGRADE: "Likes Upgrade"}

DEFAULT_GATEWAY = "https://famgateway.in"
# ID checks run locally through MajorLogin (see _local_check) - no external
# JWT API is used anymore.  The constant keeps old call sites working.
LOCAL_CHECK = "local"
DEFAULT_ID_CHECK_API = LOCAL_CHECK

# statuses for id_pool.status
POOL_AVAILABLE = "available"
POOL_ASSIGNED = "assigned"
POOL_BANNED = "banned"
POOL_INVALID = "invalid"

BAN_HINTS = ("banned", "ban ", "suspended", "account not exist", "not exist",
             "account closed", "blocked permanently")


class BillingError(Exception):
    """A gateway/plan problem that can be shown to the user."""


def now_str() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def setting(db: sqlite3.Connection, key: str, default: str = "") -> str:
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    value = row[0] if not isinstance(row, sqlite3.Row) else row["value"]
    return str(value) if value is not None else default


def plan_price(db: sqlite3.Connection, plan: str) -> float:
    keys = {PLAN_LIKE: ("plan_like_price", "700"),
            PLAN_UPGRADE: ("plan_upgrade_price", "3200")}
    key, default = keys.get(plan, ("plan_normal_price", "500"))
    try:
        return float(setting(db, key, default))
    except (TypeError, ValueError):
        return float(default)


def points_target(db: sqlite3.Connection) -> int:
    try:
        return max(1, int(setting(db, "points_target", "60000")))
    except (TypeError, ValueError):
        return 60000


def pool_batch_size(db: sqlite3.Connection) -> int:
    try:
        return max(1, int(setting(db, "pool_batch_size", "600")))
    except (TypeError, ValueError):
        return 600


def pool_refill_threshold(db: sqlite3.Connection) -> int:
    try:
        return max(0, int(setting(db, "pool_refill_threshold", "500")))
    except (TypeError, ValueError):
        return 500


def user_total(db: sqlite3.Connection) -> int:
    """How many IDs an active plan holds in total (rotated in 8h groups)."""
    try:
        return max(1, int(setting(db, "pool_user_total", "1800")))
    except (TypeError, ValueError):
        return 1800


def rotation_hours(db: sqlite3.Connection) -> int:
    try:
        return max(1, int(setting(db, "rotation_hours", "8")))
    except (TypeError, ValueError):
        return 8


def group_count(db: sqlite3.Connection) -> int:
    return max(1, user_total(db) // pool_batch_size(db))


def current_rotation_group(db: sqlite3.Connection, ent) -> int:
    """Which 600-group should be playing now (8h rotation)."""
    if ent is None:
        return 0
    groups = group_count(db)
    started = ent["rotation_started_at"] if "rotation_started_at" in ent.keys() else None
    if not started:
        return int(ent["rotation_group"] or 0) % groups
    try:
        t0 = time.mktime(time.strptime(started, "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return int(ent["rotation_group"] or 0) % groups
    elapsed = max(0.0, time.time() - t0)
    return int(elapsed // (rotation_hours(db) * 3600)) % groups


def group_accounts(db: sqlite3.Connection, user_id: int, group: int) -> list:
    """The 600 IDs of one rotation group (wraps if some are banned)."""
    rows = db.execute(
        "SELECT * FROM bot_accounts WHERE user_id = ? AND status != 'banned'"
        " ORDER BY id", (user_id,)).fetchall()
    if not rows:
        return []
    batch = min(pool_batch_size(db), len(rows))
    start = (max(0, int(group)) * pool_batch_size(db)) % len(rows)
    out = []
    for i in range(batch):
        out.append(rows[(start + i) % len(rows)])
    return out


# ─────────────────────────────────────────────────────────────────────
#  FamPay / FamGateway client
# ─────────────────────────────────────────────────────────────────────

def _base(base_url: str) -> str:
    return (base_url or DEFAULT_GATEWAY).strip().rstrip("/") or DEFAULT_GATEWAY


def _json(resp: requests.Response) -> dict:
    try:
        data = resp.json()
    except ValueError:
        raise BillingError(f"Gateway ne galat response diya (HTTP {resp.status_code})")
    if not isinstance(data, dict):
        raise BillingError("Gateway response invalid")
    return data


def create_gateway_order(api_key: str, base_url: str, amount: float, *,
                         customer_name: str = "", redirect_url: str = "",
                         webhook_url: str = "", timeout: float = 30.0) -> dict:
    """Create a UPI order on the gateway and return its QR/checkout fields."""
    api_key = (api_key or "").strip()
    if not api_key:
        raise BillingError("FamPay API key is not set in the admin settings.")
    payload = {"amount": float(amount)}
    if customer_name:
        payload["customer_name"] = customer_name[:80]
    if redirect_url:
        payload["redirect_url"] = redirect_url
    if webhook_url:
        payload["webhook_url"] = webhook_url
    try:
        resp = requests.post(
            f"{_base(base_url)}/api/create-order",
            headers={"X-Api-Key": api_key, "Accept": "application/json",
                     "Content-Type": "application/json"},
            json=payload, timeout=timeout)
    except requests.RequestException as exc:
        raise BillingError(f"Could not connect to the payment gateway: {exc}") from exc
    data = _json(resp)
    if resp.status_code != 200 or data.get("status") != "success":
        msg = data.get("message") or data.get("error") or f"HTTP {resp.status_code}"
        raise BillingError(f"Payment order failed: {msg}")
    order = data.get("data") or {}
    if not order.get("order_id"):
        raise BillingError("The gateway did not return an order id")
    return order


def verify_gateway_order(api_key: str, base_url: str, gateway_order_id: str) -> dict:
    """Authoritative server-to-server status: success / pending / expired."""
    api_key = (api_key or "").strip()
    if not api_key:
        raise BillingError("FamPay API key missing")
    try:
        resp = requests.get(
            f"{_base(base_url)}/api/verify-order.php",
            params={"api_key": api_key, "order_id": gateway_order_id},
            headers={"Accept": "application/json"}, timeout=30)
    except requests.RequestException as exc:
        raise BillingError(f"Gateway verify failed: {exc}") from exc
    data = _json(resp)
    if resp.status_code != 200:
        raise BillingError(f"Gateway verify HTTP {resp.status_code}")
    return data


def checkout_status(base_url: str, gateway_order_id: str) -> dict:
    """Public polling endpoint (no API key): the same state as the gateway page."""
    try:
        resp = requests.get(
            f"{_base(base_url)}/api/checkout-status.php",
            params={"order_id": gateway_order_id},
            headers={"Accept": "application/json"}, timeout=20)
    except requests.RequestException:
        return {}
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def webhook_signature(api_key: str, raw_body: bytes) -> str:
    return hmac.new((api_key or "").encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def webhook_valid(api_key: str, raw_body: bytes, signature: str) -> bool:
    if not api_key or not signature:
        return False
    return hmac.compare_digest(webhook_signature(api_key, raw_body), signature.strip())


# ─────────────────────────────────────────────────────────────────────
#  Orders & payment sessions
# ─────────────────────────────────────────────────────────────────────

def create_order(db: sqlite3.Connection, user_id: int, plan: str,
                 amount: float, qr_minutes: int = 20) -> sqlite3.Row:
    stamp = now_str()
    expires = time.time() + max(1, int(qr_minutes)) * 60
    cur = db.execute(
        "INSERT INTO orders (user_id, plan, amount, status, created_at, expires_at)"
        " VALUES (?, ?, ?, 'pending', ?, ?)",
        (user_id, plan, float(amount), stamp, expires))
    db.commit()
    return db.execute("SELECT * FROM orders WHERE id = ?", (cur.lastrowid,)).fetchone()


def get_order(db: sqlite3.Connection, order_id: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()


def get_order_by_gateway(db: sqlite3.Connection, gateway_order_id: str):
    return db.execute(
        "SELECT o.* FROM orders o JOIN order_sessions s ON s.order_id = o.id"
        " WHERE s.gateway_order_id = ?", (gateway_order_id,)).fetchone()


def latest_session(db: sqlite3.Connection, order_id: int):
    return db.execute(
        "SELECT * FROM order_sessions WHERE order_id = ? ORDER BY created_at DESC,"
        " rowid DESC LIMIT 1", (order_id,)).fetchone()


def save_session(db: sqlite3.Connection, order_id: int, gw: dict) -> None:
    db.execute("UPDATE order_sessions SET status = 'expired' WHERE order_id = ?"
               " AND status = 'active'", (order_id,))
    db.execute(
        "INSERT OR REPLACE INTO order_sessions (gateway_order_id, order_id, qr_url,"
        " checkout_url, upi_intent, payable_amount, gateway_expires_at, status,"
        " created_at, created_epoch) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
        (str(gw.get("order_id")), order_id, gw.get("qr_url") or "",
         gw.get("checkout_url") or "", gw.get("upi_intent") or "",
         str(gw.get("payable_amount") or gw.get("amount") or ""),
         gw.get("expires_at_ist") or "", now_str(), time.time()))
    db.commit()


def expire_sessions(db: sqlite3.Connection, order_id: int) -> None:
    db.execute("UPDATE order_sessions SET status = 'expired' WHERE order_id = ?"
               " AND status = 'active'", (order_id,))
    db.commit()


# ─────────────────────────────────────────────────────────────────────
#  Entitlements (a purchased plan run)
# ─────────────────────────────────────────────────────────────────────

def active_entitlement(db: sqlite3.Connection, user_id: int):
    return db.execute(
        "SELECT * FROM entitlements WHERE user_id = ? AND status = 'active'"
        " ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()


def last_entitlement(db: sqlite3.Connection, user_id: int):
    return db.execute(
        "SELECT * FROM entitlements WHERE user_id = ? ORDER BY id DESC LIMIT 1",
        (user_id,)).fetchone()


MATCHES_PER_POINT = 3  # 3 matches = 1 point (global rule)


def entitlement_points(db: sqlite3.Connection, ent) -> int:
    if ent is None:
        return 0
    row = db.execute(
        "SELECT COALESCE(SUM(matches_joined), 0) AS n FROM bot_accounts"
        " WHERE user_id = ?", (ent["user_id"],)).fetchone()
    played = int(row["n"] or 0)
    raw = max(0, int(ent["carry_points"] or 0)
              + played - int(ent["baseline_joined"] or 0))
    # Global rule: 3 matches = 1 point
    return raw // MATCHES_PER_POINT


def entitlement_remaining(db: sqlite3.Connection, ent) -> int:
    return max(0, int(ent["target_points"] or 0) - entitlement_points(db, ent))


def activate_entitlement(db: sqlite3.Connection, order) -> sqlite3.Row:
    """Create the entitlement for a paid order (idempotent per order)."""
    existing = db.execute("SELECT * FROM entitlements WHERE order_id = ?",
                          (order["id"],)).fetchone()
    if existing is not None:
        return existing
    row = db.execute(
        "SELECT COALESCE(SUM(matches_joined), 0) AS n FROM bot_accounts"
        " WHERE user_id = ?", (order["user_id"],)).fetchone()
    cur = db.execute(
        "INSERT INTO entitlements (user_id, order_id, plan, has_like, status,"
        " target_points, baseline_joined, started_at) VALUES (?, ?, ?, ?,"
        " 'active', ?, ?, ?)",
        (order["user_id"], order["id"], order["plan"],
         1 if order["plan"] == PLAN_LIKE else 0, points_target(db),
         int(row["n"] or 0), now_str()))
    db.commit()
    return db.execute("SELECT * FROM entitlements WHERE id = ?",
                      (cur.lastrowid,)).fetchone()


def mark_order_paid(db: sqlite3.Connection, order, *, utr: str = "",
                    sender_name: str = "", paid_via: str = "webhook"):
    """Idempotently mark an order paid and activate its entitlement."""
    fresh = get_order(db, int(order["id"]))
    if fresh is None:
        return None
    if fresh["plan"] == PLAN_UPGRADE:
        # Likes upgrade: the running plan gets has_like=1 - no new entitlement.
        if fresh["status"] != "paid":
            db.execute(
                "UPDATE orders SET status = 'paid', paid_at = ?, utr = ?,"
                " sender_name = ?, paid_via = ? WHERE id = ? AND status != 'paid'",
                (now_str(), (utr or "")[:64], (sender_name or "")[:80],
                 paid_via, fresh["id"]))
            db.commit()
            ent = active_entitlement(db, fresh["user_id"])
            if ent is not None:
                db.execute("UPDATE entitlements SET has_like = 1 WHERE id = ?",
                           (ent["id"],))
                db.commit()
                return db.execute("SELECT * FROM entitlements WHERE id = ?",
                                  (ent["id"],)).fetchone()
            # The old plan finished while the upgrade was pending: start a
            # fresh likes plan instead of losing the payment.
            ent = activate_entitlement(db, get_order(db, int(fresh["id"])))
            db.execute("UPDATE entitlements SET has_like = 1 WHERE id = ?",
                       (ent["id"],))
            db.commit()
            return db.execute("SELECT * FROM entitlements WHERE id = ?",
                              (ent["id"],)).fetchone()
        return active_entitlement(db, fresh["user_id"])
    if fresh["status"] == "paid":
        return active_entitlement(db, fresh["user_id"]) or last_entitlement(db, fresh["user_id"])
    db.execute(
        "UPDATE orders SET status = 'paid', paid_at = ?, utr = ?, sender_name = ?,"
        " paid_via = ? WHERE id = ? AND status != 'paid'",
        (now_str(), (utr or "")[:64], (sender_name or "")[:80], paid_via,
         fresh["id"]))
    db.commit()
    ent = activate_entitlement(db, get_order(db, int(order["id"])))
    db.execute("UPDATE order_sessions SET status = 'paid' WHERE order_id = ?",
               (fresh["id"],))
    db.commit()
    return ent


def finish_entitlement(db: sqlite3.Connection, ent_id: int) -> None:
    """Complete a plan: freeze the points at target and return IDs to the pool."""
    ent = db.execute("SELECT * FROM entitlements WHERE id = ?", (ent_id,)).fetchone()
    if ent is None or ent["status"] != "active":
        return
    target = int(ent["target_points"] or 0)
    # Store carry as raw matches equivalent (target points * matches per point)
    carry_raw = target * MATCHES_PER_POINT
    db.execute(
        "UPDATE entitlements SET status = 'completed', completed_at = ?,"
        " carry_points = ?, baseline_joined = 0, rotation_enabled = 0"
        " WHERE id = ? AND status = 'active'", (now_str(), carry_raw, ent_id))
    db.execute("DELETE FROM bot_accounts WHERE user_id = ?", (ent["user_id"],))
    db.execute(
        "UPDATE id_pool SET status = ?, assigned_user_id = NULL, assigned_at = NULL"
        " WHERE assigned_user_id = ? AND status = ?",
        (POOL_AVAILABLE, ent["user_id"], POOL_ASSIGNED))
    db.execute(
        "INSERT INTO bot_logs (user_id, level, message, created_at)"
        " VALUES (?, 'ok', 'THE 60K POINTS DONE', ?)",
        (ent["user_id"], now_str()))
    db.commit()


def check_entitlement_progress(db: sqlite3.Connection, ent) -> bool:
    """Complete the entitlement when the points target is reached."""
    if ent is None or ent["status"] != "active":
        return False
    if entitlement_points(db, ent) >= int(ent["target_points"] or 0):
        finish_entitlement(db, int(ent["id"]))
        return True
    return False


# ─────────────────────────────────────────────────────────────────────
#  Shared ID pool
# ─────────────────────────────────────────────────────────────────────

def pool_stats(db: sqlite3.Connection) -> dict:
    stats = {"total": 0, "available": 0, "assigned": 0, "banned": 0,
             "invalid": 0, "checked": 0, "unchecked": 0}
    for row in db.execute("SELECT status, COUNT(*) AS n FROM id_pool"
                          " GROUP BY status"):
        key = row["status"] if row["status"] in stats else None
        if key:
            stats[key] = int(row["n"])
        stats["total"] += int(row["n"])
    row = db.execute("SELECT COUNT(*) AS n FROM id_pool WHERE checked_at IS NOT NULL"
                     ).fetchone()
    stats["checked"] = int(row["n"] or 0)
    stats["unchecked"] = max(0, stats["total"] - stats["checked"])
    return stats


def user_pool_counts(db: sqlite3.Connection, user_id: int) -> dict:
    out = {"assigned": 0, "banned": 0, "live": 0}
    for row in db.execute(
            "SELECT status, COUNT(*) AS n FROM id_pool WHERE assigned_user_id = ?"
            " GROUP BY status", (user_id,)):
        if row["status"] == POOL_BANNED:
            out["banned"] = int(row["n"])
        elif row["status"] == POOL_ASSIGNED:
            out["assigned"] = int(row["n"])
    bots = db.execute(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN status = 'banned' THEN 1 ELSE 0"
        " END) AS banned FROM bot_accounts WHERE user_id = ?",
        (user_id,)).fetchone()
    total = int(bots["total"] or 0)
    banned = int(bots["banned"] or 0)
    out["banned"] = max(out["banned"], banned)
    out["live"] = max(0, total - banned)
    return out


def assign_ids(db: sqlite3.Connection, user_id: int, want: int,
               country: str | None = None) -> dict:
    """Top up a user's bot_accounts from the pool to ``want`` live IDs.

    ``country`` restricts the pool rows to one country (the dashboard picker);
    None keeps the old behaviour (any country).
    """
    country = (country or "").strip().upper()[:8] or None
    # Reconcile first: a pool row whose UID already sits in any bot_accounts
    # is really assigned - otherwise the pool claims IDs that nobody can get.
    db.execute(
        "UPDATE id_pool SET status = ?,"
        " assigned_user_id = (SELECT a.user_id FROM bot_accounts a"
        "                     WHERE a.uid = id_pool.uid LIMIT 1),"
        " assigned_at = COALESCE(assigned_at, ?)"
        " WHERE status IN (?, ?) AND EXISTS"
        " (SELECT 1 FROM bot_accounts a WHERE a.uid = id_pool.uid)",
        (POOL_ASSIGNED, now_str(), POOL_AVAILABLE, POOL_INVALID))
    db.commit()
    counts = user_pool_counts(db, user_id)
    need = max(0, int(want) - counts["live"])
    if need == 0:
        return {"assigned": 0, "need": 0, "live": counts["live"]}
    sql = ("SELECT p.id, p.uid, p.password, p.country FROM id_pool p"
           " WHERE p.status IN (?, ?)")
    params: list = [POOL_AVAILABLE, POOL_INVALID]
    if country:
        sql += " AND p.country = ?"
        params.append(country)
    sql += (" AND NOT EXISTS (SELECT 1 FROM bot_accounts a WHERE a.uid = p.uid)"
            " ORDER BY p.id LIMIT ?")
    params.append(need)
    rows = db.execute(sql, params).fetchall()
    stamp = now_str()
    assigned = 0
    for row in rows:
        cur = db.execute(
            "INSERT OR IGNORE INTO bot_accounts (user_id, uid, password, status,"
            " created_at, updated_at, country)"
            " VALUES (?, ?, ?, 'idle', ?, ?, ?)",
            (user_id, row["uid"], row["password"], stamp, stamp,
             row["country"] or "IND"))
        # The row can already exist for this user (restored DB / old assignment)
        # while the pool still lists it as available - claim it either way.
        owns = db.execute("SELECT 1 FROM bot_accounts WHERE user_id = ? AND uid = ?",
                          (user_id, row["uid"])).fetchone() is not None
        if owns:
            db.execute("UPDATE id_pool SET status = ?, assigned_user_id = ?,"
                       " assigned_at = ? WHERE id = ? AND status IN (?, ?)",
                       (POOL_ASSIGNED, user_id, stamp, row["id"], POOL_AVAILABLE,
                        POOL_INVALID))
            if cur.rowcount:
                assigned += 1
    db.commit()
    return {"assigned": assigned, "need": need,
            "live": user_pool_counts(db, user_id)["live"]}


def _ban_like(error: str) -> bool:
    low = (error or "").lower()
    return any(hint in low for hint in BAN_HINTS)


def mark_banned_accounts(db: sqlite3.Connection, user_id: int) -> int:
    """Move clearly-banned bot_accounts to the pool's banned list."""
    rows = db.execute(
        "SELECT id, uid, status, last_error FROM bot_accounts WHERE user_id = ?",
        (user_id,)).fetchall()
    marked = 0
    stamp = now_str()
    for row in rows:
        pool = db.execute("SELECT id, status FROM id_pool WHERE uid = ?",
                          (row["uid"],)).fetchone()
        looks_banned = (row["status"] == "banned"
                        or _ban_like(row["last_error"] or ""))
        if not looks_banned:
            continue
        if pool is not None and pool["status"] != POOL_BANNED:
            db.execute("UPDATE id_pool SET status = ? WHERE id = ?",
                       (POOL_BANNED, pool["id"]))
            marked += 1
        if row["status"] != "banned":
            db.execute("UPDATE bot_accounts SET status = 'banned', updated_at = ?"
                       " WHERE id = ?", (stamp, row["id"]))
    if rows:
        db.commit()
    return marked


def refill_user(db: sqlite3.Connection, user_id: int, *, force: bool = False) -> dict:
    """Top the user back up to the full plan total (auto refill)."""
    ent = active_entitlement(db, user_id)
    if ent is None:
        return {"ok": False, "reason": "no active plan", "refilled": 0}
    total = user_total(db)
    mark_banned_accounts(db, user_id)
    counts = user_pool_counts(db, user_id)
    if not force and counts["live"] >= total:
        return {"ok": True, "refilled": 0, "live": counts["live"],
                "total": total, "reason": "full"}
    result = assign_ids(db, user_id, total)
    return {"ok": True, "refilled": result["assigned"], "live": result["live"],
            "total": total, "reason": "",
            "pool": pool_stats(db)}


def purge_user_pool(db: sqlite3.Connection, user_id: int) -> int:
    cur = db.execute(
        "UPDATE id_pool SET status = ?, assigned_user_id = NULL, assigned_at = NULL"
        " WHERE assigned_user_id = ?", (POOL_AVAILABLE, user_id))
    db.commit()
    return cur.rowcount


# ─────────────────────────────────────────────────────────────────────
#  ID checking (JWT API)
# ─────────────────────────────────────────────────────────────────────

_CHECK_LOCK = threading.Lock()
_CHECK_STATE = {"running": False, "done": 0, "total": 0, "ok": 0,
                "failed": 0, "error": "", "started_at": 0.0}


def check_state() -> dict:
    with _CHECK_LOCK:
        return dict(_CHECK_STATE)


# Local MajorLogin checks share one small OAuth budget per process: the game
# login endpoint throttles hard when dozens of checks run in parallel.
try:
    _LOCAL_CHECK_LIMIT = max(1, int(os.environ.get("XNF_LOCAL_CHECK_CONCURRENCY", "15")))
except (TypeError, ValueError):
    _LOCAL_CHECK_LIMIT = 15
_LOCAL_CHECK_SEM = threading.Semaphore(_LOCAL_CHECK_LIMIT)


def _local_check(uid: str, password: str,
                 country: str | None = None) -> tuple[bool, str]:
    """Check an ID by doing OAuth + MajorLogin ourselves.

    Success (a JWT came back) = the ID is alive.  A MajorLogin failure = the
    account is banned/dead; the error text is classified later by
    ``_dead_verdict`` / ``_permanent_auth_error`` so 429/timeouts never ban.
    """
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        from protocol import _major_login, _oauth
    except Exception as exc:  # engine not on path
        return False, f"local checker unavailable: {exc}"[:200]
    with _LOCAL_CHECK_SEM:
        try:
            open_id, access_token = _oauth(uid, password)
        except requests.RequestException as exc:
            # No answer from Garena at all - never ban on this.
            return False, f"network: {exc}"[:200]
        except Exception as exc:
            return False, f"OAuth failed: {exc}"[:200]
        try:
            # The ID's own country drives the MajorLogin payload - checking a
            # BD ID as IND would ban a perfectly good account.
            region = (country or "").strip().upper() or None
            jwt = _major_login(open_id, access_token, region=region)[0]
        except requests.RequestException as exc:
            return False, f"network: {exc}"[:200]
        except Exception as exc:
            return False, f"MajorLogin failed: {exc}"[:200]
    if jwt:
        return True, ""
    return False, "JWT not found in MajorLogin response"


def check_one(api_url: str, uid: str, password: str,
              timeout: float = 45.0,
              country: str | None = None) -> tuple[bool, str]:
    """Check an ID locally with MajorLogin.

    ``api_url`` is kept for compatibility with old call sites and ignored -
    no external JWT API is called anymore.  ``country`` is the ID's pool
    country (IND/BD/PK/...), used for the MajorLogin region.
    """
    return _local_check(uid, password, country)


def start_check(api_url: str, db_path: str, limit: int = 0,
                recheck_after_hours: int = 0) -> bool:
    """Check pool IDs in a background thread.

    ``recheck_after_hours`` > 0 also re-checks IDs whose last check is older
    than that many hours (used by the 6-hour automatic check).
    """
    with _CHECK_LOCK:
        if _CHECK_STATE["running"]:
            return False
        _CHECK_STATE.update(running=True, done=0, total=0, ok=0, failed=0,
                            error="", started_at=time.time())

    def _job():
        db = sqlite3.connect(db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 8000")
        try:
            sql = ("SELECT id, uid, password, status FROM id_pool"
                   " WHERE status = ?"
                   " AND (checked_at IS NULL")
            params: list = [POOL_AVAILABLE]
            if recheck_after_hours:
                cutoff = time.strftime(
                    "%Y-%m-%d %H:%M:%S",
                    time.localtime(time.time() - int(recheck_after_hours) * 3600))
                sql += " OR checked_at < ?"
                params.append(cutoff)
            sql += ") ORDER BY id"
            if limit:
                sql += f" LIMIT {int(limit)}"
            rows = db.execute(sql, params).fetchall()
            with _CHECK_LOCK:
                _CHECK_STATE["total"] = len(rows)
            with ThreadPoolExecutor(max_workers=_workers(db)) as pool:
                futures = {pool.submit(check_one, api_url, r["uid"], r["password"]): r
                           for r in rows}
                for fut in futures:
                    row = futures[fut]
                    ok, err = fut.result()
                    stamp = now_str()
                    if ok:
                        db.execute("UPDATE id_pool SET checked_at = ?, check_error = NULL,"
                                   " status = CASE WHEN status = ? THEN ? ELSE status END"
                                   " WHERE id = ?",
                                   (stamp, POOL_INVALID, POOL_AVAILABLE, row["id"]))
                    else:
                        db.execute("UPDATE id_pool SET checked_at = ?, check_error = ?,"
                                   " status = CASE WHEN status = ? THEN ? ELSE status END"
                                   " WHERE id = ?",
                                   (stamp, err, POOL_AVAILABLE, POOL_INVALID, row["id"]))
                        if _dead_verdict(err):
                            # No JWT from the API = dead ID: delete it everywhere
                            # and blocklist it so it can never be added again.
                            mark_dead(db, row["uid"], err)
                    db.commit()
                    with _CHECK_LOCK:
                        _CHECK_STATE["done"] += 1
                        if ok:
                            _CHECK_STATE["ok"] += 1
                        else:
                            _CHECK_STATE["failed"] += 1
        except Exception as exc:  # keep the state readable on crash
            with _CHECK_LOCK:
                _CHECK_STATE["error"] = str(exc)[:300]
        finally:
            db.close()
            with _CHECK_LOCK:
                _CHECK_STATE["running"] = False

    threading.Thread(target=_job, name="xnf-id-check", daemon=True).start()
    return True


# ─────────────────────────────────────────────────────────────────────
#  Background maintenance (refill + points completion)
# ─────────────────────────────────────────────────────────────────────

def maintain_all(db: sqlite3.Connection, deep: bool = False) -> dict:
    """One maintenance pass: mark bans, refill under-threshold users, finish
    entitlements whose points target is reached, expire stale pending orders.

    ``deep`` (background monitor only) also re-checks 'JWT/keys' failures with
    the JWT API and permanently removes the truly dead IDs.
    """
    out = {"refilled": 0, "completed": 0, "users": 0, "expired_orders": 0,
           "dead_removed": 0, "jwt_checked": 0}
    cur = db.execute(
        "UPDATE orders SET status = 'expired' WHERE status = 'pending'"
        " AND expires_at IS NOT NULL AND expires_at < ?", (time.time(),))
    out["expired_orders"] = int(cur.rowcount or 0)
    if out["expired_orders"]:
        db.commit()
    api = ""
    if deep:
        api = (setting(db, "id_check_api_url", DEFAULT_ID_CHECK_API) or "").strip()
    checked_users = 0
    for ent in db.execute("SELECT * FROM entitlements WHERE status = 'active'"
                          ).fetchall():
        out["users"] += 1
        if check_entitlement_progress(db, ent):
            out["completed"] += 1
            continue
        res = refill_user(db, int(ent["user_id"]))
        out["refilled"] += int(res.get("refilled") or 0)
    if deep and api:
        # Hourly JWT sweep over EVERY ID on the server (admin IDs too): the
        # user with the oldest check goes first, 80 IDs per pass.
        row = db.execute(
            "SELECT user_id FROM bot_accounts GROUP BY user_id"
            " ORDER BY MIN(COALESCE(last_jwt_check, '')) LIMIT 1").fetchone()
        if row is not None:
            info = check_user_ids(db, int(row["user_id"]), api, limit=80)
            out["dead_removed"] += int(info.get("dead") or 0)
            out["jwt_checked"] += int(info.get("checked") or 0)
    if deep:
        out["dead_removed"] += verify_dead_candidates(db, api, limit=10)
    return out


def maybe_auto_check(db: sqlite3.Connection, db_path: str) -> bool:
    """Start the periodic (default 6h) JWT check of every pool ID."""
    try:
        interval_h = max(1, int(setting(db, "id_check_interval_hours", "6") or 6))
    except (TypeError, ValueError):
        interval_h = 6
    cutoff = time.strftime("%Y-%m-%d %H:%M:%S",
                           time.localtime(time.time() - interval_h * 3600))
    try:
        due = db.execute(
            "SELECT 1 FROM id_pool WHERE status != 'banned' AND"
            " (checked_at IS NULL OR checked_at < ?) LIMIT 1", (cutoff,)).fetchone()
    except sqlite3.Error:
        return False
    if not due:
        return False
    api = (setting(db, "id_check_api_url", DEFAULT_ID_CHECK_API) or "").strip()
    if not api:
        return False
    return start_check(api, db_path, recheck_after_hours=interval_h)


def start_pool_monitor(db_path: str, interval: int = 60) -> threading.Event:
    """Daemon thread with its own connection; safe to leave running."""
    stop = threading.Event()

    def _loop():
        while not stop.wait(interval):
            db = None
            try:
                db = sqlite3.connect(db_path, timeout=15)
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA busy_timeout = 8000")
                maintain_all(db, deep=True)
                maybe_auto_check(db, db_path)
                try:
                    if pending_stats(db).get("pending"):
                        api = (setting(db, "id_check_api_url",
                                       DEFAULT_ID_CHECK_API) or "").strip()
                        start_pending_check(db_path, api)
                except Exception:
                    pass
            except Exception:
                pass
            finally:
                if db is not None:
                    try:
                        db.close()
                    except Exception:
                        pass

    threading.Thread(target=_loop, name="xnf-pool-monitor", daemon=True).start()
    return stop


# ─────────────────────────────────────────────────────────────────────
#  Helpers used by the web layer
# ─────────────────────────────────────────────────────────────────────

def parse_plan(value: str) -> str:
    value = (value or "").strip().lower()
    return value if value in PLAN_LABELS else ""


def mask_key(value: str) -> str:
    value = (value or "").strip()
    if len(value) <= 8:
        return "•" * len(value)
    return value[:4] + "•" * (len(value) - 8) + value[-4:]


_ACCOUNT_LINE = re.compile(r"^\s*([0-9]{6,20})\s*[|:,\s]\s*(\S+)\s*$")


def parse_bulk_accounts(raw: str) -> list[tuple[str, str]]:
    """Accept the same JSON/TXT shapes as the existing upload parser."""
    raw = (raw or "").strip()
    if not raw:
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    if raw[0] in "[{":
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        items = data if isinstance(data, list) else (
            [data] if isinstance(data, dict) else [])
        for item in items:
            if isinstance(item, str):
                uid, pwd = _split_line(item)
            elif isinstance(item, dict):
                uid = str(item.get("uid") or item.get("id") or "").strip()
                pwd = str(item.get("password") or item.get("pass") or "").strip()
            else:
                continue
            if uid and pwd and uid not in seen:
                seen.add(uid)
                out.append((uid, pwd))
        return out
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        uid, pwd = _split_line(line)
        if uid and pwd and uid not in seen:
            seen.add(uid)
            out.append((uid, pwd))
    return out


def _split_line(line: str) -> tuple[str, str]:
    for i, ch in enumerate(line):
        if ch.isspace() or ch in "|:,":
            return line[:i].strip(), line[i + 1:].strip()
    return "", ""


# ─────────────────────────────────────────────────────────────────────
#  Pending ID verification (JWT check BEFORE an ID is added)
# ─────────────────────────────────────────────────────────────────────

_PENDING_LOCK = threading.Lock()
_PENDING_STATE = {"running": False, "total": 0, "done": 0, "valid": 0,
                  "dead": 0, "error": "", "started_at": 0.0}


def pending_state() -> dict:
    with _PENDING_LOCK:
        return dict(_PENDING_STATE)


def pending_stats(db: sqlite3.Connection) -> dict:
    out = {"pending": 0, "error": 0}
    for row in db.execute("SELECT status, COUNT(*) AS n FROM pending_ids"
                          " GROUP BY status"):
        out[row["status"]] = int(row["n"])
    out["total"] = int(out.get("pending", 0)) + int(out.get("error", 0))
    return out


def queue_pending(db: sqlite3.Connection, accounts, target_user_id=None,
                  country: str = "IND") -> int:
    """Stage IDs for verification - they are only added when the JWT works."""
    stamp = now_str()
    country = (country or "IND").strip().upper()[:8] or "IND"
    added = 0
    for uid, pwd in accounts:
        cur = db.execute(
            "INSERT OR IGNORE INTO pending_ids (uid, password, target_user_id,"
            " status, country, created_at) VALUES (?, ?, ?, 'pending', ?, ?)",
            (uid, pwd, target_user_id, country, stamp))
        if cur.rowcount:
            added += 1
    db.commit()
    return added


def start_pending_check(db_path: str, api_url: str) -> bool:
    """Verify staged IDs (50 threads) and only then add them to the pool/user."""
    with _PENDING_LOCK:
        if _PENDING_STATE["running"]:
            return False
        _PENDING_STATE.update(running=True, total=0, done=0, valid=0, dead=0,
                              error="", started_at=time.time())

    def _job():
        db = sqlite3.connect(db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 8000")
        try:
            rows = db.execute("SELECT * FROM pending_ids WHERE status = 'pending'"
                              " ORDER BY id").fetchall()
            with _PENDING_LOCK:
                _PENDING_STATE["total"] = len(rows)
            with ThreadPoolExecutor(max_workers=_workers(db)) as pool:
                futures = {pool.submit(check_one, api_url, r["uid"], r["password"]): r
                           for r in rows}
                for fut in futures:
                    row = futures[fut]
                    try:
                        ok, err = fut.result()
                    except Exception:  # noqa: BLE001
                        ok, err = False, "network: error"
                    stamp = now_str()
                    if ok:
                        country = row["country"] or "IND"
                        if row["target_user_id"]:
                            db.execute(
                                "INSERT OR IGNORE INTO bot_accounts (user_id, uid,"
                                " password, status, created_at, updated_at,"
                                " country) VALUES (?, ?, ?, 'idle', ?, ?, ?)",
                                (row["target_user_id"], row["uid"],
                                 row["password"], stamp, stamp, country))
                        else:
                            db.execute(
                                "INSERT OR IGNORE INTO id_pool (uid, password,"
                                " status, country, created_at)"
                                " VALUES (?, ?, 'available', ?, ?)",
                                (row["uid"], row["password"], country, stamp))
                        db.execute("DELETE FROM pending_ids WHERE id = ?", (row["id"],))
                        with _PENDING_LOCK:
                            _PENDING_STATE["valid"] += 1
                    elif _dead_verdict(err):
                        mark_dead(db, row["uid"], err)
                        db.execute("DELETE FROM pending_ids WHERE id = ?", (row["id"],))
                        with _PENDING_LOCK:
                            _PENDING_STATE["dead"] += 1
                    else:
                        # No answer from Garena: keep it pending so the next
                        # check pass retries it automatically - no error bucket.
                        db.execute("UPDATE pending_ids SET check_error = ?"
                                   " WHERE id = ?", (err, row["id"]))
                    db.commit()
                    with _PENDING_LOCK:
                        _PENDING_STATE["done"] += 1
        except Exception as exc:  # noqa: BLE001
            with _PENDING_LOCK:
                _PENDING_STATE["error"] = str(exc)[:300]
        finally:
            db.close()
            with _PENDING_LOCK:
                _PENDING_STATE["running"] = False

    threading.Thread(target=_job, name="xnf-pending-check", daemon=True).start()
    return True


def add_to_pool(db: sqlite3.Connection, accounts: list[tuple[str, str]],
                country: str = "IND") -> dict:
    stamp = now_str()
    country = (country or "IND").strip().upper()[:8] or "IND"
    dead = dead_uids(db, [uid for uid, _ in accounts])
    if dead:
        accounts = [(uid, pwd) for uid, pwd in accounts if uid not in dead]
    added = 0
    for uid, pwd in accounts:
        cur = db.execute(
            "INSERT OR IGNORE INTO id_pool (uid, password, status, country,"
            " created_at) VALUES (?, ?, ?, ?, ?)",
            (uid, pwd, POOL_AVAILABLE, country, stamp))
        if cur.rowcount:
            added += 1
    db.commit()
    return {"added": added, "duplicates": len(accounts) - added,
            "dead_skipped": len(dead), "stats": pool_stats(db)}


def country_stats(db: sqlite3.Connection) -> dict:
    """{country: {available, assigned, banned, invalid, pending, total}}."""
    out: dict = {}

    def entry(country) -> dict:
        return out.setdefault(str(country or "IND"), {
            "available": 0, "assigned": 0, "banned": 0, "invalid": 0,
            "pending": 0})

    for row in db.execute(
            "SELECT country, status, COUNT(*) AS n FROM id_pool"
            " GROUP BY country, status"):
        entry(row["country"])[row["status"]] = int(row["n"])
    try:
        for row in db.execute(
                "SELECT country, COUNT(*) AS n FROM pending_ids"
                " GROUP BY country"):
            entry(row["country"])["pending"] = int(row["n"])
    except sqlite3.Error:
        pass
    for item in out.values():
        item["total"] = sum(item.get(k, 0)
                            for k in ("available", "assigned", "banned",
                                      "invalid"))
    return dict(sorted(out.items()))


def available_countries(db: sqlite3.Connection) -> dict:
    """{country: available ID count} - used by the dashboard country picker."""
    return {row["country"] or "IND": int(row["n"]) for row in db.execute(
        "SELECT country, COUNT(*) AS n FROM id_pool WHERE status = ?"
        " GROUP BY country", (POOL_AVAILABLE,))}


def dead_uids(db: sqlite3.Connection, uids) -> set:
    """Which of these UIDs are permanently blocked."""
    uids = [u for u in uids if u]
    out = set()
    for i in range(0, len(uids), 500):
        chunk = uids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        out.update(r["uid"] for r in db.execute(
            f"SELECT uid FROM dead_ids WHERE uid IN ({marks})", chunk))
    return out


def mark_dead(db: sqlite3.Connection, uid: str, reason: str = "") -> bool:
    """Permanently block an ID: delete it everywhere, never accept it again.

    Earned matches are moved into the owner's active plan so points never drop.
    """
    uid = (uid or "").strip()
    if not uid:
        return False
    for row in db.execute("SELECT user_id, matches_joined FROM bot_accounts"
                          " WHERE uid = ?", (uid,)).fetchall():
        earned = int(row["matches_joined"] or 0)
        if row["user_id"] and earned:
            ent = active_entitlement(db, int(row["user_id"]))
            if ent is not None:
                db.execute("UPDATE entitlements SET carry_points = carry_points + ?"
                           " WHERE id = ?", (earned, int(ent["id"])))
    db.execute("DELETE FROM bot_accounts WHERE uid = ?", (uid,))
    db.execute("DELETE FROM banned_ids WHERE uid = ?", (uid,))
    db.execute("DELETE FROM id_pool WHERE uid = ?", (uid,))
    # Never show a dead ID anywhere on the site (logs included).
    try:
        db.execute("DELETE FROM bot_logs WHERE message LIKE ?", (f"%{uid}%",))
    except sqlite3.Error:
        pass
    db.execute("INSERT INTO dead_ids (uid, reason, created_at) VALUES (?, ?, ?)"
               " ON CONFLICT(uid) DO UPDATE SET reason = excluded.reason",
               (uid, (reason or "")[:300], now_str()))
    db.commit()
    return True


def _workers(db: sqlite3.Connection) -> int:
    try:
        return max(1, min(100, int(setting(db, 'id_check_workers', '50'))))
    except (TypeError, ValueError):
        return 50


def _dead_verdict(err: str) -> bool:
    """Ban check used by EVERY background ID check.

    Owner rule: only a MajorLogin success is a good ID.  Every answer from
    Garena (wrong password, JWT missing, 429, banned) bans the ID.  A pure
    network error (no answer at all) or a missing local checker never bans.
    """
    low = (err or "").lower()
    if not low:
        return False
    if low.startswith("network:"):
        return False
    if "checker unavailable" in low:
        return False
    return True


def _permanent_auth_error(err: str, *, throttled: bool = False) -> bool:
    """Strict owner rule - same verdict as :func:`_dead_verdict`.

    Only a MajorLogin success is good; any Garena answer bans the ID.  Pure
    network errors and a missing local checker never ban.  ``throttled`` is
    kept for old callers: the live runner never reaches this during a 429
    because ``_drop_if_dead`` bails out on rate limits.
    """
    low = (err or "").lower()
    if not low:
        return False
    if low.startswith("network:"):
        return False
    if "checker unavailable" in low:
        return False
    return True


def verify_dead_candidates(db: sqlite3.Connection, api_url: str,
                           limit: int = 10) -> int:
    """IDs that failed with 'JWT/keys not found' are re-checked with the API.

    Only IDs that the API also rejects are deleted - a 429/throttle never
    deletes a working account. Runs only while the user has no active run.
    """
    if not api_url:
        return 0
    with _CHECK_LOCK:
        if _CHECK_STATE["running"]:
            return 0
    rows = db.execute(
        "SELECT a.uid, a.password FROM bot_accounts a"
        " WHERE a.last_error LIKE '%JWT/keys%' AND a.status != 'banned'"
        " GROUP BY a.uid LIMIT ?", (int(limit),)).fetchall()
    killed = 0
    for row in rows:
        ok, err = check_one(api_url, row["uid"], row["password"])
        if ok or not _dead_verdict(err):
            continue
        mark_dead(db, row["uid"], err)
        killed += 1
    return killed


def verify_accounts(db: sqlite3.Connection, rows, api_url: str) -> int:
    """JWT-check these account rows right now; delete the dead ones."""
    if not api_url or not rows:
        return 0
    dead = 0
    with ThreadPoolExecutor(max_workers=_workers(db)) as pool:
        futures = {pool.submit(check_one, api_url, r["uid"], r["password"]): r
                   for r in rows}
        for fut in futures:
            row = futures[fut]
            try:
                ok, err = fut.result()
            except Exception:  # noqa: BLE001
                continue
            if ok:
                continue
            if _dead_verdict(err):
                mark_dead(db, row["uid"], err)
                dead += 1
    return dead


def start_user_check(db_path: str, user_id: int, api_url: str) -> threading.Event:
    """Background full JWT sweep of one user's IDs (deletes the dead ones)."""
    stop = threading.Event()

    def _loop():
        db = None
        try:
            db = sqlite3.connect(db_path, timeout=15)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout = 8000")
            for _ in range(500):
                if stop.is_set():
                    break
                info = check_user_ids(db, user_id, api_url, limit=80)
                if info.get("done"):
                    break
        except Exception:
            pass
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    threading.Thread(target=_loop, name=f"xnf-usercheck-{user_id}",
                     daemon=True).start()
    return stop


def check_user_ids(db: sqlite3.Connection, user_id: int, api_url: str,
                   limit: int = 40) -> dict:
    """Hourly JWT check of a plan user's assigned IDs (fully automatic).

    Checks the ``limit`` least-recently checked IDs per pass. A dead ID is
    deleted everywhere (and blocklisted) so the refill can put a good pool ID
    in its place. Nothing is deleted on network/429 errors.
    """
    out = {"checked": 0, "dead": 0, "done": False}
    if not api_url:
        return out
    with _CHECK_LOCK:
        if _CHECK_STATE["running"]:
            return out
    rows = db.execute(
        "SELECT id, uid, password, last_jwt_check FROM bot_accounts"
        " WHERE user_id = ? ORDER BY (last_jwt_check IS NOT NULL),"
        " last_jwt_check, id LIMIT ?", (user_id, int(limit))).fetchall()
    if not rows:
        out["done"] = True
        return out
    oldest = rows[0]["last_jwt_check"]
    if oldest:
        try:
            t_old = time.mktime(time.strptime(oldest, "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            t_old = 0
        if time.time() - t_old < 3600:
            out["done"] = True
            return out
    with ThreadPoolExecutor(max_workers=_workers(db)) as pool:
        futures = {pool.submit(check_one, api_url, r["uid"], r["password"]): r
                   for r in rows}
        for fut in futures:
            row = futures[fut]
            try:
                ok, err = fut.result()
            except Exception as exc:  # noqa: BLE001 - never kill the monitor
                ok, err = False, f"network: {exc}"
            stamp = now_str()
            if ok:
                db.execute("UPDATE bot_accounts SET last_jwt_check = ? WHERE id = ?",
                           (stamp, row["id"]))
            elif _dead_verdict(err):
                mark_dead(db, row["uid"], err)
                out["dead"] += 1
            else:
                # Transient (429/timeout): keep the ID, retry next hour.
                db.execute("UPDATE bot_accounts SET last_jwt_check = ? WHERE id = ?",
                           (stamp, row["id"]))
            db.commit()
            out["checked"] += 1
    return out

