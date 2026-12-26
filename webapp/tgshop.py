"""Telegram shop bot for XNF CRAFTS.

Completely separate from the backup bot (``tgbackup.py``): own token, own
poller, own settings.  Everything is driven by a custom reply keyboard (no
inline keyboards): wallet, refer & earn, history, profile, redeem codes,
orders and plan purchases with Telegram Stars or UPI.

Admin panel: Settings -> Telegram Stars Shop Bot (token, admins, prices).
"""

from __future__ import annotations

import collections
import json
import random
import re
import secrets
import sqlite3
import string
import threading
import time
from pathlib import Path

import requests

import billing
from resilience import log_event

API_BASE = "https://api.telegram.org"
POLL_TIMEOUT = 25
ALLOWED_UPDATES = ["message", "pre_checkout_query"]


# ── premium emojis (custom emoji ids from the owner) ───────────────────
PREMIUM = {
    "eyes": ("👀", "5210956306952758910"),
    "smile": ("🙂", "5461117441612462242"),
    "bolt": ("⚡️", "5456140674028019486"),
    "comet": ("☄️", "5224607267797606837"),
    "bag": ("🛍", "5229064374403998351"),
    "noentry": ("⛔️", "5260293700088511294"),
    "prohibited": ("🚫", "5240241223632954241"),
    "exclaim": ("❗️", "5274099962655816924"),
    "double_exclaim": ("‼️", "5440660757194744323"),
    "question": ("❓", "5436113877181941026"),
    "warn": ("⚠️", "5447644880824181073"),
    "globe": ("🌐", "5447410659077661506"),
    "speech": ("💬", "5443038326535759644"),
    "chart": ("📊", "5231200819986047254"),
    "up": ("🔼", "5449683594425410231"),
    "down": ("🔽", "5447183459602669338"),
    "candle": ("🕯", "5451882707875276247"),
    "graph": ("📈", "5244837092042750681"),
    "check": ("✔️", "5206607081334906820"),
    "cross": ("❌", "5210952531676504517"),
    "cool": ("🆒", "5222079954421818267"),
    "bell": ("🔔", "5458603043203327669"),
    "incognito": ("🥸", "5391112412445288650"),
    "clown": ("🤡", "5269531045165816230"),
    "pin": ("📌", "5397782960512444700"),
    "dollar": ("💵", "5409048419211682843"),
    "money": ("💸", "5233326571099534068"),
    "money2": ("💸", "5231449120635370684"),
    "exchange": ("💱", "5402186569006210455"),
    "play": ("▶️", "5264919878082509254"),
    "red": ("🔴", "5411225014148014586"),
    "green": ("🟢", "5416081784641168838"),
    "arrow": ("➡️", "5416117059207572332"),
    "fire": ("🔥", "5424972470023104089"),
    "boom": ("💥", "5276032951342088188"),
    "mic": ["🎙", "5294339927318739359"],
    "megaphone": ("📣", "5424818078833715060"),
    "search": ("🔍", "5231012545799666522"),
    "shield": ("🛡", "5251203410396458957"),
    "link": ("🔗", "5271604874419647061"),
    "pc": ("🖥", "5282843764451195532"),
    "info": ("ℹ️", "5334544901428229844"),
    "thumb": ("👍", "5337080053119336309"),
    "hundred": ("💯", "5341498088408234504"),
    "refresh": ("🔄", "5375338737028841420"),
    "top": ("🔝", "5415655814079723871"),
    "new": ("🆕", "5382357040008021292"),
    "location": ("📍", "5391032818111363540"),
    "plus": ("➕", "5397916757333654639"),
    "diamond": ("💎", "5427168083074628963"),
    "star": ("⭐️", "5438496463044752972"),
    "sparkles": ("✨", "5325547803936572038"),
    "crown": ("👑", "5217822164362739968"),
    "trash": ("🗑", "5445267414562389170"),
    "bookmark": ("🔖", "5222444124698853913"),
    "mail": ("✉️", "5253742260054409879"),
    "lock": ("🔒", "5296369303661067030"),
    "gear": ("⚙️", "5341715473882955310"),
    "game": ("🎮", "5361741454685256344"),
    "hourglass": ("⌛", "5386367538735104399"),
    "bulb": ("💡", "5422439311196834318"),
    "gold": ("🥇", "5440539497383087970"),
    "silver": ("🥈", "5447203607294265305"),
    "bronze": ("🥉", "5453902265922376865"),
    "music": ("🎵", "5463107823946717464"),
    "free": ("🆓", "5406756500108501710"),
    "pencil": ("✏️", "5395444784611480792"),
    "siren": ("🚨", "5395695537687123235"),
    "home": ("🏠", "5416041192905265756"),
    "flag": ("🚩", "5460755126761312667"),
    "party": ("🎉", "5461151367559141950"),
}


def pe(name: str) -> str:
    """Premium (custom) emoji HTML tag, plain emoji fallback."""
    item = PREMIUM.get(name)
    if not item:
        return ""
    fallback, emoji_id = item
    return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'


# ── text formatting: always bold + italic, first letter capital ────────
def _cap(text: str) -> str:
    """Uppercase the first visible letter of every line (HTML tags skipped)."""
    out = []
    for line in str(text).splitlines():
        chars = list(line)
        in_tag = False
        for i, ch in enumerate(chars):
            if ch == "<":
                in_tag = True
            elif ch == ">":
                in_tag = False
            elif not in_tag and ch.isalpha():
                chars[i] = ch.upper()
                break
        out.append("".join(chars))
    return "\n".join(out)


def _fmt(text: str) -> str:
    return f"<b><i>{_cap(text)}</i></b>"


# ── console / status ───────────────────────────────────────────────────
_LOCK = threading.Lock()
_LOG_LOCK = threading.Lock()
_LOGS: "collections.deque[dict]" = collections.deque(maxlen=150)
_LOG_LAST: dict = {}
# One poller per bot token: {bot_id: {token, stop, thread, me, last_error, ...}}
_INSTANCES: dict = {}
# Aggregate counters shared by all shop bots.
_STATE = {
    "updates": 0,
    "invoices": 0,
    "paid": 0,
    "last_error": "",
}
# per-telegram-user conversation state (buy plan, redeem, admin flows)
_SESSIONS: dict = {}
_SESSIONS_LOCK = threading.Lock()
# verified group-join cache: (tg_id, chat) -> until epoch
_JOINED: dict = {}
_JOINED_LOCK = threading.Lock()


def _log(message: str, level: str = "info") -> None:
    with _LOG_LOCK:
        _LOGS.appendleft({"ts": time.strftime("%H:%M:%S"), "level": level,
                          "message": str(message)[:300]})


def _log_throttled(key: str, message: str, level: str = "warn",
                   every: float = 15.0) -> None:
    now = time.time()
    with _LOG_LOCK:
        if now - _LOG_LAST.get(key, 0.0) < every:
            return
        _LOG_LAST[key] = now
    _log(message, level)


def logs(limit: int = 60) -> list:
    with _LOG_LOCK:
        return list(_LOGS)[:int(limit)]


def _bot_id(token: str) -> str:
    """Numeric bot id (the part before ':' in the token)."""
    return str(token or "").split(":", 1)[0]


def status() -> dict:
    with _LOCK:
        data = dict(_STATE)
        bots = [{
            "bot_id": bid,
            "running": bool(inst["thread"] and inst["thread"].is_alive()),
            "me": inst.get("me") or "",
            "last_error": inst.get("last_error") or "",
            "started_at": inst.get("started_at") or 0.0,
        } for bid, inst in _INSTANCES.items()]
    starts = [b["started_at"] for b in bots if b["started_at"]]
    data["bots"] = bots
    data["running"] = any(b["running"] for b in bots)
    data["me"] = ", ".join("@" + b["me"] for b in bots if b["me"])
    data["uptime"] = int(time.time() - min(starts)) if starts else 0
    data["logs"] = logs()
    return data


# ── Telegram API ──────────────────────────────────────────────────────

def _api(token: str, method: str, _timeout: float = 40, **params):
    data = {}
    for key, value in params.items():
        if value is None:
            continue
        data[key] = (json.dumps(value) if isinstance(value, (dict, list))
                     else str(value))
    url = f"{API_BASE}/bot{token}/{method}"
    try:
        # Short connect timeout: a dead route fails in 8s, not 40s.
        r = requests.post(url, data=data, timeout=(8, _timeout))
    except requests.exceptions.ConnectTimeout:
        # Nothing was sent yet, so one retry is safe (never duplicates).
        time.sleep(1.0)
        r = requests.post(url, data=data, timeout=(8, _timeout))
    try:
        j = r.json()
    except ValueError:
        raise RuntimeError(f"{method}: bad response HTTP {r.status_code}")
    if not j.get("ok"):
        raise RuntimeError(f"{method}: {j.get('description') or r.status_code}")
    return j.get("result")


def _send(token: str, chat_id, text: str, keyboard=None) -> None:
    try:
        _api(token, "sendMessage", chat_id=chat_id, text=_fmt(text),
             parse_mode="HTML", disable_web_page_preview=True,
             reply_markup=keyboard)
    except RuntimeError:
        if not keyboard or not _BUTTON_ICONS["on"]:
            raise
        # Button icons are Premium-only - retry once without them.
        _BUTTON_ICONS["on"] = False
        _api(token, "sendMessage", chat_id=chat_id, text=_fmt(text),
             parse_mode="HTML", disable_web_page_preview=True,
             reply_markup=_strip_icons(keyboard))


def _send_raw(token: str, chat_id, html_text: str, keyboard=None) -> None:
    _api(token, "sendMessage", chat_id=chat_id, text=html_text,
         parse_mode="HTML", disable_web_page_preview=True,
         reply_markup=keyboard)


def _send_photo(token: str, chat_id, photo_path: str, caption: str,
                keyboard=None) -> bool:
    try:
        path = Path(photo_path)
        if not path.is_file():
            return False
        data = {"chat_id": str(chat_id), "caption": _fmt(caption),
                "parse_mode": "HTML"}
        if keyboard:
            data["reply_markup"] = json.dumps(keyboard)
        with path.open("rb") as fh:
            r = requests.post(f"{API_BASE}/bot{token}/sendPhoto", data=data,
                              files={"photo": (path.name, fh, "image/png")},
                              timeout=40)
        return bool(r.json().get("ok"))
    except Exception:
        return False


# ── keyboards (custom reply keyboards only) ────────────────────────────

BTN_WALLET = "My Wallet"
BTN_REFER = "Refer & Earn"
BTN_HISTORY = "History"
BTN_PROFILE = "Profile"
BTN_REDEEM = "Redeem Code"
BTN_ORDERS = "My Orders"
BTN_BUY = "Buy Plans"
BTN_ADMIN = "Admin Panel"
BTN_BACK = "Back"
BTN_PLAN_NORMAL = "Green Name"
BTN_PLAN_LIKE = "Green + Likes"
BTN_PAY_STARS = "Pay with Stars"
BTN_PAY_UPI = "Pay with UPI"
BTN_CHECK_PAY = "Check Payment"
BTN_JOINED = "Joined"
BTN_BROADCAST = "Broadcast"
BTN_CREATE_CODE = "Create Code"

# Premium emoji shown BEFORE each button label (icon_custom_emoji_id).
_BTN_ICONS = {
    BTN_WALLET: "dollar", BTN_REFER: "party", BTN_HISTORY: "chart",
    BTN_PROFILE: "incognito", BTN_REDEEM: "bag", BTN_ORDERS: "bag",
    BTN_BUY: "game", BTN_ADMIN: "shield", BTN_BACK: "arrow",
    BTN_PLAN_NORMAL: "green", BTN_PLAN_LIKE: "star",
    BTN_PAY_STARS: "star", BTN_PAY_UPI: "dollar", BTN_CHECK_PAY: "refresh",
    BTN_JOINED: "check", BTN_BROADCAST: "megaphone",
    BTN_CREATE_CODE: "bag",
}
# Button icons need the bot owner to have Telegram Premium; on the first API
# rejection we fall back to plain (still blue) buttons for the whole process.
_BUTTON_ICONS = {"on": True}


# Verify-join is green; every other button is blue.
_GREEN_BUTTONS = {BTN_JOINED}


def _btn(text: str) -> dict:
    """Reply-keyboard button: blue (green for verify), premium emoji icon."""
    item = {"text": text,
            "style": "success" if text in _GREEN_BUTTONS else "primary"}
    key = _BTN_ICONS.get(text)
    if key and _BUTTON_ICONS["on"] and PREMIUM.get(key):
        item["icon_custom_emoji_id"] = PREMIUM[key][1]
    return item


def _kb(*rows) -> dict:
    return {"keyboard": [[_btn(t) for t in row] for row in rows],
            "resize_keyboard": True, "is_persistent": True}


def _strip_icons(keyboard):
    """Same keyboard without premium icons (fallback for non-premium bots)."""
    if not keyboard:
        return keyboard
    kb = json.loads(json.dumps(keyboard))
    for row in kb.get("keyboard", []):
        for btn in row:
            if isinstance(btn, dict):
                btn.pop("icon_custom_emoji_id", None)
    return kb


def _main_kb(is_admin: bool = False) -> dict:
    rows = [
        (BTN_WALLET, BTN_REFER),
        (BTN_HISTORY, BTN_PROFILE),
        (BTN_REDEEM, BTN_ORDERS),
        (BTN_BUY,),
    ]
    if is_admin:
        rows.append((BTN_ADMIN,))
    return _kb(*rows)


def _plans_kb() -> dict:
    return _kb((BTN_PLAN_NORMAL, BTN_PLAN_LIKE), (BTN_BACK,))


def _pay_kb() -> dict:
    return _kb((BTN_PAY_STARS, BTN_PAY_UPI), (BTN_BACK,))


def _after_upi_kb() -> dict:
    return _kb((BTN_CHECK_PAY,), (BTN_BACK,))


def _admin_kb() -> dict:
    return _kb((BTN_BROADCAST, BTN_CREATE_CODE), (BTN_BACK,))


# ── settings / db helpers ──────────────────────────────────────────────

def _settings(conn: sqlite3.Connection) -> dict:
    return {row[0]: row[1] for row in conn.execute(
        "SELECT key, value FROM settings")}


def _bot_slot(settings: dict, token: str) -> int:
    """Which configured bot is polling (1 = STAR, 2 = XNF)."""
    token = (token or "").strip()
    if token and token == (settings.get("tg_shop_bot_token_2") or "").strip():
        return 2
    if token and token == (settings.get("tg_shop_bot_token") or "").strip():
        return 1
    return 1


def _settings_for_bot(conn: sqlite3.Connection, token: str) -> dict:
    """Settings with this bot's own admin, FamPay key and username applied.

    Handlers keep reading the same keys, so each bot behaves as its own shop:
    slot 1 (STAR) uses ``tg_shop_admin_1`` / ``tg_shop_fampay_api_key_1`` and
    slot 2 (XNF) uses the ``_2`` versions.
    """
    settings = _settings(conn)
    slot = _bot_slot(settings, token)
    settings["tg_shop_slot"] = str(slot)
    settings["tg_shop_bot_token"] = token or settings.get("tg_shop_bot_token", "")
    admin = (settings.get(f"tg_shop_admin_{slot}") or "").strip()
    if admin:
        settings["tg_shop_admins"] = admin
    username = (settings.get(f"tg_shop_bot_username_{slot}")
                if slot > 1 else settings.get("tg_shop_bot_username")) or ""
    if username:
        settings["tg_shop_bot_username"] = username
    key = (settings.get(f"tg_shop_fampay_api_key_{slot}") or "").strip()
    if key:
        settings["fampay_api_key"] = key
    for field in ("tg_shop_required_chat", "tg_shop_required_link"):
        value = (settings.get(f"{field}_{slot}") or "").strip()
        if value:
            settings[field] = value
    return settings


def _admin_ids(settings: dict) -> set:
    raw = settings.get("tg_shop_admins") or ""
    out = set()
    for part in re.split(r"[,;\s]+", raw):
        if part.strip().lstrip("-").isdigit():
            out.add(int(part.strip()))
    return out


def _is_admin(settings: dict, tg_id: int) -> bool:
    return int(tg_id) in _admin_ids(settings)


def _bot_username(settings: dict) -> str:
    return (settings.get("tg_shop_bot_username") or "").strip()


def _stars(settings: dict, plan: str) -> int:
    key = "plan_like_stars" if plan == "like" else "plan_normal_stars"
    try:
        return max(1, int(float(settings.get(key) or 500)))
    except (TypeError, ValueError):
        return 500


def _plan_title(plan: str) -> str:
    return ("Green Name with Likes" if plan == "like" else "Green Name")


def _stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _linked_user(conn: sqlite3.Connection, tg_id: int):
    return conn.execute(
        "SELECT u.* FROM tg_links l JOIN users u ON u.id = l.user_id"
        " WHERE l.tg_id = ?", (int(tg_id),)).fetchone()


def _link(conn: sqlite3.Connection, tg_id: int, tg_username: str,
          user) -> None:
    conn.execute(
        "INSERT INTO tg_links (tg_id, user_id, username, tg_username,"
        " linked_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(tg_id) DO UPDATE SET"
        " user_id = excluded.user_id, username = excluded.username,"
        " tg_username = excluded.tg_username, linked_at = excluded.linked_at",
        (int(tg_id), int(user["id"]), user["username"], tg_username or "",
         _stamp()))
    conn.commit()


def _wallet_credits(conn: sqlite3.Connection, tg_id: int) -> int:
    row = conn.execute("SELECT credits FROM tg_wallet WHERE tg_id = ?",
                       (int(tg_id),)).fetchone()
    return int(row[0]) if row else 0


def _add_credits(conn: sqlite3.Connection, tg_id: int, amount: int) -> int:
    conn.execute(
        "INSERT INTO tg_wallet (tg_id, credits, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(tg_id) DO UPDATE SET"
        " credits = credits + excluded.credits, updated_at = excluded.updated_at",
        (int(tg_id), int(amount), _stamp()))
    conn.commit()
    return _wallet_credits(conn, tg_id)


def _session_get(tg_id: int) -> dict:
    with _SESSIONS_LOCK:
        return dict(_SESSIONS.get(int(tg_id)) or {})


def _session_set(tg_id: int, data: dict | None) -> None:
    with _SESSIONS_LOCK:
        if data is None:
            _SESSIONS.pop(int(tg_id), None)
        else:
            _SESSIONS[int(tg_id)] = dict(data)


def _save_offset(db_path: str, offset: int, bot_id: str) -> None:
    conn = sqlite3.connect(db_path, timeout=15)
    try:
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)"
                     " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (f"tg_shop_offset_{bot_id}", str(offset)))
        conn.commit()
    finally:
        conn.close()


# ── group join verification ───────────────────────────────────────────

def _split_list(raw: str) -> list:
    return [x.strip() for x in re.split(r"[,;\s]+", raw or "") if x.strip()]


def _joined(token: str, settings: dict, tg_id: int) -> bool:
    """True when the user is in EVERY required channel/group of this bot."""
    chats = _split_list(settings.get("tg_shop_required_chat") or "")
    if not chats:
        return True
    now = time.time()
    for chat in chats:
        key = (int(tg_id), chat.lower())
        with _JOINED_LOCK:
            if _JOINED.get(key, 0.0) > now:
                continue
        try:
            member = _api(token, "getChatMember", chat_id=chat, user_id=tg_id)
            ok = (member or {}).get("status") in ("creator", "administrator",
                                                 "member")
        except Exception as exc:
            _log_throttled("membership", f"membership check failed: {exc}",
                           "warn")
            return True  # never lock users out when the check itself fails
        if not ok:
            return False
        with _JOINED_LOCK:
            _JOINED[key] = now + 600
    return True


def _ask_join(token: str, chat_id, settings: dict) -> None:
    links = _split_list(settings.get("tg_shop_required_link") or "")
    text = (f"{pe('siren')} Join our channel/group first, then press "
            f"{BTN_JOINED}.")
    for link in links:
        text += f"\n{pe('link')} {link}"
    _send(token, chat_id, text, keyboard=_kb((BTN_JOINED,)))


# ── start linking (deep link from the website) ────────────────────────

def _handle_start(conn: sqlite3.Connection, token: str, msg: dict,
                  payload: str, settings: dict) -> None:
    chat_id = msg["chat"]["id"]
    from_user = msg.get("from") or {}
    tg_id = int(from_user.get("id") or chat_id)
    tg_username = from_user.get("username") or ""
    payload = (payload or "").strip()

    if payload.startswith("ref_"):
        referrer = payload[4:].strip()
        if referrer.isdigit() and int(referrer) != tg_id:
            conn.execute(
                "INSERT OR IGNORE INTO tg_referrals (tg_id, referrer_id,"
                " created_at) VALUES (?, ?, ?)", (tg_id, int(referrer), _stamp()))
            conn.commit()
    elif payload:
        row = conn.execute(
            "SELECT * FROM tg_link_tokens WHERE token = ? AND used_at IS NULL",
            (payload,)).fetchone()
        if row is not None:
            user = conn.execute("SELECT * FROM users WHERE id = ?",
                                (int(row["user_id"]),)).fetchone()
            if user is not None and user["status"] == "approved":
                _link(conn, tg_id, tg_username, user)
                conn.execute("UPDATE tg_link_tokens SET used_at = ?"
                             " WHERE token = ?", (_stamp(), payload))
                conn.commit()
                _send(token, chat_id,
                      f"{pe('check')} Website account @{user['username']} linked!")

    linked = _linked_user(conn, tg_id)
    name = linked["username"] if linked is not None else "guest"
    _send(token, chat_id,
          f"{pe('crown')} XNF CRAFTS {pe('sparkles')}\n"
          f"Welcome {name}!\n\n"
          f"Press {BTN_BUY} to purchase a plan."
          + ("" if linked is not None else
             f"\n\nTo link your website account: /link your_username"),
          keyboard=_main_kb(_is_admin(settings, tg_id)))


# ── menu handlers ────────────────────────────────────────────────────

def _menu_wallet(conn, token, chat_id, tg_id, settings) -> None:
    user = _linked_user(conn, tg_id)
    credits = _wallet_credits(conn, tg_id)
    lines = [f"{pe('dollar')} MY WALLET", ""]
    lines.append(f"Credits: {credits}")
    if user is not None:
        ent = billing.active_entitlement(conn, int(user["id"]))
        if ent is not None:
            pts = billing.entitlement_points(conn, ent)
            target = int(ent["target_points"] or 0)
            lines.append(f"Active plan: {_plan_title(ent['plan'])}")
            lines.append(f"Points: {pts:,} / {target:,}")
        else:
            lines.append("Active plan: none")
        ids = conn.execute("SELECT COUNT(*) FROM bot_accounts WHERE user_id = ?",
                           (int(user["id"]),)).fetchone()[0]
        lines.append(f"IDs: {ids}")
        spent = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM orders WHERE user_id = ?"
            " AND status = 'paid'", (int(user["id"]),)).fetchone()[0]
        lines.append(f"Total spent: {spent:,.0f}")
    else:
        lines.append("No website account linked - use /link username")
    _send(token, chat_id, "\n".join(lines), keyboard=_main_kb(
        _is_admin(settings, tg_id)))


def _menu_profile(conn, token, chat_id, tg_id, settings) -> None:
    user = _linked_user(conn, tg_id)
    link = conn.execute("SELECT * FROM tg_links WHERE tg_id = ?",
                        (tg_id,)).fetchone()
    refs = conn.execute("SELECT COUNT(*) FROM tg_referrals WHERE referrer_id = ?",
                        (tg_id,)).fetchone()[0]
    lines = [f"{pe('incognito')} PROFILE", ""]
    lines.append(f"Telegram: @{link['tg_username']}" if link and link["tg_username"]
                 else f"Telegram ID: {tg_id}")
    lines.append(f"Website: @{user['username']}" if user is not None
                 else "Website: not linked")
    if link is not None:
        lines.append(f"Linked at: {link['linked_at']}")
    lines.append(f"Credits: {_wallet_credits(conn, tg_id)}")
    lines.append(f"Referrals: {refs}")
    _send(token, chat_id, "\n".join(lines),
          keyboard=_main_kb(_is_admin(settings, tg_id)))


def _menu_history(conn, token, chat_id, tg_id, settings) -> None:
    user = _linked_user(conn, tg_id)
    if user is None:
        _send(token, chat_id, "Use /link your_username first.")
        return
    rows = conn.execute(
        "SELECT id, plan, amount, status, created_at, paid_via FROM orders"
        " WHERE user_id = ? ORDER BY id DESC LIMIT 10", (int(user["id"]),)
    ).fetchall()
    lines = [f"{pe('chart')} HISTORY", ""]
    if not rows:
        lines.append("No orders yet.")
    for r in rows:
        lines.append(f"#{r['id']} {_plan_title(r['plan'])} - {r['amount']:,.0f}"
                     f" - {r['status']} ({r['paid_via'] or '-'})"
                     f" {r['created_at'][:16]}")
    _send(token, chat_id, "\n".join(lines),
          keyboard=_main_kb(_is_admin(settings, tg_id)))


def _menu_orders(conn, token, chat_id, tg_id, settings) -> None:
    user = _linked_user(conn, tg_id)
    if user is None:
        _send(token, chat_id, "Use /link your_username first.")
        return
    ent = billing.active_entitlement(conn, int(user["id"]))
    lines = [f"{pe('bag')} MY ORDERS", ""]
    if ent is not None:
        pts = billing.entitlement_points(conn, ent)
        lines.append(f"Active: {_plan_title(ent['plan'])}")
        lines.append(f"Progress: {pts:,} / {int(ent['target_points'] or 0):,}")
        lines.append(f"Started: {ent['started_at']}")
    else:
        lines.append("No active plan.")
    paid = conn.execute(
        "SELECT id, plan, amount, paid_at FROM orders WHERE user_id = ?"
        " AND status = 'paid' ORDER BY id DESC LIMIT 5", (int(user["id"]),)
    ).fetchall()
    if paid:
        lines.append("")
        lines.append("Paid orders:")
        for r in paid:
            lines.append(f"#{r['id']} {_plan_title(r['plan'])} - {r['amount']:,.0f}"
                         f" - {r['paid_at'] or ''}")
    _send(token, chat_id, "\n".join(lines),
          keyboard=_main_kb(_is_admin(settings, tg_id)))


def _menu_refer(conn, token, chat_id, tg_id, settings) -> None:
    bot = _bot_username(settings) or "<bot>"
    refs = conn.execute("SELECT COUNT(*) FROM tg_referrals WHERE referrer_id = ?",
                        (tg_id,)).fetchone()[0]
    per = settings.get("tg_shop_referral_credits", "50")
    _send(token, chat_id,
          f"{pe('party')} REFER & EARN\n\n"
          f"Share your link - when a friend buys a plan you get {per} credits.\n\n"
          f"https://t.me/{bot}?start=ref_{tg_id}\n\n"
          f"Total referrals: {refs}\n"
          f"Credits: {_wallet_credits(conn, tg_id)}",
          keyboard=_main_kb(_is_admin(settings, tg_id)))


def _menu_redeem(conn, token, chat_id, tg_id, settings) -> None:
    user = _linked_user(conn, tg_id)
    if user is None:
        _send(token, chat_id, "Link your account first with /link your_username.")
        return
    _session_set(tg_id, {"flow": "redeem"})
    _send(token, chat_id, f"{pe('bag')} Send your redeem code:",
          keyboard=_kb((BTN_BACK,)))


def _redeem_code(conn, token, chat_id, tg_id, code: str, settings) -> None:
    code = code.strip().upper()[:40]
    user = _linked_user(conn, tg_id)
    if user is None:
        _send(token, chat_id, "Use /link your_username first.")
        return
    row = conn.execute("SELECT * FROM redeem_codes WHERE code = ?",
                       (code,)).fetchone()
    error = ""
    if row is None:
        error = "Invalid code."
    elif int(row["used"]) >= int(row["max_uses"]):
        error = "This code has already been fully used."
    elif row["expires_at"] and row["expires_at"] < _stamp():
        error = "This code has expired."
    elif conn.execute("SELECT 1 FROM redeem_uses WHERE code = ? AND tg_id = ?",
                      (code, tg_id)).fetchone() is not None:
        error = "You have already used this code."
    if error:
        _send(token, chat_id, f"{pe('cross')} {error}",
              keyboard=_main_kb(_is_admin(settings, tg_id)))
        return
    plan = row["plan"]
    if plan not in ("normal", "like"):
        plan = "normal"
    order = billing.create_order(conn, int(user["id"]), plan, 0, 30)
    billing.mark_order_paid(conn, order, utr=f"redeem:{code}",
                            sender_name=f"tg:{tg_id}", paid_via="redeem")
    try:
        billing.assign_ids(conn, int(user["id"]), billing.user_total(conn))
    except Exception:
        pass
    conn.execute("UPDATE redeem_codes SET used = used + 1 WHERE code = ?",
                 (code,))
    conn.execute("INSERT INTO redeem_uses (code, tg_id, used_at)"
                 " VALUES (?, ?, ?)", (code, tg_id, _stamp()))
    conn.commit()
    _send(token, chat_id,
          f"{pe('check')} Code redeemed! Plan: {_plan_title(plan)}",
          keyboard=_main_kb(_is_admin(settings, tg_id)))


# ── buy flow ─────────────────────────────────────────────────────────

def _menu_buy(token, chat_id, settings) -> None:
    _send(token, chat_id,
          f"{pe('game')} Choose a plan:\n\n"
          f"{pe('green')} {BTN_PLAN_NORMAL}: ₹{settings.get('plan_normal_price', '500')}"
          f" / {_stars(settings, 'normal')} {pe('star')}\n"
          f"{pe('star')} {BTN_PLAN_LIKE}: ₹{settings.get('plan_like_price', '700')}"
          f" / {_stars(settings, 'like')} {pe('star')}",
          keyboard=_plans_kb())


def _send_invoice(token: str, chat_id, plan: str, user_id: int,
                  tg_id: int, stars: int) -> None:
    title = f"XNF CRAFTS - {_plan_title(plan)}"
    # Telegram invoice title/description are plain text (no bold/italic), so
    # the formatted line is sent as its own message right above the invoice.
    try:
        _send(token, chat_id,
              "600 IDs · 180,000 points task · activation automatic.")
    except Exception:
        pass
    _api(token, "sendInvoice", chat_id=chat_id, title=title,
         description=f"{_plan_title(plan)} · {stars} Stars · Pay to activate.",
         payload=f"xnf:{plan}:{int(user_id)}:{tg_id}",
         currency="XTR",
         prices=[{"label": title, "amount": int(stars)}])
    with _LOCK:
        _STATE["invoices"] += 1


def _make_qr(text: str, order_id: int) -> str:
    try:
        import segno
    except Exception:
        return ""
    qr_dir = Path(__file__).resolve().parent / "instance" / "qr"
    qr_dir.mkdir(parents=True, exist_ok=True)
    path = qr_dir / f"tg-order-{order_id}.png"
    try:
        segno.make(text, error="m").save(str(path), kind="png", scale=8,
                                        border=2)
        return str(path)
    except Exception:
        return ""


def _webhook_url(settings: dict) -> str:
    base = (settings.get("public_base_url") or "").strip().rstrip("/")
    return f"{base}/webhook/famgateway" if base else ""


def _start_upi(conn, token, chat_id, plan: str, user, tg_id: int,
               settings: dict) -> None:
    order = billing.create_order(conn, int(user["id"]), plan,
                                 billing.plan_price(conn, plan), 20)
    try:
        gw = billing.create_gateway_order(
            (settings.get("fampay_api_key") or "").strip(),
            settings.get("fampay_base_url", billing.DEFAULT_GATEWAY),
            float(order["amount"]), customer_name=user["username"],
            redirect_url="", webhook_url=_webhook_url(settings), timeout=15)
        billing.save_session(conn, int(order["id"]), gw)
    except Exception as exc:
        _send(token, chat_id, f"{pe('cross')} UPI order failed: {exc}",
              keyboard=_main_kb(False))
        return
    session = billing.latest_session(conn, int(order["id"]))
    upi = (session["upi_intent"] if session is not None else "") or ""
    caption = (f"{pe('dollar')} UPI Payment\n\n"
              f"Order #{order['id']} · ₹{order['amount']:,.0f}\n"
              f"Plan: {_plan_title(plan)}\n\n"
              "Scan the QR, pay, then press Check Payment.")
    sent = False
    if upi:
        qr = _make_qr(upi, int(order["id"]))
        if qr:
            sent = _send_photo(token, chat_id, qr, caption,
                               keyboard=_after_upi_kb())
    if not sent:
        checkout = (session["checkout_url"] if session is not None else "") or ""
        _send(token, chat_id, caption + (f"\n\nPay link: {checkout}" if checkout
                                         else ""),
              keyboard=_after_upi_kb())


def _check_payment(conn, token, chat_id, user, settings) -> None:
    order = conn.execute(
        "SELECT * FROM orders WHERE user_id = ? AND status = 'pending'"
        " ORDER BY id DESC LIMIT 1", (int(user["id"]),)).fetchone()
    if order is None:
        _send(token, chat_id, "No pending UPI order found.",
              keyboard=_main_kb(False))
        return
    session = billing.latest_session(conn, int(order["id"]))
    if session is not None:
        try:
            info = billing.verify_gateway_order(
                (settings.get("fampay_api_key") or "").strip(),
                settings.get("fampay_base_url", billing.DEFAULT_GATEWAY),
                session["gateway_order_id"])
        except Exception as exc:
            _send(token, chat_id, f"{pe('warn')} Status check failed: {exc}")
            return
        details = info.get("data") if isinstance(info.get("data"), dict) else {}
        state = str(info.get("status") or details.get("status") or "").lower()
        if state == "success":
            billing.mark_order_paid(
                conn, order, utr=str(details.get("utr") or info.get("utr") or ""),
                sender_name=str(details.get("sender_name")
                                or info.get("sender_name") or ""),
                paid_via="tg_upi")
            try:
                billing.assign_ids(conn, int(user["id"]),
                                   billing.user_total(conn))
            except Exception:
                pass
            link = conn.execute("SELECT tg_id FROM tg_links WHERE user_id = ?",
                                (int(user["id"]),)).fetchone()
            if link is not None:
                _referral_reward(conn, int(link["tg_id"]), settings)
    fresh = billing.get_order(conn, int(order["id"]))
    if fresh is not None and fresh["status"] == "paid":
        _send(token, chat_id,
              f"{pe('check')} Payment received! Your plan is active.",
              keyboard=_main_kb(False))
    else:
        _send(token, chat_id,
              f"{pe('hourglass')} Payment not received yet. Press Check "
              "Payment again in a minute.",
              keyboard=_after_upi_kb())


# ── admin ────────────────────────────────────────────────────────────

def _menu_admin(conn, token, chat_id, tg_id, settings) -> None:
    if not _is_admin(settings, tg_id):
        _send(token, chat_id, f"{pe('prohibited')} Admin only.")
        return
    users = conn.execute("SELECT COUNT(*) FROM tg_links").fetchone()[0]
    paid = conn.execute("SELECT COUNT(*) FROM orders WHERE status = 'paid'"
                        ).fetchone()[0]
    codes = conn.execute("SELECT COUNT(*) FROM redeem_codes").fetchone()[0]
    _send(token, chat_id,
          f"{pe('shield')} ADMIN PANEL\n\nLinked users: {users}\n"
          f"Paid orders: {paid}\nRedeem codes: {codes}",
          keyboard=_admin_kb())


def _create_code(conn, token, chat_id, tg_id, plan: str, uses: int,
                 settings) -> None:
    alphabet = string.ascii_uppercase + string.digits
    code = "XNF-" + "".join(random.choices(alphabet, k=4)) + "-" + \
        "".join(random.choices(alphabet, k=4))
    conn.execute(
        "INSERT INTO redeem_codes (code, plan, max_uses, used, created_by,"
        " created_at) VALUES (?, ?, ?, 0, ?, ?)",
        (code, plan, max(1, int(uses)), tg_id, _stamp()))
    conn.commit()
    _send(token, chat_id,
          f"{pe('bag')} Code created:\n<code>{code}</code>\n"
          f"Plan: {_plan_title(plan)} · Uses: {uses}",
          keyboard=_admin_kb())


def _broadcast(conn, token, chat_id, text: str, settings) -> None:
    rows = conn.execute("SELECT tg_id FROM tg_links").fetchall()
    sent = failed = 0
    for row in rows:
        try:
            _send(token, int(row["tg_id"]), text)
            sent += 1
        except Exception:
            failed += 1
        time.sleep(0.05)
    _send(token, chat_id, f"{pe('megaphone')} Broadcast done: {sent} sent,"
          f" {failed} failed", keyboard=_admin_kb())


# ── update handlers ──────────────────────────────────────────────────

def _handle_text(conn, token, msg, settings) -> None:
    chat_id = msg["chat"]["id"]
    from_user = msg.get("from") or {}
    tg_id = int(from_user.get("id") or chat_id)
    text = (msg.get("text") or "").strip()
    if not text:
        return

    if text.startswith("/start"):
        payload = text.split(maxsplit=1)[1] if len(text.split()) > 1 else ""
        _handle_start(conn, token, msg, payload, settings)
        return
    if text.startswith("/link"):
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            _send(token, chat_id, "Use: /link your_username")
            return
        name = parts[1].strip()[:80]
        user = conn.execute(
            "SELECT * FROM users WHERE username = ? COLLATE NOCASE"
            " OR email = ? COLLATE NOCASE", (name, name)).fetchone()
        if user is None:
            _send(token, chat_id, f"{pe('cross')} Website account {name} not found.")
        elif user["status"] != "approved":
            _send(token, chat_id, f"{pe('cross')} That account is not approved.")
        else:
            _link(conn, tg_id, from_user.get("username") or "", user)
            _send(token, chat_id,
                  f"{pe('check')} Linked to @{user['username']}.",
                  keyboard=_main_kb(_is_admin(settings, tg_id)))
        return
    if text.startswith("/id"):
        _send(token, chat_id, f"Your Telegram ID: <code>{tg_id}</code>")
        return
    if text.startswith("/help"):
        _send(token, chat_id,
              "Commands: /start /link /plans /myplan /redeem /id\n"
              "Everything also works from the menu keyboard.",
              keyboard=_main_kb(_is_admin(settings, tg_id)))
        return
    if text.startswith("/redeem"):
        parts = text.split(maxsplit=1)
        if len(parts) > 1:
            _redeem_code(conn, token, chat_id, tg_id, parts[1], settings)
            return
    if text.startswith("/plans"):
        _menu_buy(token, chat_id, settings)
        return
    if text.startswith("/myplan"):
        _menu_orders(conn, token, chat_id, tg_id, settings)
        return
    if text.startswith("/admin"):
        _menu_admin(conn, token, chat_id, tg_id, settings)
        return

    sess = _session_get(tg_id)
    flow = sess.get("flow") or ""

    # admin flows
    if flow == "broadcast" and _is_admin(settings, tg_id):
        _session_set(tg_id, None)
        _broadcast(conn, token, chat_id, text, settings)
        return
    if flow == "code_uses" and _is_admin(settings, tg_id):
        try:
            uses = max(1, min(10000, int(text)))
        except ValueError:
            _send(token, chat_id, "Send a number (how many uses).")
            return
        _session_set(tg_id, None)
        _create_code(conn, token, chat_id, tg_id, sess.get("plan") or "normal",
                     uses, settings)
        return
    if flow == "redeem":
        _session_set(tg_id, None)
        _redeem_code(conn, token, chat_id, tg_id, text, settings)
        return
    if (flow == "code_plan" and _is_admin(settings, tg_id)
            and text in (BTN_PLAN_NORMAL, BTN_PLAN_LIKE)):
        plan = "like" if text == BTN_PLAN_LIKE else "normal"
        _session_set(tg_id, {"flow": "code_uses", "plan": plan})
        _send(token, chat_id, "How many uses? (send a number)",
              keyboard=_kb((BTN_BACK,)))
        return

    # join gate
    if text in (BTN_JOINED, BTN_BUY, BTN_PLAN_NORMAL, BTN_PLAN_LIKE,
                BTN_PAY_STARS, BTN_PAY_UPI, BTN_REDEEM):
        if not _joined(token, settings, tg_id):
            _ask_join(token, chat_id, settings)
            return
        if text == BTN_JOINED:
            _send(token, chat_id, f"{pe('check')} Verified! You can use the menu now.",
                  keyboard=_main_kb(_is_admin(settings, tg_id)))
            return

    # main menu (custom keyboard)
    if text == BTN_WALLET:
        _menu_wallet(conn, token, chat_id, tg_id, settings)
    elif text == BTN_REFER:
        _menu_refer(conn, token, chat_id, tg_id, settings)
    elif text == BTN_HISTORY:
        _menu_history(conn, token, chat_id, tg_id, settings)
    elif text == BTN_PROFILE:
        _menu_profile(conn, token, chat_id, tg_id, settings)
    elif text == BTN_ORDERS:
        _menu_orders(conn, token, chat_id, tg_id, settings)
    elif text == BTN_REDEEM:
        _menu_redeem(conn, token, chat_id, tg_id, settings)
    elif text == BTN_BUY:
        _menu_buy(token, chat_id, settings)
    elif text in (BTN_PLAN_NORMAL, BTN_PLAN_LIKE):
        plan = "like" if text == BTN_PLAN_LIKE else "normal"
        _session_set(tg_id, {"flow": "pay", "plan": plan})
        _send(token, chat_id,
              f"{pe('diamond')} {_plan_title(plan)} - choose a payment method:",
              keyboard=_pay_kb())
    elif text == BTN_PAY_STARS:
        plan = (sess.get("plan") or "normal")
        user = _linked_user(conn, tg_id)
        if user is None:
            _send(token, chat_id, "Use /link your_username first.")
            return
        _send_invoice(token, chat_id, plan, int(user["id"]), tg_id,
                      _stars(settings, plan))
    elif text == BTN_PAY_UPI:
        plan = (sess.get("plan") or "normal")
        user = _linked_user(conn, tg_id)
        if user is None:
            _send(token, chat_id, "Use /link your_username first.")
            return
        _start_upi(conn, token, chat_id, plan, user, tg_id, settings)
    elif text == BTN_CHECK_PAY:
        user = _linked_user(conn, tg_id)
        if user is not None:
            _check_payment(conn, token, chat_id, user, settings)
    elif text == BTN_ADMIN:
        _menu_admin(conn, token, chat_id, tg_id, settings)
    elif text == BTN_BROADCAST and _is_admin(settings, tg_id):
        _session_set(tg_id, {"flow": "broadcast"})
        _send(token, chat_id, "Send the broadcast message (the next message goes to everyone):",
              keyboard=_kb((BTN_BACK,)))
    elif text == BTN_CREATE_CODE and _is_admin(settings, tg_id):
        _session_set(tg_id, {"flow": "code_plan"})
        _send(token, chat_id, "Which plan is the code for?",
              keyboard=_kb((BTN_PLAN_NORMAL, BTN_PLAN_LIKE), (BTN_BACK,)))
    elif text == BTN_BACK:
        _session_set(tg_id, None)
        _send(token, chat_id, f"{pe('home')} Main menu:",
              keyboard=_main_kb(_is_admin(settings, tg_id)))
    else:
        _send(token, chat_id,
              f"{pe('question')} I did not understand that. Pick an option from the menu:",
              keyboard=_main_kb(_is_admin(settings, tg_id)))


def _on_precheckout(token: str, q: dict) -> None:
    payload = q.get("invoice_payload") or ""
    ok = payload.startswith("xnf:")
    _api(token, "answerPreCheckoutQuery",
         pre_checkout_query_id=q.get("id"), ok=ok,
         error_message=None if ok else "Invalid order payload")


def _on_paid(conn, msg: dict, settings: dict) -> None:
    sp = msg.get("successful_payment") or {}
    payload = sp.get("invoice_payload") or ""
    charge = sp.get("telegram_payment_charge_id") or ""
    stars = int(sp.get("total_amount") or 0)
    tg_id = int((msg.get("from") or {}).get("id") or 0)
    parts = payload.split(":")
    if len(parts) != 4 or parts[0] != "xnf" or not charge:
        _log(f"unexpected successful_payment payload: {payload[:80]}", "error")
        return
    plan, user_id = parts[1], int(parts[2])
    if plan not in ("normal", "like"):
        return
    done = conn.execute(
        "SELECT id FROM orders WHERE utr = ? AND paid_via = 'telegram_stars'",
        (charge,)).fetchone()
    if done is not None:
        _log(f"stars payment already processed ({charge[:12]})")
        return
    order = billing.create_order(conn, user_id, plan, stars, qr_minutes=30)
    billing.mark_order_paid(conn, order, utr=charge, sender_name=f"tg:{tg_id}",
                            paid_via="telegram_stars")
    try:
        billing.assign_ids(conn, user_id, billing.user_total(conn))
    except Exception as exc:
        _log(f"assign_ids after stars payment failed: {exc}", "error")
    _referral_reward(conn, tg_id, settings)
    with _LOCK:
        _STATE["paid"] += 1
    _log(f"stars payment OK: user {user_id} plan {plan} ({stars} stars)")
    log_event("tgshop.paid", user_id=user_id, plan=plan, stars=stars)
    token = settings.get("tg_shop_bot_token") or ""
    chat_id = (msg.get("chat") or {}).get("id")
    if token and chat_id:
        try:
            _send(token, chat_id,
                  f"{pe('check')} Payment received! Plan: {_plan_title(plan)}\n"
                  f"Stars: {stars}\n\nWebsite dashboard pe plan dekh sakte ho.",
                  keyboard=_main_kb(False))
        except Exception:
            pass


def _referral_reward(conn, buyer_tg_id: int, settings: dict) -> None:
    row = conn.execute("SELECT referrer_id FROM tg_referrals WHERE tg_id = ?"
                       " AND rewarded = 0", (buyer_tg_id,)).fetchone()
    if row is None:
        return
    cur = conn.execute("UPDATE tg_referrals SET rewarded = 1 WHERE tg_id = ?"
                       " AND rewarded = 0", (buyer_tg_id,))
    conn.commit()
    if cur.rowcount != 1:
        return
    try:
        amount = max(0, int(float(settings.get("tg_shop_referral_credits") or 50)))
    except (TypeError, ValueError):
        amount = 50
    credits = _add_credits(conn, int(row["referrer_id"]), amount)
    _log(f"referral reward: tg {row['referrer_id']} +{amount} credits (now {credits})")


# ── poller ───────────────────────────────────────────────────────────

def _poll_loop(db_path: str, token: str, stop: threading.Event,
               inst: dict) -> None:
    bot_id = _bot_id(token)
    offset_key = f"tg_shop_offset_{bot_id}"
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 15000")
    try:
        try:
            me = _api(token, "getMe", _timeout=15)
            name = (me or {}).get("username") or ""
            inst["me"] = name
            if name:
                conn.execute("INSERT INTO settings (key, value) VALUES"
                             " (?, ?) ON CONFLICT(key)"
                             " DO UPDATE SET value = excluded.value",
                             (f"tg_shop_username_{bot_id}", name))
                conn.commit()
            _log(f"bot online: @{name}")
        except Exception as exc:
            inst["last_error"] = str(exc)[:300]
            _log(f"getMe failed: {exc}", "error")
        row = conn.execute("SELECT value FROM settings WHERE key = ?",
                           (offset_key,)).fetchone()
        if row is None:
            # First run after the multi-bot upgrade: the primary bot keeps the
            # old single-bot offset so already handled updates are not redone.
            primary = conn.execute("SELECT value FROM settings WHERE key ="
                                   " 'tg_shop_bot_token'").fetchone()
            if primary is not None and str(primary[0]).strip() == token:
                row = conn.execute("SELECT value FROM settings WHERE key ="
                                   " 'tg_shop_offset'").fetchone()
        offset = int(row[0]) if row and str(row[0]).isdigit() else 0
        while not stop.is_set():
            try:
                updates = _api(
                    token, "getUpdates", _timeout=POLL_TIMEOUT + 15,
                    offset=offset or None, timeout=POLL_TIMEOUT,
                    allowed_updates=ALLOWED_UPDATES) or []
            except Exception as exc:
                inst["last_error"] = str(exc)[:300]
                with _LOCK:
                    _STATE["last_error"] = str(exc)[:300]
                if "conflict" in str(exc).lower():
                    _log_throttled(f"conflict-{bot_id}",
                                   f"@{inst.get('me') or bot_id}: Telegram 409 - "
                                   "the same bot is polling in another instance, "
                                   "stop it there", "warn")
                    stop.wait(10)
                else:
                    _log_throttled(f"pollerr-{bot_id}",
                                   f"getUpdates error: {exc}", "warn")
                    stop.wait(3)
                continue
            for upd in updates:
                offset = int(upd.get("update_id", 0)) + 1
                try:
                    settings = _settings_for_bot(conn, token)
                    if "message" in upd:
                        msg = upd["message"]
                        if "successful_payment" in msg:
                            _on_paid(conn, msg, settings)
                        else:
                            _handle_text(conn, token, msg, settings)
                    elif "pre_checkout_query" in upd:
                        _on_precheckout(token, upd["pre_checkout_query"])
                    with _LOCK:
                        _STATE["updates"] += 1
                except Exception as exc:
                    inst["last_error"] = str(exc)[:300]
                    with _LOCK:
                        _STATE["last_error"] = str(exc)[:300]
                    _log_throttled("upderr", f"update error: {exc}", "error")
            if updates:
                _save_offset(db_path, offset, bot_id)
    finally:
        conn.close()


# ── lifecycle ────────────────────────────────────────────────────────

def start(db_path, token: str) -> bool:
    """Start one shop bot poller for this token (idempotent per bot)."""
    token = (token or "").strip()
    if not token:
        return False
    bot_id = _bot_id(token)
    with _LOCK:
        inst = _INSTANCES.get(bot_id)
        if inst and inst["thread"] and inst["thread"].is_alive():
            return False
        stop_event = threading.Event()
        inst = {"token": token, "stop": stop_event, "thread": None, "me": "",
                "last_error": "", "started_at": time.time()}
        inst["thread"] = threading.Thread(
            target=_poll_loop,
            args=(str(db_path), token, stop_event, inst),
            name=f"tgshop-{bot_id}", daemon=True)
        _INSTANCES[bot_id] = inst
        thread = inst["thread"]
    thread.start()
    log_event("tgshop.started", bot_id=bot_id)
    return True


def stop(bot_id: str | None = None, timeout: float = 5.0) -> bool:
    """Stop one bot (or every shop bot)."""
    with _LOCK:
        ids = [str(bot_id)] if bot_id else list(_INSTANCES)
        targets = [(_INSTANCES[i]) for i in ids if i in _INSTANCES]
        for inst in targets:
            inst["stop"].set()
    if not targets:
        return False
    for inst in targets:
        thread = inst["thread"]
        if thread is not None:
            thread.join(max(0.0, float(timeout)))
        with _LOCK:
            for bid, cur in list(_INSTANCES.items()):
                if cur is inst:
                    _INSTANCES.pop(bid)
    log_event("tgshop.stopped", bot_id=bot_id or "all")
    return True


def start_all(db_path, tokens) -> int:
    """Start every configured token, stop bots that were removed."""
    tokens = [t.strip() for t in (tokens or []) if t and t.strip()]
    wanted = {_bot_id(t) for t in tokens}
    with _LOCK:
        current = list(_INSTANCES)
    for bid in current:
        if bid not in wanted:
            stop(bid)
    return sum(1 for t in tokens if start(db_path, t))


def restart_all(db_path, tokens) -> int:
    stop()
    return start_all(db_path, tokens)


def maybe_start(db_path) -> int:
    """Start the shop bots when enabled: every configured token runs."""
    try:
        conn = sqlite3.connect(str(db_path), timeout=15)
        values = dict(conn.execute(
            "SELECT key, value FROM settings WHERE key IN"
            " ('tg_shop_enabled', 'tg_shop_bot_token',"
            " 'tg_shop_bot_token_2')").fetchall())
        conn.close()
    except sqlite3.Error:
        return 0
    if str(values.get("tg_shop_enabled") or "0") != "1":
        return 0
    tokens = [values.get("tg_shop_bot_token") or "",
              values.get("tg_shop_bot_token_2") or ""]
    return start_all(db_path, tokens)
