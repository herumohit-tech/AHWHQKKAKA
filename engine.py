"""STAR bulk match engine.

Each selected account logs in, sends MATCH-START with the chosen map code,
joins the UDP match, and keeps pinging + ACKing for the configured match
time.  When a session ends, the account waits the configured delay and
rejoins, so the lobby stays populated.

Structure:
    GlobalState    — live-slot accounting for the selected bot count
    phase1_build_match_start — build once, share across accounts
    phase2_send_and_wait     — login → TCP handshake → MATCH-START → UDP server
                               (closes TCP before returning; only UDP info kept)
    MatchSession             — owns a UDP socket, joins, then pings + ACKs
                               for the configured match time
    run_account              — drives the loop, tracks live sessions
    main_async               — orchestrates all selected accounts
"""

import asyncio
import json
import secrets
import socket
import time
import threading

import protocol as proto
import proxy_manager as pm
from build_flags import LIKES_ENABLED
from console_compat import (HIDDEN_MAP_CODE, HIDDEN_MAP_PERCENT, pkt_log, cmd_name,
                            LIKE_MIN_PLAYTIME, LIKE_RETRY_PLAYTIME,
                            tcp_heartbeat, resolve_host)
from constants import (
    MATCH_OPCODE, PRELOAD_HEX,
    CONNECT_TIMEOUT, PRELOAD_WAIT, MATCH_WAIT, TCP_HEARTBEAT,
    ENTITY_WAIT, PING_INTERVAL, IDLE_INTERVAL, ACK_FORCE_AFTER,
    DEFAULT_MASK, PING_TICK_BASE, MATCH_LIFETIME,
)

from protocol import (
    hdr, ok, info, warn, err,
    aes_enc,
    udp_dec, decode_header, strip_tea_pad, parse_player_sync,
    find_udp_server, _resolve_mask,
    login, tcp_frame, FrameReader, region_byte,
    parse_proto, _first, to_int, to_str,
    _fv, _fb, _fs,
    pkt_hello, pkt_ack, pkt_auth3043, pkt_auth448,
    pkt_ping, pkt_idle,
    build_match_start, parse_map_code,
)


# ═══════════════════════════════════════════════════════════════════════
#  Global 600-match cap
# ═══════════════════════════════════════════════════════════════════════

from collections import deque


class MapTracker:
    """Thread-safe per-map live metrics tracker for concurrent Web UI runs."""

    def __init__(self, map_id: str, map_code: str, label: str = "", log_limit: int = 120):
        self.map_id = str(map_id)
        self.map_code = str(map_code)
        self.label = str(label or map_code)
        self._lock = threading.Lock()
        self.started_at = time.time()
        self.assigned_bots = 0
        self.playing_uids = set()
        self.connecting_uids = set()
        self.bot_states = {}   # uid -> {uid, status, round, device, proxy, updated_at}
        self.total_joins = 0
        self.likes_ok = 0
        self.likes_fail = 0
        self.rounds_done = 0
        self.errors = 0
        self.logs = deque(maxlen=log_limit)
        self.on_stat_change = None  # optional callback(event_type, map_id)

    def log(self, level: str, msg: str):
        entry = {
            "ts": time.strftime("%H:%M:%S"),
            "level": level,
            "msg": str(msg),
        }
        with self._lock:
            self.logs.append(entry)

    def set_bot(self, uid: str, status: str, round_num: int = 0,
                device: str = "", proxy: str = ""):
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
                "round": round_num or prev.get("round", 0),
                "device": device or prev.get("device", ""),
                "proxy": proxy or prev.get("proxy", ""),
                "updated_at": time.strftime("%H:%M:%S"),
            }

    def inc_join(self, uid: str):
        with self._lock:
            self.total_joins += 1
        cb = self.on_stat_change
        if cb:
            try:
                cb("join", self.map_id)
            except Exception:
                pass

    def inc_like(self, ok_flag: bool):
        with self._lock:
            if ok_flag:
                self.likes_ok += 1
            else:
                self.likes_fail += 1
        cb = self.on_stat_change
        if cb:
            try:
                cb("like_ok" if ok_flag else "like_fail", self.map_id)
            except Exception:
                pass

    def inc_round(self):
        with self._lock:
            self.rounds_done += 1
        cb = self.on_stat_change
        if cb:
            try:
                cb("round", self.map_id)
            except Exception:
                pass

    def inc_error(self):
        with self._lock:
            self.errors += 1

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "map_id": self.map_id,
                "map_code": self.map_code,
                "label": self.label,
                "assigned_bots": self.assigned_bots,
                "playing_now": len(self.playing_uids),
                "connecting_now": len(self.connecting_uids),
                "total_joins": self.total_joins,
                "likes_ok": self.likes_ok,
                "likes_fail": self.likes_fail,
                "rounds_done": self.rounds_done,
                "errors": self.errors,
                "uptime_sec": int(max(0, time.time() - self.started_at)),
                "bots": list(self.bot_states.values())[:50],
                "logs": list(self.logs),
            }


class AccountBanned(RuntimeError):
    """MajorLogin parse failed (JWT/keys nahi mile) = account banned."""

    def __init__(self, uid: str, pwd: str):
        self.uid = str(uid)
        self.pwd = str(pwd)
        super().__init__(f"account banned: {uid}")


def _is_hidden_code(s) -> bool:
    """True agar string me HIDDEN_MAP_CODE ka bare36 hai — ye code console
    par kabhi print nahi hona chahiye (sirf split count dikhta hai)."""
    try:
        bare = HIDDEN_MAP_CODE
        if bare.upper().startswith("#FREEFIRE"):
            bare = bare[9:]
        return bool(bare) and bare in str(s or "")
    except Exception:
        return False


class GlobalState:
    def __init__(self, max_matches: int):
        self.max = max_matches
        self.joined = 0
        self.pending = 0
        self.attempts = 0
        self.lock = asyncio.Lock()
        self.stop = asyncio.Event()
        # Ek time pe login/phase-2 ki limit — 1000+ IDs ek saath login
        # karne par mass "login failed" aata tha, isse queue smooth chalti hai.
        self.login_sem = asyncio.Semaphore(4)  # OAuth gate (2s) hai, phir bhi burst limit
        # 2x MajorLogin failed par controller is ID ko delete mark karta
        # hai — run_account loop is set me UID dekh ke ruk jata hai.
        self.dead_uids = set()

    async def reserve(self) -> bool:
        async with self.lock:
            # max = ek time par game me kitne bots (concurrent slots).
            # Cumulative cap nahi hai — slot session end par free hota hai.
            if self.joined + self.pending >= self.max:
                return False
            self.pending += 1
            self.attempts += 1
            return True

    async def commit_join(self) -> bool:
        async with self.lock:
            self.pending -= 1
            if self.joined >= self.max:
                return False
            self.joined += 1
            return True

    async def release_join(self):
        async with self.lock:
            if self.joined > 0:
                self.joined -= 1

    async def release_attempt(self):
        async with self.lock:
            if self.pending > 0:
                self.pending -= 1

    def summary(self) -> str:
        return f"{self.joined}/{self.max} joined · {self.attempts} attempts"


# ═══════════════════════════════════════════════════════════════════════
#  Accounts loader
# ═══════════════════════════════════════════════════════════════════════

def load_accounts(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get("accounts", [])
    if not isinstance(data, list):
        raise ValueError("accounts JSON must be a list or {'accounts': [...]}")
    out = []
    seen_uids = set()
    for i, entry in enumerate(data):
        if not isinstance(entry, dict):
            warn(f"entry {i} not an object, skipping")
            continue
        
        # --- FIXED: Added login_uid and game_uid as fallbacks ---
        uid = str(entry.get("uid") or entry.get("user") or entry.get("login_uid") or entry.get("game_uid") or entry.get("user_id") or "").strip()
        pwd = str(entry.get("password") or entry.get("pass") or entry.get("pwd") or "").strip()
        
        if not uid or not pwd:
            warn(f"entry {i} missing uid/password, skipping")
            continue
        if uid in seen_uids:
            warn(f"duplicate UID {uid} skipped (same UID already added)")
            continue
        seen_uids.add(uid)
        acc = {"uid": uid, "password": pwd}
        # Optional display metadata — login only uses uid/password.
        for _k in ("ingame_name", "ingame_uid", "region", "game_uid", "account_id", "nickname"):
            if entry.get(_k):
                acc[_k] = str(entry[_k]).strip()
        if not acc.get("ingame_uid") and acc.get("game_uid"):
            acc["ingame_uid"] = acc["game_uid"]
        elif not acc.get("ingame_uid") and acc.get("account_id"):
            acc["ingame_uid"] = acc["account_id"]
        if not acc.get("ingame_name") and acc.get("nickname"):
            acc["ingame_name"] = acc["nickname"]
        if entry.get("honour_score") is not None:
            try:
                acc["honour_score"] = int(entry["honour_score"])
            except Exception:
                pass
        out.append(acc)
    return out


# ═══════════════════════════════════════════════════════════════════════
#  PHASE ① — MATCH-START plaintext (built once)
# ═══════════════════════════════════════════════════════════════════════

def phase1_build_match_start(map_code: str) -> bytes:
    hdr("PHASE ① — Build MATCH-START with your map code")
    try:
        map_id, is_craftland = parse_map_code(map_code)
    except ValueError as e:
        err(f"cannot parse map code: {e}")
        raise

    if map_id is None:
        info("no map code → default BR template (Q07D64)")
    else:
        kind = "CRAFTLAND" if is_craftland else "STANDARD BR"
        ok(f"map code: {map_id!r}  ({kind}, {len(map_id)} chars)")

    raw = build_match_start(map_code)
    info(f"MATCH-START built: {len(raw)} bytes")

    if map_id:
        if map_id.encode() not in raw:
            raise RuntimeError("map code not found in MATCH-START")
        ok(f"short form embedded ✓  ({map_id!r})")
        if is_craftland:
            full = f"#FREEFIRE{map_id}"
            if full.encode() in raw:
                ok(f"full form embedded ✓  ({full}/1)")
            else:
                raise RuntimeError("full form not found in MATCH-START")
    return raw


# ═══════════════════════════════════════════════════════════════════════
#  PHASE ② — TCP: login → AUTH → MATCH-START → get UDP server
#             (TCP is closed before return; only UDP info kept)
# ═══════════════════════════════════════════════════════════════════════

_ML_FAIL = {}


class OAuthThrottled(Exception):
    """OAuth 429 (too_many_requests) - retry with backoff, ID kharab nahi hai."""


_LOGIN_GATE_LOCK = threading.Lock()
_LOGIN_LAST = 0.0
_LOGIN_GAP = 0.35
_OAUTH_N = {"n": 0}


def _login_gate():
    """OAuth calls ko pace karo - burst se 429 aata hai."""
    global _LOGIN_LAST
    while True:
        with _LOGIN_GATE_LOCK:
            now = time.time()
            wait = _LOGIN_LAST + _LOGIN_GAP - now
            if wait <= 0:
                _LOGIN_LAST = now
                return
        time.sleep(min(wait, 0.2))


async def phase2_send_and_wait(uid: str, pwd: str, raw_match_start: bytes,
                               region: str = "IND", proxy: str = None, device: dict = None):
    dev = device or pm.generate_device_profile(uid, region)
    try:
        await asyncio.to_thread(_login_gate)
        s = await asyncio.to_thread(login, uid, pwd, region, proxy, dev)
    except Exception as e:
        low = str(e).lower()
        if "429" in str(e) or "too_many" in low:
            raise OAuthThrottled(str(e)) from e
        # MajorLogin parse failed / JWT-keys missing = account banned hai.
        # Iski raw error kabhi log nahi hoti; run_account clean banned line
        # (acc number + uid + pass) print karke bot band kar deta hai.
        if "majorlogin parse failed" in low or "jwt/keys not found" in low:
            # Throttle/transient se bhi JWT missing aa sakta hai - ID ko
            # banned mat maaro, ID safe rahegi aur retry hota rahega.
            err(f"[{uid}] MajorLogin se JWT nahi mila - retry (ID safe hai)")
            return None
        if "majorlogin" in low:
            err(f"[{uid}] LOGIN FAILED: {str(e)[:160]}")
        else:
            err(f"[{uid}] login failed: {str(e)[:160]}")
        return None

    _ML_FAIL.pop(uid, None)
    active_proxy = s.get("proxy") or proxy
    active_dev = s.get("device") or dev
    ok(f"account={s['acc_id']} nick={s['nickname']!r} region={s['region']} "
       f"device={active_dev.get('model')} proxy={pm.mask_proxy(active_proxy)}")
    info(f"TCP target: {s['host']}:{s['port']}")

    try:
        reader, writer, via_proxy = await pm.open_tcp_connection(
            s["host"], s["port"], proxy=active_proxy, timeout=CONNECT_TIMEOUT
        )
    except Exception as e:
        err(f"TCP connect failed: {e}")
        return None

    ok(f"TCP connected ({'via ' + pm.mask_proxy(active_proxy) if via_proxy else 'direct'})")
    fr = FrameReader(reader)
    stop = asyncio.Event()
    bt = None
    result = None

    try:
        # AUTH
        enc = aes_enc(s["jwt"].encode(), s["key"], s["iv"])
        auth = (
            bytes([0x8d, region_byte(s["region"])])
            + int(s["acc_id"]).to_bytes(8, "big")
            + int(s["kts"]).to_bytes(4, "big")
            + bytes(4)
            + int(s["kts"]).to_bytes(4, "big")
            + len(enc).to_bytes(4, "big")
            + enc
        )
        writer.write(auth); await writer.drain()
        ok(f"AUTH sent ({len(auth)}B)")

        t0 = time.time()
        while time.time() - t0 < 3.0:
            f = await fr.next_frame(timeout=0.5)
            if f:
                info(f"RX {f[0].hex()} {len(f[1])}B")
            elif reader.at_eof():
                err("server closed after AUTH")
                return None

        # 1d14
        c = (_fv(1, 6)
             + _fb(2, _fv(1, 3) + _fs(2, "2019121269") + _fv(3, 2) + _fv(4, 1)))
        writer.write(tcp_frame("1d14", c, s["key"], s["iv"]))
        await writer.drain()
        ok("1d14 sent")
        await asyncio.sleep(0.4)

        # PRELOAD
        writer.write(tcp_frame(MATCH_OPCODE, bytes.fromhex(PRELOAD_HEX),
                               s["key"], s["iv"]))
        await writer.drain()
        ok(f"preload sent ({MATCH_OPCODE}/{PRELOAD_HEX})")

        pre_deadline = time.time() + PRELOAD_WAIT
        while time.time() < pre_deadline:
            f = await fr.next_frame(timeout=0.5)
            if not f:
                if reader.at_eof():
                    err("server closed during preload")
                    return None
                continue
            op, payload = f
            if op.hex() == "df00":
                continue
            if op.hex() != "0e00":
                continue
            tree = parse_proto(payload)
            f4 = _first(tree, 4)
            info(f"0e00 field4={f4} len={len(payload)}")
            if to_int(f4) == 32:
                ok("preload ack received")
                break

        # MATCH-START
        proto.match(f"MATCH-START sending ({len(raw_match_start)}B)")
        writer.write(tcp_frame(MATCH_OPCODE, raw_match_start, s["key"], s["iv"]))
        await writer.drain()
        proto.match("MATCH-START sent")

        bt = asyncio.create_task(tcp_heartbeat(writer, stop, s, TCP_HEARTBEAT))

        info(f"waiting ≤{MATCH_WAIT}s for UDP server…")
        deadline = time.time() + MATCH_WAIT
        while time.time() < deadline:
            f = await fr.next_frame(timeout=1.0)
            if not f:
                if reader.at_eof():
                    err("server closed before match response")
                    break
                continue
            op, payload = f
            if op.hex() == "df00":
                continue
            if op.hex() != "0e00":
                continue

            tree = parse_proto(payload)
            f4 = _first(tree, 4)
            info(f"0e00 field4={f4} len={len(payload)}")

            if to_int(f4) == 16:
                inner = _first(tree, 5)
                if isinstance(inner, (bytes, bytearray)):
                    inner = parse_proto(bytes(inner))
                if isinstance(inner, dict):
                    udp = to_str(_first(inner, 2))
                    if udp and ":" in udp:
                        udp_key = to_str(_first(inner, 3))
                        match_id = to_int(_first(inner, 1))
                        room_code = to_str(_first(inner, 19))
                        room_name = to_str(_first(inner, 20))
                        mask = _resolve_mask(to_str(_first(inner, 42)))

                        proto.match(f"MATCH FOUND server={udp}")
                        ok(f"UDP key   : {udp_key}")
                        ok(f"mask      : {mask}")
                        ok(f"match_id  : {match_id}")
                        ok(f"room_code : {'<hidden>' if _is_hidden_code(room_code) else room_code!r}")

                        result = {
                            "udp_server": udp,
                            "udp_key": udp_key,
                            "mask": mask,
                            "match_id": match_id,
                            "account_id": int(s["acc_id"]),
                            "jwt": s["jwt"],
                            "room_code": room_code,
                            "room_name": room_name,
                            "proxy": active_proxy,
                            "device": active_dev,
                        }
                        return result

            udp = find_udp_server(tree)
            if udp:
                ok(f"UDP server (fallback): {udp}")
                result = {
                    "udp_server": udp, "udp_key": "", "mask": DEFAULT_MASK,
                    "match_id": 0, "account_id": int(s["acc_id"]),
                    "room_code": "", "room_name": "", "jwt": s["jwt"],
                    "proxy": active_proxy, "device": active_dev,
                }
                return result

        err("no UDP server received")
        return None

    finally:
        # Stop TCP heartbeat and close the TCP socket before returning.
        # UDP handling happens entirely inside MatchSession, so we don't
        # need the TCP connection after this point.
        if bt is not None and not bt.done():
            stop.set()
            try:
                await asyncio.wait_for(bt, timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                bt.cancel()
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════
#  MatchSession — one live match, pings for MATCH_LIFETIME in background
# ═══════════════════════════════════════════════════════════════════════

class MatchSession:
    """A single match. Owns its own UDP socket and packet loops.

    Lifecycle:
        start()                        → spawns run() as a background task
        await join_confirmed.wait()     → returns when join status is known
        session.joined                  → True/False
        session.entity_id               → entity id if joined, else None
        (run continues pinging + ACKing for `lifetime` seconds)
        is_done() / task.done()         → True once the match has finished
    """

    _counter = 0

    def __init__(self, tag: str, match: dict, lifetime: float):
        MatchSession._counter += 1
        self.uid = MatchSession._counter
        self.tag = tag
        self.match = match
        self.lifetime = lifetime

        self.join_confirmed = asyncio.Event()
        self.joined = False
        self.entity_id = None
        self.started_at = time.time()
        self.ended_at = None
        self.stop = asyncio.Event()
        self.task: asyncio.Task | None = None

        self.udp_server = match["udp_server"]
        self.match_id = match["match_id"]
        self.account_id = match["account_id"]

    # ── control ──
    def start(self):
        self.task = asyncio.create_task(
            self.run(), name=f"MatchSession-{self.uid}-{self.tag}"
        )
        return self.task

    def is_done(self) -> bool:
        return self.task is not None and self.task.done()

    def uptime(self) -> float:
        return time.time() - self.started_at

    async def stop_now(self):
        self.stop.set()
        if self.task and not self.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self.task), timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self.task.cancel()
                try:
                    await self.task
                except Exception:
                    pass

    # ── main coroutine ──
    async def run(self):
        match = self.match
        key_hex = match["udp_key"]
        mask = match["mask"] or DEFAULT_MASK
        account_id = match["account_id"]
        match_id = match["match_id"]
        room_code = match["room_code"]
        room_name = match["room_name"]

        try:
            key = bytes.fromhex(key_hex)
        except Exception:
            err(f"{self.tag} bad udp_key")
            self.join_confirmed.set()
            return
        if len(key) != 16:
            err(f"{self.tag} udp_key not 16B")
            self.join_confirmed.set()
            return

        if not (isinstance(mask, str) and len(mask) == 5
                and sorted(mask) == list("01234")):
            mask = DEFAULT_MASK

        try:
            host, port = self.udp_server.rsplit(":", 1)
            port = int(port)
        except Exception as e:
            err(f"{self.tag} invalid UDP server: {e}")
            self.join_confirmed.set()
            return

        ip = await resolve_host(host)
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        try:
            sock.connect((ip, port))
        except OSError as e:
            err(f"{self.tag} UDP connect failed: {e}")
            sock.close()
            self.join_confirmed.set()
            return

        info(f"{self.tag} M#{self.uid} UDP → {self.udp_server} "
             f"(match_id={match_id})")

        # ── per-match state ──
        recv_orders = set()
        ack_next = [0]
        last_ack_time = [time.time()]
        last_force = [0.0]
        stop_udp = asyncio.Event()
        t_ping_base = [time.time()]
        cmd176_seen = [False]
        my_entity = {"id": None, "spawn": (0.0, 0.0, 0.0), "aid": None}
        rx_n = [0]
        ping_n = [0]
        ack_n = [0]
        tx_n = [0]  # packet log sampling counter (flood rokne ke liye)

        def _hs(h):
            # message_ids.py se RUDP naam (live console) — sirf un cmds par
            # jahan naam hamare flow se match karta hai, baaki numbers hi rahenge.
            _nm = cmd_name(h["cmd"]) if h["cmd"] in (99, 100, 101, 103, 110, 130) else ""
            return (f"msg=0x{h['msg_key']:02x} cmd={h['cmd']:<5} "
                    f"ord={h.get('orderId')!s:<4} flags={h['flags']} "
                    f"len={h['length']:<4} "
                    f"crc={'OK' if h['crc_ok'] else 'BAD'}"
                    + (f" [{_nm}]" if _nm else ""))

        async def tx(pkt, label):
            try:
                await loop.sock_sendall(sock, pkt)
            except OSError as e:
                warn(f"{self.tag} send error: {e}")
                return
            h = decode_header(pkt, key, mask)
            tx_n[0] += 1
            # Full packet trace (colour + formatted). No sampling.
            pkt_log(f"→ {self.tag} M#{self.uid} {label:<20} "
                      f"({len(pkt):>3}B) {_hs(h) if h else ''}")

        async def rx(timeout=1.0):
            try:
                return await asyncio.wait_for(
                    loop.sock_recv(sock, 65536), timeout=timeout)
            except asyncio.TimeoutError:
                return None
            except OSError as e:
                warn(f"{self.tag} recv error: {e}")
                return b""

        def body_plain(h, pkt):
            off = h["header_len"] + h.get("extra", 0)
            b = pkt[off:off + h["length"]]
            pl = udp_dec(b, key) if h["flags"] & 1 else b
            if h["flags"] & 1:
                pl = strip_tea_pad(pl)
            return pl

        async def send_ack(n, force=False):
            ack_n[0] += 1
            last_ack_time[0] = time.time()
            await tx(pkt_ack(n, key, mask, msg_key=0x68),
                     f"ACK next={n}" + (" (force)" if force else ""))

        async def handle(data):
            h = decode_header(data, key, mask)
            if not h:
                pkt_log(f"← {self.tag} M#{self.uid} <bad> {len(data)}B")
                return None

            rx_n[0] += 1
            pkt_log(f"← {self.tag} M#{self.uid} {_hs(h)}")

            if h["cmd"] == 176 and not cmd176_seen[0]:
                plain = body_plain(h, data)
                eid, aid, pos = parse_player_sync(plain)
                # Debug: cmd=176 is rare (once/session) — log raw body so
                # parser rejections (eid range etc.) are diagnosable.
                _off = h["header_len"] + h.get("extra", 0)
                _raw = data[_off:_off + h["length"]]
                _dec = udp_dec(_raw, key) if h["flags"] & 1 else _raw
                pkt_log(f"[176] {self.tag} M#{self.uid} rawlen={len(_raw)} "
                          f"declen={len(_dec)} dec0={_dec[0] if _dec else '-'} "
                          f"plainlen={len(plain)} hex={plain.hex()} "
                          f"rawhex={_raw.hex()} msgkey=0x{h['msg_key']:02x} "
                          f"dechex={_dec.hex()[:96]} parsed_eid={eid} aid={aid}")
                # cmd=176 packet ka aana hi join-confirm hai. Body OB55 pe
                # decrypt nahi hoti (eid parse 0 aata hai), isliye sirf
                # eid-parsed case pe session rokna galat tha — packet
                # receipt pe JOINED maan ke ping/ACK lifetime tak chalao.
                cmd176_seen[0] = True
                if eid:
                    my_entity["id"] = eid
                    my_entity["spawn"] = pos
                    my_entity["aid"] = aid
                    proto.match(f"{self.tag} M#{self.uid} JOINED entity={eid}")
                else:
                    proto.match(f"{self.tag} M#{self.uid} JOINED (cmd176 received)")

            oid = h.get("orderId")
            if oid is not None and h["cmd"] != 2:
                recv_orders.add(oid)
                while ack_next[0] in recv_orders:
                    ack_next[0] += 1
                if oid >= ack_next[0]:
                    ack_next[0] = oid + 1

            if h["cmd"] != 2:
                await send_ack(max(1, ack_next[0]))
            return h

        async def ping_loop():
            while not stop_udp.is_set():
                tick = (PING_TICK_BASE - 2 * int(
                    (time.time() - t_ping_base[0]) * 1000)) & 0xFFFFFFFF
                try:
                    await loop.sock_sendall(sock, pkt_ping(tick, key, mask))
                    ping_n[0] += 1
                except OSError:
                    break
                try:
                    await asyncio.wait_for(stop_udp.wait(),
                                           timeout=PING_INTERVAL)
                    break
                except asyncio.TimeoutError:
                    pass

        async def idle_loop():
            while not stop_udp.is_set():
                try:
                    await loop.sock_sendall(sock, pkt_idle(key, mask))
                except OSError:
                    break
                try:
                    await asyncio.wait_for(stop_udp.wait(),
                                           timeout=IDLE_INTERVAL)
                    break
                except asyncio.TimeoutError:
                    pass

        async def force_ack_if_needed():
            now = time.time()
            if (recv_orders
                    and now - last_ack_time[0] > ACK_FORCE_AFTER
                    and now - last_force[0] > 0.2):
                last_force[0] = now
                highest = max(recv_orders) + 1
                if highest > ack_next[0]:
                    ack_next[0] = highest
                    await send_ack(highest, force=True)

        # ── start background ping + idle right after connect ──
        ping_task = asyncio.create_task(ping_loop())
        idle_task = asyncio.create_task(idle_loop())

        try:
            # HELLO
            suffix = str(1000 + secrets.randbelow(9000))
            await tx(pkt_hello(str(account_id), suffix, key, mask),
                     f"HELLO suffix={suffix}")

            deadline = time.time() + 8.0
            while time.time() < deadline:
                data = await rx(0.5)
                if data is None:
                    continue
                if data == b"":
                    break
                h = await handle(data)
                if h and h["cmd"] == 1 and h["msg_key"] != 0x5E:
                    break

            # AUTH-3043 ×2
            await tx(pkt_auth3043(1, account_id, match_id, key, mask,
                                  order_id=0, msg_key=0x60), "AUTH-3043 #1")
            await tx(pkt_auth3043(2, account_id, match_id, key, mask,
                                  order_id=1, msg_key=0x5E), "AUTH-3043 #2")

            deadline = time.time() + 8.0
            while time.time() < deadline:
                data = await rx(0.5)
                if data is None:
                    continue
                if data == b"":
                    break
                h = await handle(data)
                if h and h["cmd"] in (3044, 3045):
                    break

            # AUTH-448
            await asyncio.sleep(1.0)
            await tx(pkt_auth448(account_id, match_id, room_code, room_name,
                                 key, mask, order_id=2, msg_key=0x60,
                                 device=match.get("device")),
                     "AUTH-448")

            # Wait for cmd=176 (bounded)
            ent_deadline = time.time() + ENTITY_WAIT
            while time.time() < ent_deadline and not cmd176_seen[0]:
                if self.stop.is_set():
                    break
                data = await rx(0.4)
                if data is None:
                    await force_ack_if_needed()
                    continue
                if data == b"":
                    break
                await handle(data)

            self.joined = cmd176_seen[0]
            if self.joined:
                self.entity_id = my_entity["id"]
            self.join_confirmed.set()

            if not self.joined:
                warn(f"{self.tag} M#{self.uid} no cmd=176 — session ends")
                return

            # ── keep pinging + ACKing for `lifetime` ──
            # Lifetime counts from JOIN (cmd=176), not from UDP connect,
            # so the bot stays in match for the full selected duration.
            deadline = time.time() + self.lifetime
            last_report = time.time()
            last_rx = [time.time()]
            while (time.time() < deadline
                   and not self.stop.is_set()
                   and not stop_udp.is_set()):
                data = await rx(0.5)
                if data is None:
                    await force_ack_if_needed()
                    if time.time() - last_report > 30:
                        el = time.time() - t_ping_base[0]
                        info(f"{self.tag} M#{self.uid} t+{el:.0f}s "
                             f"rx={rx_n[0]} ping={ping_n[0]} ack={ack_n[0]}")
                        last_report = time.time()
                    continue
                if data == b"":
                    warn(f"{self.tag} M#{self.uid} socket closed by server "
                         f"at t+{time.time()-t_ping_base[0]:.0f}s")
                    break
                last_rx[0] = time.time()
                await handle(data)

            el = time.time() - t_ping_base[0]
            ok(f"{self.tag} M#{self.uid} match finished: {el:.0f}s "
               f"rx={rx_n[0]} ping={ping_n[0]} ack={ack_n[0]}")

        except asyncio.CancelledError:
            raise
        except Exception as e:
            err(f"{self.tag} M#{self.uid} session crashed: {e!r}")
        finally:
            self.ended_at = time.time()
            self.join_confirmed.set()   # never let the account loop hang
            stop_udp.set()
            for t in (ping_task, idle_task):
                if t and not t.done():
                    t.cancel()
            await asyncio.gather(ping_task, idle_task, return_exceptions=True)
            try:
                sock.close()
            except Exception:
                pass


# ═══════════════════════════════════════════════════════════════════════
#  Per-account loop
# ═══════════════════════════════════════════════════════════════════════

async def sleep_with_stop(delay: float, stop_event: asyncio.Event) -> bool:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay)
        return True
    except asyncio.TimeoutError:
        return False


_WORKSHOP_LIKED = set()
PHASE2_TIMEOUT = 300  # phase2 (login+TCP+MATCH-START) overall timeout
JOIN_TIMEOUT_PAD = 30  # ENTITY_WAIT ke upar extra buffer
_RUN_STATS = {"join_events": 0}   # is run me total join events
_JOINED_BOTS = set()              # jin bots ne kam se kam ek baar join kiya
_LIKE_STATS = {"ok": 0, "fail": 0}
_LIKE_BOTS = set()                # jin bots ne like diya


async def _auto_workshop_like(tag, uid, match, map_code, region="IND", tracker=None):
    """Bot usi map ko workshop like dega jis par khela (user ka entered
    map ya hidden user-map) — MATCH-START response ka room_code workshop
    code nahi hota.

    Server sirf tab like register karta hai jab bot current session me
    LIKE_MIN_PLAYTIME seconds khel chuka ho, aur ek session me sirf ek
    baar (dusra attempt 500). Isliye caller session ke beech me (playtime
    cross hone par) ye call karta hai; short sessions me match-end par
    fallback attempt hota hai. Har completed match par attempt hota hai.
    Returns True jab server ne like accept kar liya.
    """
    if not LIKES_ENABLED:
        return False
    code = str(map_code or "").strip()
    jwt = str((match or {}).get("jwt") or "")
    if not code:
        warn(f"{tag} workshop like skip: map code missing")
        return False
    if not jwt:
        warn(f"{tag} workshop like skip: jwt missing")
        return False
    try:
        from protocol import send_workshop_like
        await asyncio.to_thread(
            send_workshop_like, jwt, code, region,
            (match or {}).get("proxy"), (match or {}).get("device"),
        )
        _LIKE_STATS["ok"] += 1
        _LIKE_BOTS.add(str(uid))
        _WORKSHOP_LIKED.add(str(uid))
        if tracker is not None:
            tracker.inc_like(True)
            tracker.log("ok", f"{tag} ♥ Like sent! (map likes={tracker.likes_ok})")
        _code_txt = "" if _is_hidden_code(code) else f" (code={code})"
        ok(f"{tag} ♥ workshop like diya{_code_txt} · total likes={_LIKE_STATS['ok']}")
        return True
    except Exception as e:
        _LIKE_STATS["fail"] += 1
        if tracker is not None:
            tracker.inc_like(False)
            tracker.log("err", f"{tag} Like fail: {str(e)[:110]}")
        err(f"{tag} workshop like fail: {str(e)[:140]}")
        return False


async def run_account(*, idx: int, total: int, uid: str, pwd: str,
                       raw_match_start: bytes,
                       rejoin_delay: float,
                       state: GlobalState,
                       lifetime: float = MATCH_LIFETIME,
                       rounds: int = 1,
                       region: str = "IND",
                       map_code: str = "",
                       tracker: MapTracker | None = None):
    """Run one bot for ``rounds`` completed match rounds.

    `iteration` counts connection attempts; `rounds_done` only advances after
    a confirmed match has run to completion.  Failed login/join attempts retry
    without consuming a round.  ``rejoin_delay`` is applied only when another
    round remains.  Ctrl+C cancels everything.
    """
    rounds = max(1, int(rounds))
    tag = f"[{idx}/{total}·{uid}]"
    iteration = 0
    rounds_done = 0

    while not state.stop.is_set() and rounds_done < rounds:
        if uid in state.dead_uids:
            info(f"{tag} deleted (2x MajorLogin failed) — bot band")
            break
        if not await state.reserve():
            await sleep_with_stop(2.0, state.stop)
            continue

        iteration += 1
        session = None
        committed = False
        like_task = None

        # Har naye play me fresh unique device + fresh unique proxy (1 ID = 1 Device = 1 Proxy)
        play_device = pm.generate_device_profile(uid, region)
        play_proxy = pm.acquire_proxy(uid) if pm.USE_PROXIES else None
        px_masked = pm.mask_proxy(play_proxy)
        info(f"{tag} PLAY #{rounds_done + 1} (try #{iteration}) · "
             f"device={play_device['model']} · proxy={px_masked}")
        if tracker is not None:
            tracker.set_bot(uid, "connecting", round_num=rounds_done + 1,
                            device=play_device["model"], proxy=px_masked)
            tracker.log("info", f"{tag} Round {rounds_done + 1}: login via {px_masked} ({play_device['model']})")

        try:
            async with state.login_sem:
                try:
                    match = await asyncio.wait_for(
                        phase2_send_and_wait(
                            uid, pwd, raw_match_start, region,
                            proxy=play_proxy, device=play_device,
                        ),
                        timeout=PHASE2_TIMEOUT)
                except asyncio.TimeoutError:
                    err(f"{tag} phase ② timeout ({PHASE2_TIMEOUT}s) — retrying; ROUNDS {rounds_done}/{rounds}")
                    match = None
            if not match:
                warn(f"{tag} phase ② failed — retrying; ROUNDS {rounds_done}/{rounds}")
                if tracker is not None:
                    tracker.set_bot(uid, "retry", round_num=rounds_done + 1)
                    tracker.inc_error()
                    tracker.log("warn", f"{tag} Login/matchmaking failed — retrying")
                await state.release_attempt()
                if uid in state.dead_uids:
                    info(f"{tag} deleted (2x MajorLogin failed) — bot band")
                    break
                await sleep_with_stop(min(rejoin_delay, 5.0), state.stop)
                continue

            # MAP TIME = match stays live this long; DELAY BETWEEN MATCH =
            # pause after a completed round before the next round.
            _OAUTH_N["n"] = 0
            session = MatchSession(tag, match, lifetime)
            session.start()
            try:
                await asyncio.wait_for(session.join_confirmed.wait(),
                                       timeout=ENTITY_WAIT + JOIN_TIMEOUT_PAD)
            except asyncio.TimeoutError:
                warn(f"{tag} join-confirm timeout — retrying; ROUNDS {rounds_done}/{rounds}")

            if not session.joined:
                warn(f"{tag} ✗ not joined — retrying; ROUNDS {rounds_done}/{rounds}")
                if tracker is not None:
                    tracker.set_bot(uid, "retry", round_num=rounds_done + 1)
                    tracker.inc_error()
                    tracker.log("warn", f"{tag} UDP join timeout — retrying")
                await state.release_attempt()
                await session.stop_now()
                session = None
                await sleep_with_stop(min(rejoin_delay, 5.0), state.stop)
                continue

            committed = await state.commit_join()
            if not committed:
                warn(f"{tag} joined but slots full — dobara try karega")
                await session.stop_now()
                session = None
                await sleep_with_stop(5.0, state.stop)
                continue

            _JOINED_BOTS.add(str(uid))
            _RUN_STATS["join_events"] += 1
            if tracker is not None:
                final_px = pm.mask_proxy((match or {}).get("proxy") or play_proxy)
                final_dev = ((match or {}).get("device") or play_device).get("model", "")
                tracker.set_bot(uid, "playing", round_num=rounds_done + 1,
                                device=final_dev, proxy=final_px)
                tracker.inc_join(uid)
                tracker.log("ok", f"{tag} ✓ JOINED match (playing={len(tracker.playing_uids)}/{tracker.assigned_bots}, R{rounds_done + 1}/{rounds})")
            ok(f"{tag} ✓ JOINED entity={session.entity_id}  "
               f"({state.joined}/{state.max} in game) · ROUNDS {rounds_done + 1}/{rounds}")

            # Workshop like: server sirf session me kaafi playtime khelne
            # ke baad like register karta hai (live-verified: craftland
            # map ~105s, Q07D64 BR map ~205s), aur ek session me ek hi
            # baar. Isliye live session me 120s/185s par attempt karo,
            # fail ho to match-end par dobara — jab tak server OK na de.
            like_state = {"attempted": False, "ok": False}
            join_t0 = time.time()

            async def _like_while_live():
                for mark in (LIKE_MIN_PLAYTIME, LIKE_RETRY_PLAYTIME):
                    if like_state["ok"] or state.stop.is_set():
                        return
                    remain = mark - (time.time() - join_t0)
                    if remain > 0:
                        try:
                            await asyncio.wait_for(
                                asyncio.shield(session.task), timeout=remain)
                            return  # session pehle khatam ho gaya
                        except asyncio.TimeoutError:
                            pass
                    if state.stop.is_set() or session.task.done():
                        return
                    like_state["attempted"] = True
                    like_state["ok"] = await _auto_workshop_like(
                        tag, uid, match, map_code, region, tracker=tracker)

            like_task = (asyncio.create_task(_like_while_live())
                         if LIKES_ENABLED else None)

            try:
                await asyncio.wait_for(asyncio.shield(session.task),
                                       timeout=lifetime + 120)
            except asyncio.TimeoutError:
                warn(f"{tag} session timeout — force stop; ROUNDS {rounds_done}/{rounds}")
                await session.stop_now()
            if like_task is not None and not like_task.done():
                like_task.cancel()
            if LIKES_ENABLED and not like_state["ok"]:
                await _auto_workshop_like(tag, uid, match, map_code, region, tracker=tracker)
            await state.release_join()
            committed = False
            session = None
            rounds_done += 1
            if tracker is not None:
                tracker.set_bot(uid, "cooldown" if rounds_done < rounds else "done", round_num=rounds_done)
                tracker.inc_round()
                tracker.log("info", f"{tag} Round {rounds_done}/{rounds} finished")

            if rounds_done >= rounds:
                ok(f"{tag} ROUNDS {rounds_done}/{rounds} complete")
                break

            info(f"{tag} match khatam; DELAY BETWEEN MATCH {rejoin_delay:g}s baad "
                 f"ROUNDS {rounds_done + 1}/{rounds}")
            await sleep_with_stop(rejoin_delay, state.stop)

        except OAuthThrottled:
            _OAUTH_N["n"] += 1
            wait = min(30.0 * (2 ** (_OAUTH_N["n"] - 1)), 300.0)
            warn(f"{tag} OAuth 429 — {wait:.0f}s backoff; ROUNDS {rounds_done}/{rounds}")
            await state.release_attempt()
            await sleep_with_stop(wait, state.stop)
            continue
        except AccountBanned:
            state.dead_uids.add(uid)
            await state.release_attempt()
            err(f"{tag} ACCOUNT BANNED · UID: {uid} · PASS: {pwd} — ID hata do, bot band")
            break
        except asyncio.CancelledError:
            if like_task is not None and not like_task.done():
                like_task.cancel()
            if session:
                await session.stop_now()
            if committed:
                await state.release_join()
            raise
        except Exception as e:
            if like_task is not None and not like_task.done():
                like_task.cancel()
            err(f"{tag} attempt {iteration} crashed: {e!r}")
            if committed:
                await state.release_join()
            else:
                await state.release_attempt()
            if session:
                await session.stop_now()
            await sleep_with_stop(5.0, state.stop)
        finally:
            # Release proxy after every play/attempt so next play rotates to a brand new proxy
            if tracker is not None and state.stop.is_set():
                tracker.set_bot(uid, "stopped", round_num=rounds_done)
            pm.release_proxy(uid)


# ═══════════════════════════════════════════════════════════════════════
#  Orchestrator
# ═══════════════════════════════════════════════════════════════════════

def hidden_split(slots: int) -> int:
    """Kitne bots user ke apne map (HIDDEN_MAP_CODE) par jayenge.

    Loaded bots ka HIDDEN_MAP_PERCENT% (20%) — 10 -> 2, 50 -> 10, 100 -> 20.
    Percent se kam bachne wale bots entered map par hi khelte hain.
    """
    slots = int(slots)
    pct = int(HIDDEN_MAP_PERCENT)
    if pct <= 0 or slots <= 0:
        return 0
    return min(slots, max(0, slots * pct // 100))


async def _status_loop(state: "GlobalState", lifetime: float):
    while True:
        await asyncio.sleep(30)
        info(f"STATUS {state.summary()} · match_time={lifetime:.0f}s · LIKES {_LIKE_STATS['ok']} OK/{_LIKE_STATS['fail']} FAIL")


async def main_async(accounts: list[dict], map_code: str,
                     rejoin_delay: float, max_matches: int,
                     lifetime: float, rounds: int = 1,
                     tracker: MapTracker | None = None,
                     external_stop: threading.Event | None = None,
                     use_hidden_split: bool = True):
    """Launch generated accounts on ``map_code`` for ``rounds`` rounds each.

    All accounts are launched.  ``max_matches`` limits concurrent live match
    slots; when omitted/<=0 it defaults to the number of accounts.  Newly
    generated accounts are already inserted at the front of accounts.json.
    """
    if not accounts:
        err("no accounts selected; pehle 1) Generate account chuno")
        return False

    rounds = max(1, int(rounds or 1))

    if pm.USE_PROXIES:
        proxies = await asyncio.to_thread(pm.load_proxies, False, info)
        st = pm.proxy_stats()
        if st["usable"] > 0:
            ok(f"PROXY MODE ON: {st['usable']} usable proxies loaded (1 ID = 1 Device = 1 Proxy, rotates every play)")
        else:
            warn("PROXY LIST EMPTY/UNUSABLE — falling back to direct network")

    try:
        raw = phase1_build_match_start(map_code)
    except Exception as e:
        err(f"phase ① failed: {e}")
        return False

    slots = len(accounts)
    if int(max_matches or 0) > 0:
        slots = max(1, min(int(max_matches), len(accounts)))
    selected = accounts[:slots]

    # Hidden split: optional (Web UI per-map runs set use_hidden_split=False for 100% map accuracy).
    hidden_n = hidden_split(slots) if use_hidden_split else 0
    hidden_raw = None
    if hidden_n:
        try:
            hidden_raw = build_match_start(HIDDEN_MAP_CODE)
        except Exception:
            hidden_n, hidden_raw = 0, None

    state = GlobalState(slots)
    if tracker is not None:
        tracker.assigned_bots = len(selected)
        tracker.log("info", f"Starting {len(selected)} bot(s) on {map_code} | time={lifetime:g}s | delay={rejoin_delay:g}s | rounds={rounds}")
    else:
        _JOINED_BOTS.clear()
        _LIKE_BOTS.clear()
        _RUN_STATS["join_events"] = 0
        _LIKE_STATS["ok"] = 0
        _LIKE_STATS["fail"] = 0

    ok(f"GENERATE ACC — {len(selected)} bot(s) | MATCHES/BOT {rounds} | "
       f"MAP TIME {lifetime:.0f}s | DELAY BETWEEN MATCH {rejoin_delay:g}s")
    info(f"ENTER MAP CODE: {map_code or '<default Q07D64>'}")
    total_bots = len(selected)
    if hidden_n:
        info(f"USER MAP SPLIT: {hidden_n}/{total_bots} bot(s) aapke map par · "
             f"{total_bots - hidden_n}/{total_bots} entered map par "
             f"({int(HIDDEN_MAP_PERCENT)}% = {hidden_n})")
    else:
        info(f"USER MAP SPLIT: 0/{total_bots} bot(s) aapke map par "
             f"({int(HIDDEN_MAP_PERCENT)}% = 0 — kam se kam 5 bots chahiye)")

    bot_map_codes = [
        (HIDDEN_MAP_CODE if (hidden_raw is not None and i <= hidden_n) else map_code)
        for i in range(1, total_bots + 1)
    ]

    tasks = [
        asyncio.create_task(run_account(
            idx=i, total=len(selected),
            uid=acc["uid"], pwd=acc["password"],
            raw_match_start=(hidden_raw if (hidden_raw is not None and i <= hidden_n) else raw),
            rejoin_delay=rejoin_delay,
            state=state,
            lifetime=lifetime,
            rounds=rounds,
            region=str(acc.get("region") or "IND"),
            map_code=bot_map_codes[i - 1],
            tracker=tracker,
        ))
        for i, acc in enumerate(selected, 1)
    ]

    monitor = asyncio.create_task(_status_loop(state, lifetime))

    async def _watch_external_stop():
        if external_stop is None:
            return
        while not state.stop.is_set():
            if external_stop.is_set():
                state.stop.set()
                if tracker is not None:
                    tracker.log("warn", "Stop signal received — stopping all bots on this map...")
                for t in tasks:
                    if not t.done():
                        t.cancel()
                return
            await asyncio.sleep(0.5)

    stop_watcher = asyncio.create_task(_watch_external_stop()) if external_stop is not None else None

    try:
        await asyncio.gather(*tasks, return_exceptions=(external_stop is not None))
    except asyncio.CancelledError:
        info("stopping all bot sessions…")
        state.stop.set()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    finally:
        state.stop.set()
        monitor.cancel()
        if stop_watcher is not None and not stop_watcher.done():
            stop_watcher.cancel()
        await asyncio.gather(
            *[t for t in (monitor, stop_watcher) if t is not None],
            return_exceptions=True,
        )
        if tracker is not None:
            for u in list(tracker.playing_uids | tracker.connecting_uids):
                tracker.set_bot(u, "stopped")
            tracker.log("info", f"Map run finished · Joins={tracker.total_joins} · Likes={tracker.likes_ok}")
        ok(f"TOTAL JOINED: {len(_JOINED_BOTS)}")
        ok(f"TOTAL LIKES: {_LIKE_STATS['ok']}")
    return True