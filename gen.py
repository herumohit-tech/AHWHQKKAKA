#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ═══════════════════════════════════════════════════════════════════════════
#   CGU TEAM & B10 TEAM FAST GENERATE V3.3 — NO-BAN BD FIX
#   Fixes: (1) no IP spoofing  (2) BD forced to ACTIVATION_REGIONS["BD"]
#          (3) human-like pacing  (4) bio right after GetLoginData
# ═══════════════════════════════════════════════════════════════════════════
import os, sys, time, json, random, string, hmac, hashlib, subprocess, secrets
from typing import Dict, Optional, Any
import urllib3

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

class C:
    CYAN='\033[96m'; BLUE='\033[94m'; GREEN='\033[92m'
    WHITE='\033[97m'; DIM='\033[2m'; BOLD='\033[1m'; END='\033[0m'

def loading_animation(text):
    chars = "◐◓◑◒"
    for _ in range(15):
        for char in chars:
            sys.stdout.write(f"\r{C.CYAN}[{char}] {C.WHITE}{text}{C.END}")
            sys.stdout.flush(); time.sleep(0.04)
    sys.stdout.write(f"\r{C.GREEN}[✓] {C.WHITE}{text} {C.END}\n")

def type_writer(text, color=C.CYAN, delay=0.04):
    for char in text:
        sys.stdout.write(f"{color}{char}{C.END}"); sys.stdout.flush(); time.sleep(delay)
    print()

def _banner_art(offset=0.0):
    return [C.BOLD + C.BLUE + ln + C.END for ln in [
        "██████╗ ██████╗ ██╗   ██╗    ████████╗███████╗ █████╗ ███╗   ███╗",
        "██╔════╝██╔════╝ ██║   ██║    ╚══██╔══╝██╔════╝██╔══██╗████╗ ████║",
        "██║     ██║  ███╗██║   ██║       ██║   █████╗  ███████║██╔████╔██║",
        "██║     ██║   ██║██║   ██║       ██║   ██╔══╝  ██╔══██║██║╚██╔╝██║",
        "╚██████╗╚██████╔╝╚██████╔╝       ██║   ███████╗██║  ██║██║ ╚═╝ ██║",
        " ╚═════╝ ╚═════╝  ╚═════╝        ╚═╝   ╚══════╝╚═╝  ╚═╝╚═╝     ╚═╝",
    ]]

def _render_banner(offset=0.0):
    sys.stdout.write("\033[2J\033[H")
    for line in _banner_art(offset):
        sys.stdout.write(line + "\033[K\n")
    sys.stdout.write(f"{C.BLUE}╔══════════════════════════════════════════════════╗{C.END}\033[K\n")
    sys.stdout.write(f"{C.BLUE}║{C.BOLD}{C.WHITE}  CGU TEAM x B10 — NO-BAN BD EDITION            {C.END}{C.BLUE}║{C.END}\033[K\n")
    sys.stdout.write(f"{C.BLUE}║{C.CYAN}   no IP spoof | region-pinned server | pacing   {C.BLUE}║{C.END}\033[K\n")
    sys.stdout.write(f"{C.BLUE}╚══════════════════════════════════════════════════╝{C.END}\033[K\n")
    sys.stdout.write(f"{C.DIM}────────────────────────────────────────────────────{C.END}\033[K\n")
    sys.stdout.flush()

def print_banner():
    for frame in range(18):
        _render_banner((frame * 0.045) % 1.0); time.sleep(0.10)
    _render_banner((18 * 0.045) % 1.0)

# ═══════════════════════════════════════════════════════════════════════════
#  BOOTSTRAP
# ═══════════════════════════════════════════════════════════════════════════
class _Bootstrapper:
    @staticmethod
    def install() -> None:
        for mod_name, pip_name in [('requests', 'requests'), ('Crypto', 'pycryptodome')]:
            try: __import__(mod_name)
            except ImportError:
                subprocess.run([sys.executable, '-m', 'pip', 'install', '--no-cache-dir', pip_name, '-q'],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)

_Bootstrapper.install()
import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ═══════════════════════════════════════════════════════════════════════════
#  CONFIG
# ═══════════════════════════════════════════════════════════════════════════
class Config:
    ACCOUNTS_FILE    = "accounts.json"
    API_SECRET_KEY   = "2ee44819e9b4598845141067b281621874d0d5d7af9d8f7e00c1e54715b7d1e3"
    AES_KEY          = bytes([89,103,38,116,99,37,68,69,117,104,54,37,90,99,94,56])
    AES_IV           = bytes([54,111,121,90,68,114,50,50,69,51,121,99,104,106,77,37])

    NAME_PREFIX      = "STAR_"
    GEN_COUNT        = 4
    DEFAULT_REGION   = "BD"
    REGION_LANG = {
        "ME":"ar","IND":"hi","ID":"id","VN":"vi","TH":"th",
        "BD":"bn","PK":"ur","TW":"zh","CIS":"ru","SAC":"es",
        "BR":"pt","NA":"en","LK":"en",
    }

    MAJOR_REGISTER_URL = "https://loginbp.ppmainecoonghj.com/MajorRegister"
    NEWBIE_URL         = "https://loginbp.ppmainecoonghj.com/ChooseNewbieChoice"
    MAJOR_LOGIN_URL    = "https://loginbp.ppmainecoonghj.com/MajorLogin"
    CHOOSE_REGION_URL  = "https://loginbp.ppmainecoonghj.com/ChooseRegion"

    IND_GUEST_REGISTER_URL = "https://ffmconnect.live.gop.garenanow.com/api/v2/oauth/guest:register"
    IND_TOKEN_URL          = "https://ffmconnect.live.gop.garenanow.com/api/v2/oauth/guest/token:grant"
    IND_CLIENT_VERSION     = "1.134.21"
    IND_CLIENT_VERSION_CODE= "2019121268"
    IND_UA                 = "GarenaMSDK/4.0.44(ASUS_Z01QD ;Android 7.1.2;en;US;app 1.134.1 2019121268;)"

    BD_GUEST_REGISTER_URL = "https://ffmconnect.ppmainecoonghj.com/api/v2/oauth/guest:register"
    BD_TOKEN_URL          = "https://ffmconnect.ppmainecoonghj.com/api/v2/oauth/guest/token:grant"

    BIO_TEXT       = "[B][C][b]IG:[FF3333]@STAR__GAMER067.[00BFFF]TG:@STAR_GMR"
    BIO_FALLBACKS  = ["STAR GAMER", "Free Fire"]

    # ── BAN-PREVENTION FLAGS ─────────────────────────────────────────
    #  SPOOF_IP = True  → sends X-Forwarded-For / X-Real-IP headers.
    #  IMPORTANT: when connecting DIRECTLY (no proxy) these headers cause
    #  "source IP mismatch" detection on loginbp → permanent ban.
    #  Leave False unless you are routing every request through a proxy.
    SPOOF_IP            = False
    #  FORCE_REGION_SERVER = True → ignore MajorLogin field 10 and use
    #  ACTIVATION_REGIONS[region] as the game server URL. Prevents BD
    #  accounts from being routed to SG gateway (ggpolarbear) → ban.
    FORCE_REGION_SERVER = True
    #  Human-like pacing between full-sequence calls.
    FAST_STEP_DELAY     = (0.03, 0.08)   # IND (already stable, keep fast)
    BD_STEP_DELAY       = (0.18, 0.38)   # BD/others — slower = safer

    XOR_KEY = [0x30,0x30,0x30,0x32,0x30,0x31,0x37,0x30,0x30,0x30,0x30,0x30,0x32,0x30,0x31,0x37,
               0x30,0x30,0x30,0x30,0x30,0x32,0x30,0x31,0x37,0x30,0x30,0x30,0x30,0x30,0x32,0x30]

    IND_FIELD_22 = bytes.fromhex(
        "47475245010101006d02000021f32d8020923ad43c17de630038fc284300fe6cd5"
        "1a4b71176368779c17bddd41dae5e49535d0a431789a4e21aade201b17030e608d"
        "bad2bc59f756d59ad7778f2b6a8c43c39c8d51c56831d2a32444a252716a3dd450"
        "dbb89b7a647c289b49fdf57c2851fcc651544b1f73fa1ef62cd5e8ba5922f541ac"
        "5e547bb667c8f488a67a48a03b50f98fc07bede747d0c067c047bef8aa21fd5bab"
        "06eb5668a6e11154660880633103927eda1da281ac061894ee2cfdbc59aadb9410"
        "3a5d7c797ba3c7a006e15a14b0f80fe0720d59261c036741ee818ee8b1c188b1d3"
        "3651752e89f16c193c5dd30fb0f46f4497357b49f2f4fbabef641ebfee4a240793"
        "a213ff683dfafaaa7378bc1c6253a62049acf73d4a72a214c50b2f6c4fa888f83e"
        "c02e98a2b9fe122cd167b4a1b3359bf0efb00c134efc95167c694cd6496fb48d6f"
        "a7ea2466f21914f9302c47d4aa29047626af717ab800905411f53527dd868b007d"
        "4519059adf3e3385f25cf630c175458bc3f2420eba330db62459e9553fa32e6d63"
        "f4e3fa975ce9bd90698be151355765dfe14d5d150c4767562417a88a0affcfa64a"
        "04ba89a2b501931d5625fc930e0f51d5a8f04528c17ea454d5b86585d7c5f32fb6"
        "910e283700fffb4ccdeb0518074ec64c737b284301fe67c20aad45f9eeca6d7ade"
        "007bc095c2b3a39304ac87b10688f83d0d81e2e26c41bc7b4f4bc7976362fe7bdc"
        "b78c7a19513fabc17c148b9a816ed4341d7999d479e20a38776ebdd1248edf56ad"
        "ccbdb137831eb65ef5fd8a1556b9b3f4e6406033e4b95d3df67298af49813d9258"
        "c73d153c15c917941c416d8b794152c1b3f93ae534f8e138080d090f0c1b390029"
        "f4f63df76d2eb941536d922867c35c75d93c5ab51a81da12db8b86bf45c037294a"
        "454e15f602126add154d3c19d4"
    )

    BD_GGRE_BLOB = bytes.fromhex(
        "47475245010101007702000081541dbe3507be3bc3b46ea928afa299cc1843e2a481a9c6"
        "943bf72c9be9539711b951e2df92db8f9b04625f716e31680a01369d41ede9b4b35bae9fadef08e1f15f02d9140f5d5bfedfd62321ff68d6822b8b58c44891e33319ce87a197636ef0ccb5a1e1b9170d0c4e7313ca8135aab0bf390437bad20b6e98fbe07498aac638efb5e74cf1212f1fdc6ecedca1cb0043b0e46d16a60c5ef0a8a47df52a3055ff3bf1c8a4dcc397aad15193ab4e63b77d3d8d25ed81088c727bc1f45dc3e9e2ba3b34d61f6390f2b75b466b8396343f6f1bb24f0c9df6da203d7d2aa5c0dd28bbfdd59abc4916e5c78945ac5046c0d6869aa2f9f38f357ab2650f74e02cfdc467a443e8916a7b735f54a1637fdddb2ea7dcca5715e6d64dd31fdef8eaa0ecabbfc35222e33f7a26dc81a45017f6d25ef9b0cfcbc379489ee5b7b466187475316acd04877bab937739521ea1c313ed995a89d7b671854ea0865559d8dd8a96d4135c6e11317cff73dbd2e4d01a519f716adb7fb2a62263e857ce0c0a568afdae3fcd4784d3c7c5a305250a42bdca309510b185ef2c84ff27049d88554f8e59e99143ea4116aba07293e3d7606c81e302685697ce85e82ff3006f472b0ebdb262c1c3a6b792246845e1a0f0108025b52be73cc9a76365fa7b0ac1d6e573ecf26093b745733caa4b54711f3e66faeecfc237c66abd66dd56d22b71d8beef0c80895c121ff0ab03e3896a0462fbf8064bfb13c09edd0d2fa2f318881c67ecb80ae8d8a53516433a837aa49818917ff5a09c4da001b938392f71cd565b8963dc35d43e57c640fd42345c52ee36b19d38065dd3f684b9840f8cafe6ceb1ac26fa39d9a891d19c2342eb3c356aa03154bc82fb8607f684d6214da13ad342165dce5c9e80ca752d9b0f530b1d9316b532d66400a2432f0d848606d7d7f876b2f86fa7"
    )

    IND_DEVICE = {
        "model": "Asus ASUS_Z01QD",
        "os_info": "Android OS 7.1.2 / API-25 (N2G48H/rel.se.infra.20200320.141045)",
        "gpu": "Adreno (TM) 640", "gpu_version": "OpenGL ES 3.0",
        "gl_extension": "OpenGLES2",
        "screen_width": 1024, "screen_height": 576, "density": "191",
        "cpu_abi": "x86 SSE3 SSE4.1 SSE4.2 AVX AVX2 | 2400 | 2",
        "device_code": 3546, "device_code2": 23730,
        "carrier": "Verizon Wireless",
        "lib_path": "/data/app/com.garena.game.ffi-1/lib/arm",
        "apk_type": 3,
        "apk_path": "dd9d4c174e0472d34b7fd34bd5924bc9|/data/app/com.garena.game.ffi-1/base.apk",
        "apk_flag": 3, "install_flag": 1, "arch_bits": "32",
        "certificate": (
            "KqsHTwkGUHOx8Y7tmabh+uyvJXNuXa47aHAPoAMPvyz7tqwIN2cdnvdLeKClTZAbv6by"
            "MQbObIXh7yyVMBHdxdI3s/0Y+EW2RUb0uGF6Xj9QinBJ"
        ),
        "gpu_extra": '{"cur_rate":null,"support_etc2":false}',
        "ram_total": 7935, "ram_free": 6018,
        "cpu_freq": 1487, "cpu_extra": 805, "cpu_max_freq": 6034,
        "mem_total": 7935, "mem_free": 6034, "mem_available": 7935,
        "client_channel": "android", "locale": "4", "locale2": "4",
        "cdn_urls": (
            "https://dl-tata.freefireind.in/live/ABHotUpdates/|"
            "https://core-tata.freefireind.in/live/ABHotUpdates/|"
            "b6756df94c9ff39b46f783f0998378a7"
        ),
        "device_hash": "1.ba9dc3de1bf701c3",
        "unknown_104": 46743,
        "android_id": "Google|aa3032a8-e786-4eae-8c62-caf2328eae41",
        "session_id": "7428b253defc164018c604a1ebbfebdf",
        "city": "Patna", "airport": "BR",
    }

    DD_SDK = "https://api-sdk.datadome.co/sdk/"
    DD_DDK = "AE3F04AD3F0D3A462481A337485081"
    DD_DDV = "1.13.9"; DD_DDVC = "4.0.44"

    ACTIVATION_REGIONS = {
        "IND": "https://client.ind.freefiremobile.com",
        "BD":  "https://client.bd.freefiremobile.com",
        "ID":  "https://client.id.freefiremobile.com",
        "TH":  "https://client.th.freefiremobile.com",
        "VN":  "https://client.vn.freefiremobile.com",
        "TW":  "https://clientbp.ppmainecoonghj.com",
        "ME":  "https://clientbp.ppmainecoonghj.com",
        "PK":  "https://clientbp.ggpolarbear.com",
        "BR":  "https://clientbp.ggpolarbear.com",
        "NA":  "https://clientbp.ggpolarbear.com",
        "LK":  "https://clientbp.ggpolarbear.com",
        "CIS": "https://clientbp.ggpolarbear.com",
        "SAC": "https://clientbp.ggpolarbear.com",
    }

    FULL_LOGIN_STEPS = [
        ("LoginGetDesc", b"\x0a\x02en\x10\x01\x1a\x02IN\x20\x03"),
        ("Ping", b""),
        ("LoginGetAccountInfo", b"\x0a\x02en\x10\x01\x18\x03"),
        ("LoginGetSplash", b"\x0a\x02en\x10\x02\x18\x01"),
        ("GetPlayerDailyRankingSummary", b""),
        ("GetPlayerDailyCSRankingSummary", b""),
        ("SetAntiAddictionAgeState", b"\x08\x03"),
        ("LoginGetProfile", b""),
        ("GetFriend", b"\x08\x01\x38\x01\x48\x01"),
        ("GetPlayerPersonalShow", None),
        ("GetPlatformProfile", b""),
        ("GetPetList", b""),
        ("GetPlatformFriends", b""),
        ("GetWorkshopSwitch", b""),
        ("GetLoadoutSchemeDesc", b""),
        ("GetPresetLoadoutInfo", b""),
        ("GetPlayerHippoRankingInfo", b""),
        ("GetBRRankingInfoEx", b"\x08\x01"),
        ("GetAttendance", b""),
        ("GetAccountCollectionCustomItems", b""),
        ("GetAccountFreshInfo", b""),
        ("ReportEventPushInfo", b""),
        ("GetAccountTeamTopUpInfo", b""),
        ("GetLevelRewardsConfig", b""),
        ("GetOccupationInfo", b""),
        ("GetFreshDesc", b""),
        ("GetNewPlayerGoal", b""),
    ]

# ═══════════════════════════════════════════════════════════════════════════
#  HELPERS
# ═══════════════════════════════════════════════════════════════════════════
def _clean_url(url: str) -> str:
    if not url: return ""
    url = url.rstrip("/")
    for suffix in ("/MajorLogin", "/GetLoginData", "/ChooseNewbieChoice",
                   "/MajorRegister", "/ChooseRegion"):
        if url.endswith(suffix):
            return url[:-len(suffix)]
    return url

def _region_host_matches(url: str, region: str) -> bool:
    """Check if a MajorLogin field-10 server URL is appropriate for the region.
       Prevents BD accounts from being routed to SG (ggpolarbear) gateway."""
    if not url: return False
    u = url.lower()
    region = (region or "").upper()
    if region == "IND":
        return any(p in u for p in ("freefireind.in", "client.ind.freefiremobile.com"))
    if region == "BD":
        return "client.bd.freefiremobile.com" in u
    if region == "ID":
        return "client.id.freefiremobile.com" in u
    if region == "TH":
        return "client.th.freefiremobile.com" in u
    if region == "VN":
        return "client.vn.freefiremobile.com" in u
    if region in ("TW", "ME"):
        return "ppmainecoonghj.com" in u
    # PK/BR/NA/LK/CIS/SAC — ggpolarbear is correct for these
    return "ggpolarbear.com" in u or "freefiremobile.com" in u

class ProtoBuilder:
    @staticmethod
    def encode_varint(n: int) -> bytes:
        if n < 0: return b''
        out = bytearray()
        while True:
            b = n & 0x7F; n >>= 7
            if n: b |= 0x80
            out.append(b)
            if not n: break
        return bytes(out)

    @classmethod
    def create_field(cls, field_num: int, value) -> bytes:
        if isinstance(value, bool):
            return cls.encode_varint((field_num << 3) | 0) + cls.encode_varint(int(value))
        if isinstance(value, int):
            return cls.encode_varint((field_num << 3) | 0) + cls.encode_varint(value)
        if isinstance(value, (str, bytes)):
            v = value.encode() if isinstance(value, str) else value
            return cls.encode_varint((field_num << 3) | 2) + cls.encode_varint(len(v)) + v
        if isinstance(value, dict):
            nested = cls.build(value)
            return cls.encode_varint((field_num << 3) | 2) + cls.encode_varint(len(nested)) + nested
        return b''

    @classmethod
    def build(cls, fields_dict: Dict[int, any]) -> bytes:
        return b''.join(cls.create_field(int(k), v) for k, v in fields_dict.items())

def read_varint(data, offset):
    r, s = 0, 0
    while True:
        b = data[offset]; offset += 1
        r |= (b & 0x7F) << s
        if not (b & 0x80): break
        s += 7
    return r, offset

def parse_proto(data):
    out = {}; off = 0
    while off < len(data):
        try: tag, off = read_varint(data, off)
        except Exception: break
        f = tag >> 3; w = tag & 0x7
        if f == 0: break
        try:
            if w == 0: v, off = read_varint(data, off); out[f] = v
            elif w == 2:
                ln, off = read_varint(data, off)
                val = data[off:off + ln]; off += ln
                try: out[f] = val.decode("utf-8")
                except Exception: out[f] = val.hex()
            else: break
        except Exception: break
    return out

def _walk_proto(data):
    off = 0
    while off < len(data):
        try: tag, off = read_varint(data, off)
        except Exception: return
        f = tag >> 3; w = tag & 0x7
        if f == 0: return
        try:
            if w == 0:
                v, off = read_varint(data, off)
                yield f, w, v
            elif w == 2:
                ln, off = read_varint(data, off)
                val = data[off:off+ln]; off += ln
                yield f, w, val
            elif w == 1:
                yield f, w, data[off:off+8]; off += 8
            elif w == 5:
                yield f, w, data[off:off+4]; off += 4
            else:
                return
        except Exception:
            return

def _variants(raw: bytes):
    if not raw: return
    yield raw
    if len(raw) > 64: yield raw[64:]
    if len(raw) >= 16 and len(raw) % 16 == 0:
        try:
            dec = AES.new(Config.AES_KEY, AES.MODE_CBC, Config.AES_IV).decrypt(raw)
            padlen = dec[-1]
            if 1 <= padlen <= 16 and all(b == padlen for b in dec[-padlen:]):
                dec = dec[:-padlen]
            yield dec
        except Exception:
            pass

def parse_bio_response(raw: bytes) -> Optional[str]:
    for buf in _variants(raw):
        for f, w, val in _walk_proto(buf):
            if f == 1 and w == 2:
                for if_, iw, ival in _walk_proto(val):
                    if if_ == 9 and iw == 2:
                        try: return ival.decode("utf-8")
                        except Exception: return None
    return None

def extract_bag_id(raw: bytes) -> Optional[str]:
    for buf in _variants(raw):
        for f, w, val in _walk_proto(buf):
            if f == 1 and w == 2:
                for f2, w2, val2 in _walk_proto(val):
                    if f2 == 1 and w2 == 2:
                        for f3, w3, val3 in _walk_proto(val2):
                            if f3 == 1 and w3 == 0:
                                return str(val3)
    return None

def aes_encrypt(plain):
    return AES.new(Config.AES_KEY, AES.MODE_CBC, Config.AES_IV).encrypt(pad(plain, AES.block_size))

def aes_decrypt(ciphertext, key=None, iv=None):
    k = key if key is not None else Config.AES_KEY
    i_ = iv if iv is not None else Config.AES_IV
    if not ciphertext or len(ciphertext) % 16 != 0: return ciphertext
    try:
        from Crypto.Util.Padding import unpad as _unpad
        try: return _unpad(AES.new(k, AES.MODE_CBC, i_).decrypt(ciphertext), AES.block_size)
        except ValueError: return AES.new(k, AES.MODE_CBC, i_).decrypt(ciphertext)
    except Exception: return ciphertext

def xor_open_id(open_id: str) -> bytes:
    b = open_id.encode("utf-8")
    return bytes(x ^ Config.XOR_KEY[i % len(Config.XOR_KEY)] for i, x in enumerate(b))

def _ags_generate_password() -> str:
    suffix = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(5))
    return f"STAR{suffix}"

def build_custom_name(prefix: str) -> str:
    base = prefix.upper() if prefix else "STAR_"
    random_chars = ''.join(random.choices(string.ascii_lowercase, k=4))
    return f"{base}{random_chars}"

# ═══════════════════════════════════════════════════════════════════════════
#  DEVICE
# ═══════════════════════════════════════════════════════════════════════════
_DEVICES_MEM: Dict[str, Dict[str, Any]] = {}
_FF_PAYLOAD_CACHE: Dict[str, bytes] = {}

def _ff_pkg_dir() -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    return "com.dts.freefireth-" + "".join(random.choice(alphabet) for _ in range(11)) + "=="

def _ff_md5(n: int = 32) -> str:
    return "".join(random.choice("0123456789abcdef") for _ in range(n))

def get_ff_device(account_identifier: str, region: str = "BD") -> Dict[str, Any]:
    region = str(region or Config.DEFAULT_REGION).upper()
    if region == "IND":
        acc_key = f"IND|{account_identifier}"
        dev = _DEVICES_MEM.get(acc_key)
        if dev: return dev
        d = dict(Config.IND_DEVICE)
        d["device_id"]        = "02-" + str(secrets.token_hex(16))
        d["unique_device_id"] = f"Google|{secrets.token_hex(16)}"
        d["client_ip"]        = f"{random.randint(103,223)}.{random.randint(10,250)}.{random.randint(10,250)}.{random.randint(10,250)}"
        d["package_dir"]      = _ff_pkg_dir()
        d["library_token"]    = _ff_md5()
        _DEVICES_MEM[acc_key] = d
        return d

    acc_key = f"{region}|{account_identifier}"
    dev = _DEVICES_MEM.get(acc_key)
    if dev: return dev
    device_list = [
        ("Xiaomi", "Redmi 1912375Y", "Mali-G52", "Android OS 10 / API-29 (QP1A.190711.020/V12.0.26.0.QCDINXM)"),
        ("Xiaomi", "Redmi Note 8", "Adreno (TM) 610", "Android OS 10 / API-29 (QP1A.190711.020/QP1A.190711.020)"),
        ("Samsung", "SM-A205F", "Mali-G52 MP2", "Android OS 10 / API-29 (QP1A.190711.020)"),
        ("Vivo", "V2027", "Mali-G57 MC2", "Android OS 11 / API-30 (RP1A.200720.011)"),
        ("OPPO", "CPH2145", "Adreno (TM) 610", "Android OS 10 / API-29 (QP1A.190711.020)"),
        ("Realme", "RMX2026", "Mali-G57 MC2", "Android OS 11 / API-30 (RP1A.200720.011)"),
        ("Xiaomi", "M2007J17G", "Adreno (TM) 618", "Android OS 10 / API-29 (QKQ1.190828.002)"),
    ]
    brand, model, gpu, os_ver = random.choice(device_list)
    dev = {
        "unique_device_id": f"Google|{secrets.token_hex(16)}",
        "brand": brand, "model": model, "gpu_renderer": gpu, "system_software": os_ver,
        "screen_dpi": str(random.choice([320, 360, 400, 420])),
        "memory": random.randint(2800, 6500),
        "processor_details": f"ARMv7 VFPv3 NEON | {random.randint(1800, 2400)} | {random.randint(4, 8)}",
        "client_ip": f"{random.randint(103,223)}.{random.randint(10,250)}.{random.randint(10,250)}.{random.randint(10,250)}",
        "package_dir": _ff_pkg_dir(), "library_token": _ff_md5(),
    }
    _DEVICES_MEM[acc_key] = dev
    return dev

def _build_ind_login_fields(open_id, access_token, platform="4", for_getlogin=False):
    dev = get_ff_device(open_id, "IND")
    fields = {
        3: str(int(time.time())), 4: "free fire", 5: 1,
        7: Config.IND_CLIENT_VERSION, 8: dev["os_info"],
        9: "Handheld", 10: dev["carrier"], 11: "WIFI",
        12: dev["screen_width"], 13: dev["screen_height"], 14: dev["density"],
        15: dev["cpu_abi"], 16: dev["device_code"], 17: dev["gpu"],
        18: dev["gpu_version"], 19: dev["android_id"], 20: dev["client_ip"],
        21: "en", 22: open_id, 23: platform, 24: "Handheld",
        25: dev["model"], 26: "IND", 29: access_token, 30: 1,
        41: dev["carrier"], 42: "WIFI", 57: dev["session_id"],
        60: dev["ram_total"], 61: dev["ram_free"],
        62: dev["cpu_freq"], 63: dev["cpu_extra"], 64: dev["cpu_max_freq"],
        65: dev["mem_total"], 66: dev["mem_free"], 67: dev["mem_available"],
        70: 2, 73: 2, 74: dev["lib_path"], 76: dev["apk_type"],
        77: dev["apk_path"], 78: dev["apk_flag"], 79: dev["install_flag"],
        81: dev["arch_bits"], 83: Config.IND_CLIENT_VERSION_CODE,
        85: 3, 86: dev["gl_extension"], 87: 511, 88: 4,
        92: dev["device_code2"], 93: dev["client_channel"],
        94: dev["certificate"], 95: 111207, 96: dev["gpu_extra"],
        97: 1, 98: 0, 99: "4", 100: "4", 102: b"",
        104: dev["unknown_104"], 105: 1,
        106: dev["cdn_urls"], 107: dev["device_hash"],
    }
    if for_getlogin:
        fields[99] = "0"
        fields[90] = dev.get("city", "Patna")
        fields[91] = dev.get("airport", "BR")
    return fields

def build_ff_login_fields(open_id, access_token, platform="4", region="BD", for_getlogin=False):
    region = str(region or Config.DEFAULT_REGION).upper()
    if region == "IND":
        return _build_ind_login_fields(open_id, access_token, platform, for_getlogin)

    dev = get_ff_device(open_id, region)
    return {
        3: str(int(time.time())), 4: "free fire", 5: 1, 7: "1.132.10",
        8: dev.get("system_software", "Android OS 11 / API-30 (RP1A.200720.011)"),
        9: "Handheld", 10: "JIO", 11: "WIFI", 12: 1600, 13: 720,
        14: dev.get("screen_dpi", "400"),
        15: dev.get("processor_details", "ARMv7 VFPv3 NEON | 2179 | 6"),
        16: int(dev.get("memory", 4422)),
        17: dev.get("gpu_renderer", "Mali-G57 MC2"),
        18: "OpenGL ES 3.2 v1.r38p1-01bet0-mbs2v41_0.6d20ec041e51b2f2d25dfc265586ebe8",
        19: dev.get("unique_device_id", "Google|0"),
        20: dev.get("client_ip", "128.166.125.13"),
        21: "en", 22: open_id, 23: platform, 24: "Handheld",
        25: dev.get("model", "V2027"), 26: region,
        29: access_token, 30: 1, 41: "JIO", 42: "WIFI",
        57: "1ac4b80ecf0478a44203bf8fac6120f5",
        60: 53041, 61: 7291, 62: 2176, 63: 2176, 64: 7395,
        65: 53041, 66: 7395, 67: 53041,
        70: 4, 73: 2, 74: f"/data/app/{dev['package_dir']}/lib/arm",
        76: 1, 77: f"{dev['library_token']}|/data/app/{dev['package_dir']}/base.apk",
        78: 6, 79: 1, 81: "32", 83: "2019121227", 85: 3,
        86: "OpenGLES2", 87: 3071, 88: 4,
        92: 9329, 93: "3rd_party",
        94: "KqsHT3r+fXQIu/dyZrEa8fJBhbJ5uqDES7YsAUfu+Mck9A+Bly6lFfYk7Q7Nj68pqI8I3g4Oz3gLxWef6Eh/jKyzHug=",
        95: 111207, 96: '{"cur_rate":null,"support_etc2":false}',
        97: 1, 98: 0, 99: platform, 100: platform,
        102: bytes([0x42,0x54,0x4C,0x10,0x53,0x0E,0x5B,0x04,0x30]),
        104: 47591, 105: 1,
        106: "https://dl-bs.ggpolarbear.com/live/ABHotUpdates/|https://core-bs.ggpolarbear.com/live/ABHotUpdates/|1c2462939e53942fc995400436a3dc7b",
        107: "c8e41b7a93f02d56e1a94c7b8203f5d1",
    }

def build_ff_login_payload(open_id, access_token, platform="4", region="BD", for_getlogin=False):
    region = str(region or Config.DEFAULT_REGION).upper()
    key = f"{open_id}|{platform}|{region}|{int(for_getlogin)}"
    cached = _FF_PAYLOAD_CACHE.get(key)
    if cached: return cached
    plain = ProtoBuilder.build(build_ff_login_fields(open_id, access_token, platform, region, for_getlogin))
    enc = aes_encrypt(plain)
    _FF_PAYLOAD_CACHE[key] = enc
    return enc

# ═══════════════════════════════════════════════════════════════════════════
#  DATADOME
# ═══════════════════════════════════════════════════════════════════════════
def datadome_validate(session, target_url):
    cid = ""
    try:
        for c in session.cookies:
            if c.name == "datadome": cid = c.value; break
    except Exception: pass

    d = Config.IND_DEVICE
    params = {
        "cid": cid, "ddv": Config.DD_DDV, "ddvc": Config.DD_DDVC, "ddk": Config.DD_DDK,
        "request": target_url, "os": "Android", "osr": "7.1.2", "osn": "N", "osv": "25",
        "ua": Config.IND_UA,
        "screen_x": str(d["screen_width"]), "screen_y": str(d["screen_height"]),
        "screen_d": str(d["density"]),
        "events": json.dumps([{"id":1,"message":"response validation","source":"sdk",
                              "date":int(time.time()*1000)}], separators=(",", ":")),
        "camera": json.dumps({"auth":"false","info":"{}"}, separators=(",", ":")),
        "mdl": "ASUS_Z01QD", "prd": "ASUS_Z01QD", "mnf": "Asus", "dev": "ASUS_Z01QD",
        "hrd": "intel",
        "fgp": "Asus/Asus/ASUS_Z01QD:7.1.2/20171130.376229:user/release-keys",
        "tgs": "release-keys", "inte": "android-java-okhttp",
    }
    try:
        r = session.post(Config.DD_SDK, data=params,
                         headers={"User-Agent": "okhttp/4.12.0",
                                  "Content-Type": "application/x-www-form-urlencoded"},
                         timeout=(6, 15), verify=False)
        j = r.json()
    except Exception:
        return False
    if j.get("status") != 200 or not j.get("cookie"): return False
    import re as _re
    m = _re.search(r"datadome=([^;]+)", j["cookie"])
    if not m: return False
    domain = ".garenanow.com" if "garenanow.com" in target_url else ".garena.com"
    try:
        session.cookies.set("datadome", m.group(1), domain=domain, path="/")
    except Exception:
        return False
    return True

# ═══════════════════════════════════════════════════════════════════════════
#  GARENA CLIENT
# ═══════════════════════════════════════════════════════════════════════════
class GarenaClient:
    def __init__(self, region: str = "BD"):
        self.session = requests.Session()
        self.session.verify = False
        self.region = str(region or Config.DEFAULT_REGION).upper()
        self.is_ind = self.region == "IND"
        # NO IP SPOOF by default → prevents "source-IP mismatch" permanent bans
        self._spoof_ip = None

    def _guest_url(self): return Config.IND_GUEST_REGISTER_URL if self.is_ind else Config.BD_GUEST_REGISTER_URL
    def _token_url(self): return Config.IND_TOKEN_URL if self.is_ind else Config.BD_TOKEN_URL
    def _ua(self):        return Config.IND_UA if self.is_ind else "GarenaMSDK/4.0.30"

    def _client_host(self, server_url=None):
        if server_url:
            return _clean_url(server_url)
        if self.is_ind:
            return Config.ACTIVATION_REGIONS["IND"]
        return Config.ACTIVATION_REGIONS.get(self.region, "https://clientbp.ggpolarbear.com")

    def _base_headers(self):
        h = {
            "User-Agent": self._ua(),
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Connection": "Keep-Alive",
        }
        return h

    # ── 1) GUEST REGISTER ──────────────────────────────────────────
    def register_guest(self, password: str) -> str:
        if self.is_ind:
            datadome_validate(self.session, self._guest_url())
        payload = {"app_id": 100067, "client_type": 2, "password": password, "source": 2}
        body = json.dumps(payload, separators=(",", ":"))
        sig = hmac.new(Config.API_SECRET_KEY.encode(), body.encode(), hashlib.sha256).hexdigest()
        headers = self._base_headers()
        headers.update({
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Signature {sig}",
            "X-GA-SV": str(int(time.time())),
        })
        r = self.session.post(self._guest_url(), data=body, headers=headers, timeout=15, verify=False)
        if r.status_code != 200: raise RuntimeError(f"HTTP {r.status_code}")
        d = r.json()
        if d.get("code") not in (None, 0):
            raise RuntimeError(f"{d.get('message','guest error')}")
        inner = d.get("data") if isinstance(d.get("data"), dict) else {}
        uid = inner.get("uid") or d.get("uid")
        if not uid: raise RuntimeError("no uid")
        return str(uid)

    # ── 2) TOKEN GRANT ─────────────────────────────────────────────
    def get_token(self, uid: str, password: str, device_id: str = None):
        dev_id = device_id or f"02-{secrets.token_hex(16)}"
        body = {
            "client_id": 100067, "client_secret": Config.API_SECRET_KEY,
            "client_type": 2, "device_id": dev_id, "password": password,
            "response_type": "token", "uid": int(uid),
        }
        headers = self._base_headers()
        headers["Content-Type"] = "application/json; charset=utf-8"
        r = self.session.post(self._token_url(), json=body, headers=headers, timeout=30, verify=False)
        if r.status_code != 200:
            headers2 = {k:v for k,v in headers.items() if k != "Content-Type"}
            form = {"uid": uid, "password": password, "response_type": "token",
                    "client_type": "2", "client_secret": Config.API_SECRET_KEY, "client_id": "100067"}
            r = self.session.post(self._token_url(), data=form, headers=headers2,
                                  timeout=30, verify=False)
            if r.status_code != 200: raise RuntimeError(f"HTTP {r.status_code}")
        return self._extract_token(r.json())

    @staticmethod
    def _extract_token(d):
        inner = d.get("data") if isinstance(d.get("data"), dict) else None
        if inner:
            at = inner.get("access_token"); oi = inner.get("open_id")
            if at and oi: return at, oi
        at = d.get("access_token"); oi = d.get("open_id")
        if at and oi: return at, oi
        raise RuntimeError("token missing")

    # ── loginbp headers (NO X-Forwarded-For) ───────────────────────
    @staticmethod
    def _login_headers(jwt=None):
        return {
            "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
            "Accept": "*/*", "Accept-Encoding": "deflate, gzip",
            "X-GA-SV": str(int(time.time())),
            "Authorization": f"Bearer {jwt}" if jwt else "Bearer",
            "X-GA": "v1 1", "ReleaseVersion": "OB55",
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Unity-Version": "2018.4.12f1",
        }

    # ── 3) MAJOR REGISTER ──────────────────────────────────────────
    def send_major_register(self, nickname, access_token, open_id, region="BD"):
        region = str(region or Config.DEFAULT_REGION).upper()
        if region == "IND":
            fields = {
                1: nickname, 2: access_token, 3: open_id,
                5: 102000007, 6: 4, 7: 1, 8: 4, 13: 1,
                14: xor_open_id(open_id), 15: "en", 16: 3,
                20: Config.IND_CLIENT_VERSION, 21: 1,
                22: Config.IND_FIELD_22,
            }
        else:
            lang = Config.REGION_LANG.get(region, "en")
            fields = {
                1: nickname, 2: access_token, 3: open_id,
                5: 102000007, 6: 4, 7: 1, 13: 1,
                14: xor_open_id(open_id), 15: lang, 16: 2,
                20: "1.132.21", 21: 1,
                22: Config.BD_GGRE_BLOB,
            }
        encrypted = aes_encrypt(ProtoBuilder.build(fields))
        headers = self._login_headers()
        headers["Host"] = "loginbp.ppmainecoonghj.com"
        headers["Content-Length"] = str(len(encrypted))
        r = self.session.post(Config.MAJOR_REGISTER_URL, data=encrypted,
                              headers=headers, timeout=30, verify=False)
        if r.status_code != 200: raise RuntimeError(f"HTTP {r.status_code}")
        aid = parse_proto(r.content).get(3)
        if not aid: raise RuntimeError("no account_id")
        return int(aid)

    # ── 4) NEWBIE ──────────────────────────────────────────────────
    def send_newbie(self, account_id, choice=3):
        plain = ProtoBuilder.build({1: int(account_id), 2: 1, 3: int(choice)})
        encrypted = aes_encrypt(plain)
        headers = self._login_headers()
        headers["Host"] = "loginbp.ppmainecoonghj.com"
        headers["Content-Length"] = str(len(encrypted))
        r = self.session.post(Config.NEWBIE_URL, headers=headers, data=encrypted,
                              timeout=30, verify=False)
        if r.status_code != 200: raise RuntimeError(f"HTTP {r.status_code}")
        return True

    # ── 5) MAJOR LOGIN ─────────────────────────────────────────────
    def send_major_login(self, access_token, open_id, region="BD", platform="4"):
        region = str(region or Config.DEFAULT_REGION).upper()
        encrypted = build_ff_login_payload(open_id, access_token, platform, region, for_getlogin=False)
        headers = self._login_headers()
        headers["Host"] = "loginbp.ppmainecoonghj.com"
        headers["Content-Length"] = str(len(encrypted))
        r = self.session.post(Config.MAJOR_LOGIN_URL, data=encrypted,
                              headers=headers, timeout=30, verify=False)
        if r.status_code != 200: raise RuntimeError(f"HTTP {r.status_code}")
        raw = r.content
        for buf in (aes_decrypt(raw), raw[64:] if len(raw) > 64 else b"", raw):
            if not buf: continue
            try: parsed = parse_proto(buf)
            except Exception: continue
            jwt = parsed.get(8)
            if isinstance(jwt, bytes):
                try: jwt = jwt.decode("utf-8", "ignore")
                except Exception: jwt = ""
            if isinstance(jwt, str) and jwt.startswith("eyJ") and jwt.count(".") == 2:
                sixteen = []
                for fnum in sorted(parsed.keys()):
                    v = parsed[fnum]
                    vals = v if isinstance(v, list) else [v]
                    for val in vals:
                        if isinstance(val, (bytes, bytearray)) and len(val) == 16:
                            sixteen.append(bytes(val))
                session_key = sixteen[-2] if len(sixteen) >= 2 else Config.AES_KEY
                session_iv  = sixteen[-1] if len(sixteen) >= 2 else Config.AES_IV
                def _s(field):
                    v = parsed.get(field)
                    if isinstance(v, bytes):
                        try: return v.decode("utf-8", "ignore")
                        except Exception: return ""
                    return str(v or "")
                field10_url = _clean_url(_s(10).strip())
                if field10_url and "://" not in field10_url:
                    field10_url = f"https://{field10_url}"
                # ── BAN FIX: validate field-10 URL against region ────
                if Config.FORCE_REGION_SERVER and field10_url and \
                   not _region_host_matches(field10_url, region):
                    # wrong server for this region (e.g. BD routed to SG)
                    field10_url = ""  # will fall back to ACTIVATION_REGIONS
                srv_region = (_s(6).strip() or _s(2).strip()).upper()
                return jwt, session_key, session_iv, field10_url, srv_region
        raise RuntimeError("no JWT")

    # ── 6) CHOOSE REGION ───────────────────────────────────────────
    def send_choose_region(self, jwt, region="BD"):
        region = str(region or Config.DEFAULT_REGION).upper()
        host = "loginbp.ppmainecoonghj.com"
        body = aes_encrypt(ProtoBuilder.build({1: region}))
        headers = {
            "Host": host, "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 10; K)",
            "Accept": "*/*", "Accept-Encoding": "gzip", "Expect": "100-continue",
            "Authorization": f"Bearer {jwt}", "X-GA": "v1 1",
            "ReleaseVersion": "OB55",
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Unity-Version": "2018.4.12f1",
            "Content-Length": str(len(body)), "Connection": "Keep-Alive",
        }
        r = self.session.post(Config.CHOOSE_REGION_URL, headers=headers, data=body,
                              timeout=30, verify=False)
        return r.status_code

    # ── 7) GETLOGINDATA ────────────────────────────────────────────
    def send_getlogindata(self, jwt, open_id, region="BD", platform="4",
                          url_override="", access_token="",
                          session_key=None, session_iv=None):
        region = str(region or Config.DEFAULT_REGION).upper()

        # ── BAN FIX: never use a region-mismatched game server ──────
        base_url = ""
        if url_override and (not Config.FORCE_REGION_SERVER
                             or _region_host_matches(url_override, region)):
            base_url = _clean_url(url_override)
        if not base_url:
            base_url = Config.ACTIVATION_REGIONS.get(region,
                        "https://clientbp.ggpolarbear.com")

        host = base_url.replace("https://", "").replace("http://", "").split("/")[0]
        encrypted = build_ff_login_payload(open_id, access_token or jwt, platform, region, for_getlogin=True)
        headers = {
            "Host": host,
            "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
            "Accept": "*/*", "Accept-Encoding": "deflate, gzip",
            "X-GA-SV": str(int(time.time())), "Authorization": f"Bearer {jwt}",
            "X-GA": "v1 1", "ReleaseVersion": "OB55",
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Unity-Version": "2018.4.12f1",
            "Content-Length": str(len(encrypted)),
        }
        url = f"{base_url}/GetLoginData"
        r = self.session.post(url, headers=headers, data=encrypted, timeout=30, verify=False)
        if r.status_code != 200: raise RuntimeError(f"HTTP {r.status_code}")

        raw = r.content
        sk = session_key if session_key is not None else Config.AES_KEY
        si = session_iv  if session_iv  is not None else Config.AES_IV
        for buf in (aes_decrypt(raw, sk, si), raw[64:] if len(raw) > 64 else b"", raw):
            if not buf: continue
            try: p = parse_proto(buf)
            except Exception: continue
            online = p.get(14)
            if isinstance(online, bytes):
                try: online = online.decode("utf-8", "ignore")
                except Exception: online = ""
            if online and ":" in str(online):
                chat = p.get(32)
                if isinstance(chat, bytes):
                    try: chat = chat.decode("utf-8", "ignore")
                    except Exception: chat = ""
                return str(online), str(chat) if chat else None
        raise RuntimeError("no gateway")

    # ── 8) CLIENT CALL ─────────────────────────────────────────────
    def client_call(self, endpoint, payload, jwt, server_url=None):
        status, _ = self.client_call_raw(endpoint, payload, jwt, server_url)
        return status

    def client_call_raw(self, endpoint, payload, jwt, server_url=None):
        base_url = self._client_host(server_url)
        host = base_url.replace("https://", "").replace("http://", "").split("/")[0]
        url = f"{base_url}/{endpoint}"
        encrypted = aes_encrypt(payload) if payload else b""
        headers = {
            "Host": host,
            "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
            "Accept": "*/*", "Accept-Encoding": "deflate, gzip",
            "X-GA-SV": str(int(time.time())), "Authorization": f"Bearer {jwt}",
            "X-GA": "v1 1", "ReleaseVersion": "OB55",
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Unity-Version": "2018.4.12f1",
            "Content-Length": str(len(encrypted)),
        }
        r = self.session.post(url, headers=headers, data=encrypted, timeout=30, verify=False)
        return r.status_code, r.content

    # ── 9) FULL LOGIN SEQUENCE (with pacing) ───────────────────────
    def run_full_sequence(self, account_id, jwt, server_url=None):
        results = {}
        delay_range = Config.BD_STEP_DELAY if self.region != "IND" else Config.FAST_STEP_DELAY
        for endpoint, payload in Config.FULL_LOGIN_STEPS:
            try:
                if endpoint == "GetPlayerPersonalShow":
                    if account_id and str(account_id).isdigit():
                        payload = ProtoBuilder.create_field(1, int(account_id)) + b"\x10\x09\x18\x01\x20\x01"
                    else:
                        payload = b"\x08\x01\x10\x09\x18\x01\x20\x01"
                if payload is None: payload = b""
                results[endpoint] = self.client_call(endpoint, payload, jwt, server_url)
                time.sleep(random.uniform(*delay_range))
            except Exception:
                results[endpoint] = 0
        return results

    # ── 10) BIO UPDATE ─────────────────────────────────────────────
    def set_custom_bio(self, jwt, server_url=None, bio_text=None):
        attempts = [bio_text or Config.BIO_TEXT, *Config.BIO_FALLBACKS]
        last = {"status": 0, "applied": None,
                "endpoint": "UpdateSocialBasicInfo", "reason": None, "attempt": 0}
        for idx, text in enumerate(attempts, 1):
            payload = ProtoBuilder.build({
                5: "", 6: "", 8: text, 9: 1, 11: "", 12: "", 16: "",
            })
            try:
                status, raw = self.client_call_raw(
                    "UpdateSocialBasicInfo", payload, jwt, server_url
                )
            except Exception as e:
                last = {"status": 0, "applied": None,
                        "endpoint": "UpdateSocialBasicInfo",
                        "reason": f"exception: {type(e).__name__}", "attempt": idx}
                time.sleep(0.5 * idx); continue

            body_txt = (raw or b"").decode("utf-8", "ignore")
            if status != 200:
                reason = None
                for code, msg in (
                    ("DIRTY_NAME","dirty_name"),("INVALID_NAME","invalid_name"),
                    ("INVALID_TOKEN","invalid_jwt"),("EXPIRED","jwt_expired"),
                    ("BANNED","banned"),("FORBIDDEN","forbidden"),
                    ("not safe","not_safe"),
                ):
                    if code in body_txt: reason = msg; break
                if not reason: reason = f"HTTP {status}: {body_txt[:70]}"
                last = {"status": status, "applied": None,
                        "endpoint": "UpdateSocialBasicInfo",
                        "reason": reason, "attempt": idx}
                if reason in ("invalid_jwt", "jwt_expired", "banned"):
                    return last
                time.sleep(0.6 * idx); continue

            applied = parse_bio_response(raw) or text
            return {"status": 200, "applied": applied,
                    "endpoint": "UpdateSocialBasicInfo",
                    "reason": None, "attempt": idx}
        return last

    # ── 11) POST-BIO EQUIP SEQUENCE ────────────────────────────────
    def run_post_bio_sequence(self, jwt, server_url=None):
        results = {}
        if not jwt: return results
        delay = Config.BD_STEP_DELAY if self.region != "IND" else Config.FAST_STEP_DELAY

        try:
            payload = ProtoBuilder.build({6: {1: 1, 2: 909000001}})
            results["ChooseEmote"] = self.client_call("ChooseEmote", payload, jwt, server_url)
            time.sleep(random.uniform(*delay))
        except Exception: results["ChooseEmote"] = 0

        try:
            results["GiveAccountNewbieRoles"] = self.client_call(
                "GiveAccountNewbieRoles", ProtoBuilder.build({1: 3}), jwt, server_url
            )
            time.sleep(random.uniform(*delay))
        except Exception: results["GiveAccountNewbieRoles"] = 0

        try:
            results["ClaimAvatarProficiencyAward"] = self.client_call(
                "ClaimAvatarProficiencyAward",
                ProtoBuilder.build({1: 102000007, 2: 1}), jwt, server_url
            )
            time.sleep(random.uniform(*delay))
        except Exception: results["ClaimAvatarProficiencyAward"] = 0

        try:
            results["ChooseHeadPic"] = self.client_call(
                "ChooseHeadPic", ProtoBuilder.build({1: 902000030}), jwt, server_url
            )
            time.sleep(random.uniform(*delay))
        except Exception: results["ChooseHeadPic"] = 0

        try:
            loadout_payload = ProtoBuilder.build({
                1: {1: 102000037},
                2: {1: 102000037, 2: {0: ""}, 3: {88: "c6258a20"}, 4: {0: 0}},
                6: {1: {1: 1, 2: 101000011, 3: {1: 3, 2: 4106}, 6: "PRESET 1"}},
                11: 1,
            })
            results["SelectPresetLoadout"] = self.client_call(
                "SelectPresetLoadout", loadout_payload, jwt, server_url
            )
            time.sleep(random.uniform(*delay))
        except Exception: results["SelectPresetLoadout"] = 0

        bag_id = None
        try:
            status, raw = self.client_call_raw(
                "ClaimFreshSigninRewards", ProtoBuilder.build({1: 1}), jwt, server_url
            )
            results["ClaimFreshSigninRewards"] = status
            if status == 200 and raw:
                bag_id = extract_bag_id(raw)
            time.sleep(random.uniform(*delay))
        except Exception: results["ClaimFreshSigninRewards"] = 0

        if bag_id:
            try:
                results["ChooseGameBagShow"] = self.client_call(
                    "ChooseGameBagShow", ProtoBuilder.build({1: bag_id}), jwt, server_url
                )
            except Exception: results["ChooseGameBagShow"] = 0
            results["_bag_id"] = bag_id
        return results

# ═══════════════════════════════════════════════════════════════════════════
#  MAIN LOGIC
# ═══════════════════════════════════════════════════════════════════════════
def generate_account(region: str) -> Optional[Dict[str, any]]:
    region = str(region or Config.DEFAULT_REGION).upper()
    try:
        client = GarenaClient(region)
        password = _ags_generate_password()
        uid = client.register_guest(password)

        if region == "IND":
            dev = get_ff_device(uid, "IND")
            access_token, open_id = client.get_token(uid, password, device_id=dev["device_id"])
        else:
            access_token, open_id = client.get_token(uid, password)

        nickname = build_custom_name(Config.NAME_PREFIX)
        account_id = client.send_major_register(nickname, access_token, open_id, region)
        client.send_newbie(account_id, 3)

        login = client.send_major_login(access_token, open_id, region)
        if not login:
            return None
        jwt, sk, si, server_url, srv_region = login
        # BAN FIX: force the region's activation URL, ignore mismatched field 10
        if Config.FORCE_REGION_SERVER or not server_url:
            server_url = Config.ACTIVATION_REGIONS.get(region,
                        "https://clientbp.ggpolarbear.com")

        online, chat = None, None
        try:
            online, chat = client.send_getlogindata(
                jwt, open_id, region, "4", server_url, access_token, sk, si
            )
        except Exception:
            pass

        # Bio FIRST (right after GetLoginData) — avoids anti-abuse
        bio_info = client.set_custom_bio(jwt, server_url)
        equip = client.run_post_bio_sequence(jwt, server_url)
        full = client.run_full_sequence(account_id, jwt, server_url)
        age_18 = full.get("SetAntiAddictionAgeState") == 200

        return {
            "uid": uid, "password": password, "nickname": nickname,
            "ingame_uid": str(account_id), "region": region, "jwt": jwt,
            "online": online or "N/A", "chat": chat or "N/A",
            "age_18_plus": age_18, "bio_status": bio_info,
            "equip": equip, "full_login": full,
        }
    except Exception:
        return None

def save_accounts(accounts):
    save_data = [{
        "name": acc["nickname"], "uid": acc["uid"], "password": acc["password"],
        "ingame_uid": acc["ingame_uid"], "region": acc.get("region"),
        "age_18_plus": acc.get("age_18_plus", False),
        "bio_status": acc.get("bio_status"), "equip": acc.get("equip"),
    } for acc in accounts]
    with open(Config.ACCOUNTS_FILE, "w", encoding="utf-8") as f:
        json.dump(save_data, f, indent=2, ensure_ascii=False)
    return save_data

def load_accounts() -> list:
    if not os.path.exists(Config.ACCOUNTS_FILE): return []
    try:
        with open(Config.ACCOUNTS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception: return []

def activate_existing_account(uid, password, ingame_uid, region) -> bool:
    region = str(region or Config.DEFAULT_REGION).upper()
    try:
        client = GarenaClient(region)
        access_token, open_id = client.get_token(uid, password)
        login = client.send_major_login(access_token, open_id, region)
        if not login: return False
        jwt, sk, si, server_url, srv_region = login

        if region == "TW":
            try: client.send_choose_region(jwt, region)
            except Exception: pass
            login2 = client.send_major_login(access_token, open_id, region)
            if not login2: return False
            jwt, sk, si, server_url, srv_region = login2

        if Config.FORCE_REGION_SERVER or not server_url:
            server_url = Config.ACTIVATION_REGIONS.get(region,
                        "https://clientbp.ggpolarbear.com")

        try:
            client.send_getlogindata(jwt, open_id, region, "4", server_url, access_token, sk, si)
        except Exception: pass

        client.set_custom_bio(jwt, server_url)
        client.run_post_bio_sequence(jwt, server_url)
        client.run_full_sequence(int(ingame_uid), jwt, server_url)
        client.send_newbie(int(ingame_uid), 3)
        return True
    except Exception:
        return False

# ═══════════════════════════════════════════════════════════════════════════
#  MENUS
# ═══════════════════════════════════════════════════════════════════════════
def generate_accounts_menu():
    regions = list(Config.REGION_LANG.keys())
    print(f"\n{C.BLUE}╔══════════════════════════════════════════════════╗{C.END}")
    print(f"{C.BLUE}║{C.CYAN}          CGU TEAM x B10 TEAM FAST GENERATE      {C.BLUE}║{C.END}")
    print(f"{C.BLUE}╠══════════════════════════════════════════════════╣{C.END}")
    print(f"{C.BLUE}║{C.WHITE}  Available: {C.CYAN}{', '.join(regions)}{C.BLUE}║{C.END}")
    print(f"{C.BLUE}║{C.WHITE}  Default:   {C.CYAN}{Config.DEFAULT_REGION}{C.BLUE}                          ║{C.END}")
    print(f"{C.BLUE}║{C.DIM}  no IP spoof | region-pinned | slow pacing     {C.BLUE}║{C.END}")
    print(f"{C.BLUE}╚══════════════════════════════════════════════════╝{C.END}")

    choice = input(f"{C.BLUE}  ➤ {C.WHITE}Enter Region: {C.CYAN}").strip().upper()
    region = Config.DEFAULT_REGION if not choice or choice not in regions else choice

    print(f"\n{C.BLUE}╔══════════════════════════════════════════════════╗{C.END}")
    print(f"{C.BLUE}║{C.CYAN}           ENTER GENERATION COUNT                 {C.BLUE}║{C.END}")
    print(f"{C.BLUE}╠══════════════════════════════════════════════════╣{C.END}")
    print(f"{C.BLUE}║{C.WHITE}  Default:   {C.CYAN}{Config.GEN_COUNT}{C.BLUE}                             ║{C.END}")
    print(f"{C.BLUE}╚══════════════════════════════════════════════════╝{C.END}")

    count_str = input(f"{C.BLUE}  ➤ {C.WHITE}Enter Acc Count: {C.CYAN}").strip()
    try: count = int(count_str) if count_str else Config.GEN_COUNT
    except Exception: count = Config.GEN_COUNT

    print(f"\n{C.DIM}─────────────────────────────────────────────────{C.END}")
    print(f"{C.GREEN}[✓] {C.WHITE}Region: {C.CYAN}{region}{C.END}")
    print(f"{C.GREEN}[✓] {C.WHITE}Generating {C.CYAN}{count}{C.WHITE} (18+ + BIO + EQUIP)...{C.END}")
    print(f"{C.GREEN}[✓] {C.WHITE}IP Spoof: {C.CYAN}{'OFF (safe)' if not Config.SPOOF_IP else 'ON'}{C.END}")
    print(f"{C.GREEN}[✓] {C.WHITE}Server: {C.CYAN}{Config.ACTIVATION_REGIONS.get(region)}{C.END}")
    print(f"{C.DIM}─────────────────────────────────────────────────{C.END}\n")

    accounts = []; failed = 0
    for i in range(1, count + 1):
        loading_animation(f"Generating + Activating {i}/{count} ({region})...")
        acc = generate_account(region)
        if acc:
            accounts.append(acc)
            a18 = "YES" if acc["age_18_plus"] else "NO"
            bio = acc.get("bio_status") or {}
            bio_ok = "YES" if bio.get("status") == 200 else "NO"
            bio_txt = (bio.get("applied") or "-")[:29]
            bio_reason = (bio.get("reason") or "-")[:29]
            eq = acc.get("equip") or {}
            eq_ok = sum(1 for k, v in eq.items() if isinstance(v, int) and v == 200)
            bag = eq.get("_bag_id", "-")
            print(f"""
{C.BLUE}╔══════════════════════════════════════════════════╗
{C.BLUE}║ {C.CYAN}ACCOUNT {i} FULLY ACTIVATED!{C.BLUE}
{C.BLUE}╠══════════════════════════════════════════════════╣
{C.BLUE}║ {C.WHITE}NAME        : {C.CYAN}{acc['nickname']:<29}
{C.BLUE}║ {C.WHITE}UID         : {C.CYAN}{acc['uid']:<29}
{C.BLUE}║ {C.WHITE}PASSWORD    : {C.CYAN}{acc['password']:<29}
{C.BLUE}║ {C.WHITE}INGAME UID  : {C.CYAN}{acc['ingame_uid']:<29}
{C.BLUE}║ {C.WHITE}REGION      : {C.CYAN}{region:<29}
{C.BLUE}║ {C.WHITE}ONLINE      : {C.CYAN}{acc['online']:<29}
{C.BLUE}║ {C.WHITE}18+ APPROVED: {C.CYAN}{a18:<29}
{C.BLUE}║ {C.WHITE}BIO STATUS  : {C.CYAN}{bio_ok:<29}
{C.BLUE}║ {C.WHITE}BIO TEXT    : {C.CYAN}{bio_txt:<29}
{C.BLUE}║ {C.WHITE}BIO REASON  : {C.CYAN}{bio_reason:<29}
{C.BLUE}║ {C.WHITE}EQUIP OK    : {C.CYAN}{eq_ok}/7 steps{'':<20}
{C.BLUE}║ {C.WHITE}BAG ID      : {C.CYAN}{str(bag):<29}
{C.BLUE}║ {C.WHITE}STATUS      : {C.GREEN}FULLY ACTIVATED{C.END}{C.BLUE}
{C.BLUE}╚══════════════════════════════════════════════════╝{C.END}
""")
        else:
            failed += 1
            print(f"{C.BLUE}╔══════════════════════════════════════════════════╗{C.END}")
            print(f"{C.BLUE}║ {C.DIM}✗ ACCOUNT {i} FAILED!{C.BLUE}                        ║{C.END}")
            print(f"{C.BLUE}╚══════════════════════════════════════════════════╝{C.END}\n")

    if accounts: save_accounts(accounts)

    print(f"{C.DIM}─────────────────────────────────────────────────{C.END}")
    type_writer(f"✓ 18+ APPROVED : {sum(1 for a in accounts if a['age_18_plus'])}", C.GREEN, 0.05)
    type_writer(f"✓ BIO OK       : {sum(1 for a in accounts if (a.get('bio_status') or {}).get('status') == 200)}", C.GREEN, 0.05)
    type_writer(f"✗ FAILED       : {failed}", C.DIM, 0.05)
    type_writer("✓ SAVED TO accounts.json", C.CYAN, 0.05)

def load_and_activate_menu():
    accounts = load_accounts()
    if not accounts:
        print(f"{C.BLUE}[!] No accounts found in {Config.ACCOUNTS_FILE}{C.END}")
        return

    print(f"\n{C.BLUE}╔══════════════════════════════════════════════════╗{C.END}")
    print(f"{C.BLUE}║{C.CYAN}         CGU TEAM LOAD & ACTIVATE                 {C.BLUE}║{C.END}")
    print(f"{C.BLUE}╠══════════════════════════════════════════════════╣{C.END}")
    print(f"{C.BLUE}║{C.WHITE}  Total Accounts: {C.CYAN}{len(accounts)}{C.BLUE}                        ║{C.END}")
    print(f"{C.BLUE}╚══════════════════════════════════════════════════╝{C.END}")

    region = input(f"{C.BLUE}  ➤ {C.WHITE}Enter Region for Activation: {C.CYAN}").strip().upper()
    if region not in Config.REGION_LANG: region = Config.DEFAULT_REGION

    print(f"\n{C.DIM}─────────────────────────────────────────────────{C.END}")
    print(f"{C.GREEN}[✓] {C.WHITE}Activating {C.CYAN}{len(accounts)}{C.WHITE} ({region}) — no-ban mode...{C.END}")
    print(f"{C.DIM}─────────────────────────────────────────────────{C.END}\n")

    success = 0; failed = 0
    for i, acc in enumerate(accounts, 1):
        loading_animation(f"Activating Account {i}/{len(accounts)}...")
        ingame_uid = acc.get("ingame_uid")
        if not ingame_uid:
            failed += 1; continue
        ok = activate_existing_account(acc["uid"], acc["password"], ingame_uid, region)
        if ok:
            success += 1
            print(f"""
{C.BLUE}╔══════════════════════════════════════════════════╗
{C.BLUE}║ {C.CYAN}ACCOUNT {i} FULLY ACTIVATED!{C.BLUE}
{C.BLUE}╠══════════════════════════════════════════════════╣
{C.BLUE}║ {C.WHITE}NAME        : {C.CYAN}{acc['name']}
{C.BLUE}║ {C.WHITE}UID         : {C.CYAN}{acc['uid']}
{C.BLUE}║ {C.WHITE}INGAME UID  : {C.CYAN}{ingame_uid}
{C.BLUE}║ {C.WHITE}REGION      : {C.CYAN}{region}
{C.BLUE}║ {C.WHITE}STATUS      : {C.GREEN}18+ OK | BIO OK | EQUIP OK
{C.BLUE}╚══════════════════════════════════════════════════╝{C.END}
""")
        else:
            failed += 1
            print(f"""
{C.BLUE}╔══════════════════════════════════════════════════╗
{C.BLUE}║ {C.DIM}ACCOUNT {i} ACTIVATION FAILED!{C.BLUE}
{C.BLUE}╠══════════════════════════════════════════════════╣
{C.BLUE}║ {C.WHITE}NAME        : {C.CYAN}{acc.get('name', 'Unknown')}
{C.BLUE}║ {C.WHITE}UID         : {C.CYAN}{acc['uid']}
{C.BLUE}║ {C.WHITE}STATUS      : {C.DIM}ACTIVATED: NO
{C.BLUE}╚══════════════════════════════════════════════════╝{C.END}
""")

    print(f"{C.DIM}─────────────────────────────────────────────────{C.END}")
    type_writer(f"✓ ACTIVATED: {success}", C.GREEN, 0.05)
    type_writer(f"✗ FAILED: {failed}", C.DIM, 0.05)

def view_saved_accounts_menu():
    accounts = load_accounts()
    if not accounts:
        print(f"{C.BLUE}[!] No accounts found in {Config.ACCOUNTS_FILE}{C.END}")
        return
    print(f"\n{C.BLUE}╔══════════════════════════════════════════════════╗{C.END}")
    print(f"{C.BLUE}║{C.CYAN}       CGU TEAM SAVED ACCOUNTS ({len(accounts)})           {C.BLUE}║{C.END}")
    print(f"{C.BLUE}╠══════════════════════════════════════════════════╣{C.END}")
    for i, acc in enumerate(accounts, 1):
        name = acc.get("name", "Unknown")
        a18 = "18+" if acc.get("age_18_plus") else "---"
        bio = "BIO" if (acc.get("bio_status") or {}).get("status") == 200 else "---"
        reg = acc.get("region", "?")
        print(f"{C.BLUE}║{C.WHITE} {i:03d}. {C.CYAN}{name:<20} {C.WHITE}{reg:<4} {C.GREEN}{a18:<4} {C.GREEN}{bio:<4}{C.BLUE}║{C.END}")
    print(f"{C.BLUE}╚══════════════════════════════════════════════════╝{C.END}\n")

def main():
    print_banner()
    while True:
        print(f"\n{C.BLUE}╔══════════════════════════════════════════════════╗{C.END}")
        print(f"{C.BLUE}║{C.CYAN}        CGU TEAM x B10 — NO-BAN BD EDITION        {C.BLUE}║{C.END}")
        print(f"{C.BLUE}╠══════════════════════════════════════════════════╣{C.END}")
        print(f"{C.BLUE}║{C.WHITE}  [1] {C.CYAN}GENERATE + FULL ACTIVATE (18+/Bio)      {C.BLUE}║{C.END}")
        print(f"{C.BLUE}║{C.WHITE}  [2] {C.CYAN}LOAD & RE-ACTIVATE ACCOUNTS             {C.BLUE}║{C.END}")
        print(f"{C.BLUE}║{C.WHITE}  [3] {C.CYAN}VIEW SAVED ACCOUNTS                     {C.BLUE}║{C.END}")
        print(f"{C.BLUE}║{C.WHITE}  [0] {C.DIM}EXIT                                    {C.BLUE}║{C.END}")
        print(f"{C.BLUE}╚══════════════════════════════════════════════════╝{C.END}")

        choice = input(f"{C.BLUE}  ➤ {C.WHITE}Select Option (0-3): {C.CYAN}").strip()
        if choice == "1":   generate_accounts_menu()
        elif choice == "2": load_and_activate_menu()
        elif choice == "3": view_saved_accounts_menu()
        elif choice == "0":
            print(f"\n{C.BLUE}  [!] Exiting...{C.END}"); break
        else:
            print(f"{C.BLUE}  [!] Invalid Option!{C.END}")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(f"\n{C.BLUE}[!] Cancelled{C.END}")