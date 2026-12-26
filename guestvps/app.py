#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MIDx GENERATOR - single-file backend.

Contains the Garena pipeline + Flask web app in one module.
Run:  python app.py
"""

"""
MIDx GENERATOR WEB — core pipeline
Guest register -> token -> nickname -> MajorRegister -> activation -> gacha spin

Extracted from gen.py, wrapped with callbacks + proxy support for the web UI.
Storage format stays 100% compatible with gen.py (accounts/account_<REGION>.json).
"""

import os
import re
import json
import time
import uuid
import hmac
import zlib
import io
import zipfile
import base64
import gzip
import random
import socket
import string
import binascii
import hashlib
import ipaddress
import threading
from datetime import datetime
from concurrent.futures import (
    ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED)

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Supplied ID-generation engine — zx_gen.py as-is, same-to-same.
import zx_gen as gen_capture

import asyncio


# ------------------------------------------------------------
#  FAST GUEST GEN (zx_gen) — prefix XNF
#  Engine file untouched. Ek account ka flow engine ke apne
#  generate_and_activate_one se chalta hai.
# ------------------------------------------------------------
GEN_PREFIX = "XNF"
_ZX_VC_CACHE = {"region": "", "vc": None, "ts": 0.0}
_ZX_VC_LOCK = threading.Lock()

# Engine ke andar module-level asyncio.Lock hai: "bound to a different event
# loop" error na aaye, isliye saare calls EK hi persistent loop me chalte hain.
_ZX_LOOP = None
_ZX_LOOP_LOCK = threading.Lock()


def _zx_loop():
    global _ZX_LOOP
    with _ZX_LOOP_LOCK:
        if _ZX_LOOP is None or _ZX_LOOP.is_closed():
            loop = asyncio.new_event_loop()
            threading.Thread(target=loop.run_forever, daemon=True,
                             name="zx-loop").start()
            _ZX_LOOP = loop
    return _ZX_LOOP


def _zx_run(coro, timeout=240):
    fut = asyncio.run_coroutine_threadsafe(coro, _zx_loop())
    return fut.result(timeout=timeout)


async def _zx_gen_one(region, seq):
    """Engine se ek account (file ke apne functions, koi modification nahi)."""
    import ssl

    import aiohttp

    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE
    conn = aiohttp.TCPConnector(family=socket.AF_INET, ssl=ssl_ctx)
    timeout = aiohttp.ClientTimeout(total=20, connect=6)
    async with aiohttp.ClientSession(connector=conn, timeout=timeout) as session:
        with _ZX_VC_LOCK:
            vc = _ZX_VC_CACHE["vc"]
            if (_ZX_VC_CACHE["region"] != region or not vc
                    or time.time() - _ZX_VC_CACHE["ts"] > 600):
                vc = None
        if not vc:
            vc = await gen_capture._fetch_live_vercfg(session, region)
            with _ZX_VC_LOCK:
                _ZX_VC_CACHE.update(
                    {"region": region, "vc": vc, "ts": time.time()})
        sem = asyncio.Semaphore(1)
        _all_px = gen_capture.load_proxies()
        # Sirf India-exit proxies (lock IND). Kuch nahi to [] -> engine
        # direct use karega (box India me hai, region correct).
        with _VALIDATED_LOCK:
            _ent = _VALIDATED_POOLS.get(str(region).upper())
            _now = time.time()
            _in_px = [p for p in (_ent[1] if _ent else [])
                      if _BAD_PROXIES.get(p, 0) <= _now]
        _start_validated_refill(region, _all_px)
        # IP rotation: IN proxies pehle, warna poora pool (engine rotate karta)
        _px = _in_px or _all_px
        if _px:
            random.shuffle(_px)
        try:
            return await asyncio.wait_for(
                gen_capture.generate_and_activate_one(
                    session, sem, region, GEN_PREFIX,
                    _px, seq * 16, vc),
                timeout=180)
        except asyncio.TimeoutError:
            return None, "timeout 180s"


# Register-only: onboarding step (roles/banner) skip - file untouched.
async def _zx_noop_onboarding(*_a, **_k):
    return {"roles_ok": False, "banner_ok": False}


gen_capture._apply_newbie_onboarding = _zx_noop_onboarding

# Engine ke 5 devices ke upar aur real Indian-market devices (file untouched).
_EXTRA_DEVICES = [
    ("samsung SM-M135F", "ARM64 FP ASIMD AES | 2400 | 8", "Mali-G68", 1080, 2340, "450", 6144),
    ("samsung SM-A045F", "ARM64 FP ASIMD AES | 2300 | 8", "PowerVR Rogue GE8320", 720, 1600, "320", 4096),
    ("Redmi Note 12 5G", "ARM64 FP ASIMD AES | 2200 | 8", "Adreno (TM) 619", 1080, 2400, "395", 6144),
    ("Redmi 12C", "ARM64 FP ASIMD AES | 2000 | 8", "Mali-G52 MC2", 720, 1650, "280", 4096),
    ("realme RMX3785", "ARM64 FP ASIMD AES | 2400 | 8", "Mali-G57 MC2", 1080, 2400, "400", 8192),
    ("realme RMX3710", "ARM64 FP ASIMD AES | 2200 | 8", "Adreno (TM) 610", 720, 1600, "320", 4096),
    ("vivo V2254", "ARM64 FP ASIMD AES | 2400 | 8", "Mali-G76 MC4", 1080, 2400, "409", 8192),
    ("vivo V2204", "ARM64 FP ASIMD AES | 2200 | 8", "Adreno (TM) 610", 720, 1600, "270", 6144),
    ("OPPO CPH2477", "ARM64 FP ASIMD AES | 2300 | 8", "Mali-G57 MC2", 720, 1612, "269", 4096),
    ("OPPO CPH2487", "ARM64 FP ASIMD AES | 2400 | 8", "Adreno (TM) 619", 1080, 2412, "394", 8192),
    ("motorola moto g34 5G", "ARM64 FP ASIMD AES | 2200 | 8", "Adreno (TM) 619", 720, 1600, "320", 4096),
    ("motorola moto g84 5G", "ARM64 FP ASIMD AES | 2200 | 8", "Adreno (TM) 642L", 1080, 2400, "402", 8192),
    ("OnePlus CPH2465", "ARM64 FP ASIMD AES | 2400 | 8", "Adreno (TM) 710", 1080, 2412, "394", 8192),
    ("POCO M6 Pro 5G", "ARM64 FP ASIMD AES | 2200 | 8", "Adreno (TM) 619", 1080, 2400, "395", 6144),
    ("Infinix X6837", "ARM64 FP ASIMD AES | 2300 | 8", "Mali-G52 MC2", 720, 1612, "267", 4096),
    ("Tecno CK6n", "ARM64 FP ASIMD AES | 2000 | 8", "Mali-G57 MC2", 720, 1600, "320", 6144),
    ("iQOO I2208", "ARM64 FP ASIMD AES | 2200 | 8", "Adreno (TM) 642L", 1080, 2400, "389", 8192),
]
try:
    for _d in _EXTRA_DEVICES:
        if _d not in gen_capture.DEVICE_SPECS:
            gen_capture.DEVICE_SPECS.append(_d)
    print(f"[MODE] devices: {len(gen_capture.DEVICE_SPECS)}", flush=True)
except Exception as _e:
    print(f"[MODE] devices extend skip: {_e}", flush=True)

print(f"[MODE] fast guest gen: zx_gen (prefix={GEN_PREFIX}, register-only)",
      flush=True)


# ============================================================
#  DNS OVER HTTPS PINNING
#  Some ISP/router DNS servers return dead Garena edge IPs.
#  Resolve *garena.com / *freefiremobile.com through DoH so
#  requests connect to a reachable edge while TLS SNI + Host
#  header stay untouched. Disable with NO_DOH=1.
# ============================================================
_DOH_DOMAINS = ("garena.com", "freefiremobile.com")
_DOH_CACHE = {}
_DOH_LOCK = threading.Lock()
_DOH_PROVIDER = None

# Working Garena OAuth edges (same trick as xnfguest.py). Pinning these
# avoids dead ISP/router DNS answers and keeps registration fast. Override
# with GARENA_EDGE_IPS="1.2.3.4,5.6.7.8" if Garena rotates them.
_GARENA_EDGE_HOSTS = ("100067.connect.garena.com",)
_GARENA_EDGE_IPS = [
    ip.strip() for ip in os.environ.get(
        "GARENA_EDGE_IPS", "43.205.19.48,34.124.234.158").split(",")
    if ip.strip()
]
_PINNED_DISABLED_UNTIL = 0


def mark_edge_failure(seconds=120):
    """Temporarily fall back to DoH if the pinned OAuth edge is unreachable."""
    global _PINNED_DISABLED_UNTIL
    _PINNED_DISABLED_UNTIL = max(_PINNED_DISABLED_UNTIL, time.time() + seconds)
_DOH_ENDPOINTS = [
    "https://dns.google/resolve",
    "https://cloudflare-dns.com/dns-query",
    "https://1.1.1.1/dns-query",
    "https://1.0.0.1/dns-query",
    "https://8.8.8.8/resolve",
    "https://8.8.4.4/resolve",
    "https://dns.adguard-dns.com/resolve",
    "https://doh.sb/dns-query",
    "https://doh.dns.sb/dns-query",
    "https://dns.quad9.net/dns-query",
    "https://dns11.quad9.net/dns-query",
    "https://doh.tiar.app/dns-query",
    "https://dns.flatuslifir.is/dns-query",
    "https://dns.alidns.com/resolve",
    "https://doh.pub/dns-query",
    "https://doh.li/dns-query",
]
_ORIG_GETADDRINFO = socket.getaddrinfo
_DOH_ENABLED = os.environ.get("NO_DOH", "").strip() not in ("1", "true", "yes")


def _needs_doh(host):
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in _DOH_DOMAINS)


def _doh_query_one(url, host):
    """Single JSON DoH provider query -> A records."""
    try:
        r = requests.get(
            url, params={"name": host, "type": "A"},
            headers={"Accept": "application/dns-json"},
            timeout=3, verify=False)
        if r.status_code != 200:
            return []
        data = r.json()
        ips = []
        for answer in data.get("Answer") or []:
            if answer.get("type") != 1:
                continue
            ip = str(answer.get("data") or "").strip()
            try:
                ipaddress.ip_address(ip)
            except Exception:
                continue
            if ip not in ips:
                ips.append(ip)
        return ips
    except Exception:
        return []


def _doh_lookup(host):
    """Resolve A records through a pool of JSON DoH providers.

    PARALLEL: saare providers ek saath pooche jate hain, pehla kaam
    karne wala answer jeetta hai (sequential 9x3s stall nahi).
    """
    global _DOH_PROVIDER
    with _DOH_LOCK:
        provider = _DOH_PROVIDER
    endpoints = list(_DOH_ENDPOINTS)
    if provider in endpoints:
        endpoints.remove(provider)
        endpoints.insert(0, provider)

    pool = ThreadPoolExecutor(max_workers=min(12, len(endpoints)),
                              thread_name_prefix="doh")
    futs = {pool.submit(_doh_query_one, url, host): url for url in endpoints}
    try:
        for fut in as_completed(futs, timeout=4.0):
            try:
                ips = fut.result()
            except Exception:
                ips = []
            if ips:
                url = futs[fut]
                with _DOH_LOCK:
                    _DOH_PROVIDER = url
                for f in futs:
                    if not f.done():
                        f.cancel()
                return ips
    except Exception:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return []


def _patched_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if (isinstance(host, str) and host.lower().rstrip(".") in _GARENA_EDGE_HOSTS
            and time.time() >= _PINNED_DISABLED_UNTIL):
        resolved = []
        for ip in random.sample(_GARENA_EDGE_IPS, len(_GARENA_EDGE_IPS)):
            try:
                resolved.extend(_ORIG_GETADDRINFO(
                    ip, port, family, type, proto, flags))
            except OSError:
                continue
        if resolved:
            return resolved
    if _DOH_ENABLED and isinstance(host, str) and _needs_doh(host):
        try:
            now = time.time()
            with _DOH_LOCK:
                cached = _DOH_CACHE.get(host)
            if not cached or cached[0] < now:
                ips = _doh_lookup(host)
                if ips:
                    cached = (now + 600, ips)
                    with _DOH_LOCK:
                        _DOH_CACHE[host] = cached
            if cached:
                resolved = []
                for ip in cached[1]:
                    try:
                        resolved.extend(_ORIG_GETADDRINFO(
                            ip, port, family, type, proto, flags))
                    except OSError:
                        continue
                if resolved:
                    return resolved
        except Exception:
            pass
    return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)


socket.getaddrinfo = _patched_getaddrinfo


def doh_status():
    """Small diagnostic helper for the web UI / tests."""
    return {
        "enabled": _DOH_ENABLED,
        "domains": list(_DOH_DOMAINS),
        "providers": len(_DOH_ENDPOINTS),
        "provider": _DOH_PROVIDER,
        "cached": {k: v[1] for k, v in _DOH_CACHE.items()},
    }

# ============================================================
#  CONSTANTS
# ============================================================
CLIENT_VERSION = "2.133.21"
CLIENT_VERSION_CODE = "2019118527"
OB_VERSION = "OB55"
DEFAULT_NICK_PREFIX = os.environ.get("NICKNAME_PREFIX", "XNF")

# Region routing taken from a real Free Fire client capture (v2.133.21,
# Android 16, Samsung SM-S938B). MajorRegister/MajorLogin/ChooseRegion all
# use the shared "server" host; activation uses the "client" host.
REGION_URLS = {
    "IND": {
        "server": "https://loginbp.ppmainecoonghj.com/",
        "client": "https://client.ind.freefiremobile.com/",
    },
    "AMERICA": {
        "server": "https://loginbp.ppmainecoonghj.com/",
        "client": "https://client.us.freefiremobile.com/",
    },
    "OTHERS": {
        "server": "https://loginbp.ppmainecoonghj.com/",
        "client": "https://clientbp.ppmainecoonghj.com/",
    },
}
REGION_GROUPS = {
    "IND": "IND",
    "BR": "AMERICA", "USA": "AMERICA", "US": "AMERICA",
    "NA": "AMERICA", "SAC": "AMERICA",
}

AES_KEY = bytes([89, 103, 38, 116, 99, 37, 68, 69, 117, 104, 54, 37, 90, 99, 94, 56])
AES_IV = bytes([54, 111, 121, 90, 68, 114, 50, 50, 69, 51, 121, 99, 104, 106, 77, 37])
CLIENT_SECRET = "2ee44819e9b4598845141067b281621874d0d5d7af9d8f7e00c1e54715b7d1e3"
APP_ID = 100067
NICK_XOR_KEY = b'1e5898ccb8dfdd921f9bdea848768b64a201'

OAUTH_REGISTER_URL = "https://100067.connect.garena.com/api/v2/oauth/guest:register"
OAUTH_TOKEN_URL = "https://100067.connect.garena.com/oauth/guest/token/grant"
MAJOR_REGISTER_URL = "https://loginbp.ppmainecoonghj.com/MajorRegister"
NEWBIE_URL = "https://loginbp.ppmainecoonghj.com/ChooseNewbieChoice"
MAJOR_LOGIN_URL = "https://loginbp.ppmainecoonghj.com/MajorLogin"
GENERATE_NICKNAME_URL = "https://loginbp.ppmainecoonghj.com/GenerateNickname"
# Region binding. Without this, ID/TH/VN/SG guests keep lock_region empty and
# every GetLoginData host rejects their JWT with "signature is invalid".
CHOOSE_REGION_URL = "https://loginbp.ppmainecoonghj.com/ChooseRegion"

GETLOGIN_HOSTS = {
    "IND": "client.ind.freefiremobile.com",
    "BR": "client.us.freefiremobile.com",
    "USA": "client.us.freefiremobile.com",
    "NA": "client.us.freefiremobile.com",
    "SAC": "client.us.freefiremobile.com",
    "ID": "clientbp.ppmainecoonghj.com",
    "TH": "clientbp.ppmainecoonghj.com",
    "VN": "clientbp.ppmainecoonghj.com",
    "ME": "clientbp.ppmainecoonghj.com",
    "SG": "clientbp.ppmainecoonghj.com",
    "PK": "clientbp.ppmainecoonghj.com",
    "BD": "clientbp.ppmainecoonghj.com",
    "EUROPE": "clientbp.ppmainecoonghj.com",
    "RU": "clientbp.ppmainecoonghj.com",
    "TW": "clientbp.ppmainecoonghj.com",
}

# MajorRegister field-14 XOR key — NEW capture seq4 se (gen_capture.zip).
XOR_KEY_REG = list(b"00020170000020170000020170000020")

FIELD_22_HEX = (
    # NEW gen_capture.zip (BG_Https_decoded seq4) — 688-byte blob
    "47475245010101007c020000d54e29a9154e9b46ee25689f5be175eb8d37cb695f694c5275b686c71117d628bdf0ccd628f37dcf2a3a87a9a0239e1dc98ad405037dca0e0c9f70cc65359b10fafe8c958a3a8274cea2916186670fd6ec1912e8d6cb3c198abeec99f10ff987c86e7de6c8727a025914fc39f08d8db4d3dffbd405f4b6a9cf35e561d676b5bb1402bedb0d031669261d0c0b3f146200ff16a24606844ce5b57c0243a8b1a36867b42e9b93a49c36e8a3c846fc7deaeb7f05f5ba5d2e63680fc15c9807f57b9380f8e56af1ee6d44ea28f32594763877f0289564814b28ce15d1b1e2b8a8f216eb10c5d82bf48e87f1c770b648fccc3b851aa04380370b35be0bbb1bef08eab3a1dc813d770773624b1852f723747273da252acd5394d80143a48c495f32e5263a6e93226a4d55f3eef2b2576a33f6b7397ef809d4203bbfd6298f63c4245418f65c9694da7b0155869683f099c29ce5380fa968d07c80432ed85aab78f8d7a8ab5937e411df76dd4adeccee7cd3bdeffaa8f59fd45a06d7e89b46931c116b79449a152234b6a5ce13750c3ea6a4deb3505527cc6658ea7d45faf173672084aecdd63fd7541f2289f9c64f1199f1203d147c2554ee536e735efd9a46a6558c862a91a026f8ec9080d726107414602866b391a3dcb3110b6bf5536fbcbc0a3cb71ed93f5268b003743013250b81c29dca5cfd2b5825e3ae98e84c8565af373353e732dfaea86bb8555c2dec153d53a5273681e744bf4ddf0e232fd4003d8e57aaac005e5b2f8aa282c7e4ce9507d9533e8b10ca9f56e38223d5c27cda8bb850f96086327b56588e9cd2d8eeb295c349723808bf48ab139fd03a09f70284da28243a6d4b4ec24d39051c82c3c8ce7b4c3da1f02ae83dc7d9b4ea2443d2c9965f527488ef7c868cb54a3e394ec2411cad7003a7b2e2324c721029a348779132602d3f0921b4"
)

# Capture seq6/seq8: IND account ne bhi lang="en" bheja hai, isliye hi/fr
# jaise purane guesses hata kar capture-exact mapping rakhi hai.
REGION_LANG = {
    "IND": "en", "BR": "pt", "USA": "en", "ID": "id", "TH": "th",
    "VN": "vi", "ME": "ar", "SG": "ms", "PK": "ur", "BD": "bn",
    "EUROPE": "en", "EU": "en", "RU": "ru", "NA": "en", "SAC": "es",
    "TW": "zh", "US": "en", "CIS": "ru",
}


def session_region(region):
    """Field-26 me jane wala region code (capture/new-gen convention)."""
    r = (region or "IND").upper().strip()
    return {"USA": "US", "NA": "US", "EUROPE": "EU", "CIS": "RU"}.get(r, r)


def region_lang(region):
    return REGION_LANG.get(session_region(region),
                           REGION_LANG.get((region or "").upper(), "en"))

REGION_BASE_URLS = {
    "IND": "https://client.ind.freefiremobile.com",
    "BR": "https://client.us.freefiremobile.com",
    "USA": "https://client.us.freefiremobile.com",
    "ID": "https://clientbp.ppmainecoonghj.com",
    "TH": "https://clientbp.ppmainecoonghj.com",
    "VN": "https://clientbp.ppmainecoonghj.com",
    "ME": "https://clientbp.ppmainecoonghj.com",
    "SG": "https://clientbp.ppmainecoonghj.com",
    "PK": "https://clientbp.ppmainecoonghj.com",
    "BD": "https://clientbp.ppmainecoonghj.com",
    "EUROPE": "https://clientbp.ppmainecoonghj.com",
    "RU": "https://clientbp.ppmainecoonghj.com",
    "NA": "https://client.us.freefiremobile.com",
    "SAC": "https://client.us.freefiremobile.com",
    "TW": "https://clientbp.ppmainecoonghj.com",
}

FF_REGION_CODES = [
    "SAC", "IND", "ME", "MENA", "ID", "VN", "TH", "BD", "PK",
    "TW", "CIS", "US", "BR", "RU", "SG", "EU", "EUROPE", "NA", "USA",
]

REGION_KEY_CANDIDATES = ["region", "reg", "country", "locale", "noti_region", "lock_region"]

# Garena mixes US/NA/USA depending on the endpoint; treat them as one region.
REGION_ALIASES = {"USA": "US", "NA": "US", "EUROPE": "EU"}


def _region_group(region):
    """IND / AMERICA / OTHERS group for a game region (REGION_URLS key)."""
    key = (region or "IND").upper().strip()
    group = REGION_GROUPS.get(key)
    if not group:
        normalized = REGION_ALIASES.get(key, key)
        group = REGION_GROUPS.get(normalized, "OTHERS")
    return group


def get_region_urls(region):
    """Return {"server": ..., "client": ...} for a game region."""
    return REGION_URLS[_region_group(region)]


def regions_match(a, b):
    if not a or not b:
        return False
    norm = lambda r: REGION_ALIASES.get(str(r).upper(), str(r).upper())
    return norm(a) == norm(b)

COUNTRY_TO_FF_REGION = {
    "IN": "IND", "BD": "BD", "PK": "PK", "ID": "ID",
    "VN": "VN", "TH": "TH", "TW": "TW", "SG": "SG",
    "AE": "ME", "SA": "ME", "EG": "ME",
    "RU": "RU",
    "UA": "CIS", "BY": "CIS", "KZ": "CIS",
    "BR": "BR",
    "AR": "SAC", "CL": "SAC", "CO": "SAC", "PE": "SAC", "MX": "SAC",
    "US": "US", "CA": "US",
}

ITEM_DB = {
    710047022: ("NARUTO BUNDLE", "VERY_RARE"),
    909047015: ("RASENGAN EMOTE", "RARE"),
    907104746: ("HOKAGE ROCK GLOW WALL", "RARE"),
    904047008: ("HOKAGE GLOW WALL", "NORMAL"),
    903047008: ("RASENGAN SKIN", "NORMAL"),
    907104745: ("FIST - NINJUTSU THEME", "RARE"),
    911004701: ("THE NINE TAILS THEME", "VERY_RARE"),
    907104744: ("M4A1 - NARUTO THEME", "RARE"),
    211047048: ("OBITO HEADWEAR", "RARE"),
}

GACHA_EVENTS = [
    {"name": "NARUTO_LEGENDARY", "event_id": None, "chest_id": None, "sub_id": 561,
     "payload_hex": "d120b9daac2c87872b8c115dfd74a832", "weight": 3},
    {"name": "T_22_R_GACHA_FADED", "event_id": 29, "chest_id": 29, "sub_id": 561,
     "payload_hex": "50D8F7E57969BB3C99D45777E6D2FE0B", "weight": 2},
    {"name": "TXT_OB8_CHEST_RULE_TILTE", "event_id": 11, "chest_id": 11, "sub_id": 561,
     "payload_hex": "2D41F20BFF93302B3326372942870984", "weight": 2},
]

# Legacy export kept for compatibility with gen.py style callers.
SPIN_PATH = "/PurchaseGacha"
GACHA_DESC_PATH = "/GetGachaDesc"

# Gold chest is the one free daily draw; other lotteries need event currency
# that fresh guest accounts never have.
FREE_GACHA_HINTS = ("CHEST_NAME_GOLD", "FREE", "DAILY")

_ITEM_DB_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "items.json.gz")
_ITEM_DB = {}
_ITEM_DB_READY = False
_ITEM_DB_LOCK = threading.Lock()

RARITY_MAP = {
    "WHITE": "NORMAL", "GREEN": "NORMAL", "BLUE": "NORMAL", "NONE": "NORMAL",
    "PURPLE": "RARE", "PURPLE_PLUS": "RARE",
    "ORANGE": "VERY_RARE", "ORANGE_PLUS": "VERY_RARE", "RED": "VERY_RARE",
}


def _load_item_db():
    global _ITEM_DB_READY
    if _ITEM_DB_READY:
        return
    with _ITEM_DB_LOCK:
        if _ITEM_DB_READY:
            return
        _ITEM_DB.update(ITEM_DB)
        try:
            with gzip.open(_ITEM_DB_PATH, "rb") as fh:
                for iid, row in json.loads(fh.read().decode("utf-8")).items():
                    _ITEM_DB[int(iid)] = row
        except Exception:
            pass
        _ITEM_DB_READY = True

DEVICES = [
    "ASUS_AI2401_A", "SM-G998B", "CPH2095", "Pixel 6", "OnePlus 9 Pro",
    "Samsung Galaxy S23 Ultra", "iPhone 14 Pro Max", "Xiaomi 13 Pro",
    "Redmi Note 10 Pro", "Moto G100", "OPPO Find X3", "Vivo X60 Pro",
    "Realme GT 5G", "Nokia 8.3", "OnePlus Nord 2", "Pixel 5a",
    "Samsung A52", "Xiaomi Mi 11", "Poco X3", "LG Velvet",
]

SUPERSCRIPT_MAP = str.maketrans({
    '0': '⁰', '1': '¹', '2': '²', '3': '³', '4': '⁴',
    '5': '⁵', '6': '⁶', '7': '⁷', '8': '⁸', '9': '⁹',
})


# ============================================================
#  MISC HELPERS
# ============================================================
def _b64url_decode(s):
    if isinstance(s, str):
        s = s.encode("ascii", "ignore")
    pad_len = (-len(s)) % 4
    if pad_len:
        s += b"=" * pad_len
    return base64.urlsafe_b64decode(s)


def decode_jwt_payload_json(jwt):
    try:
        parts = jwt.split(".")
        if len(parts) < 2:
            return None
        return json.loads(_b64url_decode(parts[1]).decode("utf-8", "ignore"))
    except Exception:
        return None


def extract_region_from_jwt(jwt):
    if not jwt or not isinstance(jwt, str):
        return None
    payload = decode_jwt_payload_json(jwt)
    if payload and isinstance(payload, dict):
        # Gameplay region lock is authoritative. country_code reflects the
        # egress IP used when the guest was created (e.g. an ID account made
        # from a US IP still has country_code=US but lock_region=ID).
        lock = str(payload.get("lock_region") or "").upper().strip()
        if lock in FF_REGION_CODES:
            return lock
        cc = str(payload.get("country_code") or "").upper().strip()
        mapped = COUNTRY_TO_FF_REGION.get(cc)
        if mapped:
            return mapped
        for key in ("region", "reg", "country", "locale", "noti_region"):
            val = payload.get(key)
            if isinstance(val, str):
                v = val.upper().strip()
                if v in FF_REGION_CODES:
                    return v
                if "-" in v:
                    tail = v.split("-")[-1]
                    if tail in FF_REGION_CODES:
                        return tail
        # Decoded JSON payload but no recognised region: raw-text regex would
        # false-match keys like account_id ("ID"). Stop here.
        return None
    try:
        parts = jwt.split(".")
        raw = _b64url_decode(parts[1]) if len(parts) > 1 else b""
        txt = raw.decode("utf-8", "ignore").upper()
        for code in FF_REGION_CODES:
            if re.search(r'(?<![A-Z])' + re.escape(code) + r'(?![A-Z])', txt):
                return code
    except Exception:
        pass
    return None


def decode_nickname(jwt):
    try:
        parts = jwt.split('.')
        payload = parts[1] + '=' * (4 - len(parts[1]) % 4)
        data = json.loads(base64.b64decode(payload))
        lock_region = data.get("lock_region") or data.get("noti_region")
        raw = data.get("nickname")
        if raw:
            decoded = base64.b64decode(raw)
            nick = bytes(decoded[i] ^ NICK_XOR_KEY[i % len(NICK_XOR_KEY)]
                         for i in range(len(decoded)))
            nick = nick.decode('utf-8', errors='ignore')
        else:
            nick = ""
        return lock_region, nick
    except Exception:
        return None, None


def generate_custom_name(prefix):
    try:
        digits = ''.join(random.choices(string.digits, k=3))
        name = f"{prefix}ㅤ{digits.translate(SUPERSCRIPT_MAP)}"
        name.encode('utf-8').decode('utf-8')
        return name
    except Exception:
        return None


def make_nickname(prefix):
    fancy = generate_custom_name(prefix)
    if fancy:
        return fancy
    return f"{prefix}{random.randint(10000, 99999)}"


def make_safe_nickname(prefix):
    """ASCII nickname: keep the user prefix (A-Z, 0-9, _) and append
    3 random lowercase letters, e.g. Midx__kqv. Total max 12 chars."""
    base = re.sub(r"[^A-Za-z0-9_]", "", str(prefix or ""))[:9] or "XNF"
    suffix = "".join(random.choice("abcdefghijklmnopqrstuvwxyz")
                     for _ in range(3))
    return f"{base}{suffix}"


def random_user_agent_msdk():
    device = random.choice(DEVICES)
    version = random.choice(["9", "10", "11", "12", "13"])
    lang = random.choice(["en", "hi", "id", "th"])
    return f"GarenaMSDK/4.0.42({device} ;Android {version};{lang};SAC;app {CLIENT_VERSION} {CLIENT_VERSION_CODE};)"


def random_user_agent_unity():
    return "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)"


def random_password():
    return hashlib.sha256(os.urandom(32)).hexdigest().upper()


def generate_random_user_id():
    return f"Google|{uuid.uuid4()}"


# ============================================================
#  PROTOBUF
# ============================================================
def varint_encode(n):
    out = []
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            break
    return bytes(out)


def build_field(field_num, value):
    if isinstance(value, bool):
        return varint_encode((field_num << 3) | 0) + varint_encode(1 if value else 0)
    elif isinstance(value, int):
        return varint_encode((field_num << 3) | 0) + varint_encode(value)
    elif isinstance(value, (str, bytes)):
        data = value.encode('utf-8') if isinstance(value, str) else value
        return varint_encode((field_num << 3) | 2) + varint_encode(len(data)) + data
    elif isinstance(value, dict):
        sub = assemble_proto(value)
        return varint_encode((field_num << 3) | 2) + varint_encode(len(sub)) + sub
    raise TypeError(f"Unsupported type for field {field_num}: {type(value)}")


def assemble_proto(fields):
    packet = b''
    for k in sorted(fields.keys(), key=lambda x: int(x)):
        v = fields[k]
        idx = int(k)
        if isinstance(v, list):
            for item in v:
                packet += build_field(idx, item)
        else:
            packet += build_field(idx, v)
    return packet


def aes_encrypt(plain):
    return AES.new(AES_KEY, AES.MODE_CBC, AES_IV).encrypt(pad(plain, AES.block_size))


def aes_decrypt(d):
    if len(d) % 16 != 0:
        return d
    raw = AES.new(AES_KEY, AES.MODE_CBC, AES_IV).decrypt(d)
    try:
        return unpad(raw, AES.block_size)
    except ValueError:
        return raw


def send_bio(session, jwt, region="IND", bio_text=None, base_url=None):
    """Bio lagao — engine protocol (set_bio_jwt) wala tarika, sirf admin ON par."""
    text = str(bio_text or "").strip()[:120]
    if not text or not jwt:
        return False
    reg = str(region or "IND").upper().strip()
    if reg == "MENA":
        reg = "ME"
    surl = _region_client_url(reg, base_url).rstrip("/")
    url = surl + "/UpdateSocialBasicInfo"
    host = surl.replace("https://", "").replace("http://", "").split("/")[0]
    fields = {2: 17, 8: text, 9: 1}
    body = aes_encrypt(assemble_proto(fields))
    headers = {
        "authorization": f"Bearer {jwt}",
        "x-ga": "v1 1",
        "content-type": "application/x-www-form-urlencoded",
        "accept-encoding": "deflate, gzip",
        "releaseversion": OB_VERSION,
        "user-agent": "UnityPlayer/2022.3.47f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "accept": "*/*",
        "x-unity-version": "2022.3.47f1",
        "host": host,
    }
    r = session.post(url, headers=headers, data=body, timeout=20, verify=False)
    return r.status_code == 200


def _read_varint(data, pos):
    result = 0
    shift = 0
    while pos < len(data):
        bv = data[pos]
        pos += 1
        result |= (bv & 0x7F) << shift
        if not (bv & 0x80):
            break
        shift += 7
    return result, pos


def parse_proto(data):
    out = {}
    off = 0
    while off < len(data):
        try:
            tag, off = _read_varint(data, off)
        except Exception:
            break
        f = tag >> 3
        w = tag & 0x7
        if f == 0:
            break
        try:
            if w == 0:
                v, off = _read_varint(data, off)
                out[f] = v
            elif w == 2:
                ln, off = _read_varint(data, off)
                val = data[off:off + ln]
                off += ln
                try:
                    out[f] = val.decode("utf-8")
                except Exception:
                    out[f] = val.hex()
            else:
                break
        except Exception:
            break
    return out


def _try_parse_proto(raw: bytes):
    if not raw:
        return None
    out = {}
    pos = 0
    seen = 0
    try:
        while pos < len(raw):
            tag, pos = _read_varint(raw, pos)
            if tag == 0:
                return None
            fn, wt = tag >> 3, tag & 7
            if fn == 0 or fn > 536870911:
                return None
            if wt == 0:
                v, pos = _read_varint(raw, pos)
                out[fn] = v
            elif wt == 2:
                ln, pos = _read_varint(raw, pos)
                if pos + ln > len(raw):
                    return None
                val = raw[pos:pos + ln]
                pos += ln
                nested = _try_parse_proto(val)
                if nested and len(nested) >= 1:
                    out[fn] = nested
                else:
                    try:
                        out[fn] = val.decode('utf-8')
                    except Exception:
                        out[fn] = val.hex()
            elif wt == 5:
                if pos + 4 > len(raw):
                    return None
                out[fn] = raw[pos:pos + 4].hex()
                pos += 4
            elif wt == 1:
                if pos + 8 > len(raw):
                    return None
                out[fn] = raw[pos:pos + 8].hex()
                pos += 8
            else:
                return None
            seen += 1
        return out if seen else None
    except Exception:
        return None


def _pb_decode(raw):
    """Protobuf wire decoder that preserves repeated fields.

    Returns {field_number: [("int", value) | ("bytes", raw)]} or None.
    """
    if not raw:
        return None
    out = {}
    pos = 0
    total = len(raw)
    seen = 0
    while pos < total:
        try:
            tag, pos = _read_varint(raw, pos)
        except Exception:
            return None
        if not tag:
            return None
        fn, wt = tag >> 3, tag & 7
        if fn == 0 or fn > 536870911:
            return None
        try:
            if wt == 0:
                val, pos = _read_varint(raw, pos)
                out.setdefault(fn, []).append(("int", val))
            elif wt == 2:
                ln, pos = _read_varint(raw, pos)
                if pos + ln > total:
                    return None
                out.setdefault(fn, []).append(("bytes", raw[pos:pos + ln]))
                pos += ln
            elif wt == 1:
                if pos + 8 > total:
                    return None
                out.setdefault(fn, []).append(("bytes", raw[pos:pos + 8]))
                pos += 8
            elif wt == 5:
                if pos + 4 > total:
                    return None
                out.setdefault(fn, []).append(("bytes", raw[pos:pos + 4]))
                pos += 4
            else:
                return None
        except Exception:
            return None
        seen += 1
    return out if seen else None


def _pb_int(msg, field, index=0):
    vals = msg.get(field) or []
    hits = [v for k, v in vals if k == "int"]
    if index < len(hits):
        return hits[index]
    return None


def _pb_str(msg, field, index=0):
    vals = msg.get(field) or []
    hits = [v for k, v in vals if k == "bytes"]
    if index < len(hits):
        try:
            return hits[index].decode("utf-8", "ignore")
        except Exception:
            return None
    return None


def _pb_msg(msg, field, index=0):
    vals = msg.get(field) or []
    hits = [v for k, v in vals if k == "bytes"]
    if index < len(hits):
        return _pb_decode(hits[index])
    return None


def parse_gacha_desc(data):
    """Parse /GetGachaDesc into current lottery definitions."""
    if not data:
        return []
    top = _pb_decode(data)
    if not top:
        top = _pb_decode(aes_decrypt(data))
    if not top:
        return []
    events = []
    for kind, raw in top.get(1, []):
        if kind != "bytes":
            continue
        outer = _pb_decode(raw)
        if not outer:
            continue
        gacha_id = _pb_int(outer, 1)
        if gacha_id is None:
            continue
        inner = _pb_msg(outer, 2)
        if not inner:
            continue
        title = _pb_str(inner, 6) or f"GACHA_{gacha_id}"
        consume = _pb_int(inner, 39)
        gtype = _pb_int(inner, 3)
        start = _pb_str(inner, 4) or ""
        end = _pb_str(inner, 5) or ""
        free_hint = (gtype == 1) or any(
            h in title.upper() for h in FREE_GACHA_HINTS)
        events.append({
            "name": title,
            "gacha_id": gacha_id,
            "consume_item": consume if consume else 561,
            "type": gtype,
            "start": start,
            "end": end,
            "free_hint": free_hint,
        })
    return events


def fetch_gacha_events(session, jwt, region="IND", pinned_ip=None):
    """Ask Garena which lotteries are live right now."""
    region = (region or "IND").upper()
    base = REGION_BASE_URLS.get(region, REGION_BASE_URLS["IND"])
    headers = {
        "User-Agent": random_user_agent_unity(),
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())),
        "Authorization": f"Bearer {jwt}",
        "X-GA": "v1 1",
        "ReleaseVersion": OB_VERSION,
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
    }
    _apply_ip_headers(headers, pinned_ip)
    r = session.post(base + GACHA_DESC_PATH, data=aes_encrypt(b""),
                     headers=headers, timeout=20, verify=False)
    if r.status_code != 200:
        return []
    return parse_gacha_desc(r.content)


def _decode_gacha_body(data):
    if not data:
        return None
    if data[:2] == b"\x1f\x8b":
        try:
            data = zlib.decompress(data, 16 + zlib.MAX_WBITS)
        except Exception:
            pass
    top = _pb_decode(data)
    if top:
        return top
    return _pb_decode(aes_decrypt(data))


def _collect_rewards(msg, out, depth=0):
    """Find reward submessages: {1: type, 2: item_id, 3: count, 7: duration}."""
    if depth > 4 or not msg:
        return
    for field, vals in msg.items():
        for kind, val in vals:
            if kind != "bytes":
                continue
            sub = _pb_decode(val)
            if not sub:
                continue
            iid = _pb_int(sub, 2)
            if iid and 10_000_000 <= iid <= 999_999_999:
                if not any(it["id"] == iid for it in out):
                    out.append({
                        "id": iid,
                        "count": _pb_int(sub, 3) or 1,
                        "duration": _pb_int(sub, 7) or 0,
                    })
            else:
                _collect_rewards(sub, out, depth + 1)


def parse_gacha_response(data: bytes) -> dict:
    top = _decode_gacha_body(data)
    if not top:
        return {"items": [], "raw": {}}
    found = []
    _collect_rewards(top, found)
    if not found:
        # Last resort: text payloads from some regions.
        text = data.decode("utf-8", "ignore")
        for mm in re.finditer(r"\b(\d{9})\b", text):
            iid = int(mm.group(1))
            if 10_000_000 <= iid <= 999_999_999:
                found.append({"id": iid, "count": 1, "duration": 0})
    items = []
    for it in found:
        name, rarity = classify_item(it["id"])
        items.append({
            "id": it["id"],
            "name": name,
            "rarity": rarity,
            "count": it.get("count", 1),
        })
    return {"items": items, "raw": top}


def _collect_16bytes(node, out):
    if isinstance(node, dict):
        for v in node.values():
            _collect_16bytes(v, out)
    elif isinstance(node, (bytes, bytearray)):
        if len(node) == 16:
            out.append(bytes(node))
    elif isinstance(node, str):
        try:
            b = bytes.fromhex(node)
            if len(b) == 16:
                out.append(b)
        except Exception:
            pass


def xor_open_id(open_id: str) -> bytes:
    b = open_id.encode("utf-8")
    return bytes(x ^ XOR_KEY_REG[i % len(XOR_KEY_REG)] for i, x in enumerate(b))


def retry(func, retries=3, delay=0.6, backoff=2.0):
    last = None
    for attempt in range(1, retries + 1):
        try:
            return func()
        except Exception as e:
            last = e
            if attempt < retries:
                time.sleep(delay * (backoff ** (attempt - 1)))
    return None


def classify_item(item_id: int):
    try:
        item_id = int(item_id)
    except Exception:
        return (f"ITEM_{item_id}", "NORMAL")
    _load_item_db()
    entry = _ITEM_DB.get(item_id)
    if entry:
        if isinstance(entry, (list, tuple)):
            name = entry[0] if len(entry) > 0 else f"ITEM_{item_id}"
            rarity = entry[1] if len(entry) > 1 else "NORMAL"
        else:
            name, rarity = str(entry), "NORMAL"
        rarity = RARITY_MAP.get(str(rarity).upper(), rarity)
        return (name, rarity)
    return (f"ITEM_{item_id}", "NORMAL")


# ============================================================
#  HTTP SESSION
# ============================================================
def create_session(proxy=None):
    s = requests.Session()
    s.verify = False
    adapter = requests.adapters.HTTPAdapter(
        pool_connections=100, pool_maxsize=100, max_retries=0)
    s.mount('https://', adapter)
    s.mount('http://', adapter)
    if proxy:
        s.proxies = {"http": proxy, "https": proxy}
    return s


# ---- FAST PROXY HEALTH (TCP check + latency cache) ----
# Mara hua proxy use karne se pehle hi 1.5s me pakad lo, warna poora
# HTTP flow 6-8s timeout par waste hota hai.
_PROXY_HEALTH_LOCK = threading.Lock()
_PROXY_HEALTH = {}
_PROXY_HEALTH_TTL = 120.0
# GitHub source text cache (fetch fast rakhne ke liye)
_SRC_CACHE = {}
_SRC_CACHE_LOCK = threading.Lock()
_SRC_CACHE_TTL = 600.0


def _proxy_endpoint(proxy):
    try:
        rest = str(proxy).split("://", 1)[-1]
        rest = rest.split("@")[-1]
        host, port = rest.rsplit(":", 1)
        return host.strip("[]"), int(port)
    except Exception:
        return None, None


def proxy_quick_check(proxy, timeout=1.5):
    """(ok, latency) — TCP connect + Garena HTTP reachability.

    Success 3 min cache, FAILURE sirf 20s (proxy load ke waqt ek timeout se
    poora pool 2 min ke liye "dead" nahi ho jata).
    """
    now = time.time()
    with _PROXY_HEALTH_LOCK:
        h = _PROXY_HEALTH.get(proxy)
        if h:
            ttl = _PROXY_HEALTH_TTL if h["ok"] else 20.0
            if now - h["ts"] < ttl:
                return h["ok"], h["lat"]
    host, port = _proxy_endpoint(proxy)
    ok, lat = False, 999.0
    if host and port:
        t0 = time.time()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                ok = True
                lat = time.time() - t0
        except Exception:
            ok = False
    if ok:
        # TCP khula hai, par HTTP CONNECT bhi kaam karta hai ya nahi?
        # Dead proxy yahan hi pakda jaye to 8s timeout waste nahi hota.
        try:
            t1 = time.time()
            requests.get(GARENA_LOGIN_URL, timeout=4,
                         proxies={"http": proxy, "https": proxy},
                         verify=False, allow_redirects=False,
                         headers={"User-Agent": "Mozilla/5.0",
                                  "Connection": "close"})
            lat += time.time() - t1
        except Exception:
            ok = False
    with _PROXY_HEALTH_LOCK:
        _PROXY_HEALTH[proxy] = {"ok": ok, "lat": lat, "ts": time.time()}
    return ok, lat


def proxy_mark_bad(proxy):
    if not proxy:
        return
    with _PROXY_HEALTH_LOCK:
        _PROXY_HEALTH[proxy] = {"ok": False, "lat": 999.0, "ts": time.time()}


_PROXY_BAD_COOLDOWN = 20.0


def proxy_recently_bad(proxy):
    """Timeout/error hone ke baad proxy ko 20s skip karo (health-bad)."""
    if not proxy:
        return False
    with _PROXY_HEALTH_LOCK:
        h = _PROXY_HEALTH.get(proxy)
        if not h or h.get("ok"):
            return False
        return time.time() - float(h.get("ts") or 0.0) < _PROXY_BAD_COOLDOWN


def proxy_mark_ok(proxy, lat=1.0):
    """Verified-working proxy ko cache karo — agli stages isi ko pehle
    chunengi, isliye dead proxy par registration waste nahi hota."""
    if not proxy:
        return
    with _PROXY_HEALTH_LOCK:
        _PROXY_HEALTH[proxy] = {"ok": True, "lat": float(lat),
                                "ts": time.time()}


def proxy_garena_check(proxy, timeout=4.0):
    """Strict check: proxy se Garena OAuth tak pahunchna chahiye aur asli
    Garena 405 JSON aana chahiye. Fake/200-for-everything proxies reject.

    Returns latency (seconds) ya None.
    """
    proxy_map = {"http": proxy, "https": proxy}
    headers = {"User-Agent": "Mozilla/5.0", "Connection": "close"}
    t0 = time.time()
    try:
        r = requests.get(GARENA_OAUTH_URL, headers=headers,
                         proxies=proxy_map, timeout=timeout,
                         verify=False, allow_redirects=False)
        if (r.status_code == 405
                or "error_method_not_allowed" in r.text):
            return time.time() - t0
    except Exception:
        return None
    return None


def proxy_tcp_check(proxy, timeout=1.0):
    """Sirf TCP connect (fast). Garena HTTP pre-check ab stage par nahi —
    wahi pre-check 14x chal kar gen ko slow aur 429-heavy bana raha tha."""
    host, port = _proxy_endpoint(proxy)
    if not host or not port:
        return False, 999.0
    t0 = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, time.time() - t0
    except Exception:
        return False, 999.0


# Ek proxy ko 12s ke andar dobara pick na karo — isse load spread hota
# hai aur ek hi proxy par kai accounts ek saath nahi jaate.
_PROXY_LAST_PICK = {}
_PROXY_PICK_LOCK = threading.Lock()
_PROXY_PICK_COOLDOWN = 12.0


def proxy_health_ok_count():
    """Kitne proxies abhi (2-3 min me) verified working hain."""
    now = time.time()
    with _PROXY_HEALTH_LOCK:
        return sum(1 for h in _PROXY_HEALTH.values()
                   if h["ok"] and now - h["ts"] < _PROXY_HEALTH_TTL)


def _apply_ip_headers(headers, pinned_ip):
    """Garena assigns the guest account's region from X-Forwarded-For.

    We pin a target-region IP and send it as X-Forwarded-For,
    X-Real-IP and Client-IP. This lets BD/PK/ID/etc. accounts be created
    in the selected region even when the real connection exits in another
    country (verified: BD account + Lv.2 via direct connection).

    Set SPOOF_IP_HEADERS=0 to disable.
    """
    if (os.environ.get("SPOOF_IP_HEADERS", "1").strip().lower()
            in ("0", "false", "no", "off") or not pinned_ip):
        return headers
    headers["X-Forwarded-For"] = pinned_ip
    headers["X-Real-IP"] = pinned_ip
    headers["Client-IP"] = pinned_ip
    return headers


# ============================================================
#  PINNED IP POOL (region-locked, header spoof as original)
# ============================================================
class IPRotator:
    REGION_IP_CIDRS = {
        "BD": ["27.147.128.0/17", "37.111.192.0/19", "49.0.32.0/20", "59.152.96.0/20",
               "114.130.0.0/17", "115.127.0.0/17", "119.30.32.0/20", "123.49.0.0/18"],
        "IND": ["1.6.0.0/15", "1.38.0.0/15", "14.96.0.0/15", "27.4.0.0/14", "27.56.0.0/13",
                "49.32.0.0/11", "106.51.0.0/16", "117.192.0.0/12", "182.64.0.0/11",
                "203.192.192.0/19", "219.64.0.0/12"],
        "ID": ["36.64.0.0/11", "101.255.0.0/16", "103.10.60.0/22", "114.120.0.0/13",
               "180.240.0.0/12", "202.134.0.0/16"],
        "TH": ["1.46.0.0/15", "27.55.0.0/16", "49.228.0.0/15", "101.108.0.0/15",
               "171.96.0.0/13", "203.150.0.0/16"],
        "VN": ["1.52.0.0/14", "14.160.0.0/11", "27.64.0.0/12", "113.160.0.0/12",
               "171.224.0.0/11", "203.113.128.0/18"],
        "PK": ["39.32.0.0/11", "111.68.96.0/19", "182.176.0.0/12",
               "203.81.192.0/19", "119.73.0.0/16"],
        "ME": ["2.88.0.0/13", "5.100.0.0/14", "31.166.0.0/15", "37.104.0.0/13",
               "94.200.0.0/13", "176.28.0.0/15"],
        "BR": ["177.0.0.0/13", "186.192.0.0/12", "189.0.0.0/11", "200.96.0.0/12",
               "201.0.0.0/12", "177.128.0.0/12"],
        "EUROPE": ["2.16.0.0/12", "5.144.0.0/14", "31.40.0.0/14", "46.16.0.0/14",
                   "62.0.0.0/12", "80.0.0.0/11", "194.0.0.0/10"],
        "RU": ["2.92.0.0/14", "5.136.0.0/13", "31.128.0.0/12", "46.0.0.0/12",
               "77.88.0.0/15", "95.108.0.0/14"],
        "NA": ["3.0.0.0/9", "8.0.0.0/12", "12.0.0.0/10", "24.0.0.0/10",
               "67.0.0.0/10", "72.0.0.0/11", "98.0.0.0/10"],
        "USA": ["3.0.0.0/9", "8.0.0.0/12", "12.0.0.0/10", "24.0.0.0/10",
                "67.0.0.0/10", "72.0.0.0/11", "98.0.0.0/10"],
        "SAC": ["186.0.0.0/10", "190.0.0.0/11", "200.0.0.0/11",
                "179.0.0.0/11", "191.0.0.0/11"],
        "TW": ["1.160.0.0/12", "36.224.0.0/12", "114.24.0.0/12", "118.160.0.0/12",
               "210.60.0.0/14", "220.128.0.0/12"],
        "SG": ["116.12.0.0/14", "118.189.0.0/16", "119.56.0.0/16",
               "165.21.0.0/16", "175.156.0.0/14", "182.55.0.0/16",
               "183.90.0.0/16", "202.156.0.0/16", "203.116.0.0/14",
               "210.184.0.0/13"],
    }

    # Countries accepted for a target game region when verifying a pinned IP.
    REGION_ACCEPT_COUNTRIES = {
        "IND": {"IN"},
        "BD": {"BD"},
        "PK": {"PK"},
        "ID": {"ID"},
        "TH": {"TH"},
        "VN": {"VN"},
        "SG": {"SG"},
        "ME": {"AE", "SA", "EG", "JO", "KW", "QA", "OM", "BH", "IQ", "LB"},
        "BR": {"BR"},
        "USA": {"US", "CA"},
        "NA": {"US", "CA"},
        "SAC": {"AR", "CL", "CO", "PE", "MX", "BR", "UY", "PY", "BO",
                "EC", "VE"},
        "EUROPE": {"GB", "DE", "FR", "IT", "ES", "NL", "PL", "SE", "NO",
                   "FI", "DK", "BE", "CH", "AT", "PT", "IE", "CZ", "RO",
                   "GR", "HU", "BG", "SK", "HR", "RS"},
        "RU": {"RU"},
        "TW": {"TW"},
    }

    REGION_ALIASES = {"USA": "US", "NA": "US", "EUROPE": "EU"} 

    REGION_TO_COUNTRY = {
        "IND": "IN", "BR": "BR", "USA": "US", "NA": "US", "SAC": "SA",
        "ID": "ID", "TH": "TH", "VN": "VN", "ME": "AE",
        "SG": "SG", "PK": "PK", "BD": "BD",
        "EUROPE": "EU", "RU": "RU", "TW": "TW",
    }

    _cache = {}
    _cache_lock = threading.Lock()
    _pool = {}
    _pool_loaded = False
    _pool_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "ip_pool.json")
    POOL_TTL = 12 * 3600
    POOL_MIN = 6

    @classmethod
    def _load_pool(cls):
        if cls._pool_loaded:
            return
        cls._pool_loaded = True
        try:
            with open(cls._pool_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                cls._pool = data
        except Exception:
            cls._pool = {}

    @classmethod
    def _save_pool(cls):
        try:
            tmp = cls._pool_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(cls._pool, fh)
            os.replace(tmp, cls._pool_path)
        except Exception:
            pass

    @classmethod
    def _generate_candidates(cls, region, count=120):
        cidrs = cls.REGION_IP_CIDRS.get(region) or cls.REGION_IP_CIDRS["IND"]
        out = []
        for _ in range(count):
            cidr = random.choice(cidrs)
            try:
                net = ipaddress.ip_network(cidr, strict=False)
                total = 2 ** (32 - net.prefixlen)
                if total <= 2:
                    continue
                out.append(str(net.network_address +
                               random.randint(1, total - 2)))
            except Exception:
                continue
        return out

    @classmethod
    def _verify_countries(cls, ips):
        """Batch-check IP countries with ip-api. Returns {ip: country}."""
        result = {}
        try:
            r = requests.post(
                "http://ip-api.com/batch?fields=status,countryCode,query",
                json=ips, timeout=8)
            if r.status_code == 200:
                for row in r.json():
                    if row.get("status") == "success":
                        result[row.get("query")] = str(
                            row.get("countryCode") or "").upper()
        except Exception:
            pass
        return result

    @classmethod
    def get_random_ip(cls, region):
        region = (region or "IND").upper()
        if region == "US":
            region = "USA"
        if region not in cls.REGION_IP_CIDRS:
            region = "IND"
        accept = cls.REGION_ACCEPT_COUNTRIES.get(region) or {
            cls.REGION_TO_COUNTRY.get(region, "")}
        with cls._cache_lock:
            cls._load_pool()
            row = cls._pool.get(region) or {}
            ips = row.get("ips") or []
            ts = float(row.get("ts") or 0)
            if ips and time.time() - ts < cls.POOL_TTL and len(ips) >= cls.POOL_MIN:
                return random.choice(ips)
            verified = []
            for _ in range(2):
                cands = cls._generate_candidates(region, 100)
                mapping = cls._verify_countries(cands)
                verified = [ip for ip in cands if mapping.get(ip) in accept]
                if len(verified) >= cls.POOL_MIN:
                    break
            if verified:
                verified = list(dict.fromkeys(verified))
                cls._pool[region] = {"ips": verified, "ts": time.time(),
                                     "countries": sorted(accept)}
                cls._save_pool()
                return random.choice(verified)
            if region not in cls._cache:
                cls._cache[region] = cls._generate_candidates(region, 400)
            return random.choice(cls._cache[region])

    @classmethod
    def country_for(cls, region):
        return cls.REGION_TO_COUNTRY.get((region or "").upper(), "??")


# ============================================================
#  SERVER IP REGION DETECTION
# ============================================================
class IPRegionDetector:
    ENDPOINTS = [
        ("ipapi.co", "https://ipapi.co/json/", "country_code"),
        ("ipinfo.io", "https://ipinfo.io/json", "country"),
        ("ip-api.com", "http://ip-api.com/json/", "countryCode"),
        ("freeipapi", "https://freeipapi.com/api/json", "countryCode"),
    ]

    @classmethod
    def detect_region(cls):
        ip = None
        country = None
        for name, url, key in cls.ENDPOINTS:
            try:
                r = requests.get(url, timeout=5, verify=False)
                if r.status_code != 200:
                    continue
                data = r.json()
                if not ip:
                    candidate = data.get("ip") or data.get("query")
                    if candidate and str(candidate).count(".") == 3:
                        ip = str(candidate)
                if not country:
                    c = data.get(key)
                    if c and len(str(c)) == 2:
                        country = str(c).upper()
                if ip and country:
                    break
            except Exception:
                continue
        region = COUNTRY_TO_FF_REGION.get(country or "")
        if not region and ip:
            region = cls._guess_region(ip)
        return region, country, ip

    @classmethod
    def _guess_region(cls, ip_str):
        try:
            ip = ipaddress.ip_address(ip_str)
            for region, cidrs in IPRotator.REGION_IP_CIDRS.items():
                for cidr in cidrs:
                    try:
                        if ip in ipaddress.ip_network(cidr, strict=False):
                            return region
                    except Exception:
                        continue
        except Exception:
            pass
        return "IND"


# ============================================================
#  STORAGE
# ============================================================
def _atomic_json_write(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    serialized = json.dumps(data, indent=2, ensure_ascii=False)
    tmp = (f"{path}.{os.getpid()}.{threading.get_ident()}."
           f"{time.time_ns()}.tmp")

    def _write_tmp():
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(serialized)

    _write_tmp()
    try:
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.06)
            except FileNotFoundError:
                if attempt == 7:
                    raise
                _write_tmp()
                time.sleep(0.02)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def _atomic_json_write_if_changed(path, data):
    """Skip rewrite when the JSON file already has exactly this content."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            current = json.load(f)
        if current == data:
            return False
    except Exception:
        pass
    _atomic_json_write(path, data)
    return True


def _read_json_list(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        return loaded if isinstance(loaded, list) else []
    except Exception:
        return []


# ============================================================
#  RARE GAME UID FILTER
# ============================================================
RARE_UID_MIN_LEN = 7
RARE_UID_MAX_LEN = 20


def rare_uid_reason(value):
    """Return a short pattern name when a UID looks rare/collectible.

    Covers patterns like 111111111, 22233334444, 10000001,
    199999999, 19876543210, 123456789, 12121212, 11223344,
    11223344556677889900, 12344444, 6755557777, 1000000000,
    1023456789 (pandigital).
    """
    digits = re.sub(r"\D", "", str(value or ""))
    if not (RARE_UID_MIN_LEN <= len(digits) <= RARE_UID_MAX_LEN):
        return ""

    # 111111111 / 99999999
    if len(set(digits)) == 1:
        return "all_same_digits"

    # 10000001 / 12344321
    if digits == digits[::-1]:
        return "palindrome"

    # 12121212 / 123123123 / 1234512345
    for size in range(2, len(digits) // 2 + 1):
        if len(digits) % size == 0 and digits == digits[:size] * (len(digits) // size):
            return "repeated_block"

    runs = [(m.group(0)[0], len(m.group(0)))
            for m in re.finditer(r"(\d)\1*", digits)]

    # 199999999 / 1000000000 / 8555500000
    if runs and max(length for _, length in runs) >= 5:
        return "long_same_digit_run"

    # 12345678 / 987654321 / 19876543210 / 890123 (0 wrap bhi)
    def _seq(chunk, step):
        return all((int(chunk[j]) + step) % 10 == int(chunk[j + 1])
                   for j in range(len(chunk) - 1))

    for i in range(len(digits) - 5):
        chunk = digits[i:i + 6]
        if _seq(chunk, 1) or _seq(chunk, -1):
            return "consecutive_sequence"

    # 22233334444 / 11223344 / 99887766 / 11223344556677889900
    if len(runs) >= 3 and all(length >= 2 for _, length in runs):
        values = [int(digit) for digit, _ in runs]
        if all((values[i] + 1) % 10 == values[i + 1]
               for i in range(len(values) - 1)):
            return "ascending_digit_pairs"
        if all((values[i] - 1) % 10 == values[i + 1]
               for i in range(len(values) - 1)):
            return "descending_digit_pairs"

    # 1023456789 (0-9 har digit exactly ek baar)
    if len(digits) == 10 and set(digits) == set("0123456789"):
        return "pandigital"

    # 10000001 (2 distinct), 111222333 (3 distinct), etc.
    distinct = len(set(digits))
    if (len(digits) >= 9 and distinct <= 3) or (len(digits) < 9 and distinct <= 2):
        return "low_digit_variety"

    return ""


def rare_uid_match(account):
    """Return {field, value, reason} for a rare in-game UID.

    Sirf in-game UID (`account_id` / `game_uid`) check hota hai — login
    `uid` (855...) nahi.
    """
    if not isinstance(account, dict):
        return None
    seen = set()
    for field in ("account_id", "game_uid"):
        value = str(account.get(field) or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        reason = rare_uid_reason(value)
        if reason:
            return {"field": field, "value": value, "reason": reason}
    return None


def manual_rare_match(account):
    """Fallback match used when the user manually marks an account rare."""
    if not isinstance(account, dict):
        return None
    for field in ("account_id", "game_uid", "uid"):
        value = str(account.get(field) or "").strip()
        if value:
            return {"field": field, "value": value, "reason": "manual"}
    return None


def is_rare_uid(value):
    return bool(rare_uid_reason(value))


class AccountStore:
    """Per-region account vault sharded into 10000-account JSON files.

    On-disk shards: account_<REGION>_0001.json, account_<REGION>_0002.json,
    ... Each shard contains at most 10000 accounts. When a shard fills, a
    NEW JSON file is created; verified-generated accounts aren't dumped as
    one huge all-accounts JSON. Legacy account_<REGION>.json files are
    migrated safely on first load. SQLite/My Accounts pagination + disk
    shards both retain accounts; nothing renders "all accounts" at once.

    In-memory `_cache`, `_uids`, `_aids` remain authoritative while a job
    is running; `_cache` rebuilds from shards when a new store opens.
    """

    CHUNK_SIZE = 10000

    def __init__(self, base_folder):
        self.base_folder = base_folder
        self.lock = threading.RLock()
        self._cache = {}
        self._uids = {}
        self._aids = {}
        os.makedirs(base_folder, exist_ok=True)

    def _region(self, region):
        return (region or "IND").upper()

    def path_for(self, region):
        """Legacy single-file path retained for backward compatibility."""
        region = self._region(region)
        return os.path.join(self.base_folder, f"account_{region}.json")

    def shard_path(self, region, index):
        region = self._region(region)
        return os.path.join(
            self.base_folder, f"account_{region}_{int(index):04d}.json")

    def _shard_paths(self, region):
        region = self._region(region)
        prefix = f"account_{region}_"
        out = []
        try:
            names = os.listdir(self.base_folder)
        except OSError:
            return out
        for name in names:
            if not name.startswith(prefix) or not name.endswith(".json"):
                continue
            middle = name[len(prefix):-5]
            if not middle.isdigit():
                continue
            out.append(os.path.join(self.base_folder, name))
        return sorted(out)

    def _read_list(self, path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            return loaded if isinstance(loaded, list) else []
        except Exception:
            return []

    def _write_shards(self, region, data):
        """Rewrite shards safely: pehle naye likho, phir extra purane hatao."""
        region = self._region(region)
        valid = [a for a in data if isinstance(a, dict)]
        new_count = (len(valid) + self.CHUNK_SIZE - 1) // self.CHUNK_SIZE
        for idx in range(0, len(valid), self.CHUNK_SIZE):
            chunk = valid[idx:idx + self.CHUNK_SIZE]
            _atomic_json_write(
                self.shard_path(region, idx // self.CHUNK_SIZE + 1), chunk)
        prefix = f"account_{region}_"
        for old in self._shard_paths(region):
            try:
                n = int(os.path.basename(old)[len(prefix):-5])
            except Exception:
                continue
            if n > new_count:
                try:
                    os.remove(old)
                except OSError:
                    pass

    def _append_shard(self, region, account):
        """Append one account; create a NEW shard only when last has 10000."""
        region = self._region(region)
        shards = self._shard_paths(region)
        if not shards:
            name = os.path.basename(self.shard_path(region, 1))
            _atomic_json_write(self.shard_path(region, 1), [account])
            return name
        last = shards[-1]
        last_data = self._read_list(last)
        if len(last_data) < self.CHUNK_SIZE:
            last_data.append(account)
            _atomic_json_write(last, last_data)
            return os.path.basename(last)
        name = os.path.basename(self.shard_path(region, len(shards) + 1))
        _atomic_json_write(os.path.join(self.base_folder, name), [account])
        return name

    def _maybe_consolidate(self, region, data, force=False):
        """Purane chhote (1k) shards ko naye CHUNK_SIZE me milao - ek baar.

        Marker file likh dete hain taaki har boot par dobara na ho.
        force=True marker ignore karta hai (boot-time merge ke liye).
        """
        region = self._region(region)
        marker = os.path.join(
            self.base_folder, f".shards_{self.CHUNK_SIZE}_{region}")
        if not force and os.path.exists(marker):
            return False
        shards = self._shard_paths(region)
        need = False
        if shards:
            need = any(len(self._read_list(p)) != self.CHUNK_SIZE
                       for p in shards[:-1])
            need = need or len(self._read_list(shards[-1])) > self.CHUNK_SIZE
        if need:
            self._write_shards(region, data)
        try:
            with open(marker, "w", encoding="utf-8") as f:
                f.write(str(len(data)))
        except OSError:
            pass
        return need

    # ---------------- global ID ledger + non-activated vault ----------------
    @property
    def all_ids_path(self):
        return os.path.join(self.base_folder, "all_ids.json")

    @property
    def non_activated_ids_path(self):
        return os.path.join(self.base_folder, "non_activated_ids.json")

    @property
    def non_activated_accounts_path(self):
        return os.path.join(self.base_folder, "non_activated_accounts.json")

    @property
    def rare_ids_path(self):
        return os.path.join(self.base_folder, "rare_ids.json")

    @property
    def rare_accounts_path(self):
        return os.path.join(self.base_folder, "rare_accounts.json")

    @property
    def rare_manual_path(self):
        return os.path.join(self.base_folder, "rare_manual.json")

    def _register_all_id(self, uid, activated, region="", nickname="", source=""):
        uid = str(uid or "").strip()
        if not uid:
            return
        rows = [x for x in self._read_list(self.all_ids_path)
                if isinstance(x, dict)]
        for item in rows:
            if str(item.get("uid")) == uid:
                if item.get("activated") and not activated:
                    return
                item["activated"] = bool(activated)
                item["region"] = region or item.get("region") or ""
                item["nickname"] = nickname or item.get("nickname") or ""
                item["source"] = source or item.get("source") or ""
                item["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                _atomic_json_write(self.all_ids_path, rows)
                return
        rows.append({
            "uid": uid,
            "activated": bool(activated),
            "region": region or "",
            "nickname": nickname or "",
            "source": source or "non_activated_accounts.json" if not activated else source,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        _atomic_json_write(self.all_ids_path, rows)

    def _remove_all_id(self, uid):
        uid = str(uid or "")
        rows = [x for x in self._read_list(self.all_ids_path)
                if isinstance(x, dict)]
        kept = [x for x in rows if str(x.get("uid")) != uid]
        if len(kept) != len(rows):
            _atomic_json_write(self.all_ids_path, kept)

    def _remove_from_non_activated(self, uid):
        uid = str(uid or "")
        ids = [str(x) for x in self._read_list(self.non_activated_ids_path)]
        kept_ids = [x for x in ids if x != uid]
        if len(kept_ids) != len(ids):
            _atomic_json_write(self.non_activated_ids_path, kept_ids)
        records = [x for x in self._read_list(self.non_activated_accounts_path)
                   if isinstance(x, dict)]
        kept_records = [x for x in records if str(x.get("uid")) != uid]
        if len(kept_records) != len(records):
            _atomic_json_write(self.non_activated_accounts_path, kept_records)

    def _remove_from_rare(self, uid):
        uid = str(uid or "")
        with self.lock:
            manual = [str(x) for x in self._read_list(self.rare_manual_path)]
            kept_manual = [x for x in manual if x != uid]
            if len(kept_manual) != len(manual):
                _atomic_json_write(self.rare_manual_path, kept_manual)
            ids = [str(x) for x in self._read_list(self.rare_ids_path)]
            kept_ids = [x for x in ids if x != uid]
            if len(kept_ids) != len(ids):
                _atomic_json_write(self.rare_ids_path, kept_ids)
            records = [x for x in self._read_list(self.rare_accounts_path)
                       if isinstance(x, dict)]
            kept_records = [x for x in records if str(x.get("uid")) != uid]
            if len(kept_records) != len(records):
                _atomic_json_write(self.rare_accounts_path, kept_records)

    def record_non_activated(self, account):
        """Save generated-but-not-activated/saved ID; thread-safe + atomic."""
        if not isinstance(account, dict):
            return False
        uid = str(account.get("uid") or "").strip()
        if not uid:
            return False
        with self.lock:
            rec = dict(account)
            rec["activated"] = False
            rec["uid"] = uid
            rec.setdefault("nickname", rec.get("name") or "")
            rec.setdefault("name", rec.get("nickname") or "")
            rec.setdefault("region", "")
            rec.setdefault("stage", "activation")
            rec.setdefault("error", "")
            rec.setdefault("created_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            rec.setdefault("created", rec["created_at"])

            records = [x for x in self._read_list(self.non_activated_accounts_path)
                       if isinstance(x, dict)]
            replaced = False
            for i, old in enumerate(records):
                if str(old.get("uid")) == uid:
                    records[i] = rec
                    replaced = True
                    break
            if not replaced:
                records.append(rec)
            _atomic_json_write(self.non_activated_accounts_path, records)

            ids = [str(x) for x in self._read_list(self.non_activated_ids_path)]
            if uid not in ids:
                ids.append(uid)
                _atomic_json_write(self.non_activated_ids_path, ids)

            # Never downgrade an already-activated/saved ID.
            existing = [x for x in self._read_list(self.all_ids_path)
                        if isinstance(x, dict)]
            already_activated = any(
                str(x.get("uid")) == uid and x.get("activated") for x in existing)
            if not already_activated:
                self._register_all_id(
                    uid, False, str(rec.get("region") or ""),
                    str(rec.get("nickname") or rec.get("name") or ""),
                    "non_activated_accounts.json")
            return True

    def _record_rare(self, account, match=None):
        """Copy a rare-UID account into this user's separate rare vault."""
        match = match or rare_uid_match(account)
        if not match or not isinstance(account, dict):
            return False
        uid = str(account.get("uid") or "").strip()
        if not uid:
            return False

        ids = [str(x) for x in self._read_list(self.rare_ids_path)]
        if uid not in ids:
            ids.append(uid)
            _atomic_json_write(self.rare_ids_path, ids)

        rec = dict(account)
        rec["rare_match"] = dict(match)
        rec["rare_saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        records = [x for x in self._read_list(self.rare_accounts_path)
                   if isinstance(x, dict)]
        for i, old in enumerate(records):
            if str(old.get("uid")) == uid:
                records[i] = rec
                break
        else:
            records.append(rec)
        _atomic_json_write(self.rare_accounts_path, records)
        return True

    def mark_rare(self, account, match=None):
        """Manually mark an account as rare; survives future indexer rebuilds."""
        if not isinstance(account, dict):
            return None
        uid = str(account.get("uid") or "").strip()
        if not uid:
            return None
        with self.lock:
            manual = [str(x) for x in self._read_list(self.rare_manual_path)]
            if uid not in manual:
                manual.append(uid)
                _atomic_json_write(self.rare_manual_path, manual)
            match = match or rare_uid_match(account) or manual_rare_match(account)
            if not match:
                return None
            self._record_rare(account, match)
            return match

    def unmark_rare(self, uid):
        """Remove a manual/automatic rare flag and its copied record."""
        uid = str(uid or "").strip()
        if not uid:
            return
        with self.lock:
            self._remove_from_rare(uid)

    def rebuild_rare_vault(self):
        """Rebuild this user's rare vault from current activated shards."""
        with self.lock:
            previous = {
                str(x.get("uid")): x
                for x in self._read_list(self.rare_accounts_path)
                if isinstance(x, dict) and x.get("uid")
            }
            manual = {str(x) for x in self._read_list(self.rare_manual_path)}
            ids, records, seen = [], [], set()
            try:
                names = os.listdir(self.base_folder)
            except OSError:
                names = []
            for name in sorted(names):
                if not re.fullmatch(r"account_[A-Za-z0-9_]+\.json", name):
                    continue
                path = os.path.join(self.base_folder, name)
                for acc in self._read_list(path):
                    if not isinstance(acc, dict) or not acc.get("uid"):
                        continue
                    uid = str(acc["uid"])
                    if uid in seen:
                        continue
                    match = rare_uid_match(acc)
                    if not match and uid in manual:
                        match = manual_rare_match(acc)
                    if not match:
                        continue
                    seen.add(uid)
                    rec = dict(acc)
                    rec["rare_match"] = dict(match)
                    rec["rare_saved_at"] = (
                        previous.get(uid, {}).get("rare_saved_at")
                        or datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                    ids.append(uid)
                    records.append(rec)
            _atomic_json_write_if_changed(self.rare_ids_path, ids)
            _atomic_json_write_if_changed(self.rare_accounts_path, records)
            return len(records)

    def rebuild_all_ids(self):
        """Rebuild master ledger from activated shards + non-activated vault."""
        rows = []
        seen = {}
        regions = set()
        try:
            names = os.listdir(self.base_folder)
        except OSError:
            names = []
        shard_re = __import__("re").compile(r"account_[A-Z0-9]+_\d{4}\.json$")
        for name in sorted(names):
            if not shard_re.fullmatch(name):
                continue
            for acc in self._read_list(os.path.join(self.base_folder, name)):
                if not isinstance(acc, dict) or not acc.get("uid"):
                    continue
                uid = str(acc["uid"])
                regions.add(str(acc.get("region") or ""))
                seen[uid] = {
                    "uid": uid,
                    "activated": bool(acc.get("activated", True)),
                    "region": str(acc.get("region") or ""),
                    "nickname": str(acc.get("nickname") or acc.get("name") or ""),
                    "source": name,
                }
        for acc in self._read_list(self.non_activated_accounts_path):
            if not isinstance(acc, dict) or not acc.get("uid"):
                continue
            uid = str(acc["uid"])
            if uid in seen:
                continue
            seen[uid] = {
                "uid": uid,
                "activated": False,
                "region": str(acc.get("region") or ""),
                "nickname": str(acc.get("nickname") or acc.get("name") or ""),
                "source": "non_activated_accounts.json",
            }
        rows = list(seen.values())
        _atomic_json_write(self.all_ids_path, rows)
        return len(rows)

    def _rebuild_identity(self, region):
        data = self._cache.get(region, [])
        uids, aids = set(), set()
        for entry in data:
            if not isinstance(entry, dict):
                continue
            if entry.get("uid"):
                uids.add(str(entry["uid"]))
            aid = entry.get("account_id") or entry.get("game_uid")
            if aid:
                aids.add(str(aid))
        self._uids[region] = uids
        self._aids[region] = aids

    def _load(self, region):
        region = self._region(region)
        if region in self._cache:
            return self._cache[region]

        data = []
        shards = self._shard_paths(region)
        for shard in shards:
            data.extend(a for a in self._read_list(shard) if isinstance(a, dict))

        legacy = self.path_for(region)
        legacy_exists = os.path.exists(legacy)
        if legacy_exists:
            legacy_data = [a for a in self._read_list(legacy) if isinstance(a, dict)]
            if shards:
                # Merge only missing IDs, never duplicate an account.
                have_uids = {str(a.get("uid")) for a in data if a.get("uid")}
                have_aids = {str(a.get("account_id") or a.get("game_uid"))
                             for a in data if (a.get("account_id") or a.get("game_uid"))}
                for entry in legacy_data:
                    uid = str(entry.get("uid") or "")
                    aid = str(entry.get("account_id") or entry.get("game_uid") or "")
                    if uid and uid in have_uids:
                        continue
                    if aid and aid in have_aids:
                        continue
                    data.append(entry)
                    if uid:
                        have_uids.add(uid)
                    if aid:
                        have_aids.add(aid)
            else:
                data.extend(legacy_data)

        if legacy_exists or shards:
            if legacy_exists:
                # Legacy one-big-json -> 1000-per-file shards, no data loss.
                # Only rewrite when migrating legacy; sharded reads stay fast.
                try:
                    if legacy_data:
                        # If shards already exist, data is merged; rewrite all.
                        self._write_shards(region, data)
                    else:
                        self._write_shards(region, data)
                    os.remove(legacy)
                except Exception:
                    # Reads still work; a later load can retry migration.
                    pass

        # De-duplicate in memory without dropping valid generated entries.
        deduped = []
        seen_uids, seen_aids = set(), set()
        for entry in data:
            uid = str(entry.get("uid") or "")
            aid = str(entry.get("account_id") or entry.get("game_uid") or "")
            if uid and uid in seen_uids:
                continue
            if aid and aid in seen_aids:
                continue
            deduped.append(entry)
            if uid:
                seen_uids.add(uid)
            if aid:
                seen_aids.add(aid)
        data = deduped

        self._cache[region] = data
        self._rebuild_identity(region)
        return data

    def exists(self, region, uid=None, account_id=None):
        region = self._region(region)
        with self.lock:
            self._load(region)
            if uid and str(uid) in self._uids[region]:
                return True
            if account_id and str(account_id) in self._aids[region]:
                return True
            return False

    def forget(self, region, uid):
        """Drop an account from the in-memory cache (disk removal handled elsewhere)."""
        region = self._region(region)
        with self.lock:
            data = self._load(region)
            kept = [a for a in data if str(a.get("uid")) != str(uid)]
            if len(kept) == len(data):
                return
            self._cache[region] = kept
            self._rebuild_identity(region)

    def clear(self):
        """Delete every account JSON shard + legacy file; reset caches."""
        with self.lock:
            for region in list(self._cache.keys()):
                self._cache[region] = []
                self._uids[region] = set()
                self._aids[region] = set()
            try:
                names = os.listdir(self.base_folder)
            except OSError:
                names = []
            for name in names:
                if name.startswith("account_") and name.endswith(".json"):
                    try:
                        os.remove(os.path.join(self.base_folder, name))
                    except OSError:
                        pass
            # Global ledger + non-activated + rare vaults bhi reset karo.
            for path in (self.all_ids_path, self.non_activated_ids_path,
                         self.non_activated_accounts_path,
                         self.rare_ids_path, self.rare_accounts_path,
                         self.rare_manual_path):
                try:
                    if os.path.exists(path):
                        os.remove(path)
                except OSError:
                    pass

    def save(self, region, account):
        region = self._region(region)
        with self.lock:
            data = self._load(region)
            uid = str(account.get("uid") or "")
            aid = str(account.get("account_id") or account.get("game_uid") or "")
            if uid and uid in self._uids[region]:
                return False
            if aid and aid in self._aids[region]:
                return False
            data.append(account)
            if self._maybe_consolidate(region, data):
                source = os.path.basename(self.shard_path(
                    region, (len(data) - 1) // self.CHUNK_SIZE + 1))
            else:
                source = self._append_shard(region, account)
            if uid:
                self._register_all_id(
                    uid, True, region,
                    str(account.get("nickname") or account.get("name") or ""),
                    source or "")
                self._remove_from_non_activated(uid)
                self._uids[region].add(uid)
                match = rare_uid_match(account)
                if match:
                    self._record_rare(account, match)
            if aid:
                self._aids[region].add(aid)
            return True


class BufferedJsonList:
    """Append-heavy JSON array with lazy background flush."""

    def __init__(self, path, interval=1.5):
        self.path = path
        self.lock = threading.Lock()
        self.data = []
        self.dirty = False
        self._stop = threading.Event()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, list):
                    self.data = loaded
            except Exception:
                self.data = []
        else:
            try:
                _atomic_json_write(path, [])
            except Exception:
                pass
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def append(self, entry):
        with self.lock:
            self.data.append(entry)
            self.dirty = True

    def _loop(self):
        while not self._stop.wait(1.5):
            self.flush()

    def flush(self):
        with self.lock:
            if not self.dirty:
                return
            snapshot = list(self.data)
            self.dirty = False
        try:
            _atomic_json_write(self.path, snapshot)
        except Exception:
            with self.lock:
                self.dirty = True

    def close(self):
        self._stop.set()
        self.thread.join(timeout=2.0)
        self.flush()


# ============================================================
#  STEP 1 — REGISTER GUEST
# ============================================================
def register_guest(session, password, client_ip=None, ua=None):
    payload = {"app_id": APP_ID, "client_type": 2, "password": password, "source": 2}
    body = json.dumps(payload, separators=(",", ":"))
    sig = hmac.new(CLIENT_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    headers = {
        "User-Agent": ua or random_user_agent_msdk(),
        "Accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
        "Connection": "Keep-Alive",
        "Accept-Encoding": "gzip",
        "Authorization": f"Signature {sig}",
    }
    _apply_ip_headers(headers, client_ip)
    r = session.post(OAUTH_REGISTER_URL, data=body, headers=headers, timeout=4)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    d = r.json()
    if d.get("code") != 0:
        raise RuntimeError(f"register failed: {d.get('message')}")
    return str(d["data"]["uid"])


# ============================================================
#  STEP 2 — TOKEN GRANT
# ============================================================
def get_token(session, uid, password, client_ip=None, ua=None):
    payload = {
        "uid": str(uid),
        "password": password,
        "response_type": "token",
        "client_type": "2",
        "client_secret": CLIENT_SECRET,
        "client_id": "100067",
    }
    headers = {
        "User-Agent": ua or random_user_agent_msdk(),
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "Connection": "Keep-Alive",
    }
    _apply_ip_headers(headers, client_ip)
    r = session.post(OAUTH_TOKEN_URL, data=payload, headers=headers, timeout=5)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:150]}")
    try:
        d = r.json()
    except Exception:
        raise RuntimeError(f"non-JSON: {r.text[:150]}")
    at = d.get("access_token") or d.get("token")
    if not at and isinstance(d.get("data"), dict):
        at = d["data"].get("access_token") or d["data"].get("token")
    oi = d.get("open_id")
    if not oi and isinstance(d.get("data"), dict):
        oi = d["data"].get("open_id")
    if not at or not oi:
        raise RuntimeError(
            f"OAuth response missing access_token or open_id | "
            f"keys={list(d.keys())} | body={json.dumps(d)[:200]}")
    return at, oi


# ============================================================
#  STEP 3 — GENERATE NICKNAME
# ============================================================
def generate_nickname(session, open_id, client_ip=None, lang=None):
    plain = assemble_proto({1: lang or "en", 2: open_id})
    encrypted = aes_encrypt(plain)
    headers = {
        "Accept-Encoding": "gzip",
        "Authorization": "Bearer",
        "Connection": "Keep-Alive",
        "Content-Type": "application/x-www-form-urlencoded",
        "Expect": "100-continue",
        "Host": GENERATE_NICKNAME_URL.split("/")[2],
        "ReleaseVersion": OB_VERSION,
        "User-Agent": random_user_agent_unity(),
        "X-GA": "v1 1",
        "X-Unity-Version": "2018.4.12f1",
    }
    _apply_ip_headers(headers, client_ip)
    r = session.post(GENERATE_NICKNAME_URL, data=encrypted, headers=headers, timeout=8)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    # Capture/gen.py: response proto field-1 me nickname aata hai.
    name = ""
    try:
        parsed = parse_proto(r.content)
        value = parsed.get(1)
        if isinstance(value, (bytes, bytearray)):
            value = bytes(value).decode("utf-8", "ignore")
        name = str(value or "").strip("\x00\n\r\t ")
    except Exception:
        name = ""
    if not name:
        name = r.text.strip()
    if not name:
        raise RuntimeError("empty nickname")
    return name


# ============================================================
#  STEP 4 — MAJOR REGISTER
# ============================================================
def send_major_register(session, nickname, access_token, open_id, region="IND",
                        client_ip=None):
    region = REGION_ALIASES.get((region or "IND").upper(),
                                (region or "IND").upper())
    fields = {
        1: nickname,
        2: access_token,
        3: open_id,
        5: 102000007,
        6: 4,
        7: 1,
        13: 1,
        14: xor_open_id(open_id),
        15: region_lang(region),
        16: 2,
        20: CLIENT_VERSION,
        21: 1,
        22: bytes.fromhex(FIELD_22_HEX),
    }
    encrypted = aes_encrypt(assemble_proto(fields))
    headers = {
        "Host": MAJOR_REGISTER_URL.split("/")[2],
        "User-Agent": random_user_agent_unity(),
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())),
        "Authorization": "Bearer",
        "X-GA": "v1 1",
        "ReleaseVersion": OB_VERSION,
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
        "Content-Length": str(len(encrypted)),
    }
    _apply_ip_headers(headers, client_ip)
    r = session.post(MAJOR_REGISTER_URL, data=encrypted, headers=headers, timeout=5)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    parsed = parse_proto(r.content)
    aid = parsed.get(3)
    if not aid:
        raise RuntimeError("no account_id")
    return int(aid)


# ============================================================
#  STEP 5 — NEWBIE CHOICE
# ============================================================
def send_newbie(session, account_id, choice=3, client_ip=None):
    # Capture seq5: {1: account_id, 2: 2, 3: 3} — field 2 hamesha 2 hota hai.
    plain = assemble_proto({1: int(account_id), 2: 2, 3: int(choice)})
    encrypted = aes_encrypt(plain)
    headers = {
        "Host": NEWBIE_URL.split("/")[2],
        "User-Agent": random_user_agent_unity(),
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())),
        "Authorization": "Bearer",
        "X-GA": "v1 1",
        "ReleaseVersion": OB_VERSION,
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
        "Content-Length": str(len(encrypted)),
    }
    _apply_ip_headers(headers, client_ip)
    r = session.post(NEWBIE_URL, headers=headers, data=encrypted, timeout=4, verify=False)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return True


# ============================================================
#  STEP 5.5 — CHOOSE REGION (lock the guest to the target server)
# ============================================================
def send_choose_region(session, jwt, region="IND", client_ip=None):
    """Bind the account to the requested game region.

    MajorLogin alone leaves ID/TH/VN/SG guests with an empty lock_region and
    no client_url, so every GetLoginData host answers 401 "signature is
    invalid". Choosing the region first makes Garena rewrite the JWT with
    lock_region=<target> and return the correct client_url.
    """
    region = (region or "IND").upper()
    if region == "CIS":
        region = "RU"
    region = REGION_ALIASES.get(region, region)
    host = CHOOSE_REGION_URL.split("/")[2]
    body = aes_encrypt(assemble_proto({1: region}))
    headers = {
        "Host": host,
        "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 12; M2101K7AG Build/SKQ1.210908.001)",
        "Connection": "Keep-Alive",
        "Accept-Encoding": "gzip",
        "Content-Type": "application/x-www-form-urlencoded",
        "Expect": "100-continue",
        "Authorization": f"Bearer {jwt}",
        "X-Unity-Version": "1.123.1",
        "X-GA": "v1 1",
        "ReleaseVersion": OB_VERSION,
    }
    _apply_ip_headers(headers, client_ip)
    r = session.post(CHOOSE_REGION_URL, data=body, headers=headers,
                     timeout=8, verify=False)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return True


# ============================================================
#  STEP 6 — MAJOR LOGIN (JWT + session keys)
# ============================================================
# Device profile copied from a real Free Fire client capture:
# v2.133.21, Android 16 / API-36, Samsung SM-S938B.
ANDROID_OS = "Android OS 16 / API-36 (BP2A.250605.031.A3/S938BXXU5ZYI3)"
ANDROID_GL = ("OpenGL ES 3.2 V@0800.40.1 (GIT@e4a2ccdb56, "
              "Icac6f3510c, 1753112526) (Date:07/21/25)")
DEVICE_MODEL = "samsung SM-S938B"
APK_DIR = ("/data/app/~~NsqKoaqXvZMsRKskFMYDNA==/"
           "com.dts.freefiremax-G4bvAtiQ2jS7qqzYAQAsSQ==")
DEVICE_BLOB = "KqsHT0/rQo/5pBuf3GpvJEou/UcakQwfhHnrCveSfXcNWAsisvmDZcdZhiDpo7Pl3XhNN4WXyG1d1dTtJonJnmWk4WQhWc5FRnW3zqAEXmmPn6F8"
HOT_UPDATE_URL = ("https://dl-tata.freefireind.in/live/ABHotUpdates/"
                  "|https://core-tata.freefireind.in/live/ABHotUpdates/"
                  "|ac2c27398b1d5d95a4b6b6e04fa94066")
# Region-wise hotfix (session field 106) + vercfg sign (field 107) for
# MajorLogin / GetLoginData — real client apne region ka CDN bhejta hai:
# - IND: Tata India CDN (user capture seq 1/3 se verified)
# - AMERICA (BR/US/NA/SAC): freefiremobile CDN pair
# - OTHERS (ID/TH/VN/ME/SG/PK/BD/EU/RU/TW...): ggpolarbear "bs" CDN pair
REGION_HOTFIX = {
    "IND": {
        "hotfix": HOT_UPDATE_URL,
        "sign": "1.1686d744a88f55b9",
    },
    "AMERICA": {
        "hotfix": ("https://dl.cdn.freefiremobile.com/live/ABHotUpdates/"
                   "|https://dl-core.cdn.freefiremobile.com/live/ABHotUpdates/"
                   "|6b2078db9d22dd98f8e9386a39af8462"),
        "sign": "c8e41b7a93f02d56e1a94c7b8203f5d1",
    },
    "OTHERS": {
        "hotfix": ("https://dl-bs.ggpolarbear.com/live/ABHotUpdates/"
                   "|https://core-bs.ggpolarbear.com/live/ABHotUpdates/"
                   "|ac2c27398b1d5d95a4b6b6e04fa94066"),
        "sign": "1.7808b26c4b1c200c",
    },
}


def get_region_hotfix(region):
    """Return {"hotfix", "sign"} for MajorLogin/GetLoginData of a region."""
    return REGION_HOTFIX[_region_group(region)]


# ---- NEW generator engine (gen_capture.zip / BG_Https_decoded seq6+seq8) ----
# New capture ka session template: field106/107 = ggpolarbear "bs" pair.
# field26 account ke region se set hota hai (session_region), field21 lang
# bhi region se (region_lang). Endpoint routing REGION_URLS server/client
# hosts se region-wise rehti hai.
NEW_HOTFIX_URL = ("https://dl-bs.ggpolarbear.com/live/ABHotUpdates/"
                  "|https://core-bs.ggpolarbear.com/live/ABHotUpdates/"
                  "|ac2c27398b1d5d95a4b6b6e04fa94066")
NEW_HOTFIX_SIGN = "1.7808b26c4b1c200c"
NETWORK_CARRIER = "Jio True5G"

# Asli phone profiles ka pool (42 devices: Android 13/14/15/16 ke popular
# models) — har account par ek device randomly rotate hota hai taaki bahut
# saare accounts alag-alag device fingerprints se generate hon. Ek account
# ke MajorLogin + GetLoginData dono me WAHI device jata hai (capture jaisa).
DEVICE_PROFILES = [
    {"model": "samsung SM-S938B", "os": "Android OS 16 / API-36 (BP2A.250605.031.A3/S938BXXU5ZYI3)",
     "gl": "OpenGL ES 3.2 V@0800.40.1 (GIT@e4a2ccdb56, Icac6f3510c, 1753112526) (Date:07/21/25)",
     "w": 2340, "h": 1080, "gpu": "Adreno (TM) 830", "cpu": "ARM64 FP ASIMD AES | 4473 | 8", "carrier": "Jio True5G"},
    {"model": "samsung SM-S928B", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/S928BXXU4CXK7)",
     "gl": "OpenGL ES 3.2 V@0767.0 (GIT@8f3f8b7, If6c1f4a0d7, 1729073000) (Date:10/16/24)",
     "w": 3120, "h": 1440, "gpu": "Adreno (TM) 750", "cpu": "ARM64 FP ASIMD AES | 3811 | 8", "carrier": "Airtel"},
    {"model": "samsung SM-A546E", "os": "Android OS 14 / API-34 (UP1A.231005.007/A546EXXS7CXB2)",
     "gl": "OpenGL ES 3.2 V@0530.0 (GIT@2c3a1b0, I9a2f8c1e5b, 1697180000) (Date:10/13/23)",
     "w": 2340, "h": 1080, "gpu": "Mali-G68", "cpu": "ARM64 FP ASIMD AES | 2216 | 8", "carrier": "Vi India"},
    {"model": "Xiaomi 23127PN0CC", "os": "Android OS 15 / API-35 (AQ3A.240912.001/UKQ1.231003.002)",
     "gl": "OpenGL ES 3.2 V@0720.0 (GIT@a1d2e3f, I7c8f9b0a4e, 1730280000) (Date:10/30/24)",
     "w": 2670, "h": 1200, "gpu": "Adreno (TM) 750", "cpu": "ARM64 FP ASIMD AES | 3897 | 8", "carrier": "Jio 4G"},
    {"model": "Redmi 2312DRA50I", "os": "Android OS 14 / API-34 (UKQ1.230917.001/OS1.0.4.0.UMQINXM)",
     "gl": "OpenGL ES 3.2 V@0615.0 (GIT@3b4c5d6, I2e1f0a9b8c, 1712000000) (Date:04/02/24)",
     "w": 2712, "h": 1220, "gpu": "Adreno (TM) 710", "cpu": "ARM64 FP ASIMD AES | 2894 | 8", "carrier": "Airtel"},
    {"model": "POCO 23122PCD1G", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/OS2.0.8.0.VNPMIXM)",
     "gl": "OpenGL ES 3.2 V@0701.0 (GIT@f1a2b3c, I5d6e7f8a9b, 1728000000) (Date:10/04/24)",
     "w": 2712, "h": 1220, "gpu": "Adreno (TM) 720", "cpu": "ARM64 FP ASIMD AES | 3011 | 8", "carrier": "Jio True5G"},
    {"model": "OnePlus PJD110", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/CPH2581_14.0.0.820)",
     "gl": "OpenGL ES 3.2 V@0672.0 (GIT@9e8d7c6, I1a2b3c4d5e, 1725120000) (Date:09/01/24)",
     "w": 3168, "h": 1440, "gpu": "Adreno (TM) 750", "cpu": "ARM64 FP ASIMD AES | 4012 | 8", "carrier": "Jio True5G"},
    {"model": "OnePlus CPH2613", "os": "Android OS 14 / API-34 (UKQ1.231003.002/CPH2613_14.0.1.400)",
     "gl": "OpenGL ES 3.2 V@0650.0 (GIT@4f5e6d7, I8b9a0c1d2e, 1718000000) (Date:06/10/24)",
     "w": 2412, "h": 1080, "gpu": "Adreno (TM) 710", "cpu": "ARM64 FP ASIMD AES | 2750 | 8", "carrier": "Vi India"},
    {"model": "realme RMX3851", "os": "Android OS 14 / API-34 (UKQ1.230924.001/RMX3851_14.0.0.501)",
     "gl": "OpenGL ES 3.2 V@0612.0 (GIT@b2c3d4e, I6f7a8b9c0d, 1716000000) (Date:05/18/24)",
     "w": 2780, "h": 1264, "gpu": "Adreno (TM) 732", "cpu": "ARM64 FP ASIMD AES | 3120 | 8", "carrier": "Airtel"},
    {"model": "vivo V2318", "os": "Android OS 14 / API-34 (UP1A.231005.007/PD2318BF_EX_A_14.0.9.3)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2400, "h": 1080, "gpu": "Mali-G610", "cpu": "ARM64 FP ASIMD AES | 2645 | 8", "carrier": "Jio 4G"},
    {"model": "iQOO I2302", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/PD2302CF_EX_A_14.1.7.6)",
     "gl": "OpenGL ES 3.2 v1.r42p0-01eac0.2c3d4e (Date:11/12/24)",
     "w": 2800, "h": 1260, "gpu": "Mali-G610", "cpu": "ARM64 FP ASIMD AES | 2988 | 8", "carrier": "Jio True5G"},
    {"model": "OPPO CPH2591", "os": "Android OS 14 / API-34 (UKQ1.230917.001/CPH2591_14.0.0.601)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.1a2b3c (Date:04/15/24)",
     "w": 2412, "h": 1080, "gpu": "Mali-G57", "cpu": "ARM64 FP ASIMD AES | 2510 | 8", "carrier": "BSNL"},
    {"model": "motorola XT2405", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/U1UM34.72-14-3)",
     "gl": "OpenGL ES 3.2 V@0615.0 (GIT@5a6b7c, I0d1e2f3a4b, 1720000000) (Date:07/04/24)",
     "w": 2712, "h": 1220, "gpu": "Adreno (TM) 720", "cpu": "ARM64 FP ASIMD AES | 2870 | 8", "carrier": "Airtel"},
    {"model": "google GKWS6", "os": "Android OS 15 / API-35 (AP3A.241105.008/12855413)",
     "gl": "OpenGL ES 3.2 V@0770.0 (GIT@c8d9e0, I3f4a5b6c7d, 1731000000) (Date:11/06/24)",
     "w": 2400, "h": 1080, "gpu": "Mali-G715", "cpu": "ARM64 FP ASIMD AES | 3300 | 9", "carrier": "Jio True5G"},
    # ---- Android 13 (API-33) ----
    {"model": "samsung SM-A346E", "os": "Android OS 13 / API-33 (TP1A.220624.014/A346EXXU1AWB2)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2340, "h": 1080, "dpi": 440, "gpu": "Mali-G68", "cpu": "ARM64 FP ASIMD AES | 3250 | 8", "carrier": "Jio True5G"},
    {"model": "samsung SM-A145F", "os": "Android OS 13 / API-33 (TP1A.220624.014/A145FXXS1AWA2)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2400, "h": 1080, "dpi": 400, "gpu": "Mali-G52", "cpu": "ARM64 FP ASIMD AES | 2600 | 8", "carrier": "Airtel"},
    {"model": "samsung SM-M346B", "os": "Android OS 13 / API-33 (TP1A.220624.014/M346BXXS1AWB2)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2340, "h": 1080, "dpi": 440, "gpu": "Mali-G68", "cpu": "ARM64 FP ASIMD AES | 3300 | 8", "carrier": "Jio 4G"},
    {"model": "samsung SM-S911B", "os": "Android OS 13 / API-33 (TP1A.220624.014/S911BXXS1AWB4)",
     "gl": "OpenGL ES 3.2 V@0672.0 (GIT@9e8d7c6, I1a2b3c4d5e, 1697180000) (Date:10/13/23)",
     "w": 2340, "h": 1080, "dpi": 425, "gpu": "Adreno (TM) 740", "cpu": "ARM64 FP ASIMD AES | 4464 | 8", "carrier": "Jio True5G"},
    {"model": "Xiaomi 22111317PG", "os": "Android OS 13 / API-33 (TKQ1.220905.001/V14.0.5.0.TMUMIXM)",
     "gl": "OpenGL ES 3.2 V@0615.0 (GIT@5a6b7c, I0d1e2f3a4b, 1685577600) (Date:06/01/23)",
     "w": 2400, "h": 1080, "dpi": 401, "gpu": "Adreno (TM) 642L", "cpu": "ARM64 FP ASIMD AES | 3300 | 8", "carrier": "Jio True5G"},
    {"model": "Xiaomi 23049RADV8", "os": "Android OS 13 / API-33 (TKQ1.220905.001/V14.0.3.0.TMQMIXM)",
     "gl": "OpenGL ES 3.2 V@0650.0 (GIT@4f5e6d7, I8b9a0c1d2e, 1693526400) (Date:09/01/23)",
     "w": 2460, "h": 1080, "dpi": 396, "gpu": "Adreno (TM) 710", "cpu": "ARM64 FP ASIMD AES | 2800 | 8", "carrier": "Airtel"},
    {"model": "Xiaomi 2212AR8CG", "os": "Android OS 13 / API-33 (TKQ1.220905.001/V14.0.2.0.TMFMIXM)",
     "gl": "OpenGL ES 3.2 V@0610.0 (GIT@3b4c5d6, I2e1f0a9b8c, 1672531200) (Date:01/01/23)",
     "w": 2400, "h": 1080, "dpi": 401, "gpu": "Adreno (TM) 610", "cpu": "ARM64 FP ASIMD AES | 2650 | 8", "carrier": "Vi India"},
    {"model": "OnePlus CPH2449", "os": "Android OS 13 / API-33 (TP1A.220624.014/CPH2449_13.1.0.540)",
     "gl": "OpenGL ES 3.2 V@0650.0 (GIT@4f5e6d7, I8b9a0c1d2e, 1693526400) (Date:09/01/23)",
     "w": 2400, "h": 1080, "dpi": 401, "gpu": "Adreno (TM) 710", "cpu": "ARM64 FP ASIMD AES | 3000 | 8", "carrier": "Vi India"},
    {"model": "iQOO I2212", "os": "Android OS 13 / API-33 (TP1A.220624.014/PD2212F_EX_A_13.0.9.1)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2400, "h": 1080, "dpi": 401, "gpu": "Mali-G68", "cpu": "ARM64 FP ASIMD AES | 3100 | 8", "carrier": "Jio 4G"},
    {"model": "realme RMX3741", "os": "Android OS 13 / API-33 (TP1A.220624.014/RMX3741_13.1.0.132)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2400, "h": 1080, "dpi": 401, "gpu": "Mali-G68", "cpu": "ARM64 FP ASIMD AES | 3100 | 8", "carrier": "Airtel"},
    {"model": "motorola XT2341", "os": "Android OS 13 / API-33 (T1TDS33.0-282-12-2/U2TDS33.0-282-12-2)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2400, "h": 1080, "dpi": 401, "gpu": "Mali-G68", "cpu": "ARM64 FP ASIMD AES | 3050 | 8", "carrier": "Jio True5G"},
    {"model": "google GE2AE", "os": "Android OS 13 / API-33 (TQ2A.230505.002/10010371)",
     "gl": "OpenGL ES 3.2 v1.r44p0-01eac0.7f8a9b (Date:05/05/23)",
     "w": 2400, "h": 1080, "dpi": 420, "gpu": "Mali-G710", "cpu": "ARM64 FP ASIMD AES | 3300 | 8", "carrier": "Jio True5G"},
    {"model": "OPPO CPH2415", "os": "Android OS 13 / API-33 (TP1A.220624.014/CPH2415_13.1.0.460)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2412, "h": 1080, "dpi": 401, "gpu": "Mali-G57", "cpu": "ARM64 FP ASIMD AES | 2600 | 8", "carrier": "BSNL"},
    {"model": "vivo V2230", "os": "Android OS 13 / API-33 (TP1A.220624.014/PD2230F_EX_A_13.0.9.4)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2408, "h": 1080, "dpi": 401, "gpu": "Mali-G68", "cpu": "ARM64 FP ASIMD AES | 3100 | 8", "carrier": "Airtel"},
    # ---- Android 14 (API-34) extra ----
    {"model": "samsung SM-A556B", "os": "Android OS 14 / API-34 (UP1A.231005.007/A556BXXS2AXA1)",
     "gl": "OpenGL ES 3.2 v1.r42p0-01eac0.2c3d4e (Date:11/12/24)",
     "w": 2340, "h": 1080, "dpi": 440, "gpu": "Xclipse 530", "cpu": "ARM64 FP ASIMD AES | 3400 | 8", "carrier": "Jio True5G"},
    {"model": "samsung SM-A356E", "os": "Android OS 14 / API-34 (UP1A.231005.007/A356EXXS2AXA1)",
     "gl": "OpenGL ES 3.2 v1.r42p0-01eac0.2c3d4e (Date:11/12/24)",
     "w": 2340, "h": 1080, "dpi": 440, "gpu": "Xclipse 530", "cpu": "ARM64 FP ASIMD AES | 3300 | 8", "carrier": "Vi India"},
    {"model": "samsung SM-S918B", "os": "Android OS 14 / API-34 (UP1A.231005.007/S918BXXS3BWL1)",
     "gl": "OpenGL ES 3.2 V@0701.0 (GIT@f1a2b3c, I5d6e7f8a9b, 1728000000) (Date:10/04/24)",
     "w": 3120, "h": 1440, "dpi": 505, "gpu": "Adreno (TM) 740", "cpu": "ARM64 FP ASIMD AES | 4464 | 8", "carrier": "Airtel"},
    {"model": "Xiaomi 23129PC14I", "os": "Android OS 14 / API-34 (UKQ1.230917.001/V816.0.5.0.UNLMIXM)",
     "gl": "OpenGL ES 3.2 v1.r40p0-01eac0.7f8a9b (Date:04/02/24)",
     "w": 2712, "h": 1220, "dpi": 429, "gpu": "Mali-G68", "cpu": "ARM64 FP ASIMD AES | 2900 | 8", "carrier": "Jio 4G"},
    {"model": "POCO 2311PCD51G", "os": "Android OS 14 / API-34 (UKQ1.230917.001/V816.0.4.0.UNPMIXM)",
     "gl": "OpenGL ES 3.2 V@0701.0 (GIT@f1a2b3c, I5d6e7f8a9b, 1728000000) (Date:10/04/24)",
     "w": 2712, "h": 1220, "dpi": 429, "gpu": "Adreno (TM) 710", "cpu": "ARM64 FP ASIMD AES | 3400 | 8", "carrier": "Jio True5G"},
    {"model": "OnePlus CPH2581", "os": "Android OS 14 / API-34 (UKQ1.230917.001/CPH2581_14.0.0.850)",
     "gl": "OpenGL ES 3.2 V@0720.0 (GIT@a1d2e3f, I7c8f9b0a4e, 1730280000) (Date:10/30/24)",
     "w": 2780, "h": 1264, "dpi": 450, "gpu": "Adreno (TM) 750", "cpu": "ARM64 FP ASIMD AES | 4464 | 8", "carrier": "Airtel"},
    {"model": "OnePlus CPH2691", "os": "Android OS 14 / API-34 (UKQ1.230917.001/CPH2691_14.0.1.600)",
     "gl": "OpenGL ES 3.2 V@0710.0 (GIT@b2c3d4e, I6f7a8b9c0d, 1728000000) (Date:10/04/24)",
     "w": 2755, "h": 1272, "dpi": 450, "gpu": "Adreno (TM) 732", "cpu": "ARM64 FP ASIMD AES | 3800 | 8", "carrier": "Jio 4G"},
    {"model": "vivo V2324", "os": "Android OS 14 / API-34 (UP1A.231005.007/PD2324F_EX_A_14.0.9.2)",
     "gl": "OpenGL ES 3.2 V@0615.0 (GIT@5a6b7c, I0d1e2f3a4b, 1720000000) (Date:07/04/24)",
     "w": 2400, "h": 1080, "dpi": 401, "gpu": "Adreno (TM) 642L", "cpu": "ARM64 FP ASIMD AES | 3300 | 8", "carrier": "Vi India"},
    {"model": "OPPO CPH2631", "os": "Android OS 14 / API-34 (UKQ1.230917.001/CPH2631_14.0.1.470)",
     "gl": "OpenGL ES 3.2 v1.r44p0-01eac0.7f8a9b (Date:11/06/24)",
     "w": 2412, "h": 1080, "dpi": 401, "gpu": "Mali-G715", "cpu": "ARM64 FP ASIMD AES | 3600 | 8", "carrier": "Airtel"},
    {"model": "realme RMX3840", "os": "Android OS 14 / API-34 (UKQ1.230917.001/RMX3840_14.0.0.400)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2400, "h": 1080, "dpi": 401, "gpu": "Mali-G68", "cpu": "ARM64 FP ASIMD AES | 3100 | 8", "carrier": "Jio True5G"},
    {"model": "motorola XT2387", "os": "Android OS 14 / API-34 (UDC34.54-49/U3UDC34.54-49)",
     "gl": "OpenGL ES 3.2 v1.r38p1-01eac0.7f8a9b (Date:03/21/24)",
     "w": 2400, "h": 1080, "dpi": 401, "gpu": "Mali-G68", "cpu": "ARM64 FP ASIMD AES | 3200 | 8", "carrier": "Jio 4G"},
    # ---- Android 15 (API-35) extra ----
    {"model": "samsung SM-S931B", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/S931BXXS1AXRA)",
     "gl": "OpenGL ES 3.2 V@0800.40.1 (GIT@e4a2ccdb56, Icac6f3510c, 1753112526) (Date:07/21/25)",
     "w": 2340, "h": 1080, "dpi": 425, "gpu": "Adreno (TM) 830", "cpu": "ARM64 FP ASIMD AES | 4473 | 8", "carrier": "Jio True5G"},
    {"model": "samsung SM-A566B", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/A566BXXS1AXAA)",
     "gl": "OpenGL ES 3.2 v1.r42p0-01eac0.2c3d4e (Date:11/12/24)",
     "w": 2340, "h": 1080, "dpi": 440, "gpu": "Xclipse 540", "cpu": "ARM64 FP ASIMD AES | 3500 | 8", "carrier": "Airtel"},
    {"model": "OnePlus CPH2705", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/CPH2705_15.0.0.300)",
     "gl": "OpenGL ES 3.2 V@0800.40.1 (GIT@e4a2ccdb56, Icac6f3510c, 1753112526) (Date:07/21/25)",
     "w": 2780, "h": 1264, "dpi": 450, "gpu": "Adreno (TM) 830", "cpu": "ARM64 FP ASIMD AES | 4473 | 8", "carrier": "Jio True5G"},
    {"model": "iQOO I2401", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/PD2401F_EX_A_15.0.6.1)",
     "gl": "OpenGL ES 3.2 V@0767.0 (GIT@8f3f8b7, If6c1f4a0d7, 1729073000) (Date:10/16/24)",
     "w": 2800, "h": 1264, "dpi": 452, "gpu": "Adreno (TM) 750", "cpu": "ARM64 FP ASIMD AES | 4464 | 8", "carrier": "Jio 4G"},
    {"model": "vivo V2435", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/PD2435F_EX_A_15.0.5.2)",
     "gl": "OpenGL ES 3.2 V@0710.0 (GIT@b2c3d4e, I6f7a8b9c0d, 1728000000) (Date:10/04/24)",
     "w": 2392, "h": 1080, "dpi": 398, "gpu": "Adreno (TM) 710", "cpu": "ARM64 FP ASIMD AES | 3400 | 8", "carrier": "Vi India"},
    {"model": "realme RMX3991", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/RMX3991_15.0.0.300)",
     "gl": "OpenGL ES 3.2 V@0710.0 (GIT@b2c3d4e, I6f7a8b9c0d, 1728000000) (Date:10/04/24)",
     "w": 2412, "h": 1080, "dpi": 401, "gpu": "Adreno (TM) 710", "cpu": "ARM64 FP ASIMD AES | 3400 | 8", "carrier": "Airtel"},
    {"model": "motorola XT2363", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/U1UM34.72-14-3)",
     "gl": "OpenGL ES 3.2 V@0710.0 (GIT@b2c3d4e, I6f7a8b9c0d, 1728000000) (Date:10/04/24)",
     "w": 2400, "h": 1080, "dpi": 401, "gpu": "Adreno (TM) 710", "cpu": "ARM64 FP ASIMD AES | 3400 | 8", "carrier": "Jio True5G"},
    {"model": "google G82U0", "os": "Android OS 15 / API-35 (AP3A.241005.015/12401223)",
     "gl": "OpenGL ES 3.2 V@0770.0 (GIT@c8d9e0, I3f4a5b6c7d, 1731000000) (Date:11/06/24)",
     "w": 2424, "h": 1080, "dpi": 422, "gpu": "Mali-G715", "cpu": "ARM64 FP ASIMD AES | 3400 | 9", "carrier": "Airtel"},
    {"model": "POCO 24069PC21G", "os": "Android OS 15 / API-35 (AP3A.240905.015.A2/OS2.0.102.0.VPMINXM)",
     "gl": "OpenGL ES 3.2 v1.r44p0-01eac0.7f8a9b (Date:11/06/24)",
     "w": 2712, "h": 1220, "dpi": 429, "gpu": "Mali-G615", "cpu": "ARM64 FP ASIMD AES | 3600 | 8", "carrier": "Jio True5G"},
]
_DEVICE_LOCAL = threading.local()

# ---- NEW gen_capture.zip device engine ----
# Random session-field combos Garena pe BR_AUTH_ABNORMAL_GAME_CLIENT dete
# hain, isliye MajorLogin/GetLoginData ke proven sets hi use hote hain.
# Diversity UA model / carrier / Android version / Google-UUID / IP se aati
# hai — gen.py ka exact approach (1000 virtual device labels).
PROVEN_PROFILES = [
    ("capture-samsung", {}),  # SESSION_TEMPLATE hi capture ka proven set hai
    ("v38-samsung", {
        61: 94382, 64: 94510, 66: 94510, 92: 6337,
        94: "KqsHTwBkeQb8ZDnvnDPrBGeNLptol9dbNeJ3xk6tu/KvwmMLwtoEN0HzV4Luz9tZmtovlgQDFEZVG8FKT2qX2pKRo7a+L7L4UIpAKPUXd7r359qb",
        95: 16231, 104: 19305,
        74: "/data/app/~~DeFdMsZ-tJgTlNG-yP4Blw==/com.dts.freefiremax-KVad_-vB2TXogkdxMC7U5A==/lib/arm64",
        77: "38f4751a330688ab124c2c804cec90a5|/data/app/~~DeFdMsZ-tJgTlNG-yP4Blw==/com.dts.freefiremax-KVad_-vB2TXogkdxMC7U5A==/base.apk",
    }),
]
ANDROID_VERSIONS = [
    ("16", "36", "BP2A.250605.031.A3"), ("15", "35", "AP3A.240905.015.A2"),
    ("14", "34", "UP1A.231005.007.A1"), ("13", "33", "TP1A.220624.014.A1"),
]
DEVICE_CARRIERS = {
    "IND": ["Jio True5G", "airtel", "Vi India", "Jio 4G", "BSNL"],
    "BD": ["Grameenphone", "Banglalink", "Robi", "Teletalk"],
    "BR": ["Claro", "VIVO", "TIM", "Oi"],
    "SAC": ["Claro", "Movistar", "VIVO", "TIM"],
    "US": ["TMOBILE", "Verizon", "AT&T"],
    "USA": ["TMOBILE", "Verizon", "AT&T"],
    "NA": ["TMOBILE", "Verizon", "AT&T"],
}
UA_DEVICE_MODELS = [
    "SM-S938B", "SM-G998B", "Pixel 6", "Pixel 8", "Xiaomi 13 Pro",
    "Redmi Note 10 Pro", "Samsung A52", "Poco X3", "Moto G100",
    "OPPO Find X3", "Vivo X60 Pro", "Realme GT 5G", "OnePlus 9 Pro",
    "OnePlus Nord 2", "Nokia 8.3", "ASUS_AI2401_A", "CPH2095", "LG Velvet",
]


def _ua_model_pool():
    """gen.py ke 18 UA models + project ke 42 device models (Android 13/14/15)."""
    out = list(UA_DEVICE_MODELS)
    for p in DEVICE_PROFILES:
        m = str(p.get("model") or "").strip()
        for prefix in ("samsung ", "google "):
            if m.lower().startswith(prefix):
                m = m[len(prefix):]
        if m and m not in out:
            out.append(m)
    return out


_UA_MODEL_POOL = []


def make_device_profile(region):
    """Ek account ke liye device: proven session profile + alag UA/carrier/UUID."""
    global _UA_MODEL_POOL
    if not _UA_MODEL_POOL:
        _UA_MODEL_POOL = _ua_model_pool()
    sr = session_region(region)
    prof_name, prof_fields = random.choice(PROVEN_PROFILES)
    carriers = (DEVICE_CARRIERS.get(sr)
                or DEVICE_CARRIERS.get((region or "").upper())
                or DEVICE_CARRIERS["IND"])
    carrier = random.choice(carriers)
    ver, _api, _build = random.choice(ANDROID_VERSIONS)
    ua_model = random.choice(_UA_MODEL_POOL)
    lang = region_lang(region)
    fields = dict(prof_fields)
    fields[10] = carrier
    fields[41] = carrier
    # New capture ka hotfix pair har region ke liye valid hai; legacy v38
    # profile ka Tata pair sirf IND ke liye chhodo.
    if _region_group(region) != "IND":
        fields[106] = NEW_HOTFIX_URL
        fields[107] = NEW_HOTFIX_SIGN
    dev_no = random.randint(0, 999)
    return {
        "fields": fields,
        "google_uuid": generate_random_user_id(),
        "ua_msdk": (f"GarenaMSDK/4.0.42({ua_model} ;Android {ver};{lang};"
                    f"SAC;app {CLIENT_VERSION} {CLIENT_VERSION_CODE};)"),
        "model": ua_model,
        "carrier": carrier,
        "lang": lang,
        "label": (f"device#{dev_no}/1000 UA:{ua_model} Android {ver} "
                  f"{carrier} ({prof_name})"),
    }


def rotate_device_profile(region="IND"):
    prof = make_device_profile(region)
    _DEVICE_LOCAL.profile = prof
    return prof


def current_device_profile(region="IND"):
    prof = getattr(_DEVICE_LOCAL, "profile", None)
    if prof is None:
        prof = rotate_device_profile(region)
    return prof


def is_ipv4(value):
    return bool(re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$",
                         str(value or "").strip()))


# Capture seq6/seq8 session template (1:1) — gen_capture.zip se.
SESSION_TEMPLATE = {
    3: "__TIME__", 4: "free fire", 5: 1, 7: CLIENT_VERSION,
    8: ANDROID_OS, 9: "Handheld", 10: NETWORK_CARRIER, 11: "WIFI",
    12: 2340, 13: 1080, 14: "310",
    15: "ARM64 FP ASIMD AES | 4473 | 8", 16: 11114,
    17: "Adreno (TM) 830",
    18: ANDROID_GL,
    19: "__GOOGLE_UUID__", 20: "__IP__", 21: "en",
    22: "__OPEN_ID__", 23: "4", 24: "Handheld",
    25: DEVICE_MODEL, 26: "__REGION__",
    29: "__TOKEN__", 30: 1,
    41: NETWORK_CARRIER, 42: "WIFI",
    57: "1ac4b80ecf0478a44203bf8fac6120f5",
    60: 223870, 61: 91506, 62: 7921, 64: 91634,
    65: 223870, 66: 91634, 67: 223870, 73: 3,
    74: APK_DIR + "/lib/arm64",
    76: 2,
    77: "38f4751a330688ab124c2c804cec90a5|" + APK_DIR + "/base.apk",
    78: 2, 79: 2, 81: "64", 83: CLIENT_VERSION_CODE, 85: 3,
    86: "OpenGLES3", 87: 8191, 88: 4, 92: 5501, 93: "android_max",
    94: DEVICE_BLOB, 95: 111207,
    96: '{"cur_rate":[120,24,30,48,60,80,10],"support_etc2":true}',
    97: 1, 99: "0", 100: "4", 102: "",
    104: 2598, 105: 1,
    106: NEW_HOTFIX_URL,
    107: NEW_HOTFIX_SIGN,
}


def build_session_fields(region, open_id, token, client_ip=None,
                         for_login=True, profile=None):
    """NEW MajorLogin/GetLoginData payload (gen_capture.zip, 2026-12-12).

    Capture seq6 (MajorLogin) aur seq8 (GetLoginData) ka full diff sirf
    field 99 hai: MajorLogin me "4", GetLoginData me "0". Dynamic fields:
    3 timestamp, 19 Google UUID, 20 client IP, 22 open_id, 26 region,
    29 access_token. Baaki sab capture ke exact static values hain.
    """
    client_ip = str(client_ip or "").strip()
    if not is_ipv4(client_ip):
        client_ip = (f"{random.randint(1, 223)}.{random.randint(1, 255)}."
                     f"{random.randint(1, 255)}.{random.randint(1, 255)}")
    fields = dict(SESSION_TEMPLATE)
    fields.update({
        3: time.strftime("%Y-%m-%d %H:%M:%S"),
        19: (profile or {}).get("google_uuid") or generate_random_user_id(),
        20: client_ip,
        21: region_lang(region),
        22: open_id,
        26: session_region(region),
        29: token,
        99: "4" if for_login else "0",
    })
    if profile:
        fields.update(profile.get("fields") or {})
        fields[21] = region_lang(region)
        fields[26] = session_region(region)
        fields[99] = "4" if for_login else "0"
    return fields


def send_major_login(session, access_token, open_id, region="IND", client_ip=None,
                     profile=None):
    url = get_region_urls(region)["server"].rstrip("/") + "/MajorLogin"
    host = url.split("/")[2]
    fields = build_session_fields(region, open_id, access_token, client_ip,
                                  for_login=True, profile=profile)
    encrypted = aes_encrypt(assemble_proto(fields))
    headers = {
        "Host": host,
        "User-Agent": random_user_agent_unity(),
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())),
        "Authorization": "Bearer",
        "X-GA": "v1 1",
        "ReleaseVersion": OB_VERSION,
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
        "Content-Length": str(len(encrypted)),
    }
    _apply_ip_headers(headers, client_ip)
    r = session.post(url, data=encrypted, headers=headers, timeout=6, verify=False)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")

    raw = r.content
    jwt = None
    parsed = {}
    buffers = [aes_decrypt(raw)]
    if len(raw) > 64:
        buffers.append(raw[64:])
    buffers.append(raw)
    for buf in buffers:
        if not buf:
            continue
        try:
            p = _try_parse_proto(buf) or parse_proto(buf)
        except Exception:
            continue
        candidate = p.get(8)
        if isinstance(candidate, bytes):
            try:
                candidate = candidate.decode("utf-8", "ignore")
            except Exception:
                candidate = ""
        if (isinstance(candidate, str) and candidate.startswith("eyJ")
                and candidate.count(".") == 2):
            jwt = candidate
            parsed = p
            break
    if not jwt:
        # Some builds wrap the response in a small binary prefix; scan for
        # the JWT itself as a last resort.
        for buf in buffers:
            m = re.search(
                rb"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+",
                buf)
            if m:
                jwt = m.group(0).decode("utf-8", "ignore")
                break
    if not jwt:
        raise RuntimeError("no JWT")

    sixteen = []
    _collect_16bytes(parsed, sixteen)
    k = sixteen[-2] if len(sixteen) >= 2 else AES_KEY
    iv = sixteen[-1] if len(sixteen) >= 2 else AES_IV
    level = parsed.get(31)
    if isinstance(level, int):
        if not (1 <= level <= 100):
            level = 1
    elif isinstance(level, dict):
        found = None
        for key in (1, 2, 31):
            val = level.get(key)
            if isinstance(val, int) and 1 <= val <= 100:
                found = val
                break
        level = found or 1
    else:
        level = 1
    # Prefer the level embedded in the JWT when Garena provides it.
    try:
        payload = decode_jwt_payload_json(jwt)
        if isinstance(payload, dict):
            for key in ("level", "account_level", "lv"):
                val = payload.get(key)
                if isinstance(val, int) and 1 <= val <= 100:
                    level = val
                    break
    except Exception:
        pass
    # Field 10 is the region-correct client base URL. Fall back to the
    # REGION_URLS mapping when Garena omits it.
    client_url = parsed.get(10)
    if isinstance(client_url, bytes):
        try:
            client_url = client_url.decode("utf-8", "ignore")
        except Exception:
            client_url = None
    if not isinstance(client_url, str) or not client_url.startswith("http"):
        client_url = get_region_urls(region)["client"].rstrip("/")
    return jwt, k, iv, level, client_url


def _region_client_url(region, client_url=None):
    """Region ke hisab se GetLoginData/client host chuno.

    MajorLogin response ka client_url sirf tabhi accept karo jab uska host
    is region ke expected hosts (REGION_URLS client / REGION_BASE_URLS /
    GETLOGIN_HOSTS) me se ek ho. Warna REGION_URLS wala canonical host —
    taaki galat-region ka URL (jaise IND host BR account par) kabhi use na
    ho aur GetLoginData "signature is invalid" na de.
    """
    key = (region or "IND").upper().strip()
    expected = set()
    for candidate in (get_region_urls(key)["client"],
                      REGION_BASE_URLS.get(key),
                      GETLOGIN_HOSTS.get(key)):
        if candidate:
            parts = str(candidate).split("/")
            if len(parts) > 2 and parts[2]:
                expected.add(parts[2])
    if key == "IND":
        # New capture: MajorLogin field10 IND ke liye yahi host deta hai.
        expected.add("clientbp.freefireind.in")
    if isinstance(client_url, str) and client_url.startswith("http"):
        parts = client_url.split("/")
        if len(parts) > 2 and parts[2] in expected:
            return client_url.rstrip("/")
    return get_region_urls(key)["client"].rstrip("/")


# ============================================================
#  STEP 7 — GET LOGIN DATA (activation)
# ============================================================
def send_getlogindata(session, jwt, open_id, region="IND", platform="4",
                      client_ip=None, client_url=None, access_token=None,
                      profile=None):
    url = _region_client_url(region, client_url) + "/GetLoginData"
    host = url.split("/")[2]
    # The real 2.133.21 client puts the 64-hex access_token in field 29 and
    # sends the JWT only as the Authorization header.
    token = access_token or jwt
    fields = build_session_fields(region, open_id, token, client_ip,
                                  for_login=False, profile=profile)
    fields[23] = str(platform)
    encrypted = aes_encrypt(assemble_proto(fields))
    headers = {
        "Host": host,
        "User-Agent": random_user_agent_unity(),
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())),
        "Authorization": f"Bearer {jwt}",
        "X-GA": "v1 1",
        "ReleaseVersion": OB_VERSION,
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
        "Content-Length": str(len(encrypted)),
    }
    _apply_ip_headers(headers, client_ip)
    r = session.post(url, headers=headers, data=encrypted, timeout=6, verify=False)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    raw = r.content
    for buf in (aes_decrypt(raw), raw[64:] if len(raw) > 64 else b"", raw):
        if not buf:
            continue
        try:
            p = parse_proto(buf)
        except Exception:
            continue
        online = p.get(14)
        if isinstance(online, bytes):
            try:
                online = online.decode("utf-8", "ignore")
            except Exception:
                online = ""
        if online and ":" in str(online):
            chat = p.get(32)
            if isinstance(chat, bytes):
                try:
                    chat = chat.decode("utf-8", "ignore")
                except Exception:
                    chat = ""
            # Garena sends the real account level in GetLoginData field 6.
            # MajorLogin does not include it (new guests are Lv.2, not Lv.1).
            level = p.get(6)
            if not isinstance(level, int) or not (1 <= level <= 100):
                level = None
            return str(online), str(chat) if chat else None, level
    raise RuntimeError("no gateway")


def send_client_call(session, endpoint, payload, jwt, client_ip=None,
                     client_url=None, region="IND"):
    """Generic game-client endpoint call (e.g. SetAntiAddictionAgeState)."""
    url = _region_client_url(region, client_url) + "/" + endpoint
    host = url.split("/")[2]
    body = aes_encrypt(payload if isinstance(payload, (bytes, bytearray)) else b"")
    headers = {
        "Host": host,
        "User-Agent": random_user_agent_unity(),
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())),
        "Authorization": f"Bearer {jwt}",
        "X-GA": "v1 1",
        "ReleaseVersion": OB_VERSION,
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
        "Content-Length": str(len(body)),
    }
    _apply_ip_headers(headers, client_ip)
    r = session.post(url, headers=headers, data=body, timeout=9, verify=False)
    return r.status_code


# ============================================================
#  SPIN
# ============================================================
def get_spin_url(region):
    region = (region or "IND").upper()
    base = REGION_BASE_URLS.get(region, REGION_BASE_URLS["IND"])
    return base + SPIN_PATH


def send_spin(session, jwt, event, region="IND", pinned_ip=None):
    payload = {
        1: event["gacha_id"],
        2: 1,
        3: event.get("consume_item") or 561,
        4: event.get("draws", 1),
    }
    body = aes_encrypt(assemble_proto(payload))
    headers = {
        "User-Agent": random_user_agent_unity(),
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())),
        "Authorization": f"Bearer {jwt}",
        "X-GA": "v1 1",
        "ReleaseVersion": OB_VERSION,
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
    }
    _apply_ip_headers(headers, pinned_ip)
    r = session.post(get_spin_url(region), data=body, headers=headers,
                     timeout=20, verify=False)
    return r.status_code, r.content, event


# ============================================================
#  WEB GENERATOR
# ============================================================
_GEN_PROXY_POOL = None
_GEN_PROXY_CACHE_AT = 0.0


def _gen_proxy_pool():
    """proxies.txt se proxy lines (15s cache: GitHub refill ki nayi proxies
    bhi turant mil jati hain, pehle ek baar padh kar cache ho jati thin)."""
    global _GEN_PROXY_POOL, _GEN_PROXY_CACHE_AT
    now = time.time()
    if _GEN_PROXY_POOL is not None and now - _GEN_PROXY_CACHE_AT < 15.0:
        return list(_GEN_PROXY_POOL)
    out, seen = [], set()
    try:
        _pf = os.path.join(os.path.dirname(
            os.path.abspath(__file__)), "proxies.txt")
        if os.path.exists(_pf):
            with open(_pf, encoding="utf-8", errors="ignore") as _f:
                for _ln in _f:
                    _ln = _ln.strip()
                    if not _ln or _ln.startswith("#") or _ln in seen:
                        continue
                    seen.add(_ln)
                    out.append(_ln)
    except Exception:
        out = []
    _GEN_PROXY_POOL = out
    _GEN_PROXY_CACHE_AT = now
    return list(out)


_PROXY_INFLIGHT = {}
_PROXY_INFLIGHT_LOCK = threading.Lock()
_BAD_PROXIES = {}
_VALIDATED_POOLS = {}
_VALIDATED_LOCK = threading.Lock()
_VALIDATE_LOCK = threading.Lock()
_PROXY_REJECTED = {}
_VALIDATED_REFILL_LOCK = threading.Lock()
_VALIDATED_REFILL = {"active": False, "last": 0.0}
_REGION_WANT_CC = {
    "IND": {"IN"}, "BD": {"BD"}, "SG": {"SG"}, "ID": {"ID"},
    "TH": {"TH"}, "VN": {"VN"}, "TW": {"TW"}, "BR": {"BR"},
    "PK": {"PK"}, "RU": {"RU"}, "US": {"US"}, "USA": {"US"},
    "NA": {"US", "CA"}, "ME": {"AE", "SA", "EG", "QA", "KW", "OM", "BH", "JO", "LB", "IQ"},
    "MENA": {"AE", "SA", "EG", "QA", "KW", "OM", "BH", "JO", "LB", "IQ"},
    "EUROPE": {"GB", "DE", "FR", "IT", "ES", "NL", "PL", "SE", "NO", "FI",
               "DK", "BE", "CH", "AT", "PT", "IE", "CZ", "RO", "GR", "HU",
               "BG", "SK", "HR", "RS"},
    "SAC": {"AR", "CL", "CO", "PE", "MX"},
}
_VALIDATED_TARGET = 150
_VALIDATED_LOW = 25
_PROXY_BAD_429 = 180.0
_PROXY_BAD_OTHER = 90.0


def _drop_validated(region, proxy, reason="429"):
    if not proxy:
        return
    with _VALIDATED_LOCK:
        ent = _VALIDATED_POOLS.get(str(region or "").upper())
        if ent and proxy in ent[1]:
            ent[1].remove(proxy)
    rsn = str(reason)
    if "429" in rsn:
        cool = _PROXY_BAD_429
    elif "fake" in rsn:
        cool = 600.0
    else:
        cool = _PROXY_BAD_OTHER
    with _PROXY_INFLIGHT_LOCK:
        _BAD_PROXIES[proxy] = time.time() + cool


def _proxy_pick(pool):
    if not pool:
        return ""
    with _PROXY_INFLIGHT_LOCK:
        counts = [(_PROXY_INFLIGHT.get(px, 0), px) for px in pool]
    low = min(n for n, _ in counts)
    cands = [px for n, px in counts if n == low]
    return random.choice(cands)


def _proxy_acquire(px):
    if not px:
        return
    with _PROXY_INFLIGHT_LOCK:
        _PROXY_INFLIGHT[px] = _PROXY_INFLIGHT.get(px, 0) + 1


def _proxy_release(px):
    if not px:
        return
    with _PROXY_INFLIGHT_LOCK:
        n = _PROXY_INFLIGHT.get(px, 0) - 1
        if n <= 0:
            _PROXY_INFLIGHT.pop(px, None)
        else:
            _PROXY_INFLIGHT[px] = n


def _proxy_acquire_exclusive(pool, stop_event=None, timeout=0.0):
    """Ek proxy par ek hi account ek saath — 429 storm ka asli fix.
    Jitne healthy proxies, utne hi parallel accounts. Sabse kam recently-used
    free proxy return karta hai, warna ''."""
    if not pool:
        return ""
    end = time.time() + timeout if timeout else 0.0
    while True:
        if stop_event is not None and stop_event.is_set():
            return ""
        now = time.time()
        with _PROXY_INFLIGHT_LOCK:
            live = [p for p in pool
                    if _BAD_PROXIES.get(p, 0) <= now
                    and _PROXY_INFLIGHT.get(p, 0) == 0]
            if live:
                # Pehle wo proxy jo abhi kaam kar chuki hai (health OK),
                # phir sabse kam recently-used. Isse hit rate badhta hai.
                with _PROXY_HEALTH_LOCK:
                    def _score(p):
                        h = _PROXY_HEALTH.get(p)
                        ok = bool(h and h.get("ok")
                                  and now - float(h.get("ts") or 0) < _PROXY_HEALTH_TTL)
                        return (0 if ok else 1, _PROXY_LAST_PICK.get(p, 0.0))
                best = min(live, key=_score)
                _PROXY_INFLIGHT[best] = 1
                _PROXY_LAST_PICK[best] = now
                return best
        if not end or time.time() >= end:
            return ""
        time.sleep(0.15)


def _gather_proxy_sources(region, extra=None):
    """Saare sources: job proxies + region pool + proxies.txt (fresh) +
    GitHub verified batch. Banned / recently-bad / rejected skip."""
    code = str(region or "IND").upper()
    now = time.time()
    out, seen = [], set()

    def add(items):
        for p in items or []:
            p = str(p or "").strip()
            if not p or p in seen:
                continue
            if _BAD_PROXIES.get(p, 0) > now:
                continue
            if _PROXY_REJECTED.get(p, 0) > now:
                continue
            seen.add(p)
            out.append(p)

    add(extra)
    add(_gen_proxy_pool())
    try:
        add(_PROXY_BATCH.get("active"))
        add(_PROXY_BATCH.get("reserve"))
    except Exception:
        pass
    try:
        add(load_proxy_file(limit=1600))
    except Exception:
        pass
    try:
        add(load_region_proxy_files(limit=80).get(code))
    except Exception:
        pass
    return out


def _check_proxy_garena(px, want=None):
    """TCP connect + exit country match + asli Garena OAuth 405 fingerprint."""
    try:
        host, port = _proxy_endpoint(px)
        if not host or not port:
            return None
        try:
            with socket.create_connection((host, port), timeout=1.5):
                pass
        except Exception:
            return None
        if want:
            try:
                r = requests.get("https://ipwho.is/",
                                 proxies={"http": px, "https": px},
                                 timeout=5,
                                 headers={"User-Agent": "Mozilla/5.0"})
                cc = str((r.json() or {}).get("country_code") or "").upper()
                if r.status_code != 200 or cc not in want:
                    return None
            except Exception:
                return None
        return px if proxy_garena_check(px, timeout=5.0) is not None else None
    except Exception:
        return None


def _validated_refill_worker(code, extra):
    try:
        sources = _gather_proxy_sources(code, extra)
        random.shuffle(sources)
        sources = sources[:400]
        if not sources:
            return
        print(f"[VALIDATED] {code}: checking {len(sources)} proxies...", flush=True)
        accepted, rejected = [], []
        want = _REGION_WANT_CC.get(code)
        with ThreadPoolExecutor(max_workers=24) as ex:
            futs = {ex.submit(_check_proxy_garena, p, want): p for p in sources}
            for fut in as_completed(futs):
                p = futs[fut]
                try:
                    res = fut.result()
                except Exception:
                    res = None
                if res:
                    accepted.append(res)
                else:
                    rejected.append(p)
                if len(accepted) >= _VALIDATED_TARGET:
                    for f in futs:
                        if not f.done():
                            f.cancel()
                    break
        now = time.time()
        if rejected:
            until = now + 300.0
            for p in rejected:
                _PROXY_REJECTED[p] = until
        if accepted:
            with _VALIDATED_LOCK:
                ent = _VALIDATED_POOLS.get(code)
                cur = list(ent[1]) if ent else []
                for p in accepted:
                    if p not in cur:
                        cur.append(p)
                _VALIDATED_POOLS[code] = (now, cur)
            print(f"[VALIDATED] {code}: +{len(accepted)} working proxies "
                  f"(pool={len(cur)})", flush=True)
    except Exception as e:
        print(f"[VALIDATED] refill fail ({code}): {e}", flush=True)
    finally:
        with _VALIDATED_REFILL_LOCK:
            _VALIDATED_REFILL["active"] = False
            _VALIDATED_REFILL["last"] = time.time()


def _start_validated_refill(code, extra=None):
    now = time.time()
    with _VALIDATED_REFILL_LOCK:
        if _VALIDATED_REFILL["active"]:
            return False
        if now - _VALIDATED_REFILL["last"] < 2.0:
            return False
        _VALIDATED_REFILL["active"] = True
    try:
        threading.Thread(target=_validated_refill_worker,
                         args=(code, list(extra or [])),
                         daemon=True, name="validated-refill").start()
        return True
    except Exception:
        with _VALIDATED_REFILL_LOCK:
            _VALIDATED_REFILL["active"] = False
        return False


def _validated_pool(region, extra):
    """Garena-verified working proxies. Pool low hote hi background refill;
    khaali ho to thoda wait (direct 429 storm nahi)."""
    code = str(region or "IND").upper()
    now = time.time()
    with _VALIDATED_LOCK:
        ent = _VALIDATED_POOLS.get(code)
        cur = [p for p in (ent[1] if ent else [])
               if _BAD_PROXIES.get(p, 0) <= now]
        _VALIDATED_POOLS[code] = (ent[0] if ent else now, cur)
    if cur:
        if len(cur) < _VALIDATED_LOW:
            _start_validated_refill(code, extra)
        return list(cur)
    _start_validated_refill(code, extra)
    deadline = time.time() + 12.0
    while time.time() < deadline:
        time.sleep(0.35)
        with _VALIDATED_LOCK:
            ent = _VALIDATED_POOLS.get(code)
            cur = [p for p in (ent[1] if ent else [])
                   if _BAD_PROXIES.get(p, 0) <= time.time()]
            _VALIDATED_POOLS[code] = (ent[0] if ent else time.time(), cur)
        if cur:
            break
    return list(cur)


class WebGenerator:
    def __init__(self, cfg, base_folder, on_log=None, on_state=None, on_account=None):
        self.cfg = cfg
        self.region = (cfg.get("region") or "IND").upper()
        self.total = int(cfg.get("total", 1))
        self.threads = max(1, min(int(cfg.get("threads", 150)), 200))
        self.retries = max(1, min(int(cfg.get("retries", 3)), 10))
        self.spins = max(0, min(int(cfg.get("spins", 1)), 10))
        self.prefix = (cfg.get("prefix") or DEFAULT_NICK_PREFIX)[:20]
        self.nick_mode = str(cfg.get("nick_mode") or "auto").lower()
        self._bio_enabled, _bt = bio_setting()
        self._bio_text = _bt or DEFAULT_BIO_TEXT
        self.proxies = [p.strip() for p in (cfg.get("proxies") or []) if p.strip()][:200]
        self.proxies_by_region = {}
        for code, items in (cfg.get("proxies_by_region") or {}).items():
            clean = [p.strip() for p in (items or []) if p.strip()][:30]
            if clean:
                self.proxies_by_region[str(code).upper()] = clean
        try:
            self.delay = max(0.0, min(float(cfg.get("delay", 0.5)), 30.0))
        except (TypeError, ValueError):
            self.delay = 0.5
        try:
            self.cooldown = max(0.0, min(float(cfg.get("cooldown", 5.0)), 120.0))
        except (TypeError, ValueError):
            self.cooldown = 5.0

        self.on_log = on_log
        self.on_state = on_state
        self.on_account = on_account
        self.lock = threading.RLock()
        self._pace_lock = threading.Lock()
        self._next_start = 0.0
        self._rate_lock = threading.Lock()
        self._rate_until = 0.0
        from collections import deque as _dq
        self._429_times = _dq()
        self._wave_count = 0
        self._direct_block_until = 0.0
        self._direct_lock = threading.Lock()
        self._direct_next_at = 0.0
        self._direct_in_use = 0
        self._direct_gap = 1.0
        self._soft_429 = 0
        self._pause_level = 0
        # TURBO: proxy batch (120) ke hisaab se poore threads chalao.
        # Global semaphore total accounts ko proxy capacity tak rakhta hai,
        # isliye kai users ek saath gen karein to bhi overload nahi hota.
        self._conc_cap = min(self.threads, PROXY_BATCH_SIZE)
        self._last429log = 0.0
        self._last_pool_log = 0.0
        self._last_errlog = 0.0
        self._last_hb = 0.0
        self._last_hb_log = 0.0
        self._consec429 = 0
        self._last429_brake_at = 0.0

        self.store = AccountStore(base_folder)
        self.no_item = BufferedJsonList(os.path.join(base_folder, "no_item.json"))
        self.ultra_rare = BufferedJsonList(os.path.join(base_folder, "ultra_rare.json"))

        self.saved_count = 0
        self.activated_count = 0
        self.skipped_count = 0
        self.failed_count = 0
        self.rare_count = 0
        self.very_rare_count = 0
        self.ultra_count = 0
        self.total_spins = 0
        self.total_items = 0
        self.uid_rarity = {}
        self.resolved_region = self.region
        self._gacha_cache = {}
        self.started_at = None
        self.stop_event = threading.Event()
        self._seq = 0

    # ---------- callbacks ----------
    def log(self, message, level="info"):
        if self.on_log:
            try:
                self.on_log(message, level)
            except Exception:
                pass

    def state_payload(self):
        elapsed = time.time() - self.started_at if self.started_at else 0.0
        with self.lock:
            saved = self.saved_count
            return {
                "saved": saved,
                "activated": self.activated_count,
                "skipped": self.skipped_count,
                "failed": self.failed_count,
                "spins": self.total_spins,
                "items": self.total_items,
                "rare": self.rare_count,
                "very_rare": self.very_rare_count,
                "ultra": self.ultra_count,
                "total": self.total,
                "region": self.resolved_region,
                "elapsed": round(elapsed, 1),
                "rate": round(saved / elapsed, 2) if elapsed > 1 else 0.0,
            }

    def emit_state(self):
        if self.on_state:
            try:
                self.on_state(self.state_payload())
            except Exception:
                pass

    # ---------- region ----------
    def _resolve_region(self):
        if self.region != "IP_REGION":
            self.resolved_region = self.region
            return self.region
        self.log("IP_REGION mode — detecting server public IP...", "dim")
        region, country, ip = IPRegionDetector.detect_region()
        self.resolved_region = region or "IND"
        if region:
            self.log(f"Detected {region} ({country or '??'}) from server IP {ip or '?'}", "ok")
        else:
            self.log("Detection failed — falling back to IND", "warn")
        return self.resolved_region

    # ---------- anti-429 pacing ----------
    def _wait_rate_gate(self):
        """Block every worker while the shared 429 cooldown is active."""
        while not self.stop_event.is_set():
            with self._rate_lock:
                wait = self._rate_until - time.time()
            if wait <= 0:
                return
            self.stop_event.wait(min(wait, 1.0))

    def _pace(self):
        """Serialize registration starts at least self.delay seconds apart."""
        if self.delay <= 0:
            return
        with self._pace_lock:
            now = time.time()
            start = max(now, self._next_start)
            self._next_start = start + self.delay
            wait = start - now
        if wait > 0:
            self.stop_event.wait(wait)

    def _trip_rate_limit(self, seq):
        """Ek 429 = sirf us proxy ka limit. Global 15s brake nahi — proxy
        rotate hota hai; bahut saare 429 ek saath aayen to 1-4s chhota pause."""
        now = time.time()
        self._direct_block_until = max(
            getattr(self, "_direct_block_until", 0.0), now + 20.0)
        pause = 0.0
        wave = False
        with self._rate_lock:
            self._429_times.append(now)
            while self._429_times and self._429_times[0] < now - 5.0:
                self._429_times.popleft()
            if len(self._429_times) >= 12:
                self._429_times.clear()
                self._wave_count += 1
                wave = True
                pause = min(4.0, 1.0 + 0.5 * self._wave_count)
                self._rate_until = max(self._rate_until, now + pause)
                if self._wave_count >= 4:
                    self._wave_count = 0
            _lg = False
            if now - self._last429log >= 10.0:
                self._last429log = now
                _lg = True
        if wave:
            if _lg:
                self.log(f"[429] wave — {pause:.0f}s chhota brake, phir fresh proxies",
                         "dim")
            self._wait_rate_gate()
        elif _lg:
            self.log(f"[429] #{seq} proxy rate-limited — fresh proxy par retry",
                     "dim")

    def _stage_proxy(self, seq, stage, used, region=None, slots=None):
        """Har stage (GEN / ACTIVATE) ke liye NAYA public IP.

        TURBO: koi Garena HTTP pre-check nahi (pehle 14 candidates × 3
        stages = 42 extra requests per account, wahi speed kha raha tha).
        Pehle cached-working proxy, phir sirf TCP check, phir unchecked
        proxy. Dead proxy real request par turant ban ho jata hai.
        """
        region = region or self.resolved_region
        pool = self.proxies_by_region.get(region) or self.proxies
        # GitHub verified harvest chal raha ho to chhota ka wait + koi
        # unchecked/poisoned fallback inject nahi karte.
        refill_waiting = _PROXY_REFILL_ACTIVE
        for round_no in range(180 if refill_waiting else 2):
            cands = []
            # proxy_candidates(): sabse kam recently-used proxies deta hai,
            # par mark nahi karta. Pehle 10 candidates turant cooldown me
            # chale jate the aur chhota pool khatam hote hi direct 429 storm
            # shuru ho jata tha.
            for p in proxy_candidates(6):
                if (p not in used and p not in cands
                        and not proxy_recently_bad(p)):
                    cands.append(p)
            if pool and not cands and not _PROXY_REFILL_ACTIVE:
                # Fallback SIRF tab jab shared verified/working candidates
                # khaali hon. Kabhi verified list ko unchecked pool se pad
                # nahi karte (no pool poisoning); fallback sirf last resort.
                banned = load_banned_proxies() if PROXY_BAN_ENABLED else set()
                extra = [p for p in pool
                         if p not in banned and p not in used and p not in cands
                         and not proxy_recently_bad(p)]
                random.shuffle(extra)
                cands.extend(extra[:6])
            if not cands:
                if round_no == 0 and not self.stop_event.is_set():
                    self.stop_event.wait(1.0)
                continue

            # Re-filter: concurrent workers may have just marked a proxy bad.
            cands = [p for p in cands if not proxy_recently_bad(p)]
            if not cands:
                if round_no == 0 and not self.stop_event.is_set():
                    self.stop_event.wait(1.0)
                continue

            # 1) Health cache me pehle se verified-working proxies
            now = time.time()
            cached = []
            with _PROXY_HEALTH_LOCK:
                for p in cands:
                    h = _PROXY_HEALTH.get(p)
                    if h and h["ok"] and now - h["ts"] < _PROXY_HEALTH_TTL:
                        cached.append((p, h["lat"]))
            if cached:
                cached.sort(key=lambda x: x[1])
                best = random.choice(cached[:6])[0]
                used.add(best)
                _mark_proxy_picked(best)
                return best

            # 2) Sirf TCP check (fast). Real request ka result cache par
            #    baad me aata hai — koi pre-Garena request waste nahi.
            try:
                with ThreadPoolExecutor(max_workers=min(6, len(cands))) as ex:
                    checks = list(ex.map(
                        lambda p: (p, proxy_tcp_check(p)), cands))
            except Exception:
                checks = [(p, (True, 9.9)) for p in cands]
            good = []
            for p, (ok, lat) in checks:
                if ok:
                    good.append((p, lat))
                else:
                    proxy_mark_bad(p)
            if good:
                good.sort(key=lambda x: x[1])
                best = random.choice(good[:5])[0]
                used.add(best)
                _mark_proxy_picked(best)
                return best

            if round_no == 0 and not self.stop_event.is_set():
                self.stop_event.wait(1.0)

        # 3) Last resort: unchecked UNUSED proxy, but recently health-bad
        #    known proxies kabhi return nahi karo. Permanently-banned
        #    pick_batch_proxy khud filter karta hai.
        p = pick_batch_proxy(mark=False)
        if p and p not in used and not proxy_recently_bad(p):
            used.add(p)
            _mark_proxy_picked(p)
            return p
        # Direct fallback: throttled + max 2 concurrent (429 storm band).
        if slots is not None:
            if not self._acquire_direct():
                return None
            slots.append(1)
        self._direct_throttle()
        return None

    def _direct_throttle(self, min_gap=None):
        if min_gap is None:
            min_gap = getattr(self, "_direct_gap", 1.0)
        end = time.time() + 20.0
        while not self.stop_event.is_set():
            with self._direct_lock:
                now = time.time()
                if now >= self._direct_next_at:
                    self._direct_next_at = now + min_gap
                    return
                wait = self._direct_next_at - now
            if time.time() > end:
                return
            self.stop_event.wait(min(wait, 1.0))

    # ---------- single account ----------
    def _register_one(self, seq):
        """Wrapper: direct-IP slots + GLOBAL proxy capacity manage karta hai.

        Saare users ke jobs milkar max 200 accounts ek saath — isse koi ek
        user poora proxy pool kha kar dusron ka gen nahi rokh sakta.
        """
        if self.saved_count >= self.total or self.stop_event.is_set():
            return None
        direct_slots = []
        _global_worker_acquire()
        try:
            if self.saved_count >= self.total or self.stop_event.is_set():
                return None
            return self._register_one_inner(seq, direct_slots)
        finally:
            for _ in direct_slots:
                self._release_direct()
            _global_worker_release()

    def _acquire_direct(self, timeout=90.0):
        """Direct IP par max 2 accounts ek saath (429 storm band).

        Slot na mile to WAIT karta hai (pehle bypass ho jata tha, isliye
        cap ka koi asar nahi hota tha)."""
        end = time.time() + timeout
        while not self.stop_event.is_set():
            with self._direct_lock:
                if self._direct_in_use < 2:
                    self._direct_in_use += 1
                    return True
            if time.time() > end:
                return False
            self.stop_event.wait(0.4)
        return False

    def _release_direct(self):
        with self._direct_lock:
            self._direct_in_use = max(0, self._direct_in_use - 1)

    def _note_429(self, seq):
        """Garena ne IP rok diya: adaptive shared brake (45s -> 600s).

        Message sirf EK baar log hota hai (har worker apna nahi).
        """
        self._trip_rate_limit(seq)
        _announce = False
        with self._rate_lock:
            _now = time.time()
            if _now >= self._last429_brake_at + 30.0:
                self._consec429 += 1
                self._last429_brake_at = _now
                _announce = True
            _n = max(1, self._consec429)
            _pause = min(6.0, 2.0 * _n)
            self._rate_until = max(self._rate_until, _now + _pause)
            self._conc_cap = 1 if _n >= 3 else 2
        if _announce:
            self.log(f"[429] Garena ne is IP ko rok diya \u2014 "
                     f"{_pause:.0f}s brake (level {_n}), phir khud resume",
                     "warn")
        self._wait_rate_gate()

    def _register_one_inner(self, seq, direct_slots):
        """ID generation — supplied XNFxSTAR_guestgen.py as-is.

        Engine file me koi modification nahi: create_one seedha call.
        Register-only (activation nahi) aur proxy hunting engine khud file
        ke andar karti hai — wrapper kuch nahi karta.
        """
        if self.stop_event.is_set():
            return None
        _t_start = time.time()
        region = self.resolved_region
        acc = None
        last_err = None
        for _attempt in range(3):
            if self.stop_event.is_set():
                return None
            # Shared 429 cooldown: sab workers rukte hain, burst nahi hota.
            self._wait_rate_gate()
            try:
                acc, _reason = _zx_run(_zx_gen_one(region, seq))
                if not acc:
                    last_err = RuntimeError(str(_reason or "no account"))
                    _rl = str(_reason or "").lower()
                    if ("429" in str(_reason) or "too_many" in _rl
                            or "1006" in str(_reason)):
                        self._note_429(seq)
            except Exception as e:
                last_err = e
                acc = None
                _low = str(e).lower()
                if "429" in str(e) or "too_many" in _low or "1006" in str(e):
                    self._note_429(seq)
            if acc:
                last_err = None
                with self._rate_lock:
                    self._consec429 = 0
                break
            if self.stop_event.is_set():
                return None
            self.stop_event.wait(1.0)
        if last_err is not None or not acc:
            e = last_err or RuntimeError("no account returned")
            _now = time.time()
            if _now - getattr(self, "_last_errlog", 0.0) >= 2.5:
                self._last_errlog = _now
                self.log(f"[REG] #{seq} engine error: {type(e).__name__}: {e}",
                         "dim")
            with self.lock:
                self.failed_count += 1
            return None
        if self.stop_event.is_set():
            return None

        uid = str(acc.get("uid") or "")
        account_id = str(acc.get("account_id") or "")
        nickname = str(acc.get("nickname") or acc.get("name") or "")
        jwt = str(acc.get("jwt") or acc.get("jwt_token") or "")
        reg = str(acc.get("region") or region).upper()
        if not uid or not account_id:
            self.log(f"[REG] #{seq} engine incomplete account "
                     f"(uid={uid or '-'} id={account_id or '-'})", "err")
            with self.lock:
                self.failed_count += 1
            return None

        try:
            jwt_region = extract_region_from_jwt(jwt) if jwt else None
        except Exception:
            jwt_region = None
        if jwt_region and not regions_match(jwt_region, reg):
            self.log(f"[GATE] #{seq} lock={jwt_region} != target={reg} — skip",
                     "warn")
            with self.lock:
                self.skipped_count += 1
            return None

        try:
            ip_country = IPRotator.country_for(reg)
        except Exception:
            ip_country = ""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        record = {
            "uid": uid,
            "password": str(acc.get("password") or ""),
            "level": 2,
            "account_id": account_id,
            "game_uid": account_id,
            "name": nickname,
            "nickname": nickname,
            "region": reg,
            "ip_region": reg,
            "pinned_ip": "",
            "client_ip": "",
            "ip_country": ip_country,
            "device_id": str(acc.get("device_id") or acc.get("device") or ""),
            "open_id": str(acc.get("open_id") or ""),
            "access_token": str(acc.get("access_token") or ""),
            "jwt": jwt,
            "jwt_region": jwt_region or reg,
            "session_key": str(acc.get("session_key") or acc.get("aes_ak") or ""),
            "session_iv": str(acc.get("session_iv") or acc.get("iv_i") or ""),
            "online_ip_port": acc.get("online_ip_port") or acc.get("functional_addrs") or None,
            "chat_ip_port": None,
            "server_url": str(acc.get("client_url")
                              or acc.get("server_url")
                              or REGION_BASE_URLS.get(reg, "")),
            "activated": bool(acc.get("activated")),
            "bio": str(acc.get("bio") or ""),
            "bio_status": bool(acc.get("bio_status")),
            "equip_status": acc.get("equip_status") or {},
            "avatar_id": acc.get("avatar_id"),
            "character_id": acc.get("character_id"),
            "emote_id": acc.get("emote_id"),
            "bag_id": str(acc.get("bag_id") or ""),
            "exp": acc.get("exp"),
            "status": str(acc.get("status") or ""),
            "engine": "zx_gen",
            "gen_proxy": str(acc.get("proxy_used") or "DIRECT"),
            "created": now,
            "created_at": now,
            "thread": seq,
        }
        _t_total = time.time() - _t_start
        _is_act = bool(acc.get("activated"))
        with self.lock:
            if _is_act:
                self.activated_count += 1
        self.log(
            f"[REG] #{seq} UID={uid} nick={nickname} region={reg} "
            f"id={account_id} registered=YES "
            f"activated={'YES' if _is_act else 'NO'} engine=zx_gen "
            f"time={_t_total:.0f}s", "ok")
        return record, None

    def _apply_bio_bg(self, acc):
        """Admin bio ON ho to hi bio lagao (background thread)."""
        if not getattr(self, "_bio_enabled", False):
            return
        sess = None
        uid = str(acc.get("uid") or "")
        region = str(acc.get("region") or "IND")
        text = self._bio_text or DEFAULT_BIO_TEXT
        try:
            sess = requests.Session()
            sess.trust_env = False
            ok = send_bio(sess, str(acc.get("jwt") or ""), region, text)
            if not ok:
                try:
                    at, oi = get_token(sess, uid,
                                       str(acc.get("password") or ""))
                    jwt2, _k, _iv, _lvl, curl = send_major_login(
                        sess, at, oi, region)
                    ok = send_bio(sess, jwt2, region, text, base_url=curl)
                except Exception as fe:
                    self.log(f"[BIO] UID={uid} login-fallback failed: {fe}",
                             "warn")
                    ok = False
            self.log(f"[BIO] UID={uid} bio={'OK' if ok else 'FAILED'}",
                     "ok" if ok else "warn")
        except Exception as e:
            self.log(f"[BIO] UID={uid} bio failed: {e}", "warn")
        finally:
            try:
                if sess is not None:
                    sess.close()
            except Exception:
                pass

    # ---------- spins ----------
    def _gacha_events_for(self, session, jwt, region, pinned_ip):
        with self.lock:
            cached = self._gacha_cache.get(region)
        if cached is not None:
            return cached
        events = []
        try:
            events = fetch_gacha_events(session, jwt, region, pinned_ip)
        except Exception as e:
            self.log(f"[SPIN] gacha list fetch failed: {e}", "warn")
        if not events:
            events = [{
                "name": e["name"],
                "gacha_id": e.get("event_id") or e.get("chest_id") or 6,
                "consume_item": e.get("sub_id") or 561,
                "free_hint": True,
            } for e in GACHA_EVENTS]
        free = [e for e in events if e.get("free_hint")]
        if free:
            events = free
        with self.lock:
            self._gacha_cache[region] = events
        return events

    def _spin_one(self, acc, session):
        uid = acc["uid"]
        jwt = acc.get("jwt")
        region = acc.get("region", self.resolved_region)
        pinned_ip = acc.get("pinned_ip")
        seq = acc.get("thread", 0)
        if not jwt:
            return
        with self.lock:
            self.uid_rarity.setdefault(uid, {"RARE": 0, "VERY_RARE": 0})

        events = self._gacha_events_for(session, jwt, region, pinned_ip)
        if not events:
            return

        for event in events:
            if self.stop_event.is_set():
                return
            ev_name = event["name"]
            for _ in range(self.spins):
                try:
                    status, resp, used = send_spin(session, jwt, event, region, pinned_ip)
                    ev_name = used["name"]
                except Exception as e:
                    self.log(f"[SPIN] #{seq} {ev_name} request error: {e}", "err")
                    break
                if status != 200:
                    err = resp.decode("utf-8", errors="ignore").strip()[:90]
                    if "INVALID_CONSUME_TYPE" in err or "ID_NOT_FOUND" in err:
                        break  # no free/paid currency for this lottery
                    self.log(f"[SPIN] #{seq} {ev_name} HTTP {status} {err}", "err")
                    break
                try:
                    items = parse_gacha_response(resp).get("items", [])
                except Exception as e:
                    self.log(f"[SPIN] #{seq} parse error: {e}", "err")
                    break

                with self.lock:
                    self.total_spins += 1
                if not items:
                    self.no_item.append({
                        "uid": uid, "password": acc["password"],
                        "item_id": None, "item_name": None, "rarity": "NONE",
                        "event": ev_name, "reason": "Empty response",
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    })
                    self.log(f"[SPIN] #{seq} {ev_name} → no item", "warn")
                    break

                for it in items:
                    iid = it["id"]
                    iname = it["name"]
                    rarity = it["rarity"]
                    with self.lock:
                        self.total_items += 1
                    self.no_item.append({
                        "uid": uid, "password": acc["password"],
                        "item_id": iid, "item_name": iname, "rarity": rarity,
                        "event": ev_name,
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    })
                    ultra = False
                    if rarity in ("RARE", "VERY_RARE"):
                        with self.lock:
                            prev = self.uid_rarity[uid].get(rarity, 0)
                            self.uid_rarity[uid][rarity] = prev + 1
                            if prev >= 1:
                                ultra = True
                                self.ultra_count += 1
                                if rarity == "RARE":
                                    self.rare_count += 1
                                else:
                                    self.very_rare_count += 1
                            else:
                                if rarity == "RARE":
                                    self.rare_count += 1
                                else:
                                    self.very_rare_count += 1
                    if ultra:
                        self.ultra_rare.append({
                            "uid": uid, "password": acc["password"],
                            "item_id": iid, "item_name": iname, "rarity": rarity,
                            "event": ev_name,
                            "reason": f"{rarity} obtained 2+ times from same account",
                            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        })
                        self.log(f"[ULTRA] #{seq} {iname} ({iid}) x2 {rarity}", "purple")
                    elif rarity == "VERY_RARE":
                        self.log(f"[VR] #{seq} {iname} ({iid})", "purple")
                    elif rarity == "RARE":
                        self.log(f"[R] #{seq} {iname} ({iid})", "gold")
                    else:
                        self.log(f"[N] #{seq} {iname} ({iid})", "dim")
                self.emit_state()
                break  # one successful draw per free lottery

    # ---------- main ----------
    def run(self, stop_event=None):
        if stop_event is not None:
            self.stop_event = stop_event
        self.started_at = time.time()
        self.emit_state()
        region = self._resolve_region()
        self.emit_state()
        if self.proxies or self.proxies_by_region:
            parts = []
            if self.proxies:
                parts.append(f"{len(self.proxies)} global")
            if self.proxies_by_region:
                parts.append(f"{sum(len(v) for v in self.proxies_by_region.values())} "
                             f"across {len(self.proxies_by_region)} server(s)")
            self.log("zx_gen engine ON — " + " + ".join(parts) + " proxy pool ready", "ok")
        else:
            self.log("zx_gen engine ON — direct generation mode", "dim")
        self.log(f"zx_gen fast gen ON — prefix={GEN_PREFIX}", "dim")
        spin_note = f" • {self.spins} spin(s)/account" if self.spins else ""
        self.log(f"Pipeline started • region {region} • {self.total} account(s) • "
                 f"{self.threads} threads{spin_note}", "ok")

        # Bade batch (10k+) me errors ke baad bhi workers replace hote
        # rahein aur job ruke na: attempt budget total ke hisaab se.
        attempt_cap = max(60, self.total * 30)
        attempts = 0
        capped = False
        spins_ready = []
        self.log("Continuous dispatch ON — worker khaali hote hi naya attempt "
                 "(no batch barrier)", "dim")
        try:
            ex = ThreadPoolExecutor(max_workers=self.threads)
            try:
                inflight = set()

                def _dispatch():
                    nonlocal attempts
                    target = max(3, min(
                        self.threads,
                        int(getattr(self, "_conc_cap", self.threads) or self.threads)))
                    while (len(inflight) < target
                           and attempts < attempt_cap
                           and self.saved_count + len(inflight) < self.total
                           and self.saved_count < self.total
                           and not self.stop_event.is_set()):
                        self._seq += 1
                        inflight.add(ex.submit(self._register_one, self._seq))
                        attempts += 1

                def _handle(res):
                    if not res:
                        return
                    if self.saved_count >= self.total:
                        return
                    if self.stop_event.is_set():
                        return
                    acc, session = res
                    if self.store.save(acc["region"], acc):
                        with self.lock:
                            self.saved_count += 1
                        _pst = proxy_batch_status()
                        _pcap = max(3, (_pst.get("active") or 0) + (_pst.get("reserve") or 0))
                        if getattr(self, "_conc_cap", self.threads) < min(self.threads, _pcap):
                            self._conc_cap += 4
                        self.log(f"[SAVE] UID={acc['uid']} → "
                                 f"account_{acc['region']}_NNNN.json "
                                 f"({AccountStore.CHUNK_SIZE} per JSON shard)", "ok")
                        rare_match = rare_uid_match(acc)
                        if rare_match:
                            self.log(
                                f"[RARE] {rare_match['field']}="
                                f"{rare_match['value']} "
                                f"({rare_match['reason']}) → separate "
                                f"rare vault + all users rare vault", "ok")
                        if self.on_account:
                            try:
                                self.on_account(acc)
                            except Exception:
                                pass
                        spins_ready.append((acc, session))
                    else:
                        self.log(f"[SAVE] UID={acc['uid']} duplicate — skipped", "warn")
                    self.emit_state()

                while not self.stop_event.is_set():
                    _dispatch()
                    if not inflight:
                        break
                    done, inflight = wait(
                        inflight, timeout=5.0, return_when=FIRST_COMPLETED)
                    # Heartbeat: engine silent ho (proxy hunt) to bhi job
                    # stale na lage aur elapsed live rahe.
                    _now = time.time()
                    if _now - self._last_hb >= 15.0:
                        self._last_hb = _now
                        self.emit_state()
                    if _now - self._last_hb_log >= 60.0:
                        self._last_hb_log = _now
                        self.log(
                            f"[GEN] chal raha hai — saved {self.saved_count}/{self.total}, "
                            f"{len(inflight)} worker(s) active", "dim")
                    for fut in done:
                        try:
                            res = fut.result()
                        except Exception as e:
                            self.log(f"[REG] worker error: {e}", "err")
                            res = None
                        _handle(res)
                    if self.saved_count >= self.total:
                        for f in inflight:
                            if not f.done():
                                f.cancel()

            finally:
                try:
                    ex.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass

            if spins_ready and self.spins > 0 and not self.stop_event.is_set():
                self.log(f"Spinning {len(spins_ready)} account(s) • "
                         f"free daily draws", "dim")
                with ThreadPoolExecutor(max_workers=min(len(spins_ready), self.threads)) as ex2:
                    spin_futs = [ex2.submit(self._spin_one, a, s) for a, s in spins_ready]
                    for fut in as_completed(spin_futs):
                        try:
                            fut.result()
                        except Exception as e:
                            self.log(f"[SPIN] worker error: {e}", "err")
                self.emit_state()

            if attempts >= attempt_cap and self.saved_count < self.total:
                capped = True
            if capped and not self.stop_event.is_set():
                self.log("Attempt cap reached — Garena ne kuch attempts block kiye. "
                         "Dobara start karo ya delay badhao (1.5-2s best).", "warn")
        finally:
            self.no_item.close()
            self.ultra_rare.close()

        state = self.state_payload()
        state["capped"] = capped
        state["status"] = "stopped" if self.stop_event.is_set() else "done"
        self.emit_state()
        self.log(
            f"Pipeline {state['status']} • saved {state['saved']}/{self.total} • "
            f"activated {state['activated']} • failed {state['failed']} • "
            f"skipped {state['skipped']}",
            "ok" if state["saved"] else "warn")
        return state


# ============================================================
#  WEB APP
# ============================================================

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MIDx GENERATOR
Multi-user Free Fire guest account generator + activator.

Run:  python app.py
"""

import os
import re
import sys
import json
import time
import uuid
import queue
import random
import sqlite3
import secrets
import ipaddress
import threading
import webbrowser
from pathlib import Path
from datetime import datetime, timedelta, timezone
from collections import deque
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor

import requests
from flask import (
    Flask, request, jsonify, Response, render_template, session,
    redirect, url_for, g,
)
from werkzeug.security import generate_password_hash, check_password_hash

import sys as _sys
core = _sys.modules[__name__]

# ============================================================
#  PATHS / CONFIG
# ============================================================
BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = Path(
    os.environ.get("KAZU_INSTANCE") or (BASE_DIR / "instance")
).expanduser().resolve()
DATA_DIR = INSTANCE_DIR / "data"
USERS_DIR = DATA_DIR / "users"
DB_PATH = INSTANCE_DIR / "kazugen.db"
CONFIG_PATH = BASE_DIR / "config.json"
PROXIES_PATH = BASE_DIR / "proxies.txt"
REGION_PROXIES_PATH = BASE_DIR / "proxies_regions.json"

APP_NAME = "XNF GENERATOR"
APP_BUILD = "2026-12-22-zxgen-devices-rotate"
print(f"[BOOT] {APP_NAME} build {APP_BUILD} | engine=zx_gen", flush=True)

REGIONS = [
    ("IND", "India"),
    ("BR", "Brazil"),
    ("USA", "United States"),
    ("ID", "Indonesia"),
    ("TH", "Thailand"),
    ("VN", "Vietnam"),
    ("ME", "Middle East"),
    ("SG", "Singapore"),
    ("PK", "Pakistan"),
    ("BD", "Bangladesh"),
    ("EUROPE", "Europe"),
    ("RU", "Russia"),
    ("NA", "North America"),
    ("SAC", "South America"),
    ("TW", "Taiwan"),
]
REGION_CODES = {code for code, _ in REGIONS}

# Generation supplied XNFxSTAR_guestgen.py se hogi (IND only).
GEN_REGIONS = [("IND", "India")]
GEN_REGION_CODES = {"IND"}


def engine_region_for(region):
    code = str(region or "").upper()
    return {"ME": "MENA"}.get(code, code)

PROXY_LINE_RE = re.compile(
    r"^(?:(https?|socks4|socks5)://)?"
    r"(\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})$", re.I)
PROXY_SOURCES_BD = []
PROXY_SOURCES_INDIA = []
PROXY_SOURCES_FRESH = []
GEONODE_API = ""
PROXY_SOURCES = [
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http"
    "&timeout=3500&country=all&ssl=yes&anonymity=elite",
    "https://raw.githubusercontent.com/TheSpeedX/SOCKS-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/iplocate/free-proxy-list/refs/heads/main/all-proxies.txt",
]

# Real Garena BD answers used to prove a proxy actually reaches Garena.
GARENA_LOGIN_URL = "https://loginbp.ppmainecoonghj.com/"
GARENA_OAUTH_URL = ("https://100067.connect.garena.com"
                    "/api/v2/oauth/guest:register")
GARENA_HTML_ROW_RE = re.compile(
    r"<td>(\d{1,3}(?:\.\d{1,3}){3})</td>\s*<td>(\d{2,5})</td>", re.I)

DEFAULT_CONFIG = {
    "host": "0.0.0.0",
    "port": 8080,
    "secret_key": "",
    "admin_user": "XNF",
    "admin_pass": "XNF77GEN",
    "default_limit": 500,
    "max_threads": 150,
    "max_batch": 100000,
    "allow_register": True,
    "bio_enabled": False,
    "bio_text": "",
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    created = False
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    else:
        created = True

    if not cfg.get("secret_key"):
        cfg["secret_key"] = secrets.token_hex(32)
        created = True

    if not cfg.get("admin_pass"):
        cfg["admin_pass"] = "KAZU-" + secrets.token_urlsafe(9)
        created = True

    # Environment overrides (useful for VPS / Docker)
    env_map = {
        "HOST": ("host", str),
        "PORT": ("port", int),
        "WEB_PASS": ("admin_pass", str),
        "SECRET_KEY": ("secret_key", str),
        "DEFAULT_LIMIT": ("default_limit", int),
        "DATA_DIR": ("data_dir", str),
    }
    for env, (key, caster) in env_map.items():
        val = os.environ.get(env)
        if val:
            try:
                cfg[key] = caster(val)
            except Exception:
                pass

    if created:
        try:
            CONFIG_PATH.write_text(
                json.dumps({k: cfg[k] for k in DEFAULT_CONFIG}, indent=2),
                encoding="utf-8")
        except Exception:
            pass
    return cfg


CFG = load_config()
DEFAULT_LIMIT = max(1, int(CFG.get("default_limit", 500)))
MAX_THREADS = max(1, min(int(CFG.get("max_threads", 150)), 150))
MAX_BATCH = max(1, min(int(CFG.get("max_batch", 100000)), 100000))
ALLOW_REGISTER = bool(CFG.get("allow_register", True))

DEFAULT_BIO_TEXT = "[B][C][I][00E5FF] MANAGED BY XNF LIVE & MIDxTEAM"


def bio_setting():
    return (bool(CFG.get("bio_enabled", False)),
            str(CFG.get("bio_text") or ""))


def save_bio_setting(enabled, text):
    CFG["bio_enabled"] = bool(enabled)
    CFG["bio_text"] = str(text or "").strip()[:120]
    try:
        CONFIG_PATH.write_text(
            json.dumps(CFG, indent=2, ensure_ascii=False),
            encoding="utf-8")
    except Exception:
        pass

if CFG.get("data_dir"):
    DATA_DIR = Path(CFG["data_dir"]).expanduser().resolve()
    USERS_DIR = DATA_DIR / "users"

INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)
USERS_DIR.mkdir(parents=True, exist_ok=True)


def _persisted_secret_key(cfg):
    """Secret key instance folder me persist karo.

    Zip upload config.json ko overwrite karta hai (secret badal jata tha)
    aur isi se har upload/restart par sab users auto-logout ho jate the.
    instance/ folder zip me nahi hota, isliye ye kabhi overwrite nahi hota.
    """
    path = INSTANCE_DIR / "secret_key.txt"
    try:
        if path.exists():
            val = path.read_text(encoding="utf-8").strip()
            if len(val) >= 32:
                return val
    except Exception:
        pass
    val = str(cfg.get("secret_key") or "").strip()
    if len(val) < 32:
        val = secrets.token_hex(32)
    try:
        path.write_text(val, encoding="utf-8")
    except Exception:
        pass
    return val


app = Flask(__name__)
app.secret_key = _persisted_secret_key(CFG)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    JSON_SORT_KEYS=False,
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,
)

# ============================================================
#  DATABASE
# ============================================================
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    is_active INTEGER NOT NULL DEFAULT 1,
    approved INTEGER NOT NULL DEFAULT 1,
    base_limit INTEGER,
    bonus_credits INTEGER NOT NULL DEFAULT 0,
    generated_total INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_login TEXT
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    uid TEXT NOT NULL,
    account_id TEXT,
    game_uid TEXT,
    nickname TEXT,
    level INTEGER NOT NULL DEFAULT 1,
    region TEXT,
    activated INTEGER NOT NULL DEFAULT 0,
    password TEXT,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(user_id, uid)
);
CREATE INDEX IF NOT EXISTS idx_accounts_user ON accounts(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_accounts_region ON accounts(user_id, region);

CREATE TABLE IF NOT EXISTS coupons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
    credits INTEGER NOT NULL,
    max_uses INTEGER NOT NULL DEFAULT 1,
    used_count INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT '',
    expires_at TEXT,
    created_by INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS redemptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    coupon_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    credits INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(coupon_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_redemptions_user ON redemptions(user_id, id DESC);
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db_connect():
    conn = sqlite3.connect(str(DB_PATH), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 20000")
    return conn


@contextmanager
def get_db():
    conn = db_connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_user_columns(conn):
    """Purane DB me naye columns add karo (migration, idempotent)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "approved" not in cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN approved INTEGER NOT NULL DEFAULT 1")
    # Purane users (approved IS NULL ho to 1 maan lo) — sab approved rakho
    conn.execute("UPDATE users SET approved=1 WHERE approved IS NULL")


def init_db():
    conn = sqlite3.connect(str(DB_PATH), timeout=20)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        _ensure_user_columns(conn)
        admin = conn.execute(
            "SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1"
        ).fetchone()
        created = False
        if not admin:
            username = str(CFG.get("admin_user") or "admin").strip()[:20]
            password = str(CFG.get("admin_pass") or "")
            if not password:
                password = "KAZU-" + secrets.token_urlsafe(9)
                CFG["admin_pass"] = password
            existing = conn.execute(
                "SELECT id FROM users WHERE username = ? COLLATE NOCASE",
                (username,)).fetchone()
            if existing:
                conn.execute(
                    "UPDATE users SET role='admin', password_hash=?, is_active=1 "
                    "WHERE id=?",
                    (generate_password_hash(password), existing["id"]))
            else:
                conn.execute(
                    "INSERT INTO users(username, password_hash, role, is_active, "
                    "base_limit, bonus_credits, generated_total, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (username, generate_password_hash(password), "admin", 1,
                     None, 0, 0, now_iso()))
            created = True
        conn.commit()
        return created
    finally:
        conn.close()


ADMIN_CREATED = init_db()

# ============================================================
#  HELPERS
# ============================================================
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
COUPON_RE = re.compile(r"^[A-Z0-9_-]{4,32}$")
PREFIX_RE = re.compile(r"[^A-Za-z0-9_]")


def as_int(value, default=0, lo=None, hi=None):
    try:
        out = int(value)
    except Exception:
        out = default
    if lo is not None:
        out = max(lo, out)
    if hi is not None:
        out = min(hi, out)
    return out


def as_float(value, default=0.0, lo=None, hi=None):
    try:
        out = float(value)
    except Exception:
        out = default
    if lo is not None:
        out = max(lo, out)
    if hi is not None:
        out = min(hi, out)
    return out


def quota_for_row(row):
    if row is None:
        return 0
    if row["role"] == "admin":
        return None
    base = row["base_limit"] if row["base_limit"] is not None else DEFAULT_LIMIT
    return max(0, int(base) + int(row["bonus_credits"] or 0))


def quota_for_user(user_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT role, base_limit, bonus_credits, generated_total "
            "FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        return {"limit": 0, "used": 0, "remaining": 0, "unlimited": False}
    limit = quota_for_row(row)
    if limit is None:
        return {"limit": None, "used": int(row["generated_total"]),
                "remaining": None, "unlimited": True}
    return {"limit": limit, "used": int(row["generated_total"]),
            "remaining": max(0, limit - int(row["generated_total"])),
            "unlimited": False}


def user_json(row, extra=None):
    limit = quota_for_row(row)
    data = {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "is_active": bool(row["is_active"]),
        "approved": bool(row["approved"]) if "approved" in row.keys() else True,
        "pending": not (bool(row["approved"]) if "approved" in row.keys() else True),
        "created_at": row["created_at"],
        "last_login": row["last_login"],
        "limit": limit,
        "base_limit": (int(row["base_limit"]) if row["base_limit"] is not None else None),
        "base_effective": (None if row["role"] == "admin"
                            else int(row["base_limit"] if row["base_limit"] is not None
                                     else DEFAULT_LIMIT)),
        "bonus_credits": int(row["bonus_credits"] or 0),
        "generated_total": int(row["generated_total"] or 0),
        "remaining": (None if limit is None
                      else max(0, limit - int(row["generated_total"] or 0))),
        "unlimited": limit is None,
    }
    if extra:
        data.update(extra)
    return data


def clean_account_payload(payload):
    return {k: v for k, v in (payload or {}).items() if not str(k).startswith("_")}


def public_account(row):
    return {
        "id": row["id"],
        "uid": row["uid"],
        "account_id": (str(row["account_id"] or "")
                       if "account_id" in row.keys() else ""),
        "nickname": row["nickname"],
        "level": int(row["level"] or 1),
        "region": row["region"],
        "activated": bool(row["activated"]),
        "created_at": row["created_at"],
    }


def parse_dt(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def coupon_status(row):
    if not row["active"]:
        return "disabled"
    if row["used_count"] >= row["max_uses"]:
        return "used_up"
    exp = parse_dt(row["expires_at"])
    if exp and exp < datetime.now(timezone.utc):
        return "expired"
    return "active"


def gen_coupon_code():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    parts = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(2)]
    return "MIDX-" + "-".join(parts)


# ============================================================
#  AUTH
# ============================================================
LOGIN_FAILS = {}
LOGIN_FAILS_LOCK = threading.Lock()
LOGIN_WINDOW = 300
LOGIN_MAX_FAILS = 8


def client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or "?"


def login_blocked(key):
    with LOGIN_FAILS_LOCK:
        item = LOGIN_FAILS.get(key)
        if not item:
            return 0
        count, until = item
        left = until - time.time()
        if left <= 0:
            LOGIN_FAILS.pop(key, None)
            return 0
        if count >= LOGIN_MAX_FAILS:
            return int(left)
    return 0


def login_failed(key):
    with LOGIN_FAILS_LOCK:
        count, until = LOGIN_FAILS.get(key, (0, 0))
        now = time.time()
        if until <= now:
            count, until = 0, now + LOGIN_WINDOW
        LOGIN_FAILS[key] = (count + 1, until)


def login_ok(key):
    with LOGIN_FAILS_LOCK:
        LOGIN_FAILS.pop(key, None)


@app.before_request
def load_current_user():
    g.user = None
    uid = session.get("uid")
    if not uid:
        return
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if row and row["is_active"]:
            g.user = row
        else:
            session.clear()
    except Exception:
        g.user = None


def api_unauthorized():
    return jsonify({"error": "Login required", "code": "AUTH"}), 401


def login_required(fn):
    from functools import wraps

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not g.user:
            if request.path.startswith("/api/"):
                return api_unauthorized()
            return redirect(url_for("login_page", next=request.path))
        return fn(*args, **kwargs)
    return wrapper


def admin_required(fn):
    from functools import wraps

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not g.user:
            if request.path.startswith("/api/"):
                return api_unauthorized()
            return redirect(url_for("login_page", next=request.path))
        if g.user["role"] != "admin":
            if request.path.startswith("/api/"):
                return jsonify({"error": "Admin access required"}), 403
            return redirect(url_for("dashboard_page"))
        return fn(*args, **kwargs)
    return wrapper


# ============================================================
#  JOBS / SSE
# ============================================================
JOBS = {}
JOBS_LOCK = threading.Lock()


class Job:
    def __init__(self, user_id, cfg):
        self.id = uuid.uuid4().hex[:12]
        self.user_id = user_id
        self.cfg = cfg
        self.running = True
        self.created_at = time.time()
        self.finished_at = None
        self.stop_event = threading.Event()
        self.generator = None
        self.stats = {
            "saved": 0, "activated": 0, "skipped": 0, "failed": 0,
            "total": cfg["total"], "region": cfg["region"],
            "elapsed": 0, "rate": 0,
        }
        self.lock = threading.Lock()
        self.subscribers = set()
        self.history = deque(maxlen=600)
        self.last_state_emit = 0.0
        self.seq = 0
        self.last_event_ts = time.time()
        self.runner_thread = None

    def log_event(self, message, level="info"):
        self.publish({
            "type": "log", "level": level, "message": str(message),
            "ts": datetime.now().strftime("%H:%M:%S"),
        })

    def publish(self, event):
        with self.lock:
            self.seq += 1
            self.last_event_ts = time.time()
            event = dict(event)
            event["seq"] = self.seq
            self.history.append(event)
            subs = list(self.subscribers)
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass

    def subscribe(self):
        q = queue.Queue(maxsize=800)
        with self.lock:
            replay = list(self.history)[-150:]
            self.subscribers.add(q)
        return q, replay

    def unsubscribe(self, q):
        with self.lock:
            self.subscribers.discard(q)


def sse(event):
    return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"


# Zombie job detection: thread mar chuka ho ya 4 min se koi event/progress
# na aaye to job ko finished maan lo, warna naya job hamesha 409 deta hai.
JOB_STALE_SECONDS = 240


def job_effective_running(job):
    if job is None or not job.running:
        return False
    th = getattr(job, "runner_thread", None)
    if th is not None and not th.is_alive():
        return False
    last = getattr(job, "last_event_ts", 0) or 0
    if last and (time.time() - last) > JOB_STALE_SECONDS:
        return False
    return True


def _clear_stale_job(job):
    """Zombie job ko finished mark karo (naya start ho sake)."""
    if job is None:
        return False
    if job_effective_running(job):
        return False
    job.running = False
    job.finished_at = job.finished_at or time.time()
    try:
        job.log_event("Stale job auto-cleared (no progress) — naya job allowed", "warn")
    except Exception:
        pass
    return True


def user_dir(user_id):
    path = USERS_DIR / str(user_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


# ============================================================
#  GLOBAL RARE UID VAULT (admin collection — all users)
# ============================================================
_GLOBAL_RARE_LOCK = threading.RLock()


def global_rare_folder():
    folder = DATA_DIR / "rare"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _global_rare_paths():
    folder = global_rare_folder()
    return folder / "rare_ids.json", folder / "rare_accounts.json"


def record_global_rare(account, user_id, match=None):
    """Add a rare-UID account to the admin-wide vault (all users)."""
    if not isinstance(account, dict):
        return False
    match = match or rare_uid_match(account)
    uid = str(account.get("uid") or "").strip()
    if not match or not uid:
        return False

    with _GLOBAL_RARE_LOCK:
        ids_path, accounts_path = _global_rare_paths()
        row = None
        try:
            with get_db() as conn:
                row = conn.execute(
                    "SELECT username FROM users WHERE id=?", (user_id,)
                ).fetchone()
        except Exception:
            pass
        username = row["username"] if row else ""

        ids = [str(x) for x in _read_json_list(ids_path)]
        if uid not in ids:
            ids.append(uid)
        records = [x for x in _read_json_list(accounts_path)
                   if isinstance(x, dict)]
        rec = dict(account)
        rec["rare_match"] = dict(match)
        rec["rare_saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rec["owner_id"] = user_id
        rec["owner_username"] = username
        for i, old in enumerate(records):
            if str(old.get("uid")) == uid:
                records[i] = rec
                break
        else:
            records.append(rec)

        _atomic_json_write_if_changed(ids_path, ids)
        _atomic_json_write_if_changed(accounts_path, records)
        return True


def remove_global_rare_uid(uid):
    uid = str(uid or "")
    if not uid:
        return
    with _GLOBAL_RARE_LOCK:
        ids_path, accounts_path = _global_rare_paths()
        ids = [str(x) for x in _read_json_list(ids_path)]
        kept_ids = [x for x in ids if x != uid]
        records = [x for x in _read_json_list(accounts_path)
                   if isinstance(x, dict)]
        kept_records = [x for x in records if str(x.get("uid")) != uid]
        _atomic_json_write_if_changed(ids_path, kept_ids)
        _atomic_json_write_if_changed(accounts_path, kept_records)


def remove_user_from_global_rare(user_id):
    user_id = str(user_id or "")
    if not user_id:
        return
    with _GLOBAL_RARE_LOCK:
        ids_path, accounts_path = _global_rare_paths()
        records = [x for x in _read_json_list(accounts_path)
                   if isinstance(x, dict)]
        kept_records = [
            x for x in records
            if str(x.get("owner_id")) != user_id
        ]
        kept_uids = {str(x.get("uid")) for x in kept_records}
        ids = [str(x) for x in _read_json_list(ids_path)
               if str(x) in kept_uids]
        _atomic_json_write_if_changed(ids_path, ids)
        _atomic_json_write_if_changed(accounts_path, kept_records)


def rebuild_all_rare_vaults():
    """Rebuild per-user + global rare vaults from activated shards on disk."""
    with get_db() as conn:
        users = conn.execute(
            "SELECT id, username FROM users ORDER BY id").fetchall()

    total = 0
    global_records, global_ids, seen = [], [], set()
    for row in users:
        user_id = row["id"]
        username = row["username"]
        folder = USERS_DIR / str(user_id)
        if not folder.exists():
            continue
        try:
            store = AccountStore(str(folder))
            total += store.rebuild_rare_vault()
            for acc in _read_json_list(folder / "rare_accounts.json"):
                if not isinstance(acc, dict) or not acc.get("uid"):
                    continue
                uid = str(acc["uid"])
                if uid in seen:
                    continue
                seen.add(uid)
                rec = dict(acc)
                rec["owner_id"] = user_id
                rec["owner_username"] = username
                global_records.append(rec)
                global_ids.append(uid)
        except Exception:
            continue

    ids_path, accounts_path = _global_rare_paths()
    _atomic_json_write_if_changed(ids_path, global_ids)
    _atomic_json_write_if_changed(accounts_path, global_records)
    return {"users": len(users), "rare": total, "global": len(global_records)}


def remove_account_from_disk(user_id, uid, region):
    """Remove UID from shards + master `all_ids` + non-activated/rare vaults."""
    folder = user_dir(user_id)
    region = (region or 'IND').upper()
    uid = str(uid or "")
    legacy = folder / f"account_{region}.json"
    shards = sorted(
        p for p in folder.glob(f"account_{region}_*.json")
        if p.stem.rsplit("_", 1)[-1].isdigit()
    )
    for path in [legacy] + shards:
        if not path.exists():
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                continue
            kept = [a for a in data if str(a.get("uid")) != str(uid)]
            if len(kept) == len(data):
                continue
            if kept:
                tmp = path.with_name(path.stem + ".tmp")
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(kept, f, indent=2, ensure_ascii=False)
                os.replace(tmp, path)
            else:
                os.remove(path)
        except Exception:
            pass
    try:
        ledger = AccountStore(str(folder))
        ledger._remove_all_id(uid)
        ledger._remove_from_non_activated(uid)
        ledger._remove_from_rare(uid)
    except Exception:
        pass
    try:
        remove_global_rare_uid(uid)
    except Exception:
        pass


def purge_account(user_id, uid, region):
    """Remove an account from disk and from a running job's cache.

    Deleting is allowed while generation is running, so take the generator's
    store lock to avoid racing with its atomic JSON writes.
    """
    job = JOBS.get(user_id)
    store = getattr(getattr(job, "generator", None), "store", None)
    if store is not None:
        with store.lock:
            remove_account_from_disk(user_id, uid, region)
            store.forget(region, uid)
    else:
        remove_account_from_disk(user_id, uid, region)


def clean_proxy_line(line):
    """Normalize one proxy line; returns None when invalid."""
    line = str(line or "").strip()
    if not line or line.startswith("#"):
        return None
    if "://" in line:
        scheme = line.split("://", 1)[0].lower()
        if scheme not in ("http", "https", "socks4", "socks5"):
            return None
        return line
    match = PROXY_LINE_RE.match(line)
    if not match:
        return None
    scheme, host, port = match.groups()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return None
    if not (1 <= int(port) <= 65535):
        return None
    return f"{scheme or 'http'}://{host}:{port}"


BANNED_PROXIES_PATH = BASE_DIR / "banned_proxies.json"
_BANNED_LOCK = threading.Lock()
_BANNED_CACHE = {"sig": None, "set": set()}
PROXY_BAN_ENABLED = os.environ.get("PROXY_BAN", "1").strip().lower() not in ("0", "false", "no", "off")


def _ban_sig():
    try:
        st = BANNED_PROXIES_PATH.stat()
        return (st.st_mtime_ns, st.st_size)
    except Exception:
        return None


def load_banned_proxies():
    """Har baar file se taaza banned set (mtime cache ke saath)."""
    if not PROXY_BAN_ENABLED:
        return set()
    sig = _ban_sig()
    with _BANNED_LOCK:
        if _BANNED_CACHE["sig"] == sig:
            return set(_BANNED_CACHE["set"])
        banned = set()
        try:
            if BANNED_PROXIES_PATH.exists():
                data = json.loads(BANNED_PROXIES_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    raw = data.get("banned") or []
                elif isinstance(data, list):
                    raw = data
                else:
                    raw = []
                for item in raw:
                    proxy = clean_proxy_line(item)
                    if proxy:
                        banned.add(proxy)
        except Exception:
            banned = set()
        _BANNED_CACHE["sig"] = sig
        _BANNED_CACHE["set"] = set(banned)
        return banned


def is_proxy_banned(proxy):
    if not proxy or not PROXY_BAN_ENABLED:
        return False
    return proxy in load_banned_proxies()


def ban_proxy(proxy, reason="429"):
    """Proxy ko PERMANENT ban karo — file me likho, kabhi dobara use nahi hoga."""
    if not proxy or not PROXY_BAN_ENABLED:
        return False
    proxy = clean_proxy_line(proxy)
    if not proxy:
        return False
    with _BANNED_LOCK:
        banned = _load_banned_locked()
        if proxy in banned:
            return False
        banned.add(proxy)
        try:
            payload = {
                "banned": sorted(banned),
                "count": len(banned),
                "updated_at": datetime.now().isoformat(timespec="seconds"),
                "last_banned": proxy,
                "last_reason": str(reason)[:60],
            }
            tmp = BANNED_PROXIES_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, BANNED_PROXIES_PATH)
        except Exception:
            return False
        _BANNED_CACHE["sig"] = _ban_sig()
        _BANNED_CACHE["set"] = set(banned)
    return True


def _load_banned_locked():
    banned = set()
    try:
        if BANNED_PROXIES_PATH.exists():
            data = json.loads(BANNED_PROXIES_PATH.read_text(encoding="utf-8"))
            raw = data.get("banned") if isinstance(data, dict) else data
            for item in (raw or []):
                proxy = clean_proxy_line(item)
                if proxy:
                    banned.add(proxy)
    except Exception:
        banned = set()
    return banned


def pick_fresh_proxy(pool):
    """Pool se ek NON-banned proxy randomly do. Sab banned ho to None."""
    if not pool:
        return None
    banned = load_banned_proxies()
    fresh = [p for p in pool if p not in banned]
    if not fresh:
        return None
    return random.choice(fresh)


def filter_banned(proxies):
    """List se banned proxies hata do (fresh-only pool)."""
    if not proxies or not PROXY_BAN_ENABLED:
        return list(proxies or [])
    banned = load_banned_proxies()
    return [p for p in proxies if p not in banned]


def load_proxy_file(limit=50):
    if not PROXIES_PATH.exists():
        return []
    # Banned set EK BAAR load karo — pehle har line par is_proxy_banned()
    # call hota tha (1600 lines × 1000-entry set copy = extreme CPU).
    banned = load_banned_proxies() if PROXY_BAN_ENABLED else set()
    proxies = []
    seen = set()
    try:
        for line in PROXIES_PATH.read_text(encoding="utf-8").splitlines():
            proxy = clean_proxy_line(line)
            if proxy and proxy not in seen and proxy not in banned:
                seen.add(proxy)
                proxies.append(proxy)
            if len(proxies) >= limit:
                break
    except Exception:
        return []
    return proxies


def load_region_proxy_files(limit=20):
    """Load all per-server pools from one proxies_regions.json file."""
    pools = {}
    if not REGION_PROXIES_PATH.exists():
        return pools
    try:
        data = json.loads(REGION_PROXIES_PATH.read_text(encoding="utf-8"))
    except Exception:
        return pools
    if not isinstance(data, dict):
        return pools
    for code, items in data.items():
        code = str(code).upper()
        if code not in REGION_CODES:
            continue
        clean_items = []
        banned = load_banned_proxies()
        for item in (items or []):
            proxy = clean_proxy_line(item)
            if proxy and proxy not in clean_items and proxy not in banned:
                clean_items.append(proxy)
            if len(clean_items) >= limit:
                break
        if clean_items:
            pools[code] = clean_items
    return pools


# Country -> Free Fire server, used to label freshly fetched proxies.
PROXY_COUNTRY_TO_REGION = dict(core.COUNTRY_TO_FF_REGION)
PROXY_COUNTRY_TO_REGION.update({
    "GB": "EUROPE", "DE": "EUROPE", "FR": "EUROPE", "IT": "EUROPE",
    "ES": "EUROPE", "NL": "EUROPE", "PL": "EUROPE", "SE": "EUROPE",
    "NO": "EUROPE", "FI": "EUROPE", "DK": "EUROPE", "BE": "EUROPE",
    "CH": "EUROPE", "AT": "EUROPE", "PT": "EUROPE", "IE": "EUROPE",
    "CZ": "EUROPE", "RO": "EUROPE", "GR": "EUROPE", "HU": "EUROPE",
    "BG": "EUROPE", "SK": "EUROPE", "HR": "EUROPE", "RS": "EUROPE",
    "AE": "ME", "SA": "ME", "EG": "ME", "JO": "ME", "KW": "ME",
    "QA": "ME", "OM": "ME", "BH": "ME", "IQ": "ME", "LB": "ME",
})


def _proxy_host(proxy):
    try:
        return proxy.split("://", 1)[-1].split("@")[-1].split(":")[0]
    except Exception:
        return ""


def label_proxies_by_country(proxies):
    """Return {proxy: country_code} using ip-api's batch endpoint."""
    hosts = {}
    for proxy in proxies:
        host = _proxy_host(proxy)
        if host:
            hosts[proxy] = host
    unique = list(dict.fromkeys(hosts.values()))
    countries = {}
    for start in range(0, len(unique), 100):
        chunk = unique[start:start + 100]
        try:
            resp = requests.post(
                "http://ip-api.com/batch?fields=status,countryCode,query",
                json=chunk, timeout=12)
            if resp.status_code != 200:
                continue
            for row in resp.json():
                if row.get("status") == "success":
                    countries[row.get("query")] = str(
                        row.get("countryCode") or "").upper()
        except Exception:
            continue
    return {p: countries.get(h, "") for p, h in hosts.items()}


def save_region_proxy_files(proxies):
    """Group verified proxies into one proxies_regions.json file."""
    proxies = filter_banned(proxies)
    labels = label_proxies_by_country(proxies)
    groups = {}
    for proxy, country in labels.items():
        region = PROXY_COUNTRY_TO_REGION.get(country)
        if region:
            groups.setdefault(region, []).append(proxy)
    if not groups:
        return {}
    existing = {}
    if REGION_PROXIES_PATH.exists():
        try:
            data = json.loads(REGION_PROXIES_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                existing = {str(k).upper(): list(v or [])
                            for k, v in data.items()}
        except Exception:
            existing = {}
    counts = {}
    for region, items in groups.items():
        merged = list(dict.fromkeys(list(items) + existing.get(region, [])))[:40]
        existing[region] = merged
        counts[region] = len(merged)
    try:
        tmp = REGION_PROXIES_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(existing, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
        os.replace(tmp, REGION_PROXIES_PATH)
    except Exception:
        return {}
    return counts


def save_proxy_file(proxies):
    """MERGE karke save karo — purane verified proxies kabhi na kho jayein.

    Pehle ye file ko overwrite karti thi, isliye har fetch cycle ke baad
    pool chhota ho jata tha aur generation slow. Ab naye pehle, purane
    peeche, banned hata kar, max 1600 entries.
    """
    proxies = filter_banned(proxies)
    existing = []
    try:
        if PROXIES_PATH.exists():
            for line in PROXIES_PATH.read_text(encoding="utf-8").splitlines():
                p = clean_proxy_line(line)
                if p:
                    existing.append(p)
    except Exception:
        existing = []
    merged = list(dict.fromkeys(list(proxies) + existing))[:1600]
    try:
        tmp = PROXIES_PATH.with_suffix(".tmp")
        tmp.write_text("\n".join(merged) + "\n", encoding="utf-8")
        os.replace(tmp, PROXIES_PATH)
        return True
    except Exception:
        return False


def _proxy_source_lines(text):
    """Extract (proxy_line, is_bd) pairs from text, HTML table or JSON."""
    out = []
    stripped = text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            rows = json.loads(text).get("data") or []
        except Exception:
            rows = []
        for row in rows:
            try:
                out.append((f"{row.get('ip')}:{row.get('port')}",
                            str(row.get("country") or "").upper() == "BD"))
            except Exception:
                continue
        return out
    for match in GARENA_HTML_ROW_RE.finditer(text):
        out.append((f"{match.group(1)}:{match.group(2)}", False))
    if out:
        return out
    for line in text.splitlines():
        if "<" in line and ">" in line:
            continue
        out.append((line, False))
    return out


def fetch_public_proxies(max_check=500, max_keep=50):
    """Fetch free proxy lists, keep only proxies that really reach Garena BD.

    A proxy must reproduce the real Garena answers (login 503 page + OAuth
    405 JSON). This rejects dead proxies and fake proxies that return their
    own 200 page for every URL.
    """
    urls = list(dict.fromkeys(PROXY_SOURCES))
    bd_n = len(PROXY_SOURCES_BD)
    india_n = len(PROXY_SOURCES_INDIA)
    fresh_n = len(PROXY_SOURCES_FRESH)
    preferred, fresh, others = set(), set(), set()

    def fetch_source(url):
        # 10 min cache: har cycle same bade repos dobara download na ho
        # (proxy load fast hota hai).
        with _SRC_CACHE_LOCK:
            hit = _SRC_CACHE.get(url)
            if hit and time.time() - hit[1] < _SRC_CACHE_TTL:
                return hit[0]
        text = ""
        try:
            resp = requests.get(url, timeout=12, verify=False, stream=True,
                                headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code == 200:
                # Badi files (MADEVAL/GFPCom/multilakh) — sirf pehla ~2MB lo,
                # poori list download karke fetch hang nahi hoga.
                chunks, total = [], 0
                for chunk in resp.iter_content(65536):
                    if not chunk:
                        continue
                    chunks.append(chunk)
                    total += len(chunk)
                    if total >= 2_000_000:
                        break
                text = b"".join(chunks).decode("utf-8", "ignore")
        except Exception:
            text = ""
        if text:
            with _SRC_CACHE_LOCK:
                _SRC_CACHE[url] = (text, time.time())
        return text

    with ThreadPoolExecutor(max_workers=32) as pool:
        texts = list(pool.map(fetch_source, urls))
    for idx, text in enumerate(texts):
        if not text:
            continue
        if idx < bd_n + india_n:
            bucket = preferred
        elif idx < bd_n + india_n + fresh_n:
            bucket = fresh
        else:
            bucket = others
        for raw, is_bd in _proxy_source_lines(text):
            # Bare IP:port wali SOCKS files me scheme URL se lagao —
            # warna socks proxy http:// ban jayega aur check fail hoga.
            if "://" not in str(raw):
                _u = urls[idx].lower()
                if "socks5" in _u:
                    raw = "socks5://" + str(raw).strip()
                elif "socks4" in _u:
                    raw = "socks4://" + str(raw).strip()
            proxy = clean_proxy_line(raw)
            if proxy:
                (preferred if is_bd else bucket).add(proxy)

    # GeoNode freshly-checked API (band hai - user ke sources hi use hote hain).
    geo_urls = [GEONODE_API.format(page=p) for p in (1, 2)] if GEONODE_API else []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for text in pool.map(fetch_source, geo_urls):
            if not text:
                continue
            for raw, is_bd in _proxy_source_lines(text):
                proxy = clean_proxy_line(raw)
                if proxy:
                    (preferred if is_bd else fresh).add(proxy)

    preferred_list = list(preferred)
    fresh_list = list(fresh - preferred)
    other_list = list(others - preferred - fresh)
    # Saare pools mila kar shuffle — bade repos (MADEVAL/GFPCom wagera)
    # ko bhi candidate slice me fair chance mile, sirf BD/India na bharein.
    candidates_all = preferred_list + fresh_list + other_list
    random.shuffle(candidates_all)
    candidates = candidates_all[:max_check]
    if not candidates:
        return []

    def check(proxy):
        # STRICT: sirf asli Garena 405 JSON. Pehle login 503 page bhi
        # accept hota tha — fake proxies usse pass ho kar pool kharab
        # kar rahe the (JSONDecodeError failures).
        return proxy if proxy_garena_check(proxy, timeout=5.0) is not None else None

    working = []

    # PHASE 1: sasta TCP filter (300 parallel, 1.2s) — 80-90% dead proxies
    # yahan hi hat jate hain, Garena check sirf alive par hota hai.
    def tcp_alive(proxy):
        host, port = _proxy_endpoint(proxy)
        if not host or not port:
            return None
        try:
            with socket.create_connection((host, port), timeout=1.0):
                return proxy
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=24) as pool:
        alive = [p for p in pool.map(tcp_alive, candidates) if p]
    if not alive:
        return []
    # Bahut bade alive set par HTTP phase me time na jaye.
    alive = alive[:2400]

    # PHASE 2: Garena fingerprint check sirf TCP-alive proxies par.
    # as_completed + cancel: max_keep milte hi bache candidates chhod do
    # (pehle poore alive set ka wait hota tha, fetch 2-3 min leta tha).
    with ThreadPoolExecutor(max_workers=24) as pool:
        futs = {pool.submit(check, p): p for p in alive}
        for fut in as_completed(futs):
            try:
                result = fut.result()
            except Exception:
                result = None
            if result and result not in working:
                working.append(result)
                if len(working) >= max_keep:
                    for f in futs:
                        if not f.done():
                            f.cancel()
                    break
    if working:
        save_proxy_file(working)
        try:
            save_region_proxy_files(working)
        except Exception:
            pass
    return working


# Har 10 second naya working-proxy fetch (env AUTO_PROXY=0 par band).
AUTO_PROXY_INTERVAL = 10
AUTO_PROXY_ENABLED = os.environ.get("AUTO_PROXY", "0").strip().lower() not in ("0", "false", "no", "off")


def _any_job_running():
    try:
        with JOBS_LOCK:
            return any(j.running for j in JOBS.values())
    except Exception:
        return False


# ============================================================
#  BATCH-40 PROXY MANAGER
#  Backend hamesha 40 working proxies ready rakhta hai.
#  Active 40 ban/khatam hote hi reserve 40 active ho jata hai,
#  aur peeche GitHub/public sources se naye 40 fetch ho jate hain.
# ============================================================
PROXY_BATCH_SIZE = 200
# Saare jobs milkar max itne accounts parallel (fair sharing + no overload).
_GLOBAL_ACCOUNT_CAP = 200
_GLOBAL_WORK_LOCK = threading.Lock()
_GLOBAL_WORK_ACTIVE = 0
_PROXY_BATCH_LOCK = threading.Lock()
_PROXY_REFILL_ACTIVE = False
_PROXY_BATCH_LAST_TOPUP = 0.0
_SEED_CACHE = {"ts": 0.0, "items": []}


def _global_worker_acquire():
    """Dynamic global limit: working proxies ka ~70% accounts parallel.

    Har account 3 stages me 3 proxy picks karta hai aur pick 12s cooldown
    rakhta hai, isliye N proxies ≈ 0.7N concurrent accounts handle karte
    hain. Max 120. Isse users ke jobs fair share karte hain aur 429 storm
    bhi nahi hota.
    """
    global _GLOBAL_WORK_ACTIVE
    while True:
        st = proxy_batch_status(timeout=0.2)
        pool = (st.get("active") or 0) + (st.get("reserve") or 0)
        cap = max(8, min(_GLOBAL_ACCOUNT_CAP, int(pool * 1.15)))
        with _GLOBAL_WORK_LOCK:
            if _GLOBAL_WORK_ACTIVE < cap:
                _GLOBAL_WORK_ACTIVE += 1
                return True
        time.sleep(0.3)


def _global_worker_release():
    global _GLOBAL_WORK_ACTIVE
    with _GLOBAL_WORK_LOCK:
        _GLOBAL_WORK_ACTIVE = max(0, _GLOBAL_WORK_ACTIVE - 1)
_PROXY_FETCH_LOCK = threading.Lock()
_PROXY_BATCH = {"active": [], "reserve": []}
_PROXY_RR = 0  # round-robin: har baar DUSRA proxy


def _proxy_batch_seed_from_files_locked():
    # 10s cache: pool low hone par har pick par 1600-line file + banned
    # JSON dobara padhna CPU kha raha tha.
    now = time.time()
    if now - _SEED_CACHE["ts"] < 10.0:
        return list(_SEED_CACHE["items"])
    banned = load_banned_proxies()
    seen = set()
    out = []
    try:
        for p in load_proxy_file(limit=1600):
            if p not in banned and p not in seen:
                seen.add(p); out.append(p)
    except Exception:
        pass
    try:
        pools = load_region_proxy_files(limit=60)
        for _code, items in pools.items():
            for p in items:
                if p not in banned and p not in seen:
                    seen.add(p); out.append(p)
    except Exception:
        pass
    random.shuffle(out)
    out = out[:150]
    _SEED_CACHE["ts"] = now
    _SEED_CACHE["items"] = list(out)
    return out


def _proxy_batch_fetch_locked(min_proxies=0):
    """GitHub sources se verified-working proxies fetch karo.

    min_proxies = user-selected threads. Kam se kam PROXY_BATCH_SIZE, ya
    user threads (max 200), ki target batch bharne ki koshish hoti hai.
    Failed checks kabhi verified list me padded nahi hote.
    """
    banned = load_banned_proxies()
    target = max(PROXY_BATCH_SIZE, int(min_proxies or 0))
    target = max(8, min(200, target))
    found = fetch_public_proxies(
        max_check=max(14000, target * 50),
        max_keep=max(220, target))
    fresh = [p for p in (found or []) if p not in banned]
    if fresh:
        try:
            # Verified-only harvest ko file pool me bhi merge karo; insufficient
            # results unchecked proxies se pad nahi kiye jate.
            save_proxy_file(fresh)
        except Exception:
            pass
    return fresh


def _proxy_keep_score(proxy):
    """Sort key: verified + usable proxies ko poisoned/unchecked par prefer karo."""
    if proxy_recently_bad(proxy):
        return 0
    now = time.time()
    with _PROXY_HEALTH_LOCK:
        h = _PROXY_HEALTH.get(proxy, {})
        verified = bool(h.get("ok")) and now - float(h.get("ts") or 0.0) < _PROXY_HEALTH_TTL
    return 3 if verified else 1


def _proxy_batch_ensure_locked():
    """Sirf memory state theek karo — BHAARI fetch kabhi lock ke andar nahi
    (warna /api/start aur /api/proxies hang ho jate hain).

    Unchecked poisoned file proxies kisi verified GitHub reserve me pad
    nahi hote. Verified reserve ko active full-poisoned pool me merge karke
    kam score wale proxies se jagah banao. File-pool fallback sirf tab hai
    jab active + reserve sach me khaali hain aur verified refill chal nahi.
    """
    global _PROXY_REFILL_ACTIVE
    b = _PROXY_BATCH
    if not b["active"]:
        if b["reserve"]:
            b["active"], b["reserve"] = b["reserve"][:], []
        elif not _PROXY_REFILL_ACTIVE:
            b["active"] = _proxy_batch_seed_from_files_locked()

    if b["reserve"]:
        incoming = list(dict.fromkeys(b["reserve"]))
        b["reserve"] = []
        merged = incoming + [p for p in b["active"] if p not in incoming]
        merged.sort(key=_proxy_keep_score, reverse=True)
        b["active"] = merged[:PROXY_BATCH_SIZE]
    elif len(b["active"]) > PROXY_BATCH_SIZE:
        b["active"].sort(key=_proxy_keep_score, reverse=True)
        b["active"] = b["active"][:PROXY_BATCH_SIZE]

    active_verified = sum(1 for p in b["active"] if _proxy_keep_score(p) == 3)
    _need_refill = (active_verified + len(b["reserve"]) < PROXY_BATCH_SIZE)
    if _need_refill and not _PROXY_REFILL_ACTIVE:
        _PROXY_REFILL_ACTIVE = True
        threading.Thread(
            target=_proxy_batch_refill_async,
            kwargs={"min_proxies": PROXY_BATCH_SIZE},
            daemon=True, name="proxy-batch-refill").start()


def _proxy_batch_refill_async(any_job=False, min_proxies=0):
    """Background thread body: verified-working proxies harvest karo.

    User-selected threads min target hai. Fresh proxies STRICT Garena check
    se verify hote hain; insufficient results poisoned file-pool se pad
    nahi hote. Sirf EK refill thread har waqt chalti hai.
    """
    global _PROXY_REFILL_ACTIVE
    acquired = False
    try:
        acquired = _PROXY_FETCH_LOCK.acquire(timeout=5)
        if not acquired:
            return
        with _PROXY_BATCH_LOCK:
            if _PROXY_BATCH["reserve"]:
                return
        try:
            fresh = _proxy_batch_fetch_locked(min_proxies=min_proxies)
        except Exception as e:
            print(f"[PROXY-BATCH] fetch fail: {e}", flush=True)
            return
        if not fresh:
            print("[PROXY-BATCH] koi verified proxy nahi mila is cycle me", flush=True)
            return
        target = max(PROXY_BATCH_SIZE, int(min_proxies or 0))
        target = max(8, min(200, target))
        with _PROXY_BATCH_LOCK:
            # Merge (replace nahi): har cycle ke verified proxies accumulate
            # hote hain — pehle 15 ki jagah agla cycle 1 laaye to pool khaali
            # nahi hota.
            existing = list(_PROXY_BATCH["reserve"])
            _PROXY_BATCH["reserve"] = list(
                dict.fromkeys(list(fresh) + existing))[:target]
            n = len(_PROXY_BATCH["reserve"])
        print(f"[PROXY-BATCH] GitHub verified ready: {n}/{target}; "
              f"no unchecked padding", flush=True)
    finally:
        if acquired:
            _PROXY_FETCH_LOCK.release()
        with _PROXY_BATCH_LOCK:
            _PROXY_REFILL_ACTIVE = False


def _start_proxy_refill(min_proxies=0, clear_bad=False, replace=False):
    """Start one verified GitHub refill.

    min_proxies = user-selected threads; actual pool target =
    max(PROXY_BATCH_SIZE, threads), capped at 200.
    replace=True clears currently loaded active/reserve proxies so poisoned
    free-proxy entries don't block verified replacements.
    clear_bad=True resets temporary health-bad cache, not permanently-banned.
    """
    global _PROXY_REFILL_ACTIVE
    target = max(PROXY_BATCH_SIZE, int(min_proxies or 0))
    target = max(8, min(200, target))
    with _PROXY_BATCH_LOCK:
        if _PROXY_REFILL_ACTIVE:
            return
        active_n = len(_PROXY_BATCH["active"])
        reserve_n = len(_PROXY_BATCH["reserve"])
        active_verified_n = sum(
            1 for p in _PROXY_BATCH["active"] if _proxy_keep_score(p) == 3)
        if (not replace and active_verified_n + reserve_n >= target and active_n):
            return
        if replace:
            _PROXY_BATCH["active"] = []
            _PROXY_BATCH["reserve"] = []
        if not _PROXY_BATCH["active"] and not _PROXY_BATCH["reserve"]:
            # Startup: file-pool se turant seed karo taaki dashboard/generation
            # ko pehle verified fetch (minutes) ka wait na karna pade. Fresh
            # GitHub-verified proxies background refill me merge hote rahenge.
            try:
                _PROXY_BATCH["active"] = _proxy_batch_seed_from_files_locked()
            except Exception:
                pass
        _PROXY_REFILL_ACTIVE = True
    if clear_bad:
        with _PROXY_HEALTH_LOCK:
            _PROXY_HEALTH.clear()
        with _PROXY_PICK_LOCK:
            _PROXY_LAST_PICK.clear()
    threading.Thread(target=_proxy_batch_refill_async,
                     kwargs={"min_proxies": target},
                     daemon=True, name="proxy-batch-refill").start()


_PROXY_BATCH_LAST_PRUNE = 0.0


def _proxy_batch_prune_locked(force=False):
    """Banned proxies ko batch se hamesha ke liye hata do (throttled)."""
    global _PROXY_BATCH_LAST_PRUNE
    now = time.time()
    if not force and now - _PROXY_BATCH_LAST_PRUNE < 2.0:
        return
    _PROXY_BATCH_LAST_PRUNE = now
    banned = load_banned_proxies()
    if not banned:
        return
    b = _PROXY_BATCH
    b["active"] = [p for p in b["active"] if p not in banned]
    b["reserve"] = [p for p in b["reserve"] if p not in banned]


def proxy_batch_snapshot(timeout=1.5):
    """Abhi ready proxies ki list — kabhi hang nahi hoga.
    Lock busy ho to turant file-pool fallback de do."""
    if not _PROXY_BATCH_LOCK.acquire(timeout=timeout):
        try:
            return filter_banned(load_proxy_file(limit=200))
        except Exception:
            return []
    try:
        _proxy_batch_prune_locked()
        _proxy_batch_ensure_locked()
        snap = list(_PROXY_BATCH["active"]) + list(_PROXY_BATCH["reserve"])
    finally:
        _PROXY_BATCH_LOCK.release()
    return filter_banned(snap)


def proxy_batch_status(timeout=0.3):
    if not _PROXY_BATCH_LOCK.acquire(timeout=timeout):
        return {"active": 0, "reserve": 0, "batch_size": PROXY_BATCH_SIZE, "busy": True}
    try:
        _proxy_batch_prune_locked()
        return {"active": len(_PROXY_BATCH["active"]),
                "reserve": len(_PROXY_BATCH["reserve"]),
                "batch_size": PROXY_BATCH_SIZE}
    finally:
        _PROXY_BATCH_LOCK.release()


def proxy_candidates(n=6):
    """Sabse kam recently-picked N proxies (mark kiye bina).

    Candidate collect karna proxy ko 'used' nahi karta — sirf jo actually
    chuna jata hai wahi 12s cooldown me jata hai.
    """
    active = []
    if _PROXY_BATCH_LOCK.acquire(timeout=2.0):
        try:
            _proxy_batch_prune_locked()
            _proxy_batch_ensure_locked()
            banned = load_banned_proxies()
            active = [p for p in _PROXY_BATCH["active"] if p not in banned]
        finally:
            _PROXY_BATCH_LOCK.release()
    if not active:
        return []
    active = [p for p in active if not proxy_recently_bad(p)]
    if not active:
        return []
    # VERIFIED-FIRST: kisi bhi cached-working proxy available ho to sirf
    # unhi ko return karo; unchecked proxies sirf khaali hone par fallback.
    now = time.time()
    with _PROXY_HEALTH_LOCK:
        verified = [p for p in active
                    if _PROXY_HEALTH.get(p, {}).get("ok")
                    and now - _PROXY_HEALTH.get(p, {}).get("ts", 0.0)
                    < _PROXY_HEALTH_TTL]
    if verified:
        active = verified
    with _PROXY_PICK_LOCK:
        active.sort(key=lambda p: _PROXY_LAST_PICK.get(p, 0.0))
    return active[:max(1, n)]


def _mark_proxy_picked(proxy):
    if not proxy:
        return
    with _PROXY_PICK_LOCK:
        _PROXY_LAST_PICK[proxy] = time.time()


def pick_batch_proxy(mark=True):
    """200-wale batch se ek fresh proxy do; batch khatam ho to reserve active karo.
    Sab khaali ho to file pool se fallback (kabhi None nahi jab tak pool hai)."""
    global _PROXY_REFILL_ACTIVE
    got = None
    if _PROXY_BATCH_LOCK.acquire(timeout=2.0):
        try:
            _proxy_batch_prune_locked()
            _proxy_batch_ensure_locked()
            banned = load_banned_proxies()
            active = [p for p in _PROXY_BATCH["active"] if p not in banned]
            if not active and _PROXY_BATCH["reserve"]:
                _PROXY_BATCH["active"], _PROXY_BATCH["reserve"] = _PROXY_BATCH["reserve"][:], []
                print("[PROXY-BATCH] reserve 40 ACTIVE ho gaya", flush=True)
                active = [p for p in _PROXY_BATCH["active"] if p not in banned]
            if (len(active) < PROXY_BATCH_SIZE and not _PROXY_BATCH["reserve"]
                    and not _PROXY_REFILL_ACTIVE):
                _PROXY_REFILL_ACTIVE = True
                threading.Thread(
                    target=_proxy_batch_refill_async,
                    kwargs={"min_proxies": PROXY_BATCH_SIZE},
                    daemon=True, name="proxy-batch-refill").start()
            if active:
                # Load-spread: 12s ke andar use hua proxy skip karo.
                global _PROXY_RR
                now_t = time.time()
                with _PROXY_PICK_LOCK:
                    if len(_PROXY_LAST_PICK) > 3000:
                        for k in [k for k, t in _PROXY_LAST_PICK.items()
                                  if now_t - t > 180]:
                            _PROXY_LAST_PICK.pop(k, None)
                    fresh = [p for p in active
                             if now_t - _PROXY_LAST_PICK.get(p, 0.0)
                             >= _PROXY_PICK_COOLDOWN]
                    if fresh:
                        _PROXY_RR += 1
                        got = fresh[_PROXY_RR % len(fresh)]
                    else:
                        got = min(active,
                                  key=lambda p: _PROXY_LAST_PICK.get(p, 0.0))
                    if mark:
                        _PROXY_LAST_PICK[got] = now_t
        finally:
            _PROXY_BATCH_LOCK.release()
    if got:
        return got
    # batch khaali / lock busy: file pool se seedhha fresh pick
    try:
        return pick_fresh_proxy(load_proxy_file(limit=200))
    except Exception:
        return None


def _auto_proxy_loop():
    """HAR 10 SECOND working proxies refresh karo — bilkul automatic.

    User ko "Auto-fetch" button manually dabane ki zaroorat nahi:
    - Server start hote hi pehla tick turant refill start karta hai
      (file-pool seed + background GitHub verified harvest).
    - Har 10s tick par pool target (200) se neeche ho to refill top-up
      hota hai; ek time par sirf EK refill thread chalti hai
      (_start_proxy_refill dedupe karta hai).
    - Synchronous fetch yahan NAHI hota (pehle first-cycle wala sync
      fetch loop ko minutes block karke refill thread se race karta tha).
    """
    first = True
    while AUTO_PROXY_ENABLED:
        try:
            st = proxy_batch_status()
            if st["active"] < PROXY_BATCH_SIZE or not st["reserve"]:
                _start_proxy_refill()
                if first:
                    print(f"[AUTO-PROXY] batch loop ON (active={st['active']} reserve={st['reserve']})", flush=True)
        except Exception as e:
            print(f"[AUTO-PROXY] loop fail: {e}", flush=True)
        first = False
        # 10 second ki cycle — socket wait taaki stop par jaldi nikle
        waited = 0.0
        while AUTO_PROXY_ENABLED and waited < AUTO_PROXY_INTERVAL:
            time.sleep(0.5)
            waited += 0.5


if AUTO_PROXY_ENABLED:
    threading.Thread(target=_auto_proxy_loop, daemon=True, name="auto-proxy").start()
    print("[AUTO-PROXY] har 10 second working-proxy refresh ON", flush=True)


# (Proxy-warmer hata diya: real register traffic hi
#  health cache feed karta hai; extra pre-checks speed kha rahe the.)


def insert_account_for_user(job, acc):
    """Insert account respecting quota. Returns (ok, summary|None, quota)."""
    uid = str(acc.get("uid") or "")
    if not uid:
        return False, None, quota_for_user(job.user_id)

    payload = clean_account_payload(acc)
    region = str(acc.get("region") or job.cfg["region"]).upper()
    nickname = acc.get("nickname") or acc.get("name") or ""
    level = as_int(acc.get("level"), 1, 1, 100)
    activated = 1 if acc.get("activated") else 0
    account_id = str(acc.get("account_id") or acc.get("game_uid") or "")
    password = str(acc.get("password") or "")

    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        user = conn.execute(
            "SELECT role, base_limit, bonus_credits, generated_total "
            "FROM users WHERE id=?", (job.user_id,)).fetchone()
        if not user:
            conn.rollback()
            return False, None, {"limit": 0, "used": 0, "remaining": 0,
                                 "unlimited": False}
        limit = quota_for_row(user)
        used = int(user["generated_total"] or 0)
        if limit is not None and used >= limit:
            conn.rollback()
            job.stop_event.set()
            job.log_event(
                "Account limit reached — stopping job. Redeem a coupon to add more.",
                "warn")
            return False, None, {"limit": limit, "used": used,
                                 "remaining": 0, "unlimited": False}

        cur = conn.execute(
            "INSERT OR IGNORE INTO accounts(user_id, uid, account_id, game_uid, "
            "nickname, level, region, activated, password, payload, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (job.user_id, uid, account_id, account_id, nickname, level,
             region, activated, password,
             json.dumps(payload, ensure_ascii=False), now_iso()))
        if cur.rowcount:
            conn.execute(
                "UPDATE users SET generated_total = generated_total + 1 "
                "WHERE id=?", (job.user_id,))
            used += 1
        conn.commit()
        if not cur.rowcount:
            return False, None, {"limit": limit, "used": used,
                                 "remaining": (None if limit is None
                                               else max(0, limit - used)),
                                 "unlimited": limit is None}
        summary = {
            "id": cur.lastrowid,
            "uid": uid,
            "nickname": nickname,
            "level": level,
            "region": region,
            "activated": bool(activated),
            "created_at": now_iso(),
        }
        quota = {
            "limit": limit,
            "used": used,
            "remaining": (None if limit is None else max(0, limit - used)),
            "unlimited": limit is None,
        }
        return True, summary, quota
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def run_job(job):
    user_id = job.user_id
    try:
        def on_log(message, level="info"):
            job.log_event(message, level)

        def on_state(stats):
            job.stats = dict(stats)
            now = time.time()
            if now - job.last_state_emit >= 0.45:
                job.last_state_emit = now
                job.publish({"type": "state", "stats": job.stats,
                             "ts": datetime.now().strftime("%H:%M:%S")})

        def on_account(acc):
            try:
                ok, summary, quota = insert_account_for_user(job, acc)
            except Exception as e:
                job.log_event(f"DB save failed for UID {acc.get('uid')}: {e}", "err")
                return
            if ok:
                try:
                    record_global_rare(acc, job.user_id)
                except Exception as e:
                    job.log_event(
                        f"Rare vault save failed for UID {acc.get('uid')}: {e}",
                        "warn")
                job.publish({
                    "type": "account", "account": summary, "quota": quota,
                    "ts": datetime.now().strftime("%H:%M:%S"),
                })
                job.log_event(
                    f"[SAVED] UID={summary['uid']} · {summary['nickname']} · "
                    f"Lv.{summary['level']} · {summary['region']}", "ok")
            else:
                # Quota exhausted or duplicate — keep disk clean.
                if quota.get("remaining") == 0:
                    remove_account_from_disk(user_id, acc.get("uid"),
                                             acc.get("region"))

        job.log_event(
            f"Starting · {job.cfg['region']} · {job.cfg['total']} account(s) · "
            f"{job.cfg['threads']} thread(s)", "ok")
        # Engine ke apne messages job log me dikhao (file as-is, sirf callback).
        _cb_last = {"t": 0.0}

        def _engine_cb(msg):
            now = time.time()
            if now - _cb_last["t"] < 2.0:
                return
            _cb_last["t"] = now
            job.log_event(str(msg)[:200], "dim")

        try:
            gen_capture.set_progress_callback(_engine_cb)
        except Exception:
            pass
        gen = core.WebGenerator(
            job.cfg, str(user_dir(user_id)),
            on_log=on_log, on_state=on_state, on_account=on_account)
        job.generator = gen
        final = gen.run(job.stop_event)
        status = final.get("status", "done")
        job.stats = final
        quota = quota_for_user(user_id)
        job.publish({"type": "done", "status": status, "stats": final,
                     "quota": quota,
                     "ts": datetime.now().strftime("%H:%M:%S")})
        job.log_event(
            f"Job {status} · saved {final.get('saved', 0)} · "
            f"activated {final.get('activated', 0)}", "ok")
    except Exception as e:
        job.publish({
            "type": "error",
            "message": f"Job crashed: {type(e).__name__}: {e}",
            "ts": datetime.now().strftime("%H:%M:%S"),
        })
        job.log_event(f"Job crashed: {type(e).__name__}: {e}", "err")
    finally:
        job.running = False
        job.finished_at = time.time()


def prune_jobs():
    with JOBS_LOCK:
        if len(JOBS) <= 600:
            return
        finished = [(jid, j) for jid, j in JOBS.items() if not j.running]
        finished.sort(key=lambda item: item[1].finished_at or 0)
        for jid, _ in finished[:max(0, len(JOBS) - 500)]:
            JOBS.pop(jid, None)


# ============================================================
#  PAGES
# ============================================================
@app.get("/")
def landing_page():
    with get_db() as conn:
        total_accounts = conn.execute(
            "SELECT COUNT(*) FROM accounts").fetchone()[0]
        total_activated = conn.execute(
            "SELECT COUNT(*) FROM accounts WHERE activated=1").fetchone()[0]
        total_users = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='user'").fetchone()[0]
    return render_template(
        "landing.html", app_name=APP_NAME, user=g.user,
        stats={"accounts": total_accounts, "activated": total_activated,
               "users": total_users},
        default_limit=DEFAULT_LIMIT)


@app.get("/login")
def login_page():
    if g.user:
        return redirect(url_for("admin_page" if g.user["role"] == "admin"
                                else "dashboard_page"))
    return render_template("login.html", app_name=APP_NAME,
                           next_url=request.args.get("next", ""))


@app.get("/register")
def register_page():
    if g.user:
        return redirect(url_for("admin_page" if g.user["role"] == "admin"
                                else "dashboard_page"))
    if not ALLOW_REGISTER:
        return redirect(url_for("login_page"))
    return render_template("register.html", app_name=APP_NAME,
                           default_limit=DEFAULT_LIMIT)


@app.get("/app")
@login_required
def dashboard_page():
    return render_template("dashboard.html", app_name=APP_NAME,
                           user=user_json(g.user),
                           default_limit=DEFAULT_LIMIT,
                           max_threads=MAX_THREADS,
                           max_batch=MAX_BATCH,
                           regions=REGIONS, gen_regions=GEN_REGIONS)


@app.get("/admin")
@admin_required
def admin_page():
    return render_template("admin.html", app_name=APP_NAME,
                           user=user_json(g.user),
                           default_limit=DEFAULT_LIMIT)


@app.get("/rare")
@login_required
def rare_page():
    """Alag Rare UID page — sirf rare vault ke accounts dikhai dete hain."""
    return render_template("rare.html", app_name=APP_NAME,
                           user=user_json(g.user),
                           default_limit=DEFAULT_LIMIT)


# ============================================================
#  AUTH API
# ============================================================
@app.post("/api/register")
def api_register():
    if not ALLOW_REGISTER:
        return jsonify({"error": "Registration is closed"}), 403
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    if not USERNAME_RE.match(username):
        return jsonify({"error": "Username 3-20 chars: letters, numbers, _"}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters"}), 400
    if len(password) > 128:
        return jsonify({"error": "Password too long"}), 400

    with get_db() as conn:
        exists = conn.execute(
            "SELECT id FROM users WHERE username=? COLLATE NOCASE",
            (username,)).fetchone()
        if exists:
            return jsonify({"error": "Username already taken"}), 409
        cur = conn.execute(
            "INSERT INTO users(username, password_hash, role, is_active, "
            "approved, base_limit, bonus_credits, generated_total, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (username, generate_password_hash(password), "user", 1,
             0, None, 0, 0, now_iso()))
        user_id = cur.lastrowid

    # Naya user PENDING hai — admin approve karega tabhi login hoga.
    return jsonify({"ok": True, "pending": True,
                    "message": "ACCOUNT CREATED SUCCESSFULLY — WAIT FOR ADMIN APPROVAL",
                    "redirect": "/login"})


def _password_ok(stored_hash, given):
    """Password check — trim + case-insensitive (typing galti khatam)."""
    if not given:
        return False
    given = str(given).strip()
    if check_password_hash(stored_hash, given):
        return True
    return check_password_hash(stored_hash, given.upper())


@app.post("/api/login")
def api_login():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "").strip()
    if not username or not password:
        return jsonify({"error": "Username and password required"}), 400

    key = f"{client_ip()}|{username.lower()}"
    # Admin ko kabhi lockout mat karo — wo owner hai.
    is_admin_user = username.strip().lower() == str(CFG.get("admin_user") or "admin").strip().lower()
    if not is_admin_user:
        blocked = login_blocked(key)
        if blocked:
            return jsonify({"error": f"Too many attempts. Try again in {blocked}s"}), 429

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username=? COLLATE NOCASE",
            (username,)).fetchone()
        if not row or not _password_ok(row["password_hash"], password):
            login_failed(key)
            return jsonify({"error": "Invalid username or password"}), 401
        if not row["is_active"]:
            return jsonify({"error": "This account is disabled"}), 403
        if row["role"] != "admin" and not row["approved"]:
            return jsonify({
                "error": "Account pending approval hai. Admin approve karega to login hoga — thodi der baad try karo.",
                "code": "PENDING"}), 403
        conn.execute("UPDATE users SET last_login=? WHERE id=?",
                     (now_iso(), row["id"]))

    login_ok(key)
    session.clear()
    session["uid"] = row["id"]
    session.permanent = True
    target = "/admin" if row["role"] == "admin" else "/app"
    return jsonify({"ok": True, "redirect": target})


@app.post("/api/logout")
def api_logout():
    session.clear()
    return jsonify({"ok": True, "redirect": "/"})


@app.get("/api/me")
@login_required
def api_me():
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE id=?", (g.user["id"],)).fetchone()
        acc = conn.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(activated),0) AS activated "
            "FROM accounts WHERE user_id=?", (g.user["id"],)).fetchone()
        regions = conn.execute(
            "SELECT region, COUNT(*) AS count FROM accounts "
            "WHERE user_id=? GROUP BY region ORDER BY count DESC",
            (g.user["id"],)).fetchall()
    data = user_json(row, {
        "accounts": int(acc["total"] or 0),
        "accounts_activated": int(acc["activated"] or 0),
        "regions": [{"region": r["region"], "count": r["count"]}
                    for r in regions],
    })
    job = JOBS.get(g.user["id"])
    eff = job_effective_running(job)
    data["job"] = ({"id": job.id, "running": eff,
                    "status": "running" if eff else "finished",
                    "stats": job.stats} if job else None)
    return jsonify(data)


@app.get("/api/config")
def api_config():
    return jsonify({
        "app": APP_NAME,
        "regions": [{"code": c, "label": f"{c} — {name}"}
                    for c, name in REGIONS],
        "default_limit": DEFAULT_LIMIT,
        "max_threads": MAX_THREADS,
        "max_batch": MAX_BATCH,
        "allow_register": ALLOW_REGISTER,
        "logged_in": bool(g.user),
        "admin": bool(g.user and g.user["role"] == "admin"),
        "build": APP_BUILD,
        "engine": "zx_gen",
    })


@app.get("/api/public/stats")
def api_public_stats():
    with get_db() as conn:
        accounts = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        activated = conn.execute(
            "SELECT COUNT(*) FROM accounts WHERE activated=1").fetchone()[0]
        users = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='user'").fetchone()[0]
    return jsonify({"accounts": accounts, "activated": activated,
                    "users": users, "default_limit": DEFAULT_LIMIT})


# ============================================================
#  GENERATION API
# ============================================================
@app.post("/api/start")
@login_required
def api_start():
    user = g.user
    data = request.get_json(silent=True) or {}
    with JOBS_LOCK:
        current = JOBS.get(user["id"])
        if current and current.running:
            if job_effective_running(current):
                return jsonify({"error": "A job is already running"}), 409
            _clear_stale_job(current)

    quota = quota_for_user(user["id"])
    remaining = quota["remaining"]
    if not quota["unlimited"] and (remaining is None or remaining <= 0):
        return jsonify({
            "error": "Free limit reached. Redeem a coupon to add more accounts.",
            "code": "LIMIT",
        }), 403

    region = str(data.get("region") or "IND").upper()
    if region not in GEN_REGION_CODES:
        return jsonify({"error": "Sirf IND supported hai (XNFxSTAR_guestgen IND-only hai)"}), 400

    wanted = as_int(data.get("total"), 1, 1, MAX_BATCH)
    if not quota["unlimited"]:
        wanted = min(wanted, remaining)

    threads = as_int(data.get("threads"), 10, 1, MAX_THREADS)
    retries = as_int(data.get("retries"), 3, 1, 10)
    # TURBO defaults: proxied accounts par koi global delay nahi.
    delay = as_float(data.get("delay"), 0.0, 0.0, 30.0)
    cooldown = as_float(data.get("cooldown"), 3.0, 0.0, 120.0)
    prefix = PREFIX_RE.sub("", str(data.get("prefix") or ""))[:12] or "XNF"
    nick_mode = "auto" if str(data.get("nick_mode") or "prefix").lower() == "auto" else "prefix"

    proxies = []
    raw_proxies = data.get("proxies") or []
    if isinstance(raw_proxies, str):
        raw_proxies = raw_proxies.splitlines()
    if isinstance(raw_proxies, list):
        for item in raw_proxies[:50]:
            proxy = clean_proxy_line(item)
            if proxy and proxy not in proxies:
                proxies.append(proxy)
    if not proxies:
        sole_job = not _any_job_running()
        # USER RULE: selected threads -> at least that many verified GitHub
        # proxies try karo. Current poisoned batch ko sirf khaali hone par
        # replace karo; other users' running jobs ko disturb nahi karo.
        _start_proxy_refill(
            min_proxies=threads,
            clear_bad=sole_job,
            replace=sole_job,
        )
        proxies = proxy_batch_snapshot()
        if not proxies:
            proxies = load_proxy_file(limit=max(threads, PROXY_BATCH_SIZE))
    proxies_by_region = load_region_proxy_files(limit=40)

    cfg = {
        "region": region,
        "total": wanted,
        "threads": threads,
        "retries": retries,
        "delay": delay,
        "cooldown": cooldown,
        "spins": 0,
        "prefix": prefix,
        "nick_mode": nick_mode,
        "proxies": proxies,
        "proxies_by_region": proxies_by_region,
    }
    job = Job(user["id"], cfg)
    with JOBS_LOCK:
        JOBS[user["id"]] = job
    prune_jobs()
    th = threading.Thread(target=run_job, args=(job,), daemon=True)
    job.runner_thread = th
    th.start()
    return jsonify({"ok": True, "job": {
        "id": job.id, "cfg": cfg, "stats": job.stats, "status": "running",
        "quota": quota,
    }})


@app.post("/api/stop")
@login_required
def api_stop():
    job = JOBS.get(g.user["id"])
    if not job or not job.running:
        return jsonify({"ok": True, "message": "No running job"})
    job.stop_event.set()
    if not job_effective_running(job):
        _clear_stale_job(job)
        return jsonify({"ok": True, "message": "Stale job cleared"})
    job.log_event("Stop requested — finishing current batch...", "warn")
    return jsonify({"ok": True})


PROXY_FETCH_LOCK = threading.Lock()
PROXY_FETCH_AT = {}


@app.get("/api/proxies")
@login_required
def api_proxies_status():
    proxies = proxy_batch_snapshot() or load_proxy_file(limit=200)
    pools = load_region_proxy_files(limit=40)
    batch = proxy_batch_status()
    return jsonify({
        "count": len(proxies),
        "proxies": proxies,
        "by_region": {code: len(items) for code, items in pools.items()},
        "batch": batch,
    })


@app.post("/api/proxies/fetch")
@login_required
def api_proxies_fetch():
    now = time.time()
    with PROXY_FETCH_LOCK:
        last = PROXY_FETCH_AT.get(g.user["id"], 0)
        if now - last < 60:
            # Already chal raha hai — wait karke ready batch hi de do (hang nahi)
            proxies = proxy_batch_snapshot() or filter_banned(load_proxy_file(limit=40))
            pools = load_region_proxy_files(limit=40)
            return jsonify({"ok": True, "count": len(proxies), "proxies": proxies,
                            "batch": proxy_batch_status(), "already": True,
                            "by_region": {code: len(items)
                                          for code, items in pools.items()}})
        PROXY_FETCH_AT[g.user["id"]] = now
    # Background fetch chalao aur thoda wait karke ASLI result batao
    # (pehle hamesha "success" dikhta tha chahe kuch na mila ho).
    before = len(proxy_batch_snapshot())
    _start_proxy_refill()
    deadline = time.time() + 20.0
    proxies = proxy_batch_snapshot()
    while time.time() < deadline and len(proxies) <= before:
        time.sleep(1.0)
        proxies = proxy_batch_snapshot()
    pools = load_region_proxy_files(limit=40)
    added = max(0, len(proxies) - before)
    still = added == 0
    return jsonify({
        "ok": not still,
        "count": len(proxies),
        "added": added,
        "proxies": proxies,
        "batch": proxy_batch_status(),
        "fetching": still,
        "message": (f"{added} naye working proxies mil gaye" if added else
                    "Abhi koi naya working proxy nahi mila — fetch background "
                    "me chalta rahega, milte hi batch me aa jayenge"),
        "by_region": {code: len(items) for code, items in pools.items()},
    })


@app.get("/api/state")
@login_required
def api_state():
    job = JOBS.get(g.user["id"])
    quota = quota_for_user(g.user["id"])
    if not job:
        return jsonify({"running": False, "status": "idle", "stats": None,
                        "quota": quota})
    since = as_int(request.args.get("since"), 0, 0, 10 ** 9)
    with job.lock:
        logs = [dict(e) for e in job.history if e.get("seq", 0) > since]
        last_seq = job.seq
    eff = job_effective_running(job)
    return jsonify({
        "running": eff,
        "status": "running" if eff else "finished",
        "job_id": job.id,
        "cfg": job.cfg,
        "stats": job.stats,
        "quota": quota,
        "logs": logs,
        "last_seq": last_seq,
    })


@app.get("/api/stream")
@login_required
def api_stream():
    job = JOBS.get(g.user["id"])

    def generate():
        yield "retry: 3000\n\n"
        if not job:
            yield sse({"type": "idle"})
            return
        q, replay = job.subscribe()
        try:
            eff = job_effective_running(job)
            # Finished job par hello bhejo hi nahi (reconnect spam band).
            if eff:
                yield sse({"type": "hello", "job_id": job.id,
                           "cfg": job.cfg})
            yield sse({"type": "state", "stats": job.stats,
                       "quota": quota_for_user(job.user_id)})
            for ev in replay:
                yield sse(ev)
            if not eff:
                yield sse({"type": "done", "status": "done",
                           "stats": job.stats})
                return
            while True:
                try:
                    ev = q.get(timeout=15)
                except queue.Empty:
                    if not job_effective_running(job):
                        break
                    yield ": ping\n\n"
                    continue
                yield sse(ev)
                if ev.get("type") in ("done", "error"):
                    break
        finally:
            job.unsubscribe(q)

    return Response(generate(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
    })


# ============================================================
#  ACCOUNTS API
# ============================================================
@app.get("/api/accounts")
@login_required
def api_accounts():
    page = as_int(request.args.get("page"), 1, 1, 100000)
    per_page = as_int(request.args.get("per_page"), 20, 5, 100)
    search = str(request.args.get("search") or "").strip()
    region = str(request.args.get("region") or "").strip().upper()
    status = str(request.args.get("status") or "").strip().lower()

    where = ["user_id=?"]
    params = [g.user["id"]]
    if search:
        where.append("(uid LIKE ? OR account_id LIKE ? OR nickname LIKE ? "
                     "OR region LIKE ?)")
        like = f"%{search}%"
        params += [like, like, like, like]
    if region:
        where.append("region=?")
        params.append(region)
    if status == "activated":
        where.append("activated=1")
    elif status == "pending":
        where.append("activated=0")
    clause = " AND ".join(where)

    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM accounts WHERE {clause}", params).fetchone()[0]
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, pages)
        rows = conn.execute(
            f"SELECT id, uid, account_id, nickname, level, region, activated, "
            f"created_at FROM accounts WHERE {clause} "
            f"ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [per_page, (page - 1) * per_page]).fetchall()
        region_rows = conn.execute(
            "SELECT region, COUNT(*) AS count FROM accounts "
            "WHERE user_id=? GROUP BY region ORDER BY count DESC",
            (g.user["id"],)).fetchall()
        max_row = conn.execute(
            "SELECT COALESCE(MAX(id), 0) AS m FROM accounts WHERE user_id=?",
            (g.user["id"],)).fetchone()

    folder = user_dir(g.user["id"])
    rare_uids = {str(x) for x in _read_json_list(
        os.path.join(folder, "rare_ids.json"))}
    accounts = []
    for row in rows:
        item = public_account(row)
        item["rare"] = str(row["uid"]) in rare_uids
        accounts.append(item)

    return jsonify({
        "accounts": accounts,
        "total": total,
        "page": page,
        "pages": pages,
        "per_page": per_page,
        "max_id": int(max_row["m"] or 0),
        "regions": [{"region": r["region"], "count": r["count"]}
                    for r in region_rows],
    })


@app.get("/api/accounts/json-files")
@login_required
def api_accounts_json_files():
    """List per-user 1000-account JSON shards; don't render all IDs inline."""
    folder = user_dir(g.user["id"])
    files = []

    def _count(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return len(data) if isinstance(data, list) else 0
        except Exception:
            return 0

    def _add(path, kind, chunk_size=None):
        name = path.name
        if not path.exists():
            return
        files.append({
            "name": name,
            "count": _count(path),
            "size": path.stat().st_size if path.exists() else 0,
            "kind": kind,
            "chunk_size": chunk_size,
            "download": "/api/accounts/json-files/" + name,
        })

    for path in sorted(folder.glob("account_*.json")):
        name = path.name
        if not re.fullmatch(r"account_[A-Za-z0-9_]+\.json", name):
            continue
        shard = bool(re.search(r"_\d{4}\.json$", name))
        _add(path,
             f"{AccountStore.CHUNK_SIZE}-account shard" if shard else "legacy",
             AccountStore.CHUNK_SIZE if shard else None)

    # Master ledger + generated-but-not-activated vaults.
    _add(folder / "all_ids.json", "all IDs master", None)
    _add(folder / "non_activated_ids.json", "non-activated IDs", None)
    _add(folder / "non_activated_accounts.json", "non-activated accounts", None)

    # Rare-UID accounts are a separate collection (normal save bhi rehta hai).
    _add(folder / "rare_ids.json", "rare UID ids", None)
    _add(folder / "rare_accounts.json", "rare UID accounts", None)

    return jsonify({
        "files": files,
        "chunk_size": AccountStore.CHUNK_SIZE,
        "master_file": "all_ids.json",
        "non_activated_files": ["non_activated_ids.json",
                                "non_activated_accounts.json"],
        "rare_files": ["rare_ids.json", "rare_accounts.json"],
        "note": ("All IDs in one place + non-activated/rare separate; "
                 f"shards max {AccountStore.CHUNK_SIZE}."),
    })


@app.get("/api/accounts/json-files/<name>")
@login_required
def api_accounts_json_file_download(name):
    name = str(name or "")
    allowed_master = name in ("all_ids.json", "non_activated_ids.json",
                              "non_activated_accounts.json",
                              "rare_ids.json", "rare_accounts.json")
    valid_account_name = bool(re.fullmatch(r"account_[A-Za-z0-9_]+\.json", name))
    if Path(name).name != name or not (allowed_master or valid_account_name):
        return jsonify({"error": "Invalid JSON filename"}), 400
    path = user_dir(g.user["id"]) / name
    if not path.exists() or not path.is_file():
        return jsonify({"error": "JSON file not found"}), 404
    try:
        content = path.read_text(encoding="utf-8")
    except Exception:
        return jsonify({"error": "Could not read JSON file"}), 500
    return Response(
        content,
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/rare-accounts")
@login_required
def api_rare_accounts():
    """Rare page ke liye sanitized rare-vault list (koi password/JWT nahi).

    scope=mine (default): logged-in user ke rare accounts.
    scope=all: sirf admin — sabhi users ka global rare vault (owner ke saath).
    """
    is_admin = g.user["role"] == "admin"
    scope = str(request.args.get("scope") or "mine").strip().lower()
    if scope != "all" or not is_admin:
        scope = "mine"

    page = as_int(request.args.get("page"), 1, 1, 100000)
    per_page = as_int(request.args.get("per_page"), 20, 5, 100)
    search = str(request.args.get("search") or "").strip()
    region = str(request.args.get("region") or "").strip().upper()

    if scope == "all":
        _, path = _global_rare_paths()
        records = [x for x in _read_json_list(path) if isinstance(x, dict)]
    else:
        folder = user_dir(g.user["id"])
        records = [x for x in _read_json_list(
            os.path.join(folder, "rare_accounts.json"))
            if isinstance(x, dict)]

    # DB se canonical id/level/status join karo (file fields fallback hain).
    uids, seen_uids = [], set()
    for rec in records:
        uid = str(rec.get("uid") or "")
        if uid and uid not in seen_uids:
            seen_uids.add(uid)
            uids.append(uid)

    db_by_uid = {}
    if uids:
        with get_db() as conn:
            for i in range(0, len(uids), 500):
                chunk = uids[i:i + 500]
                placeholders = ",".join("?" for _ in chunk)
                if scope == "all":
                    rows = conn.execute(
                        f"SELECT id, user_id, uid, account_id, nickname, "
                        f"level, region, activated, created_at FROM accounts "
                        f"WHERE uid IN ({placeholders})", chunk).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT id, user_id, uid, account_id, nickname, "
                        f"level, region, activated, created_at FROM accounts "
                        f"WHERE user_id=? AND uid IN ({placeholders})",
                        [g.user["id"]] + chunk).fetchall()
                for r in rows:
                    db_by_uid.setdefault(str(r["uid"]), r)

    # Purane global records me owner_username na ho to users table se bharo.
    owner_names = {}
    owner_ids = {rec.get("owner_id") for rec in records if rec.get("owner_id")}
    if owner_ids:
        try:
            with get_db() as conn:
                for oid in owner_ids:
                    urow = conn.execute(
                        "SELECT username FROM users WHERE id=?",
                        (oid,)).fetchone()
                    if urow:
                        owner_names[int(oid)] = urow["username"]
        except Exception:
            owner_names = {}

    items = []
    for rec in records:
        uid = str(rec.get("uid") or "")
        if not uid:
            continue
        match = rec.get("rare_match")
        if not isinstance(match, dict):
            match = {}
        game_id = str(match.get("value") or rec.get("account_id")
                      or rec.get("game_uid") or "")
        row = db_by_uid.get(uid)
        owner_id = None
        try:
            owner_id = int(rec.get("owner_id")
                           or (row["user_id"] if row else 0)) or None
        except Exception:
            owner_id = None
        owner_username = str(rec.get("owner_username") or "")
        if not owner_username and owner_id and owner_id in owner_names:
            owner_username = owner_names[owner_id]
        if scope == "mine" and not owner_username:
            owner_username = g.user["username"]
        items.append({
            "db_id": int(row["id"]) if row else None,
            "uid": uid,
            "account_id": game_id,
            "game_uid": game_id,
            "nickname": str((row["nickname"] if row else "")
                            or rec.get("nickname") or rec.get("name") or ""),
            "level": int(((row["level"] if row else rec.get("level")) or 1)),
            "region": str((row["region"] if row else "")
                          or rec.get("region") or ""),
            "activated": (bool(row["activated"]) if row
                          else bool(rec.get("activated"))),
            "created_at": str((row["created_at"] if row else "")
                              or rec.get("created_at") or rec.get("created")
                              or ""),
            "rare_reason": str(match.get("reason") or ""),
            "rare_field": str(match.get("field") or ""),
            "rare_value": game_id,
            "rare_saved_at": str(rec.get("rare_saved_at") or ""),
            "owner_id": owner_id,
            "owner_username": owner_username,
            "mine": bool(row and int(row["user_id"]) == int(g.user["id"])),
        })

    # Stats + region list pure scope set par (search/filter se pehle).
    region_counts = {}
    for item in items:
        code = item["region"].upper()
        if code:
            region_counts[code] = region_counts.get(code, 0) + 1
    stats = {
        "total": len(items),
        "manual": sum(1 for x in items if x["rare_reason"] == "manual"),
        "pattern": sum(1 for x in items if x["rare_reason"] != "manual"),
        "activated": sum(1 for x in items if x["activated"]),
    }

    if region:
        items = [x for x in items if x["region"].upper() == region]
    if search:
        needle = search.lower()
        items = [x for x in items
                 if needle in x["account_id"].lower()
                 or needle in x["uid"].lower()
                 or needle in x["nickname"].lower()
                 or needle in x["region"].lower()
                 or needle in x["owner_username"].lower()]

    items.sort(key=lambda x: (x["rare_saved_at"], x["created_at"]),
               reverse=True)

    total = len(items)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    start = (page - 1) * per_page

    return jsonify({
        "accounts": items[start:start + per_page],
        "total": total,
        "page": page,
        "pages": pages,
        "per_page": per_page,
        "scope": scope,
        "is_admin": is_admin,
        "stats": stats,
        "regions": [{"region": code, "count": region_counts[code]}
                    for code in sorted(region_counts)],
    })


@app.get("/api/accounts/<int:account_id>")
@login_required
def api_account_detail(account_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM accounts WHERE id=? AND user_id=?",
            (account_id, g.user["id"])).fetchone()
    if not row:
        return jsonify({"error": "Account not found"}), 404
    try:
        payload = json.loads(row["payload"])
    except Exception:
        payload = {}
    payload = clean_account_payload(payload)
    account = public_account(row)
    try:
        account["rare"] = str(row["uid"]) in {
            str(x) for x in _read_json_list(
                os.path.join(user_dir(g.user["id"]), "rare_ids.json"))}
    except Exception:
        account["rare"] = False
    return jsonify({"account": account, "payload": payload})


@app.post("/api/accounts/<int:account_id>/rare")
@login_required
def api_account_mark_rare(account_id):
    """Mark any saved account as rare (manual fallback for special IDs)."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM accounts WHERE id=? AND user_id=?",
            (account_id, g.user["id"])).fetchone()
    if not row:
        return jsonify({"error": "Account not found"}), 404

    try:
        account = clean_account_payload(json.loads(row["payload"] or "{}"))
    except Exception:
        account = {}
    account["uid"] = str(row["uid"] or "")
    account["account_id"] = str(
        row["account_id"] or account.get("account_id") or "")
    account["game_uid"] = str(
        account.get("game_uid") or account["account_id"])
    account.setdefault("nickname", row["nickname"] or "")
    account.setdefault("region", row["region"] or "")
    account.setdefault("activated", bool(row["activated"]))

    store = AccountStore(str(user_dir(g.user["id"])))
    match = store.mark_rare(account)
    if not match:
        return jsonify({"error": "Could not mark this account rare"}), 400

    global_saved = True
    try:
        record_global_rare(account, g.user["id"], match)
    except Exception:
        global_saved = False
    return jsonify({"ok": True, "rare": match,
                    "global_saved": global_saved})


@app.delete("/api/accounts/<int:account_id>/rare")
@login_required
def api_account_unmark_rare(account_id):
    """Remove an account from this user's rare vault + global rare vault."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT uid FROM accounts WHERE id=? AND user_id=?",
            (account_id, g.user["id"])).fetchone()
    if not row:
        return jsonify({"error": "Account not found"}), 404

    store = AccountStore(str(user_dir(g.user["id"])))
    store.unmark_rare(row["uid"])
    try:
        remove_global_rare_uid(row["uid"])
    except Exception:
        pass
    return jsonify({"ok": True})


@app.delete("/api/accounts/<int:account_id>")
@login_required
def api_account_delete(account_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT uid, region FROM accounts WHERE id=? AND user_id=?",
            (account_id, g.user["id"])).fetchone()
        if not row:
            return jsonify({"error": "Account not found"}), 404
        conn.execute("DELETE FROM accounts WHERE id=? AND user_id=?",
                     (account_id, g.user["id"]))
    purge_account(g.user["id"], row["uid"], row["region"])
    return jsonify({"ok": True})


@app.post("/api/accounts/bulk-delete")
@login_required
def api_accounts_bulk_delete():
    data = request.get_json(silent=True) or {}
    raw_ids = data.get("ids")
    if not isinstance(raw_ids, list):
        return jsonify({"error": "ids must be a list"}), 400
    if len(raw_ids) > 500:
        return jsonify({"error": "Max 500 accounts per bulk delete"}), 400

    ids, seen = [], set()
    for item in raw_ids:
        try:
            value = int(item)
        except (TypeError, ValueError):
            continue
        if value not in seen:
            seen.add(value)
            ids.append(value)
    if not ids:
        return jsonify({"error": "No accounts selected"}), 400

    placeholders = ",".join("?" for _ in ids)
    params = [g.user["id"]] + ids
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT id, uid, region FROM accounts "
            f"WHERE user_id=? AND id IN ({placeholders})", params).fetchall()
        if not rows:
            return jsonify({"ok": True, "deleted": 0})
        conn.execute(
            f"DELETE FROM accounts WHERE user_id=? AND id IN ({placeholders})",
            params)
    for row in rows:
        purge_account(g.user["id"], row["uid"], row["region"])
    return jsonify({"ok": True, "deleted": len(rows)})


@app.post("/api/accounts/delete-all")
@login_required
def api_accounts_delete_all():
    """Delete every account of the logged-in user (DB + JSON files).

    Requires an explicit confirm token so it can never fire by accident.
    Quota/credits are NOT refunded (same as single delete).
    """
    data = request.get_json(silent=True) or {}
    if str(data.get("confirm") or "").strip().upper() != "DELETE_ALL":
        return jsonify({"error": "Confirmation required"}), 400

    user_id = g.user["id"]
    with get_db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c, COALESCE(MAX(id), 0) AS m "
            "FROM accounts WHERE user_id=?",
            (user_id,)).fetchone()
        deleted = int(row["c"] if row else 0)
        max_id = int(row["m"] or 0)
        conn.execute("DELETE FROM accounts WHERE user_id=?", (user_id,))

    # Wipe per-user JSON vault. Take the running job's store lock so an
    # in-flight save cannot restore entries from its cache afterwards.
    job = JOBS.get(user_id)
    store = getattr(getattr(job, "generator", None), "store", None)
    if store is not None:
        store.clear()
    else:
        folder = str(user_dir(user_id))
        try:
            names = os.listdir(folder)
        except OSError:
            names = []
        for name in names:
            if name.startswith("account_") and name.endswith(".json"):
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass
        for name in ("all_ids.json", "non_activated_ids.json",
                     "non_activated_accounts.json",
                     "rare_ids.json", "rare_accounts.json"):
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass
    try:
        remove_user_from_global_rare(user_id)
    except Exception:
        pass
    return jsonify({"ok": True, "deleted": deleted, "max_id": max_id})


@app.get("/api/accounts/export")
@login_required
def api_accounts_export():
    region = str(request.args.get("region") or "").strip().upper()
    params = [g.user["id"]]
    clause = "user_id=?"
    if region:
        clause += " AND region=?"
        params.append(region)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT payload FROM accounts WHERE {clause} ORDER BY id DESC",
            params).fetchall()
    out = []
    for row in rows:
        try:
            out.append(clean_account_payload(json.loads(row["payload"])))
        except Exception:
            pass
    filename = f"XNF_accounts_{region or 'ALL'}.json"
    return Response(
        json.dumps(out, indent=2, ensure_ascii=False),
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/accounts/export/chunks")
@login_required
def api_accounts_export_chunks():
    """Export ZIP: har JSON file me 10k accounts (website se hi 10k-10k files)."""
    region = str(request.args.get("region") or "").strip().upper()
    chunk = as_int(request.args.get("chunk"), 10000, 100, 10000)
    params = [g.user["id"]]
    clause = "user_id=?"
    if region:
        clause += " AND region=?"
        params.append(region)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT payload FROM accounts WHERE {clause} ORDER BY id DESC",
            params).fetchall()
    out = []
    for row in rows:
        try:
            out.append(clean_account_payload(json.loads(row["payload"])))
        except Exception:
            pass
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i in range(0, len(out), chunk):
            part = out[i:i + chunk]
            name = (f"XNF_accounts_{region or 'ALL'}"
                    f"_{i // chunk + 1:02d}_{len(part)}.json")
            z.writestr(name, json.dumps(part, indent=2, ensure_ascii=False))
    filename = f"XNF_{region or 'ALL'}_10k_files.zip"
    return Response(
        buf.getvalue(), mimetype="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/admin/export/all")
@admin_required
def api_admin_export_all():
    """ADMIN: sabhi users ke saare accounts ek JSON me (username tag ke saath)."""
    region = str(request.args.get("region") or "").strip().upper()
    params, clause = [], ""
    if region:
        clause = "WHERE a.region=?"
        params.append(region)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT a.payload, a.user_id, a.region, u.username "
            f"FROM accounts a JOIN users u ON u.id=a.user_id "
            f"{clause} ORDER BY u.username, a.id DESC",
            params).fetchall()
    out = []
    for row in rows:
        try:
            acc = clean_account_payload(json.loads(row["payload"]))
        except Exception:
            continue
        acc["owner_username"] = row["username"]
        acc["owner_id"] = row["user_id"]
        out.append(acc)
    filename = f"XNF_ALL_USERS_accounts_{region or 'ALL'}.json"
    return Response(
        json.dumps(out, indent=2, ensure_ascii=False),
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/admin/rare/export")
@admin_required
def api_admin_rare_export():
    """ADMIN: sabhi users ke rare-UID accounts ek JSON file me."""
    _, path = _global_rare_paths()
    if not path.exists():
        return jsonify({"error": "Abhi koi rare UID account nahi mila"}), 404
    try:
        content = path.read_text(encoding="utf-8")
        records = json.loads(content)
    except Exception:
        return jsonify({"error": "Could not read rare vault"}), 500
    if not isinstance(records, list) or not records:
        return jsonify({"error": "Abhi koi rare UID account nahi mila"}), 404
    return Response(
        content,
        mimetype="application/json",
        headers={"Content-Disposition":
                 'attachment; filename="XNF_RARE_accounts_all_users.json"'})


@app.post("/api/admin/rare/rebuild")
@admin_required
def api_admin_rare_rebuild():
    """ADMIN: disk shards se per-user + global rare vaults rebuild karo."""
    result = rebuild_all_rare_vaults()
    return jsonify({"ok": True, **result})


@app.get("/api/admin/export/user/<int:user_id>")
@admin_required
def api_admin_export_user(user_id):
    """ADMIN: ek user ke saare accounts JSON me download karo."""
    region = str(request.args.get("region") or "").strip().upper()
    params = [user_id]
    clause = "user_id=?"
    if region:
        clause += " AND region=?"
        params.append(region)
    with get_db() as conn:
        uname_row = conn.execute(
            "SELECT username FROM users WHERE id=?", (user_id,)).fetchone()
        if not uname_row:
            return jsonify({"error": "User not found"}), 404
        rows = conn.execute(
            f"SELECT payload FROM accounts WHERE {clause} ORDER BY id DESC",
            params).fetchall()
    out = []
    for row in rows:
        try:
            out.append(clean_account_payload(json.loads(row["payload"])))
        except Exception:
            pass
    filename = f"XNF_user_{uname_row['username']}_accounts_{region or 'ALL'}.json"
    return Response(
        json.dumps(out, indent=2, ensure_ascii=False),
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ============================================================
#  REDEEM API
# ============================================================
@app.post("/api/redeem")
@login_required
def api_redeem():
    data = request.get_json(silent=True) or {}
    code = str(data.get("code") or "").strip().upper()
    if not code:
        return jsonify({"error": "Coupon code required"}), 400
    if not COUPON_RE.match(code):
        return jsonify({"error": "Invalid coupon code"}), 400

    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        coupon = conn.execute(
            "SELECT * FROM coupons WHERE code=? COLLATE NOCASE",
            (code,)).fetchone()
        if not coupon:
            conn.rollback()
            return jsonify({"error": "Coupon not found"}), 404
        status = coupon_status(coupon)
        if status == "disabled":
            conn.rollback()
            return jsonify({"error": "This coupon is disabled"}), 400
        if status == "used_up":
            conn.rollback()
            return jsonify({"error": "This coupon has no uses left"}), 400
        if status == "expired":
            conn.rollback()
            return jsonify({"error": "This coupon has expired"}), 400

        already = conn.execute(
            "SELECT id FROM redemptions WHERE coupon_id=? AND user_id=?",
            (coupon["id"], g.user["id"])).fetchone()
        if already:
            conn.rollback()
            return jsonify({"error": "You already redeemed this coupon"}), 409

        credits = int(coupon["credits"])
        conn.execute(
            "INSERT INTO redemptions(coupon_id, code, user_id, credits, created_at) "
            "VALUES(?,?,?,?,?)",
            (coupon["id"], coupon["code"], g.user["id"], credits, now_iso()))
        conn.execute(
            "UPDATE coupons SET used_count = used_count + 1 WHERE id=?",
            (coupon["id"],))
        conn.execute(
            "UPDATE users SET bonus_credits = bonus_credits + ? WHERE id=?",
            (credits, g.user["id"]))
        conn.commit()
    except Exception as e:
        conn.rollback()
        return jsonify({"error": f"Redeem failed: {e}"}), 500
    finally:
        conn.close()

    quota = quota_for_user(g.user["id"])
    return jsonify({"ok": True, "credits": credits, "quota": quota,
                    "message": f"+{credits} accounts added"})


@app.get("/api/redemptions")
@login_required
def api_redemptions():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, code, credits, created_at FROM redemptions "
            "WHERE user_id=? ORDER BY id DESC LIMIT 100",
            (g.user["id"],)).fetchall()
    return jsonify({"redemptions": [dict(r) for r in rows]})


# ============================================================
#  PROFILE API
# ============================================================
@app.post("/api/profile/password")
@login_required
def api_profile_password():
    data = request.get_json(silent=True) or {}
    current = str(data.get("current") or "")
    new = str(data.get("new") or "")
    if not check_password_hash(g.user["password_hash"], current):
        return jsonify({"error": "Current password is incorrect"}), 400
    if len(new) < 6:
        return jsonify({"error": "New password must be at least 6 characters"}), 400
    with get_db() as conn:
        conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                     (generate_password_hash(new), g.user["id"]))
    return jsonify({"ok": True})


# ============================================================
#  ADMIN API
# ============================================================
@app.get("/api/admin/overview")
@admin_required
def api_admin_overview():
    with get_db() as conn:
        users = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='user'").fetchone()[0]
        accounts = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        activated = conn.execute(
            "SELECT COUNT(*) FROM accounts WHERE activated=1").fetchone()[0]
        coupons = conn.execute("SELECT COUNT(*) FROM coupons").fetchone()[0]
        redeemed = conn.execute(
            "SELECT COALESCE(SUM(credits),0) FROM redemptions").fetchone()[0]
        new_accounts = conn.execute(
            "SELECT COUNT(*) FROM accounts WHERE created_at >= ?",
            ((datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(
                timespec="seconds"),)).fetchone()[0]
        new_users = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='user' AND created_at >= ?",
            ((datetime.now(timezone.utc) - timedelta(days=7)).isoformat(
                timespec="seconds"),)).fetchone()[0]
        pending_users = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='user' AND approved=0"
        ).fetchone()[0]
    with JOBS_LOCK:
        active_jobs = sum(1 for j in JOBS.values() if j.running)
    return jsonify({
        "users": users, "accounts": accounts, "activated": activated,
        "coupons": coupons, "credits_redeemed": int(redeemed),
        "new_accounts_24h": new_accounts, "new_users_7d": new_users,
        "pending_users": pending_users,
        "active_jobs": active_jobs,
    })


@app.get("/api/admin/users")
@admin_required
def api_admin_users():
    page = as_int(request.args.get("page"), 1, 1, 100000)
    per_page = as_int(request.args.get("per_page"), 20, 5, 100)
    search = str(request.args.get("search") or "").strip()
    where = ["1=1"]
    params = []
    if search:
        where.append("u.username LIKE ?")
        params.append(f"%{search}%")
    clause = " AND ".join(where)

    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM users u WHERE {clause}", params).fetchone()[0]
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, pages)
        rows = conn.execute(
            f"SELECT u.*, "
            f"(SELECT COUNT(*) FROM accounts a WHERE a.user_id=u.id) AS acc_count, "
            f"(SELECT COUNT(*) FROM accounts a WHERE a.user_id=u.id AND a.activated=1) "
            f"AS act_count "
            f"FROM users u WHERE {clause} ORDER BY u.id DESC LIMIT ? OFFSET ?",
            params + [per_page, (page - 1) * per_page]).fetchall()
    out = []
    for r in rows:
        item = user_json(r, {
            "accounts": int(r["acc_count"] or 0),
            "accounts_activated": int(r["act_count"] or 0),
        })
        out.append(item)
    return jsonify({"users": out, "total": total, "page": page,
                    "pages": pages, "per_page": per_page})


@app.post("/api/admin/users/<int:user_id>/credits")
@admin_required
def api_admin_user_credits(user_id):
    data = request.get_json(silent=True) or {}
    amount = as_int(data.get("amount"), 0, -100000, 100000)
    if amount == 0:
        return jsonify({"error": "Amount cannot be zero"}), 400
    with get_db() as conn:
        row = conn.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return jsonify({"error": "User not found"}), 404
        conn.execute(
            "UPDATE users SET bonus_credits = MAX(0, bonus_credits + ?) "
            "WHERE id=?", (amount, user_id))
        updated = conn.execute(
            "SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return jsonify({"ok": True, "user": user_json(updated)})


@app.post("/api/admin/users/<int:user_id>/limit")
@admin_required
def api_admin_user_limit(user_id):
    data = request.get_json(silent=True) or {}
    raw = data.get("limit")
    if raw in (None, "", 0, "0"):
        limit = None
    else:
        limit = as_int(raw, DEFAULT_LIMIT, 1, 100000)
    with get_db() as conn:
        row = conn.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return jsonify({"error": "User not found"}), 404
        conn.execute("UPDATE users SET base_limit=? WHERE id=?", (limit, user_id))
        updated = conn.execute(
            "SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return jsonify({"ok": True, "user": user_json(updated)})


@app.post("/api/admin/users/<int:user_id>/status")
@admin_required
def api_admin_user_status(user_id):
    data = request.get_json(silent=True) or {}
    active = 1 if data.get("active") else 0
    if user_id == g.user["id"] and not active:
        return jsonify({"error": "You cannot disable your own account"}), 400
    with get_db() as conn:
        row = conn.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return jsonify({"error": "User not found"}), 404
        conn.execute("UPDATE users SET is_active=? WHERE id=?", (active, user_id))
        updated = conn.execute(
            "SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return jsonify({"ok": True, "user": user_json(updated)})


@app.post("/api/admin/users/<int:user_id>/approve")
@admin_required
def api_admin_user_approve(user_id):
    with get_db() as conn:
        row = conn.execute("SELECT id, role FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return jsonify({"error": "User not found"}), 404
        conn.execute(
            "UPDATE users SET approved=1, is_active=1 WHERE id=?", (user_id,))
        updated = conn.execute(
            "SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return jsonify({"ok": True, "user": user_json(updated)})


@app.post("/api/admin/users/<int:user_id>/reject")
@admin_required
def api_admin_user_reject(user_id):
    if user_id == g.user["id"]:
        return jsonify({"error": "You cannot reject your own account"}), 400
    with get_db() as conn:
        row = conn.execute("SELECT id, role FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return jsonify({"error": "User not found"}), 404
        conn.execute(
            "UPDATE users SET approved=0, is_active=0 WHERE id=?", (user_id,))
        updated = conn.execute(
            "SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return jsonify({"ok": True, "user": user_json(updated)})


@app.delete("/api/admin/users/<int:user_id>")
@admin_required
def api_admin_user_delete(user_id):
    """ADMIN: user account poori tarah delete karo (username gayab ho jayega,
    wahi naam dobara register ho payega). Admin khud ko delete nahi kar sakta."""
    if user_id == g.user["id"]:
        return jsonify({"error": "You cannot delete your own admin account"}), 400
    with get_db() as conn:
        row = conn.execute(
            "SELECT username, role FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return jsonify({"error": "User not found"}), 404
        if row["role"] == "admin":
            return jsonify({"error": "Admin accounts delete nahi ho sakte"}), 400
        username = row["username"]
        # running job ho to pehle rukwa do (cache race se bachne ke liye)
        with JOBS_LOCK:
            job = JOBS.get(user_id)
            if job:
                job.stop_event.set()
        conn.execute("DELETE FROM accounts WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM redemptions WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM users WHERE id=?", (user_id,))
    # per-user folder saaf karo
    try:
        udir = USERS_DIR / str(user_id)
        if udir.exists():
            import shutil
            shutil.rmtree(udir, ignore_errors=True)
    except Exception:
        pass
    try:
        remove_user_from_global_rare(user_id)
    except Exception:
        pass
    with LOGIN_FAILS_LOCK:
        for key in [k for k in LOGIN_FAILS if k.endswith("|" + str(username).lower())]:
            LOGIN_FAILS.pop(key, None)
    return jsonify({"ok": True, "deleted": username})


@app.post("/api/admin/users/<int:user_id>/password")
@admin_required
def api_admin_user_password(user_id):
    data = request.get_json(silent=True) or {}
    password = str(data.get("password") or "")
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters"}), 400
    with get_db() as conn:
        row = conn.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return jsonify({"error": "User not found"}), 404
        conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                     (generate_password_hash(password), user_id))
    return jsonify({"ok": True})


@app.get("/api/admin/coupons")
@admin_required
def api_admin_coupons():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM coupons ORDER BY id DESC LIMIT 500").fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["status"] = coupon_status(r)
        out.append(item)
    return jsonify({"coupons": out})


@app.post("/api/admin/coupons")
@admin_required
def api_admin_create_coupon():
    data = request.get_json(silent=True) or {}
    credits = as_int(data.get("credits"), 0, 0, 100000)
    if credits < 1:
        return jsonify({"error": "Credits must be at least 1"}), 400
    max_uses = as_int(data.get("max_uses"), 1, 1, 100000)
    note = str(data.get("note") or "").strip()[:200]
    code = str(data.get("code") or "").strip().upper()
    expires_days = as_int(data.get("expires_days"), 0, 0, 3650)

    if code:
        if not COUPON_RE.match(code):
            return jsonify({
                "error": "Code 4-32 chars: A-Z, 0-9, _ or -"}), 400
    else:
        code = gen_coupon_code()

    expires_at = None
    if expires_days:
        expires_at = (datetime.now(timezone.utc) +
                      timedelta(days=expires_days)).isoformat(timespec="seconds")

    with get_db() as conn:
        exists = conn.execute(
            "SELECT id FROM coupons WHERE code=? COLLATE NOCASE",
            (code,)).fetchone()
        if exists:
            return jsonify({"error": "Coupon code already exists"}), 409
        cur = conn.execute(
            "INSERT INTO coupons(code, credits, max_uses, used_count, active, "
            "note, expires_at, created_by, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (code, credits, max_uses, 0, 1, note, expires_at,
             g.user["id"], now_iso()))
        row = conn.execute(
            "SELECT * FROM coupons WHERE id=?", (cur.lastrowid,)).fetchone()
    item = dict(row)
    item["status"] = coupon_status(row)
    return jsonify({"ok": True, "coupon": item})


@app.post("/api/admin/coupons/<int:coupon_id>/toggle")
@admin_required
def api_admin_toggle_coupon(coupon_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM coupons WHERE id=?", (coupon_id,)).fetchone()
        if not row:
            return jsonify({"error": "Coupon not found"}), 404
        conn.execute(
            "UPDATE coupons SET active = CASE active WHEN 1 THEN 0 ELSE 1 END "
            "WHERE id=?", (coupon_id,))
        row = conn.execute(
            "SELECT * FROM coupons WHERE id=?", (coupon_id,)).fetchone()
    item = dict(row)
    item["status"] = coupon_status(row)
    return jsonify({"ok": True, "coupon": item})


@app.delete("/api/admin/coupons/<int:coupon_id>")
@admin_required
def api_admin_delete_coupon(coupon_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM coupons WHERE id=?", (coupon_id,)).fetchone()
        if not row:
            return jsonify({"error": "Coupon not found"}), 404
        conn.execute("DELETE FROM coupons WHERE id=?", (coupon_id,))
    return jsonify({"ok": True})


@app.get("/api/admin/bio-settings")
@admin_required
def api_admin_bio_settings_get():
    enabled, text = bio_setting()
    return jsonify({"enabled": enabled, "text": text or DEFAULT_BIO_TEXT})


@app.post("/api/admin/bio-settings")
@admin_required
def api_admin_bio_settings_post():
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    text = str(data.get("text") or "").strip()[:120]
    save_bio_setting(enabled, text)
    return jsonify({"ok": True, "enabled": enabled,
                    "text": text or DEFAULT_BIO_TEXT})


@app.get("/api/admin/redemptions")
@admin_required
def api_admin_redemptions():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT r.id, r.code, r.credits, r.created_at, u.username "
            "FROM redemptions r LEFT JOIN users u ON u.id=r.user_id "
            "ORDER BY r.id DESC LIMIT 500").fetchall()
    return jsonify({"redemptions": [dict(r) for r in rows]})


# ============================================================
#  ERROR PAGES
# ============================================================
@app.errorhandler(404)
def not_found(_):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Not found"}), 404
    return render_template("404.html", app_name=APP_NAME, user=g.user), 404


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("Permissions-Policy",
                            "camera=(), microphone=(), geolocation=()")
    # HTML kabhi cache na ho — warna purana JS/CSS version stuck reh jata hai
    if resp.mimetype == "text/html" or request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
    return resp


# ============================================================
#  MAIN
# ============================================================
def lan_ip():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        return None


def banner(host, port):
    line = "=" * 62
    print()
    print(line)
    print(f"  {APP_NAME}  |  FREE FIRE GUEST ACCOUNTS")
    print(line)
    print(f"  Local     : http://127.0.0.1:{port}")
    if host == "0.0.0.0":
        ip = lan_ip()
        if ip:
            print(f"  Same WiFi : http://{ip}:{port}")
    print(f"  Admin     : http://127.0.0.1:{port}/admin")
    print(f"  Admin User: {CFG.get('admin_user') or 'admin'}")
    if ADMIN_CREATED:
        print(f"  Admin Pass: {CFG.get('admin_pass')}"
              "   <-- config.json me bhi saved hai")
    else:
        print("  Admin Pass: config.json me set hai (change recommended)")
    print(f"  Database  : {DB_PATH}")
    print(f"  Accounts  : {USERS_DIR}")
    print(f"  Free limit: {DEFAULT_LIMIT} accounts / user")
    print(f"  Limits    : per-job max {MAX_BATCH} · threads max {MAX_THREADS} · auto-proxy every {AUTO_PROXY_INTERVAL}s")
    print(line)
    print("  Ctrl+C to stop")
    print()


def consolidate_all_shards(force=False):
    """Saare user vaults ke 1k shards ko 10k files me merge karo.

    Sirf server process me (AUTO_PROXY=0 wala rare_indexer nahi) aur start
    par chalta hai - us waqt koi generation job nahi chalti, isliye save()
    ke saath race nahi hoti.
    """
    stats = {"users": 0, "regions_merged": 0, "files": 0}
    try:
        if not USERS_DIR.exists():
            return stats
        dirs = [d for d in USERS_DIR.iterdir() if d.is_dir()]
    except Exception:
        return stats
    for udir in dirs:
        try:
            store = AccountStore(str(udir))
            stats["users"] += 1
            for region in REGION_CODES:
                marker = os.path.join(
                    str(udir), f".shards_{store.CHUNK_SIZE}_{region}")
                if not force and os.path.exists(marker):
                    continue
                with store.lock:
                    data = store._load(region)
                    if not data:
                        continue
                    if len(store._shard_paths(region)) <= 1:
                        continue
                    if store._maybe_consolidate(region, data, force=force):
                        stats["regions_merged"] += 1
                        stats["files"] += len(store._shard_paths(region))
        except Exception as e:
            print(f"[SHARDS] {udir}: {e}", flush=True)
    return stats


if os.environ.get("AUTO_PROXY", "1").strip().lower() not in ("0", "false", "no", "off"):
    try:
        _sh = consolidate_all_shards()
        if _sh.get("regions_merged"):
            print(f"[SHARDS] 10k files ready: {_sh}", flush=True)
    except Exception as _e:
        print(f"[SHARDS] consolidate fail: {_e}", flush=True)


def main():
    host = str(CFG.get("host") or "0.0.0.0")
    port = as_int(CFG.get("port"), 8080, 1, 65535)
    banner(host, port)
    if os.environ.get("AUTO_OPEN", "1") != "0":
        threading.Timer(
            1.4, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    try:
        from waitress import serve
        serve(app, host=host, port=port, threads=32,
              channel_timeout=600, cleanup_interval=30)
    except ImportError:
        app.run(host=host, port=port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
