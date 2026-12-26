"""Exact new core + console-only helpers alag module me.

- constants.py aur protocol.py = EXACTLY naye deploy zip wale.
- Console ke extra functions (hidden map, like times, bio, clan join,
  heartbeat, resolve_host) yahan hain - taaki core files untouched rahen.
"""
import asyncio
import os
import socket

import protocol
import proxy_manager as pm
from protocol import RELEASE_VERSION, REGION, aes_enc, _fv, _fs, _serialize, tcp_frame

# ── engine ke constants (deploy constants me nahi hain) ─────────────
HIDDEN_MAP_CODE = "#FREEFIRE2301923385BA5EDA1994A786D0E97918Q249"
HIDDEN_MAP_PERCENT = 20
LIKE_MIN_PLAYTIME = 120
LIKE_RETRY_PLAYTIME = 185

# ── region-wise server/client URLs ──────────────────────────────────
REGION_URLS = {
    "IND": {"server": "https://loginbp.ppmainecoonghj.com/",
            "client": "https://client.ind.freefiremobile.com/"},
    "AMERICA": {"server": "https://loginbp.ppmainecoonghj.com/",
                "client": "https://client.us.freefiremobile.com/"},
    "OTHERS": {"server": "https://loginbp.ppmainecoonghj.com/",
               "client": "https://clientbp.ppmainecoonghj.com/"},
}
_AMERICA_REGIONS = ("BR", "US", "NA", "AMERICA", "SAC")


def region_urls(region):
    r = str(region or "").upper()
    if r == "IND":
        return REGION_URLS["IND"]
    if r in _AMERICA_REGIONS:
        return REGION_URLS["AMERICA"]
    return REGION_URLS["OTHERS"]


DEFAULT_BIO = "[B][C][I][00E5FF] INSTA : @STAR_GAMER067"


# ── engine ke helpers ───────────────────────────────────────────────
async def tcp_heartbeat(writer, stop, s, interval=1.0):
    hb = tcp_frame("0e14", bytes.fromhex("080f"), s["key"], s["iv"])
    while not stop.is_set():
        try:
            if writer.is_closing():
                return
            writer.write(hb)
            await writer.drain()
        except Exception:
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            return
        except asyncio.TimeoutError:
            pass


async def resolve_host(h):
    if not h:
        return h
    p = h.split(".")
    if len(p) == 4 and all(x.isdigit() and 0 <= int(x) <= 255 for x in p):
        return h
    try:
        inf = await asyncio.get_running_loop().getaddrinfo(h, None, family=socket.AF_INET)
        if inf:
            return inf[0][4][0]
    except Exception:
        pass
    return h


# ── bio + clan join (social APIs) ──────────────────────────────────
def _region_getlogin_host(region):
    return (region_urls(region)["client"]
            .replace("https://", "").replace("http://", "").rstrip("/"))


def _bio_server_url(region):
    return region_urls(region)["client"].rstrip("/")


def _bio_headers(jwt, surl):
    host = str(surl).replace("https://", "").replace("http://", "").split("/")[0]
    return {
        "authorization": f"Bearer {jwt}", "x-ga": "v1 1",
        "content-type": "application/x-www-form-urlencoded",
        "accept-encoding": "deflate, gzip", "releaseversion": RELEASE_VERSION,
        "user-agent": "UnityPlayer/2022.3.47f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "accept": "*/*", "x-unity-version": "2022.3.47f1", "host": host,
    }


def bio_payload(text):
    return aes_enc(_fv(2, 17) + _fs(8, text) + _fv(9, 1))


def set_bio(uid, pwd, text=DEFAULT_BIO, region=REGION, proxy=None, device=None):
    region = str(region or REGION).upper().strip() or REGION
    own_proxy = proxy is None and pm.USE_PROXIES
    px = proxy if proxy is not None else (pm.acquire_proxy(uid) if own_proxy else None)
    dev = device or pm.generate_device_profile(uid, region)
    try:
        s = protocol.login(uid, pwd, region=region, proxy=px, device=dev)
        active_px = s.get("proxy") or px
        surl = _bio_server_url(region)
        r = protocol._request("POST", f"{surl}/UpdateSocialBasicInfo",
                              proxy=active_px,
                              headers=_bio_headers(s["jwt"], surl),
                              data=bio_payload(text), timeout=20, verify=False)
        if r.status_code != 200:
            raise RuntimeError(f"UpdateSocialBasicInfo HTTP {r.status_code}")
        return True
    finally:
        if own_proxy:
            pm.release_proxy(uid)


def set_bio_jwt(jwt, text=DEFAULT_BIO, region=REGION, server_url=None, proxy=None):
    surl = str(server_url or _bio_server_url(region)).rstrip("/")
    r = protocol._request("POST", f"{surl}/UpdateSocialBasicInfo",
                          proxy=proxy,
                          headers=_bio_headers(jwt, surl),
                          data=bio_payload(text), timeout=20, verify=False)
    if r.status_code != 200:
        raise RuntimeError(f"UpdateSocialBasicInfo HTTP {r.status_code}")
    return True


def send_clan_join(jwt, clan_id, region="IND", proxy=None):
    host = _region_getlogin_host(region)
    body = aes_enc(_serialize({1: int(clan_id)}))
    headers = {
        "Host": host,
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "Accept": "*/*", "Accept-Encoding": "gzip",
        "Expect": "100-continue",
        "Authorization": f"Bearer {jwt}", "X-GA": "v1 1",
        "ReleaseVersion": RELEASE_VERSION,
        "Content-Type": "application/octet-stream",
        "X-Unity-Version": "2018.4.12f1",
        "Connection": "Keep-Alive",
        "Content-Length": str(len(body)),
    }
    r = protocol._request("POST", f"https://{host}/RequestJoinClan",
                          proxy=proxy, data=body,
                          headers=headers, timeout=20, verify=False)
    return r.status_code, (r.text or "").strip()

# ── packet trace helpers (engine ke liye) ──────────────────────────
def pkt_log(m):
    """Packet trace log (colour)."""
    if os.environ.get("STAR_PKT_LOGS", "1").strip().lower() in ("0", "false", "no", "off"):
        return
    print(f"\033[38;5;141m▐ ◇ PKT ▌\033[0m \033[38;5;245m{m}\033[0m", flush=True)


def cmd_name(cmd):
    """RUDP cmd number ka naam (na mile to '')."""
    try:
        from message_ids import MESSAGE_ID_TO_NAME as _MSG_ID_NAMES
    except Exception:
        _MSG_ID_NAMES = {}
    return _MSG_ID_NAMES.get(int(cmd), "")
