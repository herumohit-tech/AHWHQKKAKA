"""24x7 guest-ID generator feeding the shared ID pool.

Ported from ``XNFGEN.py`` (GUEST GEN by KENJI @MT_0G).  Only the guest
registration step runs here: a fresh ``uid`` + ``password`` is created and
saved DIRECTLY into ``id_pool`` - the account is registered, not activated.
Activation (OAuth + MajorLogin) happens automatically the first time the ID
is used to play.

Every attempt fetches a fresh DataDome guard cookie (one "device" per
attempt), rotates through the HTTP proxy pool (GitHub sources +
``proxies.txt``) and workers run in parallel.  Errors never stop the loop:
a worker backs off and keeps going 24x7.

Managed from the admin panel:  /admin/guestgen
"""

from __future__ import annotations

import collections
import hashlib
import hmac
import json
import random
import re
import sqlite3
import string
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
import urllib3

from resilience import log_event

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

_UPL = "ffmconnect.live.gop.garenanow.com"
_UA = "GarenaMSDK/4.0.44(25028RN03A ;Android 15;ar;EG;app 1.132.1 2019121229;)"

BASE_DIR = Path(__file__).resolve().parent
PROXIES_FILE = BASE_DIR.parent / "proxies.txt"
PROXY_SOURCES = [
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=3500&country=all&ssl=yes&anonymity=elite",
    "https://raw.githubusercontent.com/TheSpeedX/SOCKS-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/iplocate/free-proxy-list/refs/heads/main/all-proxies.txt",
]
PROXY_REFRESH_SECONDS = 600

# ── Obfuscated constants (copied verbatim from XNFGEN.py) ────────────────
_XCID_BYTES = (
    70, 87, 84, 78, 100, 74, 84, 104, 86, 112, 81, 101, 98, 83, 50, 85, 119, 70,
    68, 68, 86, 117, 84, 68, 85, 114, 111, 111, 68, 82, 79, 78, 107, 119, 99,
    51, 82, 111, 116, 107, 111, 122, 90, 69, 108, 51, 54, 85, 100, 57, 97, 109,
    70, 89, 70, 65, 83, 108, 80, 81, 77, 70, 126, 53, 80, 48, 114, 103, 68, 103,
    49, 72, 79, 85, 126, 107, 86, 82, 122, 67, 120, 70, 54, 83, 122, 75, 76,
    120, 113, 126, 110, 49, 119, 111, 75, 52, 57, 97, 82, 53, 74, 75, 68, 75,
    54, 87, 101, 79, 49, 115, 80, 99, 81, 49, 87, 52, 49, 77, 74, 76, 87, 102,
    48, 77, 117, 114, 106, 84,
)
_XCID = bytes(_XCID_BYTES).decode()

_XDK_BYTES = (65, 69, 51, 70, 48, 52, 65, 68, 51, 70, 48, 68, 51, 65, 52, 54,
              50, 52, 56, 49, 65, 51, 51, 55, 52, 56, 53, 48, 56, 49)
_XDK = bytes(_XDK_BYTES).decode()

_YKEY_BYTES = (
    50, 101, 101, 52, 52, 56, 49, 57, 101, 57, 98, 52, 53, 57, 56, 56, 52, 53,
    49, 52, 49, 48, 54, 55, 98, 50, 56, 49, 54, 50, 49, 56, 55, 52, 100, 48,
    100, 53, 100, 55, 97, 102, 57, 100, 56, 102, 55, 101, 48, 48, 99, 49, 101,
    53, 52, 55, 49, 53, 98, 55, 100, 49, 101, 51,
)
_YKEY = bytes(_YKEY_BYTES).decode("ascii").encode("ascii")

ID_PREFIX = "XNFxCRAFT"
# Region used when registering/activating a guest (the site is IND focused).
GEN_REGION = "IND"
# Round-robin region list: workers pick the next one so every country gets IDs.
_GEN_REGIONS = ["IND"]
_REGION_IDX = {"i": 0}
_REGION_LOCK = threading.Lock()


def set_regions(text) -> list:
    """Configure the countries generated ("IND,BD,PK") - returns the list."""
    global _GEN_REGIONS
    regions = [r.strip().upper() for r in re.split(r"[,;\s]+", text or "")
               if r.strip()]
    with _REGION_LOCK:
        _GEN_REGIONS = regions or ["IND"]
        _REGION_IDX["i"] = 0
        return list(_GEN_REGIONS)


def regions() -> list:
    with _REGION_LOCK:
        return list(_GEN_REGIONS)


def _next_region() -> str:
    with _REGION_LOCK:
        region = _GEN_REGIONS[_REGION_IDX["i"] % len(_GEN_REGIONS)]
        _REGION_IDX["i"] += 1
        return region

# Full registrar (register + OB56 MajorRegister + MajorLogin + ChooseRegion)
# vendored from the project's own XNF Gen Core.  Register-only IDs cannot log
# in (MajorLogin 404), so activation is part of a successful generation.
_CORE = None
_CORE_LOCK = threading.Lock()
_TLS = threading.local()

# XNFGUESTVPS engine (guestvps/ folder, used exactly as-is).  Its app.py owns
# the whole pipeline: register -> token -> MajorRegister -> MajorLogin ->
# GetLoginData -> bio/equip, with its own proxy rotation and device specs.
_VPS = None
_VPS_LOCK = threading.Lock()
_VPS_FAILED_AT = 0.0
_VPS_SEQ = {"n": 0}
_VPS_SEQ_LOCK = threading.Lock()


def _vps():
    """Load guestvps/app.py once (as-is).  None = engine unavailable."""
    global _VPS, _VPS_FAILED_AT
    if _VPS is not None:
        return _VPS
    with _VPS_LOCK:
        if _VPS is not None:
            return _VPS
        if time.time() - _VPS_FAILED_AT < 120:
            return None
        try:
            import importlib.util
            folder = Path(__file__).resolve().parent.parent / "guestvps"
            folder_str = str(folder)
            if folder_str not in sys.path:
                # Append (never prepend): guestvps/app.py must not shadow the
                # webapp's own app.py for `import app`.
                sys.path.append(folder_str)
            spec = importlib.util.spec_from_file_location(
                "xnfguestvps_app", folder / "app.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules["xnfguestvps_app"] = mod
            spec.loader.exec_module(mod)
            # ONLY the web ID pool stores generated IDs.  The engine's own
            # json/txt persistence is silenced here at runtime - its files
            # stay untouched on disk.
            try:
                engine = sys.modules.get("zx_gen")
                if engine is not None:
                    engine._save_device_entry = lambda *a, **k: None
                    engine.save_account = lambda *a, **k: None
            except Exception:
                pass
            _VPS = mod
            _log("guestvps engine loaded (as-is), ID storage: pool only")
        except Exception as exc:
            _VPS_FAILED_AT = time.time()
            _log(f"guestvps engine unavailable: {exc}", "error")
            return None
    return _VPS


def _vps_next_seq() -> int:
    with _VPS_SEQ_LOCK:
        _VPS_SEQ["n"] += 1
        return _VPS_SEQ["n"]

# ── Console (live log ring shared with the admin page) ──────────────────
_LOG_LOCK = threading.Lock()
_LOGS: "collections.deque[dict]" = collections.deque(maxlen=200)
_LOG_SEQ = {"n": 0}


def _log(message: str, level: str = "info") -> None:
    with _LOG_LOCK:
        _LOG_SEQ["n"] += 1
        entry = {"n": _LOG_SEQ["n"], "ts": time.strftime("%H:%M:%S"),
                 "level": level, "message": str(message)[:300]}
        _LOGS.appendleft(entry)


_LOG_LAST: dict = {}


def _log_throttled(key: str, message: str, level: str = "warn",
                   every: float = 10.0) -> None:
    """One line per key per ``every`` seconds - proxy storms stay readable."""
    now = time.time()
    with _LOG_LOCK:
        if now - _LOG_LAST.get(key, 0.0) < every:
            return
        _LOG_LAST[key] = now
    _log(message, level)


def logs(limit: int = 80) -> list:
    with _LOG_LOCK:
        return list(_LOGS)[:int(limit)]


# ── Proxy pool with rotation ────────────────────────────────────────────
class ProxyPool:
    """Rotating HTTP proxy pool: GitHub sources + a local proxies.txt file.

    Lines may be ``host:port``, ``user:pass@host:port`` or
    ``scheme://user:pass@host:port``.  A proxy that raises a proxy/connection
    error is benched for a while and another one is used.
    """

    def __init__(self, file_path=None, sources=None):
        self._lock = threading.Lock()
        # None = default proxies.txt, "" = no local file at all.
        self._file = str(PROXIES_FILE if file_path is None else file_path)
        self._sources = list(sources if sources is not None else PROXY_SOURCES)
        self._proxies: list[str] = []
        self._benched: dict[str, float] = {}
        self._fails: dict[str, int] = {}
        self._validated: set[str] = set()
        self._busy: set[str] = set()
        self._cursor = 0
        self._last_refresh = 0.0
        self._last_error = ""
        self._load_file()

    @staticmethod
    def parse_line(line: str) -> str | None:
        line = (line or "").strip()
        if not line or line.startswith("#"):
            return None
        scheme = "http"
        rest = line
        if "://" in line:
            scheme, rest = line.split("://", 1)
            scheme = scheme.lower() or "http"
        rest = rest.strip().strip("/")
        if not rest or any(ch.isspace() for ch in rest):
            return None
        hostport = rest.rsplit("@", 1)[-1]
        if ":" not in hostport:
            return None
        host, _, port = hostport.rpartition(":")
        if not host or not port.isdigit() or not (0 < int(port) <= 65535):
            return None
        return f"{scheme}://{rest}"

    def _read_file_lines(self) -> list[str]:
        try:
            return Path(self._file).read_text(
                encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            return []

    def _merge(self, lines) -> int:
        parsed, seen = [], set()
        for line in lines:
            p = self.parse_line(line)
            if p and p not in seen:
                seen.add(p)
                parsed.append(p)
        # Shuffle so a batch of dead proxies at the top of one source does not
        # block every first attempt after a refresh.
        random.shuffle(parsed)
        with self._lock:
            self._proxies = parsed
            self._cursor = 0
            self._last_refresh = time.time()
        return len(parsed)

    def _load_file(self) -> None:
        lines = self._read_file_lines()
        if lines:
            n = self._merge(lines)
            _log(f"proxy file loaded: {n} proxies", "info")

    def refresh(self) -> int:
        """Fetch every source + the local file and rebuild the pool."""
        lines = self._read_file_lines()
        errors = []
        for url in self._sources:
            try:
                r = requests.get(url, timeout=15)
                if r.status_code == 200:
                    lines.extend(r.text.splitlines())
                else:
                    errors.append(f"{url.split('/')[2]} HTTP {r.status_code}")
            except Exception as exc:
                errors.append(f"{url.split('/')[2]}: {exc}"[:120])
        n = self._merge(lines)
        with self._lock:
            self._last_error = " · ".join(errors)[:300]
        _log(f"proxy pool refreshed: {n} proxies"
             + (f" ({len(errors)} source errors)" if errors else ""),
             "warn" if errors else "info")
        return n

    def next(self) -> str | None:
        """Pick a proxy (None = direct connection).

        Proxies already proven to work are preferred; otherwise round-robin
        over the rest so every proxy gets a chance.
        """
        with self._lock:
            if not self._proxies:
                return None
            now = time.time()
            good = [p for p in self._proxies
                    if p in self._validated and self._benched.get(p, 0.0) <= now]
            if good:
                return good[random.randrange(len(good))]
            n = len(self._proxies)
            for _ in range(n):
                proxy = self._proxies[self._cursor % n]
                self._cursor += 1
                if self._benched.get(proxy, 0.0) <= now:
                    return proxy
            return None

    def acquire(self) -> str | None:
        """Reserve one proxy for a single in-flight request (None = direct).

        Only one request per proxy runs at a time: hammering one working IP
        with 50 parallel registrations is exactly what gets it 403/429'd.
        """
        with self._lock:
            now = time.time()
            good = [p for p in self._proxies
                    if p in self._validated and p not in self._busy
                    and self._benched.get(p, 0.0) <= now]
            if good:
                proxy = good[random.randrange(len(good))]
                self._busy.add(proxy)
                return proxy
            n = len(self._proxies)
            for _ in range(n):
                proxy = self._proxies[self._cursor % n]
                self._cursor += 1
                if proxy not in self._busy and self._benched.get(proxy, 0.0) <= now:
                    self._busy.add(proxy)
                    return proxy
            return None

    def validate_batch(self, limit: int = 160, workers: int = 24,
                       timeout: float = 6.0) -> int:
        """Probe a batch of untested proxies and remember the working ones."""
        with self._lock:
            now = time.time()
            candidates = [p for p in self._proxies
                          if p not in self._validated
                          and self._benched.get(p, 0.0) <= now][:limit]
        if not candidates:
            return 0

        def probe(proxy: str) -> bool:
            try:
                r = requests.get("https://api.ipify.org?format=json",
                                 proxies={"http": proxy, "https": proxy},
                                 timeout=timeout)
                ok = r.status_code == 200
            except Exception:
                ok = False
            self.report(proxy, ok)
            return ok

        with ThreadPoolExecutor(max_workers=workers) as pool:
            good = sum(1 for ok in pool.map(probe, candidates) if ok)
        _log(f"proxy check: {good}/{len(candidates)} working")
        return good

    def report(self, proxy: str | None, ok: bool) -> None:
        """Remember how a proxy behaved; repeated failures bench it longer."""
        if not proxy:
            return
        with self._lock:
            self._busy.discard(proxy)
            if ok:
                self._validated.add(proxy)
                self._benched.pop(proxy, None)
                self._fails.pop(proxy, None)
            else:
                self._validated.discard(proxy)
                n = self._fails.get(proxy, 0) + 1
                self._fails[proxy] = n
                # 2 min after the first failure, doubling up to 1 hour.
                self._benched[proxy] = time.time() + min(
                    3600.0, 120.0 * (2 ** min(n - 1, 5)))

    def stats(self) -> dict:
        with self._lock:
            now = time.time()
            return {
                "total": len(self._proxies),
                "working": sum(1 for p in self._validated
                               if self._benched.get(p, 0.0) <= now),
                "benched": sum(1 for t in self._benched.values() if t > now),
                "last_refresh": self._last_refresh,
                "last_error": self._last_error,
                "file": self._file,
            }


PROXIES = ProxyPool()


# ── One guest registration (register-only) ──────────────────────────────

def _req(method: str, url: str, proxy: str | None = None, **kwargs):
    proxies = {"http": proxy, "https": proxy} if proxy else None
    return requests.request(method, url, proxies=proxies, **kwargs)


class GuardFailed(RuntimeError):
    """DataDome did not hand out a cookie (proxy worked, fingerprint refused)."""


def guard_token(proxy: str | None = None) -> str | None:
    """Fresh DataDome cookie - one per attempt, like a new device.

    Proxy/connection errors are NOT swallowed: the worker uses them to bench
    the proxy and rotate to the next IP immediately.
    """
    body = {
        "cid": _XCID, "ddv": "1.13.9", "ddvc": "4.0.42", "ddk": _XDK,
        "request": "https://ffmconnect.live.gop.garenanow.com/api/v2/oauth/guest:register",
        "os": "Android", "osr": "15", "osn": "VANILLA_ICE_CREAM", "osv": "35",
        "ua": "GarenaMSDK/4.0.42(25028RN03A ;Android 15;ar;EG;app 1.128.2 2019120828;)",
        "screen_x": "1640", "screen_y": "720", "screen_d": "320",
        "events": '[{"id":1,"message":"response validation","source":"sdk","date":'
                  + str(int(time.time() * 1000)) + '}]',
        "camera": '{"auth":"false","info":"{}"}',
        "mdl": "25028RN03A", "prd": "serenity_global", "mnf": "Xiaomi",
        "dev": "serenity", "hrd": "serenity",
        "fgp": "Redmi/serenity_global/serenity:15/AP3A.240905.015.A2/A15.0.26.0.VGWMIXM:user/release-keys",
        "tgs": "release-keys", "inte": "android-java-okhttp",
    }
    r = _req("POST", "https://api-sdk.datadome.co/sdk/", proxy=proxy,
             data=body, headers={"User-Agent": "okhttp/4.12.0"},
             timeout=10, verify=False)
    try:
        m = re.search(r"datadome=([^;]+)", r.json().get("cookie", ""))
        if m:
            return m.group(1)
    except Exception:
        pass
    return r.cookies.get("datadome")


def register_guest(pwd: str, guard: str, proxy: str | None = None) -> str:
    """Create a guest account and return its uid (no activation)."""
    body = json.dumps(
        {"app_id": 100067, "client_type": 2, "password": pwd, "source": 2},
        separators=(",", ":"),
    )
    sig = hmac.new(_YKEY, body.encode(), hashlib.sha256).hexdigest()
    h = {
        "User-Agent": _UA, "Accept": "application/json",
        "Accept-Encoding": "gzip", "Authorization": f"Signature {sig}",
        "Content-Type": "application/json; charset=utf-8",
        "Cookie": f"datadome={guard}", "Host": _UPL,
    }
    r = _req("POST", f"https://{_UPL}/api/v2/oauth/guest:register", proxy=proxy,
             headers=h, data=body, timeout=15, verify=False)
    if r.status_code != 200:
        raise RuntimeError(f"reg HTTP {r.status_code}")
    j = r.json()
    if j.get("code") != 0:
        raise RuntimeError(f"reg err {j}")
    return str(j["data"]["uid"])


def new_password() -> str:
    a = string.ascii_uppercase + string.digits
    g1 = "".join(random.choice(a) for _ in range(5))
    g2 = "".join(random.choice(a) for _ in range(5))
    return f"{ID_PREFIX}_{g1}_{g2}"


def new_device_id() -> str:
    return "02-" + str(uuid.uuid4())


def _core():
    """Load XNF Gen Core once and route its HTTP session through a proxy."""
    global _CORE
    if _CORE is not None:
        return _CORE
    with _CORE_LOCK:
        if _CORE is not None:
            return _CORE
        import xnf_gen_core as core
        orig_make_session = core._make_session

        def _make_session():
            sess = orig_make_session()
            proxy = getattr(_TLS, "proxy", None)
            if proxy:
                sess.proxies = {"http": proxy, "https": proxy}
            return sess

        core._make_session = _make_session
        try:
            data_dir = Path(core.__file__).resolve().parent / "instance"
            core.ACCOUNTS_FILE = str(data_dir / "guest_accounts.json")
            core.DEVICES_FILE = str(data_dir / "guest_devices.json")
            core.Config.ACCOUNTS_FILE = core.ACCOUNTS_FILE
        except Exception:
            pass
        _CORE = core
    return _CORE


def generate_one(proxy: str | None = None) -> tuple[str, str]:
    """Create one guest ID. Returns (uid, password).

    Primary engine: guestvps/ (XNFGUESTVPS app.py + zx_gen.py, used as-is).
    Fallbacks: XNF Gen Core, then the register-only XNFGEN flow.
    """
    vps = _vps()
    if vps is not None:
        region = _next_region()
        _TLS.region = region
        rec, status = vps._zx_run(vps._zx_gen_one(region, _vps_next_seq()))
        if not rec or not rec.get("uid"):
            raise RuntimeError(str(status or "guestvps generation failed")[:200])
        return str(rec["uid"]), str(rec.get("password") or "")

    _TLS.region = GEN_REGION
    try:
        core = _core()
    except Exception as exc:
        _log_throttled("core", f"full registrar unavailable ({exc}) - using"
                               " register-only", "warn")
        core = None
    if core is None:
        guard = guard_token(proxy)
        if not guard:
            raise GuardFailed("datadome guard cookie failed")
        pwd = new_password()
        return register_guest(pwd, guard, proxy), pwd

    reg = GEN_REGION
    _TLS.proxy = proxy
    try:
        password = core.generate_password(prefix=ID_PREFIX)
        name = core.generate_random_name()
        (uid, device_id, _assigned, _acc_id, mbase,
         access_token, open_id) = core._register_global_direct(reg, password, name)
        lang = core._lang_for(reg)
        info, _ip, _profile = core._majorlogin_lock(
            access_token, open_id, lang, reg, device_id,
            preferred_mbase=mbase, bind_region=reg)
    finally:
        _TLS.proxy = None
    if not info or not info.get("jwt"):
        raise RuntimeError("activation failed (MajorLogin gave no JWT)")
    return uid, password


# ── 24x7 manager ────────────────────────────────────────────────────────

_LOCK = threading.Lock()
# A fresh stop event per run: a worker left over from an old run keeps its
# own (already set) event and can never be revived by the next start().
_STOP: threading.Event | None = None
_THREADS: list[threading.Thread] = []
_REFRESHER: threading.Thread | None = None
_STATE = {
    "running": False,
    "workers": 0,
    "ok": 0,
    "fail": 0,
    "saved": 0,
    "duplicates": 0,
    "blocked": 0,
    "proxied": 0,
    "proxy_fail": 0,
    "worker_restarts": 0,
    "last_error": "",
    "last_ok_at": 0.0,
    "last_ok_uid": "",
    "started_at": 0.0,
    "recent": [],
}
_RECENT_MAX = 15


def _stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _save_id(db_path: str, uid: str, pwd: str,
             country: str = "IND") -> str:
    """Insert a generated ID into the pool. Returns saved|duplicate|blocked."""
    country = (country or "IND").strip().upper()[:8] or "IND"
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
        dead = conn.execute("SELECT 1 FROM dead_ids WHERE uid = ?",
                            (uid,)).fetchone()
        if dead is not None:
            return "blocked"
        cur = conn.execute(
            "INSERT OR IGNORE INTO id_pool (uid, password, status, country,"
            " created_at) VALUES (?, ?, 'available', ?, ?)",
            (uid, pwd, country, _stamp()))
        if cur.rowcount:
            # Lifetime counter for the admin panel (same transaction).
            conn.execute("INSERT OR IGNORE INTO settings (key, value)"
                         " VALUES ('guest_gen_total', '0')")
            conn.execute("UPDATE settings SET value ="
                         " CAST(CAST(value AS INTEGER) + 1 AS TEXT)"
                         " WHERE key = 'guest_gen_total'")
        conn.commit()
        return "saved" if cur.rowcount else "duplicate"
    finally:
        conn.close()


def _proxy_refresher(stop_event: threading.Event) -> None:
    """Refresh the lists every 10 min and validate proxies in between."""
    last_refresh = 0.0
    while not stop_event.is_set():
        now = time.time()
        if now - last_refresh >= PROXY_REFRESH_SECONDS:
            try:
                PROXIES.refresh()
            except Exception as exc:
                _log(f"proxy refresh error: {exc}", "error")
            last_refresh = now
        try:
            PROXIES.validate_batch()
        except Exception as exc:
            _log(f"proxy check error: {exc}", "error")
        stop_event.wait(5.0)


def _ip_rejected(message: str) -> bool:
    """Garena refused this IP (403 / 429) - rotate the proxy, don't back off."""
    low = (message or "").lower()
    return ("403" in low or "429" in low or "rate limited" in low
            or "forbidden" in low)


def _proxy_broken(message: str) -> bool:
    """The proxy died mid-flow - also a rotation, not a generator error."""
    low = (message or "").lower()
    return any(k in low for k in (
        "max retries exceeded", "connection aborted", "remote end closed",
        "connectionerror", "proxyerror", "sslerror", "readtimeout",
        "connecttimeout", "timed out", "connection reset"))


def _worker(db_path: str, stop_event: threading.Event) -> None:
    fail_streak = 0
    while not stop_event.is_set():
        # The guestvps engine rotates its own proxies from its folder; our
        # pool is only used by the fallback engines.
        proxy = None
        if _vps() is None:
            # One in-flight request per proxy - 50 workers on 3 IPs is what
            # triggered the 403/429 storm.
            proxy = PROXIES.acquire()
            if proxy is None and PROXIES.stats()["total"]:
                stop_event.wait(0.5)
                continue
        try:
            uid, pwd = generate_one(proxy)
        except requests.exceptions.RequestException as exc:
            # Dead proxy / no route: bench it and rotate instantly. This is
            # not a generator error, so no long backoff and no log flood.
            PROXIES.report(proxy, False)
            if stop_event.is_set():
                continue
            with _LOCK:
                if _STATE["running"]:
                    _STATE["proxy_fail"] += 1
                    _STATE["last_error"] = f"{type(exc).__name__}: proxy failed"[:300]
            _log_throttled("proxy", f"proxy failed ({type(exc).__name__}) -"
                                   " rotating to the next IP", "warn")
            stop_event.wait(0.05)
            continue
        except GuardFailed:
            PROXIES.report(proxy, True)
            fail_streak += 1
            if stop_event.is_set():
                continue
            with _LOCK:
                if _STATE["running"]:
                    _STATE["fail"] += 1
                    _STATE["last_error"] = "DataDome guard cookie failed"
            _log_throttled("guard", "datadome guard cookie failed - retrying",
                           "warn")
            stop_event.wait(min(30.0, 2.0 * (2 ** min(fail_streak, 4))))
            continue
        except Exception as exc:  # keep generating 24x7
            msg = str(exc)
            if proxy and (_ip_rejected(msg) or _proxy_broken(msg)):
                # The IP got 403/429 or the proxy died mid-flow: drop it and
                # try another one at once.
                PROXIES.report(proxy, False)
                if stop_event.is_set():
                    continue
                with _LOCK:
                    if _STATE["running"]:
                        _STATE["proxy_fail"] += 1
                        _STATE["last_error"] = f"{type(exc).__name__}: {msg}"[:300]
                _log_throttled("ipreject", f"IP rejected ({msg[:60]}) -"
                                           " rotating proxy", "warn")
                stop_event.wait(0.2)
                continue
            PROXIES.report(proxy, True)
            fail_streak += 1
            if stop_event.is_set():
                continue
            with _LOCK:
                if _STATE["running"]:
                    _STATE["fail"] += 1
                    _STATE["last_error"] = f"{type(exc).__name__}: {msg}"[:300]
            _log_throttled("gen-" + type(exc).__name__,
                           f"error: {type(exc).__name__}: {msg[:140]}",
                           "error", every=15.0)
            log_event("guestgen.error", level="warning", error=msg[:300])
            stop_event.wait(min(60.0, 1.5 * (2 ** min(fail_streak, 5))))
            continue
        PROXIES.report(proxy, True)
        country = getattr(_TLS, "region", None) or "IND"
        outcome = _save_id(db_path, uid, pwd, country)
        if stop_event.is_set():
            # ID already saved to pool; don't resurrect session counters after stop.
            continue
        with _LOCK:
            if not _STATE["running"]:
                continue
            _STATE["ok"] += 1
            _STATE[{"saved": "saved", "duplicate": "duplicates",
                    "blocked": "blocked"}[outcome]] += 1
            if proxy:
                _STATE["proxied"] += 1
            _STATE["last_error"] = ""
            _STATE["last_ok_at"] = time.time()
            _STATE["last_ok_uid"] = uid
            _STATE["recent"].insert(0, {"uid": uid, "at": _stamp(),
                                       "outcome": outcome,
                                       "proxy": bool(proxy)})
            del _STATE["recent"][_RECENT_MAX:]
        _log(f"registered {uid} [{country}] -> {outcome}"
             + (" (proxy)" if proxy else " (direct)"))
        log_event("guestgen.created", uid=uid, outcome=outcome,
                  proxy=bool(proxy))
        fail_streak = 0
        # Same breathing room as the original burner.
        stop_event.wait(random.uniform(0.4, 1.0))


def _supervisor(db_path: str, stop_event: threading.Event,
                workers: int) -> None:
    """Keep the generator alive 24x7: restart dead workers / proxy refresher."""
    global _REFRESHER
    while not stop_event.wait(5.0):
        try:
            with _LOCK:
                alive = [t for t in _THREADS if t.is_alive()]
                missing = max(0, workers - len(alive))
                fresh = [threading.Thread(
                    target=_worker, args=(db_path, stop_event),
                    name=f"guestgen-r{i + 1}", daemon=True)
                    for i in range(missing)]
                _THREADS[:] = alive + fresh
            for t in fresh:
                t.start()
            if missing:
                with _LOCK:
                    _STATE["worker_restarts"] += missing
                _log(f"self-heal: {missing} device thread(s) restarted", "warn")
            if _REFRESHER is None or not _REFRESHER.is_alive():
                _REFRESHER = threading.Thread(
                    target=_proxy_refresher, args=(stop_event,),
                    name="guestgen-proxies", daemon=True)
                _REFRESHER.start()
                _log("self-heal: proxy refresher restarted", "warn")
        except Exception as exc:
            _log(f"supervisor error: {exc}", "error")


def start(db_path, workers: int = 3) -> bool:
    """Start ``workers`` parallel generators (idempotent)."""
    global _STOP, _THREADS, _REFRESHER
    with _LOCK:
        if _STATE["running"]:
            return False
        workers = max(1, min(50, int(workers or 3)))
        _STOP = threading.Event()
        stop_event = _STOP
        _LOGS.clear()
        _STATE.update(running=True, workers=workers, ok=0, fail=0, saved=0,
                      duplicates=0, blocked=0, proxied=0, proxy_fail=0,
                      worker_restarts=0, last_error="", last_ok_at=0.0,
                      last_ok_uid="", started_at=time.time(), recent=[])
        threads = [threading.Thread(target=_worker,
                                    args=(str(db_path), stop_event),
                                    name=f"guestgen-{i + 1}", daemon=True)
                   for i in range(workers)]
        _THREADS = threads
        _REFRESHER = threading.Thread(
            target=_proxy_refresher, args=(stop_event,),
            name="guestgen-proxies", daemon=True)
        refresher = _REFRESHER
    for t in threads:
        t.start()
    refresher.start()
    threading.Thread(target=_supervisor,
                     args=(str(db_path), stop_event, workers),
                     name="guestgen-supervisor", daemon=True).start()
    _log(f"generator started: {workers} device(s), 24x7 (auto-restart on)")
    log_event("guestgen.started", workers=workers)
    return True


def stop(timeout: float = 5.0) -> bool:
    """Stop every generator (idempotent)."""
    with _LOCK:
        if not _STATE["running"]:
            return False
        if _STOP is not None:
            _STOP.set()
        threads = list(_THREADS)
    deadline = time.monotonic() + max(0.0, float(timeout))
    for t in threads:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        t.join(remaining)
    with _LOCK:
        _STATE["running"] = False
        _STATE["workers"] = 0
        # Reset session counters on stop so next run starts clean (0 se start).
        _LOGS.clear()
        _STATE.update(ok=0, fail=0, saved=0, duplicates=0, blocked=0,
                      proxied=0, proxy_fail=0, worker_restarts=0,
                      last_error="", last_ok_at=0.0, last_ok_uid="",
                      started_at=0.0, recent=[])
    _log("generator stopped")
    log_event("guestgen.stopped")
    return True


def restart(db_path, workers: int = 3) -> bool:
    stop()
    return start(db_path, workers)


def is_running() -> bool:
    with _LOCK:
        return bool(_STATE["running"])


def status() -> dict:
    with _LOCK:
        data = dict(_STATE)
        data["recent"] = list(_STATE["recent"])
    data["uptime"] = (int(time.time() - data["started_at"])
                      if data["running"] and data["started_at"] else 0)
    data["proxies"] = PROXIES.stats()
    data["logs"] = logs()
    return data


def maybe_autostart(db_path) -> bool:
    """Restart generation after an app restart when the admin left it on."""
    try:
        conn = sqlite3.connect(str(db_path), timeout=15)
        values = dict(conn.execute(
            "SELECT key, value FROM settings WHERE key IN"
            " ('guest_gen_enabled', 'guest_gen_workers',"
            " 'guest_gen_regions')").fetchall())
        conn.close()
    except sqlite3.Error:
        return False
    if str(values.get("guest_gen_enabled") or "0") != "1":
        return False
    if values.get("guest_gen_regions"):
        set_regions(values["guest_gen_regions"])
    try:
        workers = int(float(values.get("guest_gen_workers") or 3))
    except (TypeError, ValueError):
        workers = 3
    return start(db_path, workers)
