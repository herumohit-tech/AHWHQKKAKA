"""STAR Proxy & Unique Device Manager.

- Downloads proxies from GitHub URL into local proxies.json (auto-refresh).
- Supports all formats:
    ip:port
    ip:port:user:pass
    user:pass@ip:port
    http:// / https:// / socks4:// / socks5://
- Enforces 1 ID = 1 Proxy = 1 Unique Device per play session.
- Rotates to a NEW proxy and NEW device profile on every new play/round.
- Supports optional HTTP CONNECT / SOCKS5 TCP tunnel with automatic direct fallback.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import os
import random
import socket
import struct
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    import socks as _socks_mod  # PySocks for socks4/socks5
    HAS_SOCKS = True
except Exception:
    HAS_SOCKS = False

BASE_DIR = Path(__file__).resolve().parent
_env_data = (os.environ.get("STAR_DATA_DIR") or "").strip()
if _env_data:
    DATA_DIR = Path(_env_data).resolve()
elif Path("/data").is_dir() and os.access("/data", os.W_OK):
    DATA_DIR = Path("/data")
else:
    DATA_DIR = BASE_DIR
DATA_DIR.mkdir(parents=True, exist_ok=True)
PROXIES_FILE = DATA_DIR / "proxies.json"
DEFAULT_PROXY_URL = "https://raw.githubusercontent.com/herumohit-tech/Sksiowwkw/refs/heads/main/proxi.txt"

PROXY_LIST_URL = (os.environ.get("STAR_PROXY_URL") or "").strip() or DEFAULT_PROXY_URL
USE_PROXIES = (os.environ.get("STAR_USE_PROXIES", "1").strip().lower()
               not in ("0", "false", "no", "off"))
PROXY_TCP_TUNNEL = (os.environ.get("STAR_PROXY_TCP", "1").strip().lower()
                    not in ("0", "false", "no", "off"))
PROXY_CACHE_TTL = int(os.environ.get("STAR_PROXY_TTL", "900") or 900)
BAD_PROXY_COOLDOWN = float(os.environ.get("STAR_BAD_PROXY_COOLDOWN", "120") or 120)

_LOCK = threading.RLock()
_POOL: List[str] = []
_GOOD_PROXIES: List[str] = []
_BAD_UNTIL: Dict[str, float] = {}
_ACTIVE_BY_UID: Dict[str, str] = {}     # uid -> currently locked proxy
_LAST_BY_UID: Dict[str, str] = {}       # uid -> last used proxy (avoid repeat next play)
_LAST_MODEL_BY_UID: Dict[str, str] = {} # uid -> last used device model
_LOADED_TS: float = 0.0
_RR_CURSOR: int = 0


class ProxyBadResponse(RuntimeError):
    """Raised when a proxy returns empty/HTML/non-JSON body instead of API JSON."""


# ═══════════════════════════════════════════════════════════════════════
#  Proxy Parsing, Normalization & Masking
# ═══════════════════════════════════════════════════════════════════════
def normalize_proxy(raw: str) -> Optional[str]:
    line = str(raw or "").strip().strip('"').strip("'").strip()
    if not line or line.startswith("#"):
        return None
    line = line.lstrip(".")
    if "://" in line:
        scheme, rest = line.split("://", 1)
        scheme = scheme.strip().lower()
        rest = rest.strip()
        if scheme in ("http", "https", "socks4", "socks4a", "socks5", "socks5h") and ":" in rest:
            return f"{scheme}://{rest}"
        return None
    if "@" in line and ":" in line:
        return f"http://{line}"
    parts = line.split(":")
    if len(parts) == 2 and parts[0] and parts[1].isdigit():
        return f"http://{parts[0]}:{parts[1]}"
    if len(parts) == 4 and parts[0] and parts[1].isdigit() and parts[2] and parts[3]:
        return f"http://{parts[2]}:{parts[3]}@{parts[0]}:{parts[1]}"
    return None


def proxy_usable(proxy_url: Optional[str]) -> bool:
    if not proxy_url:
        return False
    low = proxy_url.lower()
    if low.startswith(("socks4://", "socks4a://", "socks5://", "socks5h://")):
        return HAS_SOCKS
    return low.startswith(("http://", "https://"))


def mask_proxy(proxy_url: Optional[str]) -> str:
    """Hide username/password in console logs; show only scheme://host:port."""
    if not proxy_url:
        return "DIRECT"
    try:
        u = urlsplit(proxy_url)
        host = u.hostname or ""
        port = f":{u.port}" if u.port else ""
        return f"{u.scheme}://{host}{port}"
    except Exception:
        if "@" in proxy_url:
            return proxy_url.split("@", 1)[-1]
        return str(proxy_url)


def is_proxy_error(exc: Exception) -> bool:
    if isinstance(exc, (
        ProxyBadResponse,
        json.JSONDecodeError,
        requests.exceptions.ProxyError,
        requests.exceptions.ConnectTimeout,
        requests.exceptions.ReadTimeout,
        requests.exceptions.ConnectionError,
        requests.exceptions.SSLError,
        requests.exceptions.ChunkedEncodingError,
        requests.exceptions.Timeout,
    )):
        return True
    s = str(exc or "").lower()
    return any(k in s for k in (
        "proxy", "timed out", "timeout", "connection refused",
        "connection reset", "remote end closed", "socks", "429",
        "too_many", "rate limited", "max retries exceeded",
        "tunnel connection failed", "ssl", "eof occurred",
        "expecting value", "non-json", "empty body", "corrupt json",
        "http 403", "http 407", "http 502", "http 503", "http 504",
    ))


def safe_json(resp: requests.Response, step: str = "oauth") -> dict:
    raw = (resp.text or "").strip()
    if not raw:
        raise ProxyBadResponse(f"{step}: proxy returned empty body (HTTP {resp.status_code})")
    if not raw.startswith("{"):
        snippet = raw[:60].replace("\n", " ").replace("\r", " ")
        raise ProxyBadResponse(f"{step}: proxy returned non-JSON ({snippet})")
    try:
        data = resp.json()
    except Exception:
        raise ProxyBadResponse(f"{step}: proxy returned corrupt JSON")
    if not isinstance(data, dict):
        raise ProxyBadResponse(f"{step}: proxy returned invalid JSON type")
    return data


# ═══════════════════════════════════════════════════════════════════════
#  Download & Cache proxies.json
# ═══════════════════════════════════════════════════════════════════════
def _save_json(proxies: List[str], source_url: str = PROXY_LIST_URL,
               out_file: Path = PROXIES_FILE) -> None:
    http_c = sum(1 for p in proxies if p.lower().startswith(("http://", "https://")))
    socks_c = len(proxies) - http_c
    payload = {
        "source_url": source_url,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "updated_ts": int(time.time()),
        "count": len(proxies),
        "http_count": http_c,
        "socks_count": socks_c,
        "proxies": proxies,
    }
    tmp = out_file.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp, out_file)


def _read_json(in_file: Path = PROXIES_FILE) -> Tuple[List[str], float, str]:
    if not in_file.exists():
        return [], 0.0, ""
    try:
        with open(in_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            raw_list = data.get("proxies") or []
            ts = float(data.get("updated_ts") or in_file.stat().st_mtime)
            src_url = str(data.get("source_url") or "")
        elif isinstance(data, list):
            raw_list = data
            ts = float(in_file.stat().st_mtime)
            src_url = ""
        else:
            return [], 0.0, ""
        cleaned, seen = [], set()
        for item in raw_list:
            norm = normalize_proxy(item)
            if norm and norm not in seen:
                seen.add(norm)
                cleaned.append(norm)
        return cleaned, ts, src_url
    except Exception:
        return [], 0.0, ""


def download_proxies(url: str = PROXY_LIST_URL, out_file: Path = PROXIES_FILE,
                     timeout: int = 15, log_fn=None) -> List[str]:
    global _POOL, _GOOD_PROXIES, _LOADED_TS
    if log_fn:
        log_fn(f"Downloading proxies from {url} ...")
    sess = requests.Session()
    sess.trust_env = False
    sess.verify = False
    try:
        r = sess.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        proxies, seen = [], set()
        for line in r.text.splitlines():
            norm = normalize_proxy(line)
            if norm and norm not in seen:
                seen.add(norm)
                proxies.append(norm)
        if not proxies:
            raise RuntimeError("downloaded proxy list is empty")
        _save_json(proxies, source_url=url, out_file=out_file)
        with _LOCK:
            _POOL = list(proxies)
            _BAD_UNTIL.clear()
            _GOOD_PROXIES = [p for p in _GOOD_PROXIES if p in seen]
            _LOADED_TS = time.time()
        usable = sum(1 for p in proxies if proxy_usable(p))
        if log_fn:
            log_fn(f"Proxies saved to {out_file.name}: {len(proxies)} total ({usable} usable)")
        return proxies
    finally:
        try:
            sess.close()
        except Exception:
            pass


def load_proxies(force_refresh: bool = False, log_fn=None) -> List[str]:
    global _POOL, _LOADED_TS
    if not USE_PROXIES:
        return []
    now = time.time()
    with _LOCK:
        if not force_refresh and _POOL and (now - _LOADED_TS) < PROXY_CACHE_TTL:
            return list(_POOL)

    cached, cached_ts, cached_src = _read_json(PROXIES_FILE)
    same_source = (cached_src == PROXY_LIST_URL)
    if not force_refresh and cached and same_source and (now - cached_ts) < PROXY_CACHE_TTL:
        with _LOCK:
            _POOL = list(cached)
            _LOADED_TS = cached_ts
        if log_fn:
            usable = sum(1 for p in cached if proxy_usable(p))
            log_fn(f"Loaded {len(cached)} proxies from {PROXIES_FILE.name} ({usable} usable)")
        return list(cached)

    try:
        return download_proxies(url=PROXY_LIST_URL, out_file=PROXIES_FILE, log_fn=log_fn)
    except Exception as e:
        if cached:
            with _LOCK:
                _POOL = list(cached)
                _LOADED_TS = time.time()
            if log_fn:
                log_fn(f"Proxy download failed ({str(e)[:80]}); using {len(cached)} cached proxies")
            return list(cached)
        if log_fn:
            log_fn(f"Proxy download failed & no cache: {str(e)[:120]}")
        return []


# ═══════════════════════════════════════════════════════════════════════
#  Per-UID Exclusive Proxy Allocation & Rotation (1 ID = 1 Proxy per play)
# ═══════════════════════════════════════════════════════════════════════
def _is_bad_now(proxy_url: str, now: float) -> bool:
    until = _BAD_UNTIL.get(proxy_url, 0.0)
    if until > now:
        return True
    if until:
        _BAD_UNTIL.pop(proxy_url, None)
    return False


def acquire_proxy(uid: str, exclude: Optional[set] = None) -> Optional[str]:
    """Allocate a fresh proxy for `uid`, preferring unused + non-repeated proxies.

    - Guarantees `uid` gets a DIFFERENT proxy from its previous play (when >=2 proxies exist).
    - Guarantees two active UIDs don't share the same proxy (when pool size >= active UIDs).
    """
    global _RR_CURSOR
    if not USE_PROXIES:
        return None
    uid_key = str(uid or f"anon-{uuid.uuid4().hex[:6]}")
    if not _POOL:
        load_proxies()

    excl = set(exclude or ())
    now = time.time()

    with _LOCK:
        prev = _LAST_BY_UID.get(uid_key)
        if prev:
            excl.add(prev)

        # Free any stale assignment for this same uid before picking a new one
        _ACTIVE_BY_UID.pop(uid_key, None)

        usable_all = [p for p in _POOL if proxy_usable(p)]
        if not usable_all:
            return None

        # Active proxies held by OTHER running UIDs
        in_use_counts: Dict[str, int] = {}
        for other_uid, px in _ACTIVE_BY_UID.items():
            if other_uid != uid_key:
                in_use_counts[px] = in_use_counts.get(px, 0) + 1

        healthy = [p for p in usable_all if not _is_bad_now(p, now)]
        if not healthy:
            # All on cooldown — reset cooldowns and retry fresh
            _BAD_UNTIL.clear()
            healthy = list(usable_all)

        # Priority 1: healthy, NOT in use by another UID, NOT in exclude (different from last play)
        tier1 = [p for p in healthy if p not in in_use_counts and p not in excl]
        # Priority 2: healthy, NOT in use by another UID (even if same as last play)
        tier2 = [p for p in healthy if p not in in_use_counts]
        # Priority 3: healthy, least-used by other UIDs, NOT in exclude
        tier3 = [p for p in healthy if p not in excl]
        # Priority 4: any healthy proxy
        tier4 = healthy

        chosen = None
        for tier in (tier1, tier2, tier3, tier4):
            if not tier:
                continue
            # Prefer verified good proxies inside the chosen tier, with round-robin rotation
            good_in_tier = [p for p in _GOOD_PROXIES if p in tier]
            candidates = good_in_tier if (good_in_tier and len(good_in_tier) >= 2) else tier
            if tier in (tier3, tier4):
                min_use = min(in_use_counts.get(p, 0) for p in candidates)
                candidates = [p for p in candidates if in_use_counts.get(p, 0) == min_use]
            chosen = candidates[_RR_CURSOR % len(candidates)]
            _RR_CURSOR += 1
            break

        if chosen:
            _ACTIVE_BY_UID[uid_key] = chosen
            _LAST_BY_UID[uid_key] = chosen
        return chosen


def release_proxy(uid: str) -> Optional[str]:
    """Release `uid`'s active proxy lock at end of play (keeps `_LAST_BY_UID` so next play rotates)."""
    uid_key = str(uid or "")
    with _LOCK:
        return _ACTIVE_BY_UID.pop(uid_key, None)


def mark_proxy_good(proxy: Optional[str]) -> None:
    if not proxy:
        return
    with _LOCK:
        _BAD_UNTIL.pop(proxy, None)
        if proxy not in _GOOD_PROXIES:
            _GOOD_PROXIES.append(proxy)
            if len(_GOOD_PROXIES) > 300:
                _GOOD_PROXIES.pop(0)


def mark_proxy_bad(proxy: Optional[str]) -> None:
    if not proxy:
        return
    with _LOCK:
        _BAD_UNTIL[proxy] = time.time() + BAD_PROXY_COOLDOWN
        if proxy in _GOOD_PROXIES:
            try:
                _GOOD_PROXIES.remove(proxy)
            except ValueError:
                pass


def proxy_stats() -> dict:
    now = time.time()
    with _LOCK:
        usable = sum(1 for p in _POOL if proxy_usable(p))
        bad = sum(1 for p, ts in _BAD_UNTIL.items() if ts > now)
        return {
            "total": len(_POOL),
            "usable": usable,
            "good": len(_GOOD_PROXIES),
            "bad": bad,
            "active": len(_ACTIVE_BY_UID),
        }


# ═══════════════════════════════════════════════════════════════════════
#  Unique Device Fingerprint Generator (1 ID = 1 Fresh Device per play)
# ═══════════════════════════════════════════════════════════════════════
_DEVICE_MODELS = [
    ("Xiaomi MI 9 SE", "Android OS 10 / API-29 (QKQ1.190828.002)", "Adreno (TM) 640", "OpenGL ES 3.2 v1.r42p1", 1080, 2340, "409", 4086, "ARM64 FP ASIMD AES VMH | 3052 | 8", "10"),
    ("Redmi Note 12 Pro", "Android OS 13 / API-33 (TP1A.220624.014)", "Adreno (TM) 618", "OpenGL ES 3.2 V@0530.0", 1080, 2400, "440", 6144, "ARM64 FP ASIMD AES | 2600 | 8", "13"),
    ("Samsung SM-M526B", "Android OS 13 / API-33 (TP1A.220624.014.M526BXXU2CWC1)", "Adreno (TM) 642L", "OpenGL ES 3.2 V@0530.0", 1080, 2400, "420", 6144, "ARM64 FP ASIMD AES | 2400 | 8", "13"),
    ("Samsung SM-S918B", "Android OS 14 / API-34 (UP1A.231005.007)", "Adreno (TM) 740", "OpenGL ES 3.2 V@0676.0", 1440, 3088, "480", 12288, "ARM64 FP ASIMD AES | 3360 | 8", "14"),
    ("OnePlus CPH2411", "Android OS 13 / API-33 (TP1A.220905.001)", "Adreno (TM) 730", "OpenGL ES 3.2 V@0615.0", 1080, 2412, "420", 8192, "ARM64 FP ASIMD AES | 3000 | 8", "13"),
    ("Realme RMX3630", "Android OS 12 / API-31 (SP1A.210812.016)", "Mali-G57 MC2", "OpenGL ES 3.2 v1.r32p1", 1080, 2408, "400", 6144, "ARM64 FP ASIMD AES | 2200 | 8", "12"),
    ("Poco M4 Pro 5G", "Android OS 12 / API-31 (SP1A.210812.016)", "Mali-G57 MC2", "OpenGL ES 3.2 v1.r32p1", 1080, 2400, "440", 6144, "ARM64 FP ASIMD AES | 2400 | 8", "12"),
    ("Vivo V2149", "Android OS 13 / API-33 (TP1A.220624.014)", "Adreno (TM) 642L", "OpenGL ES 3.2 V@0530.0", 1080, 2404, "409", 8192, "ARM64 FP ASIMD AES | 2400 | 8", "13"),
    ("iQOO I2213", "Android OS 13 / API-33 (TP1A.220624.014)", "Adreno (TM) 740", "OpenGL ES 3.2 V@0676.0", 1440, 3200, "515", 12288, "ARM64 FP ASIMD AES | 3200 | 8", "13"),
    ("Redmi K50i", "Android OS 13 / API-33 (TP1A.220624.014)", "Mali-G610 MC6", "OpenGL ES 3.2 v1.g12p0", 1080, 2460, "440", 8192, "ARM64 FP ASIMD AES | 2850 | 8", "13"),
    ("Samsung SM-A546E", "Android OS 14 / API-34 (UP1A.231005.007)", "Mali-G68 MP5", "OpenGL ES 3.2 v1.r38p1", 1080, 2340, "450", 8192, "ARM64 FP ASIMD AES | 2400 | 8", "14"),
    ("Motorola edge 40", "Android OS 13 / API-33 (T2TL33.3-22-3)", "Mali-G77 MC9", "OpenGL ES 3.2 v1.r38p1", 1080, 2400, "402", 8192, "ARM64 FP ASIMD AES | 2600 | 8", "13"),
    ("Nothing A063", "Android OS 13 / API-33 (TKQ1.221220.001)", "Adreno (TM) 642L", "OpenGL ES 3.2 V@0530.0", 1080, 2400, "420", 8192, "ARM64 FP ASIMD AES | 2500 | 8", "13"),
    ("Asus ASUS_AI2501_B", "Android OS 12 / API-31 (SP1A.210812.016.C2)", "Adreno (TM) 640", "OpenGL ES 3.2 V@0490.0", 1080, 2448, "420", 8192, "ARM64 FP ASIMD AES | 2960 | 8", "12"),
    ("Google Pixel 7", "Android OS 14 / API-34 (UP1A.231005.007)", "Mali-G710 MP7", "OpenGL ES 3.2 v1.r43p0", 1080, 2400, "420", 8192, "ARM64 FP ASIMD AES | 2850 | 8", "14"),
    ("OPPO CPH2447", "Android OS 13 / API-33 (TP1A.220905.001)", "Adreno (TM) 619", "OpenGL ES 3.2 V@0530.0", 1080, 2400, "409", 8192, "ARM64 FP ASIMD AES | 2200 | 8", "13"),
]

_CARRIERS = {
    "IND": [("Jio 4G", "CarrierDataNetwork"), ("Airtel", "CarrierDataNetwork"), ("Vi India", "CarrierDataNetwork"), ("JioFiber", "WIFI"), ("Airtel Xstream", "WIFI")],
    "BD":  [("Grameenphone", "CarrierDataNetwork"), ("Banglalink", "CarrierDataNetwork"), ("Robi", "WIFI")],
    "PK":  [("Jazz", "CarrierDataNetwork"), ("Zong", "WIFI"), ("Telenor", "CarrierDataNetwork")],
    "SG":  [("Singtel", "WIFI"), ("StarHub", "CarrierDataNetwork")],
    "BR":  [("Vivo", "CarrierDataNetwork"), ("Claro", "WIFI"), ("TIM", "CarrierDataNetwork")],
}

_REGION_CIDRS = {
    "IND": ["27.56.0.0/13", "49.32.0.0/11", "106.51.0.0/16", "117.192.0.0/12", "182.64.0.0/11"],
    "BD":  ["27.147.128.0/17", "37.111.192.0/19", "114.130.0.0/17"],
    "PK":  ["39.32.0.0/11", "182.176.0.0/12"],
    "SG":  ["116.12.0.0/14", "118.189.0.0/16"],
    "BR":  ["177.0.0.0/13", "186.192.0.0/12"],
}


def _rand_ip(region: str) -> str:
    reg = str(region or "IND").upper()
    cidrs = _REGION_CIDRS.get(reg) or _REGION_CIDRS["IND"]
    try:
        net = ipaddress.ip_network(random.choice(cidrs), strict=False)
        total = 2 ** (32 - net.prefixlen)
        return str(net.network_address + random.randint(1, max(1, total - 2)))
    except Exception:
        return f"49.36.{random.randint(1, 250)}.{random.randint(2, 250)}"


def generate_device_profile(uid: str = "", region: str = "IND") -> Dict[str, Any]:
    """Generate a brand-new unique Android device profile for a single play session."""
    uid_key = str(uid or "")
    reg = str(region or "IND").upper()

    with _LOCK:
        prev_model = _LAST_MODEL_BY_UID.get(uid_key)
        choices = [d for d in _DEVICE_MODELS if d[0] != prev_model] or _DEVICE_MODELS
        spec = random.choice(choices)
        if uid_key:
            _LAST_MODEL_BY_UID[uid_key] = spec[0]

    model, os_str, gpu, gl_ver, width, height, dpi, ram_mb, cpu_str, and_ver = spec
    carriers = _CARRIERS.get(reg) or _CARRIERS["IND"]
    carrier, net_type = random.choice(carriers)
    client_ip = _rand_ip(reg)
    google_uuid = f"Google|{uuid.uuid4()}"
    seed = f"{uid_key}:{model}:{uuid.uuid4().hex}:{time.time_ns()}".encode()
    device_md5 = hashlib.md5(seed).hexdigest()
    udp_device_hash = hashlib.sha256(seed).hexdigest()
    udp_device_id = str(random.randint(2019000001, 2019999999))
    lang_code = "hi" if reg == "IND" else ("bn" if reg == "BD" else "en")
    country = "IN" if reg == "IND" else (reg[:2] if len(reg) >= 2 else "IN")

    return {
        "model": model,
        "os": os_str,
        "android_ver": and_ver,
        "gpu": gpu,
        "gl_ver": gl_ver,
        "width": width,
        "height": height,
        "dpi": dpi,
        "ram_mb": ram_mb,
        "cpu": cpu_str,
        "carrier": carrier,
        "net_type": net_type,
        "client_ip": client_ip,
        "google_id": google_uuid,
        "device_md5": device_md5,
        "udp_device_id": udp_device_id,
        "udp_client_ip": "127.0.0.1",
        "udp_device_hash": udp_device_hash,
        "lang": lang_code,
        "oauth_ua": f"GarenaMSDK/4.0.19P9({model} ;Android {and_ver};{lang_code};{country};)",
        "workshop_ua": f"Dalvik/2.1.0 (Linux; U; Android {and_ver}; {model} Build/TKQ1.221220.001)",
    }


# ═══════════════════════════════════════════════════════════════════════
#  Async TCP Connection via Proxy (HTTP CONNECT / SOCKS5) with Direct Fallback
# ═══════════════════════════════════════════════════════════════════════
async def _open_via_http_connect(proxy_url: str, target_host: str, target_port: int, timeout: float):
    u = urlsplit(proxy_url)
    phost = u.hostname
    pport = u.port or 8080
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(phost, pport), timeout=timeout
    )
    try:
        req = f"CONNECT {target_host}:{target_port} HTTP/1.1\r\nHost: {target_host}:{target_port}\r\n"
        if u.username is not None:
            creds = f"{u.username}:{u.password or ''}".encode("utf-8")
            req += f"Proxy-Authorization: Basic {base64.b64encode(creds).decode('ascii')}\r\n"
        req += "Proxy-Connection: Keep-Alive\r\n\r\n"
        writer.write(req.encode("ascii"))
        await writer.drain()

        status_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if b" 200 " not in status_line and not status_line.startswith(b"HTTP/1.1 200") and not status_line.startswith(b"HTTP/1.0 200"):
            raise OSError(f"HTTP CONNECT rejected: {status_line.decode('ascii', 'ignore').strip()}")
        while True:
            hdr_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
            if not hdr_line or hdr_line in (b"\r\n", b"\n"):
                break
        return reader, writer
    except Exception:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        raise


async def _open_via_socks5(proxy_url: str, target_host: str, target_port: int, timeout: float):
    u = urlsplit(proxy_url)
    phost = u.hostname
    pport = u.port or 1080
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(phost, pport), timeout=timeout
    )
    try:
        has_auth = u.username is not None
        methods = bytes([5, 2, 0, 2]) if has_auth else bytes([5, 1, 0])
        writer.write(methods)
        await writer.drain()
        resp = await asyncio.wait_for(reader.readexactly(2), timeout=timeout)
        if resp[0] != 5 or resp[1] == 0xFF:
            raise OSError("SOCKS5 handshake rejected")
        if resp[1] == 2:
            ub = (u.username or "").encode("utf-8")
            pb = (u.password or "").encode("utf-8")
            writer.write(bytes([1, len(ub)]) + ub + bytes([len(pb)]) + pb)
            await writer.drain()
            aresp = await asyncio.wait_for(reader.readexactly(2), timeout=timeout)
            if aresp[1] != 0:
                raise OSError("SOCKS5 auth failed")

        try:
            packed_ip = socket.inet_aton(target_host)
            addr_part = bytes([1]) + packed_ip
        except OSError:
            hb = target_host.encode("ascii")
            addr_part = bytes([3, len(hb)]) + hb
        writer.write(bytes([5, 1, 0]) + addr_part + struct.pack(">H", int(target_port)))
        await writer.drain()
        head = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
        if head[1] != 0:
            raise OSError(f"SOCKS5 connect error code={head[1]}")
        atyp = head[3]
        if atyp == 1:
            await asyncio.wait_for(reader.readexactly(6), timeout=timeout)
        elif atyp == 3:
            dlen = (await asyncio.wait_for(reader.readexactly(1), timeout=timeout))[0]
            await asyncio.wait_for(reader.readexactly(dlen + 2), timeout=timeout)
        elif atyp == 4:
            await asyncio.wait_for(reader.readexactly(18), timeout=timeout)
        return reader, writer
    except Exception:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        raise


async def open_tcp_connection(host: str, port: int, proxy: Optional[str] = None,
                              timeout: float = 15.0) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter, bool]:
    """Open TCP connection via proxy if enabled, falling back to direct TCP if proxy blocks game port.

    Returns (reader, writer, via_proxy: bool).
    """
    if proxy and PROXY_TCP_TUNNEL:
        low = proxy.lower()
        t_proxy = min(6.0, float(timeout))
        try:
            if low.startswith(("http://", "https://")):
                r, w = await _open_via_http_connect(proxy, host, int(port), t_proxy)
                return r, w, True
            if low.startswith(("socks5://", "socks5h://")):
                r, w = await _open_via_socks5(proxy, host, int(port), t_proxy)
                return r, w, True
        except Exception:
            # Many HTTP proxies restrict CONNECT to port 443; fall back cleanly to direct TCP.
            pass
    r, w = await asyncio.wait_for(asyncio.open_connection(host, int(port)), timeout=timeout)
    return r, w, False


def set_use_proxies(enabled: bool) -> bool:
    global USE_PROXIES
    with _LOCK:
        USE_PROXIES = bool(enabled)
        return USE_PROXIES


def set_proxy_url(new_url: str) -> str:
    global PROXY_LIST_URL, _LOADED_TS
    clean = str(new_url or "").strip().strip('"').strip("'")
    if not clean:
        return PROXY_LIST_URL
    with _LOCK:
        PROXY_LIST_URL = clean
        _LOADED_TS = 0.0
    return PROXY_LIST_URL
