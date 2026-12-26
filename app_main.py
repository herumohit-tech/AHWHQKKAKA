#!/usr/bin/env python3
"""STAR - Termux match launcher.

Clean neon console:
  1. Generate account
  2. Enter your map code
  3. Enter map time
  4. Delay between match
  5. Rounds
  6. Start
  7. Join guild
  8. Guest count
  9. Delete acc
  0. Exit

Accounts are read from accounts.json.  Generated guests are added safely;
existing accounts are preserved.  No web UI or extra tools.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
os.chdir(BASE_DIR)

import engine
try:
    import star_gen as star_guestgen
except ImportError:
    import xnf_gen as star_guestgen
import protocol
import console_compat
import proxy_manager as pm

ACCOUNTS_FILE = BASE_DIR / "accounts.json"

# ══════════════════════ AUTO-RUN / AUTOPLAY CONFIG ══════════════════════
# AUTOPLAY = False  -> Script run hote hi direct neeche wale MAP_CODE pe start ho jayega
# AUTOPLAY = False -> Normal manual menu khulega
AUTOPLAY = True
AUTOPLAY_LOOP = True         # True = rounds khatam hone ke baad wapas auto-restart | False = 1 baar chalega
AUTOPLAY_LOOP_DELAY = 5.0    # Loop restart hone se pehle wait (seconds)
AUTOPLAY_SKIP_ANIM = True    # True = boot animation skip karke turant start
AUTOPLAY_EXIT_AFTER = False  # AUTOPLAY_LOOP=False hone par: True = exit, False = menu wapas

# Yahan apna Map Code aur match settings set karo
DEFAULT_MAP_CODE = "#FREEFIREB2E671A134D5CF0931B890B51889C3C4Q335"
DEFAULT_MAP_TIME = 150.0
DEFAULT_DELAY_MATCH = 5.0
DEFAULT_ROUNDS = 9999

TELEGRAM_1 = "@STAR_GMR"
TELEGRAM_2 = "@STAR_METHODE"
TELEGRAM_YT = "@PVT_STAR"
OWNER_NAME = "@STAR_GMR"


# ══════════════════════ NEON CYBER CONSOLE · UI ══════════════════════
class _NEO:
    R = "\x1b[0m"
    B = "\x1b[1m"
    DIM = "\x1b[38;5;240m"
    CYAN = "\x1b[38;5;51m"
    SKY = "\x1b[38;5;117m"
    PINK = "\x1b[38;5;199m"
    VIOLET = "\x1b[38;5;141m"
    EMERALD = "\x1b[38;5;48m"
    LIME = "\x1b[38;5;118m"
    CRIMSON = "\x1b[38;5;196m"
    GOLD = "\x1b[38;5;220m"
    ICE = "\x1b[38;5;255m"
    SLATE = "\x1b[38;5;245m"


_PIXEL = {
    "S": [" ████", "█    ", " ███ ", "    █", "████ "],
    "T": ["█████", "  █  ", "  █  ", "  █  ", "  █  "],
    "A": [" ███ ", "█   █", "█████", "█   █", "█   █"],
    "R": ["████ ", "█   █", "████ ", "█  █ ", "█   █"],
    "M": ["█   █", "██ ██", "█ █ █", "█   █", "█   █"],
    "I": ["█████", "  █  ", "  █  ", "  █  ", "█████"],
    "D": ["████ ", "█   █", "█   █", "█   █", "████ "],
    "X": ["█   █", " █ █ ", "  █  ", " █ █ ", "█   █"],
    "C": [" ████", "█    ", "█    ", "█    ", " ████"],
    "Y": ["█   █", " █ █ ", "  █  ", "  █  ", "  █  "],
    "B": ["████ ", "█   █", "████ ", "█   █", "████ "],
    "E": ["█████", "█    ", "████ ", "█    ", "█████"],
    "Z": ["█████", "   █ ", "  █  ", " █   ", "█████"],
    "O": [" ███ ", "█   █", "█   █", "█   █", " ███ "],
    "N": ["█   █", "██  █", "█ █ █", "█  ██", "█   █"],
    "F": ["█████", "█    ", "████ ", "█    ", "█    "],
}

_PIXEL_GRAD = (_NEO.CYAN, _NEO.SKY, _NEO.VIOLET, _NEO.PINK, _NEO.GOLD)

_TTY = bool(getattr(sys.stdout, "isatty", lambda: False)())
COLOR = (
    bool(os.environ.get("FORCE_COLOR")) or _TTY
) and not os.environ.get("NO_COLOR") and os.environ.get("TERM", "").lower() != "dumb"


def c(text, *styles):
    if not COLOR:
        return str(text)
    return "".join(styles) + str(text) + _NEO.R


def _clear_screen():
    if not bool(getattr(sys.stdout, "isatty", lambda: False)()):
        return
    try:
        sys.stdout.write("\x1b[H\x1b[2J\x1b[3J\x1b[H")
        sys.stdout.flush()
    except Exception:
        pass


def _pixel_word(word):
    rows = ["", "", "", "", ""]
    for ch in word.upper():
        if ch == " ":
            for i in range(5):
                rows[i] += "   "
            continue
        glyph = _PIXEL.get(ch)
        if glyph is None:
            continue
        for i in range(5):
            rows[i] += glyph[i] + "  "
    width = max((len(r) for r in rows), default=0)
    return [r.ljust(width) for r in rows]


def _cyber_type(msg, delay=0.006):
    try:
        for ch in msg:
            print(ch, end="", flush=True)
            time.sleep(delay)
        print(flush=True)
    except Exception:
        print(msg, flush=True)


# ───────── intro animation settings (seconds) ─────────
INTRO_BOOT_TIME = 2.6      # BOOTING bars total time
INTRO_LINE_DELAY = 0.22    # pause between banner lines
INTRO_MENU_DELAY = 0.12    # pause between menu rows
INTRO_TYPE_DELAY = 0.012   # typewriter speed per character


def _anim_on():
    if os.environ.get("STAR_NO_ANIM"):
        return False
    try:
        return sys.stdout.isatty()
    except Exception:
        return False


def _anim_sleep(sec, animated=True):
    if animated and sec > 0:
        try:
            time.sleep(sec)
        except Exception:
            pass


def _term_cols(default=60):
    try:
        import shutil
        return max(30, shutil.get_terminal_size((default, 24)).columns)
    except Exception:
        return default


def _term_rows(default=30):
    try:
        import shutil
        return max(10, shutil.get_terminal_size((80, default)).lines)
    except Exception:
        return default


def _center(text, vis_len, cols):
    return " " * max(0, (cols - vis_len) // 2) + text


def _cyber_boot_animation():
    """Cascading BOOTING bars (cyan -> yellow at 50%), like the Termux intro."""
    N = _NEO
    if not _anim_on():
        _clear_screen()
        return
    if os.name == "nt":
        os.system("")
    cols = _term_cols()
    rows = max(8, min(24, _term_rows() - 3))
    bar_w = max(12, min(44, cols - 17))
    CY, YE, GR = "\x1b[38;5;51m", "\x1b[38;5;226m", "\x1b[38;5;240m"
    steps = 60
    smax = 100.0 / 8.0   # row0 starts at 8%, so s=12.5 finishes everything
    out = sys.stdout
    out.write("\x1b[?25l")
    _clear_screen()
    try:
        for r in range(rows):
            out.write("\n")
        for f in range(steps + 1):
            t = f / steps
            s = smax * (t * t * (3 - 2 * t))        # ease in/out
            lines = []
            for i in range(rows):
                pct = min(100, int((8 + 3 * i) * s))
                col = CY if pct < 50 else YE
                fill = int(bar_w * pct / 100)
                bar = f"{col}{'━' * fill}{GR}{'─' * (bar_w - fill)}"
                lines.append(f"{N.ICE}[{bar}{N.ICE}]{N.R} {col}{pct:>3}%{N.R} {N.ICE}BOOTING{N.R}")
            out.write(f"\x1b[{rows}A")
            out.write("\n".join("\x1b[2K" + l for l in lines) + "\n")
            out.flush()
            time.sleep(INTRO_BOOT_TIME / steps)
        time.sleep(0.35)
    finally:
        out.write("\x1b[?25h")
        out.flush()


def _cyber_banner(animated=False):
    N = _NEO
    animated = bool(animated) and _anim_on()
    cols = _term_cols()
    GREEN, YELLOW = "\x1b[38;5;46m", "\x1b[38;5;226m"
    CY = "\x1b[38;5;51m"
    _clear_screen()
    print()
    # ── logo: top rows cyan, bottom rows yellow ──
    pixel = _pixel_word("STAR")
    if cols >= 60:
        pixel = ["".join(ch * 2 for ch in row) for row in pixel]
    lw = max(len(r.rstrip()) for r in pixel)
    for i, r in enumerate(pixel):
        col = CY if i < 3 else YELLOW
        print(_center(f"{col}{N.B}{r.rstrip()}{N.R}", lw, cols), flush=True)
        _anim_sleep(0.07, animated)
    sub = "⚡  S T A R  ⚡"
    print(_center(f"{YELLOW}⚡{N.R}  {GREEN}{N.B}S T A R{N.R}  {YELLOW}⚡{N.R}", _vlen(sub), cols), flush=True)
    _anim_sleep(INTRO_LINE_DELAY, animated)
    # ── YT box ──
    inner = f"🔥  YT :- {TELEGRAM_YT}  ·  OFFICIAL  🔥"
    bw = _vlen(inner) + 4
    pad = max(0, (cols - (bw + 2)) // 2)
    sp = " " * pad
    print()
    print(f"{sp}{CY}╔{'═' * bw}╗{N.R}", flush=True)
    _anim_sleep(0.08, animated)
    print(f"{sp}{CY}║{N.R}  🔥  {YELLOW}YT :- {CY}{TELEGRAM_YT}{N.R}  ·  {GREEN}{N.B}OFFICIAL{N.R}  🔥  {CY}║{N.R}", flush=True)
    _anim_sleep(0.08, animated)
    print(f"{sp}{CY}╚{'═' * bw}╝{N.R}", flush=True)
    _anim_sleep(INTRO_LINE_DELAY, animated)
    print()
    # ── info lines, revealed one by one ──
    dly = INTRO_TYPE_DELAY if animated else 0

    def _line(msg):
        if animated:
            _cyber_type(msg, delay=dly)
        else:
            print(msg, flush=True)
        _anim_sleep(INTRO_LINE_DELAY, animated)

    _line(f"  {CY}▌{N.R} {YELLOW}{N.B}CRAFTLAND CONSOLE STAR NEON EDITION{N.R}")
    _line(f"  {GREEN}●{N.R} {N.SLATE}system online  ·  ready to play{N.R}")
    _line(f"  {N.SLATE}Owner :- {CY}{N.B}{OWNER_NAME}{N.R}")
    _line(f"  {N.SLATE}TG 1  :- {CY}{N.B}{TELEGRAM_1}{N.R}")
    _line(f"  {N.SLATE}TG 2  :- {CY}{N.B}{TELEGRAM_2}{N.R}")
    _pst = pm.proxy_stats()
    _ptxt = f"ON ({_pst['usable']} loaded · 1 ID = 1 Device = 1 Proxy)" if pm.USE_PROXIES else "OFF"
    _line(f"  {N.SLATE}Proxy :- {GREEN}{N.B}{_ptxt}{N.R}")


def _cyber_goodbye():
    N = _NEO
    print()
    print(f"  {N.VIOLET}{'─' * 62}{N.R}")
    _cyber_type(f"  {N.PINK}{N.B}▐ STAR ▌ session terminated — stay neon.{N.R}",
                delay=INTRO_TYPE_DELAY if _anim_on() else 0)
    print(f"  {N.VIOLET}{'─' * 62}{N.R}")


def _vlen(s):
    import unicodedata
    w = 0
    plain = str(s)
    i = 0
    while i < len(plain):
        ch = plain[i]
        if ch == "\x1b":
            # Skip ANSI colour/control sequences.
            j = plain.find("m", i + 1)
            if j != -1:
                i = j + 1
                continue
        if ord(ch) >= 0x1F000 or unicodedata.east_asian_width(ch) in ("W", "F"):
            w += 2
        else:
            w += 1
        i += 1
    return w


def _menu(map_time, delay_match, rounds, map_code, account_count, account_error=""):
    N = _NEO
    try:
        terminal_width = os.get_terminal_size().columns
    except OSError:
        terminal_width = 80
    width = max(42, min(58, terminal_width - 4))
    title = "STAR · MAIN CONSOLE"

    def border(left, fill, right):
        if not COLOR:
            return "  " + left + fill * width + right
        third = max(1, width // 3)
        return (c("  " + left, N.PINK, N.B)
                + c(fill * third, N.VIOLET, N.B)
                + c(fill * third, N.CYAN, N.B)
                + c(fill * (width - 2 * third), N.SKY, N.B)
                + c(right, N.PINK, N.B))

    def row(text, color=N.ICE, bold=False, center=False):
        plain = str(text)
        if _vlen(plain) > width - 2:
            while plain and _vlen(plain + "…") > width - 2:
                plain = plain[:-1]
            plain += "…"
        visible = _vlen(plain)
        pad_total = max(0, width - 2 - visible)
        left_pad = pad_total // 2 if center else 0
        right_pad = pad_total - left_pad
        padded = (" " * left_pad) + plain + (" " * right_pad)
        return (c("  ║", N.VIOLET) + " "
                + _paint_cell(padded, color, bold) + " "
                + c("║", N.VIOLET))

    def _paint_cell(text, color, bold):
        if not COLOR:
            return text
        return (N.B if bold else "") + color + text + N.R

    print()
    print(border("╔", "═", "╗"))
    print(row(f"◈ {title} ◈", N.PINK, bold=True, center=True))
    print(border("╠", "═", "╣"))
    if account_error:
        print(row(account_error, N.CRIMSON))
        print(border("╠", "═", "╣"))

    items = [
        ("1", "GENERATE ACCOUNT", "", N.PINK),
        ("2", "MAP CODE", str(map_code), N.CYAN),
        ("3", "MAP TIME", f"{fmt_num(map_time)}s", N.GOLD),
        ("4", "DELAY MATCH", f"{fmt_num(delay_match)}s", N.VIOLET),
        ("5", "MATCH COUNT", str(rounds), N.PINK),
        ("6", "START", "", N.EMERALD),
        ("7", "JOIN GUILD", "", N.GOLD),
        ("8", "GUEST COUNT", str(account_count), N.CYAN),
        ("9", "DELETE ACC", "", N.CRIMSON),
        ("0", "EXIT", "", N.SLATE),
    ]

    for key, label, value, color in items:
        left = f"[{key}] {label}"
        val_txt = f"  {value}" if value else ""
        # Keep every rendered row inside the border, even for a long map id.
        if value:
            max_val_visible = max(1, width - _vlen(left) - 4)
            if _vlen(val_txt) > max_val_visible:
                keep = max(1, max_val_visible - 3)  # two lead spaces + ellipsis
                val_txt = "  " + str(value)[:keep].rstrip() + "…"
        visible = _vlen(left) + _vlen(val_txt)
        pad = max(1, width - 2 - visible)
        val_txt = val_txt.upper()
        val_color = N.ICE if key == "2" else (N.EMERALD if key in ("5", "8") else N.SLATE)
        print(c("  ║", N.VIOLET, N.B) + " "
              + c(f"[{key}]", N.GOLD, N.B) + " "
              + c(label, color, N.B)
              + (c(val_txt, val_color, N.B) if val_txt else "")
              + " " * pad + " "
              + c("║", N.VIOLET, N.B))

    print(border("╚", "═", "╝"))
    print()


def _read(prompt):
    try:
        return input(prompt).strip()
    except EOFError:
        print()
        raise KeyboardInterrupt


def ask_int(prompt, default, minimum=1):
    while True:
        raw = _read(prompt)
        if not raw:
            return default
        try:
            value = int(float(raw)) if "." in raw else int(raw)
        except ValueError:
            protocol.warn("Galat value hai, dobara number dalo")
            continue
        if value < minimum:
            protocol.warn(f"Value kam se kam {minimum} rakho")
            continue
        return value


def ask_float(prompt, default, minimum=0.0):
    while True:
        raw = _read(prompt)
        if not raw:
            return default
        try:
            value = float(raw)
        except ValueError:
            protocol.warn("Galat value hai, dobara number dalo")
            continue
        if value < minimum:
            protocol.warn(f"Value {minimum:g} se kam nahi ho sakti")
            continue
        return value


def ask_map_code(current):
    print(c("  FORMAT: BR 6-CHAR, CRAFTLAND 36-CHAR, YA #FREEFIRE...", _NEO.SLATE))
    while True:
        raw = _read(c("  ENTER MAP CODE ▸ ", _NEO.CYAN, _NEO.B))
        value = raw or current or DEFAULT_MAP_CODE
        try:
            engine.parse_map_code(value)
            return value
        except ValueError as exc:
            protocol.err(str(exc))
            protocol.info("Dobara dalo: 6-char BR, 36-char ID, ya #FREEFIRE...")


def ask_generate_region():
    """Choose a region/server from attached star_guestgen.ALL_SERVERS.

    Blank Enter cancels.  Number `1`, `2`, ... selects a printed region.
    """
    fallback = ["IND", "BD", "SG", "ID", "TH", "VN", "TW", "BR", "MENA", "PK"]
    available = getattr(star_guestgen, "ALL_SERVERS", fallback) or fallback
    regions = []
    for region in available:
        name = str(region or "").upper().strip()
        if name and name not in regions:
            regions.append(name)
    if not regions:
        regions = fallback
    if "IND" in regions:
        regions.remove("IND")
        regions.insert(0, "IND")

    print()
    print(c("  CHOOSE COUNTRY / SERVER FOR GUEST IDS", _NEO.PINK, _NEO.B))
    print()
    for i, region in enumerate(regions, 1):
        print(c(f"  {i}. {region}", _NEO.ICE, _NEO.B))
    print()
    print(c("  ENTER = CANCEL", _NEO.GOLD, _NEO.B))
    print(c("  PROXY MODE ACTIVE: HAR ACCOUNT NAYI PROXY + NAYE DEVICE SE BANEGA", _NEO.SLATE))

    while True:
        raw = _read(c("  SELECT COUNTRY [1-" + str(len(regions)) + "] / ENTER = CANCEL ▸ ",
                      _NEO.CYAN, _NEO.B))
        if not raw:
            protocol.info("Country select cancelled. Koi ID generate nahi hui.")
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(regions):
            return regions[int(raw) - 1]
        protocol.warn(f"Galat number; 1-{len(regions)} dalo, ya Enter se cancel karo.")


def fmt_num(value):
    return f"{value:g}"


def _read_manual_txt(path):
    """accounts.txt se manual IDs: har line 'UID:PASSWORD' ya 'UID PASSWORD'."""
    out = []
    try:
        text = path.read_text(encoding='utf-8-sig', errors='replace')
    except FileNotFoundError:
        return out
    except Exception:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if ':' in line:
            uid, pwd = line.split(':', 1)
        elif ' ' in line:
            uid, pwd = line.split(None, 1)
        else:
            continue
        uid, pwd = uid.strip(), pwd.strip()
        if uid and pwd:
            out.append({'uid': uid, 'password': pwd})
    return out


def _load_accounts_safe():
    """accounts.json + accounts.txt (manual IDs) - dono se direct accounts use hote hain."""
    missing_json = False
    try:
        accounts = engine.load_accounts(str(ACCOUNTS_FILE))
    except FileNotFoundError:
        accounts, missing_json = [], True
    except Exception as exc:
        return [], f"ACCOUNTS.JSON LOAD NAHI HUI: {exc}".upper()
    seen = {str(a.get('uid')) for a in accounts}
    for row in _read_manual_txt(BASE_DIR / 'accounts.txt'):
        if row['uid'] not in seen:
            accounts.append(row)
            seen.add(row['uid'])
    if not accounts and missing_json:
        return [], "ACCOUNTS.JSON NAHI MILI"
    return accounts, ""


def _show_guest_count(accounts, account_error=""):
    count = len(accounts)
    protocol.hdr("GUEST COUNT")
    protocol.ok(f"GUEST COUNT: {count}")
    if account_error:
        protocol.err(account_error)
    if count == 0:
        protocol.warn("YOU HAVE NO ANY GUEST ACCOUNTS")
        protocol.info("Pehle 1. Generate account chuno, phir 6. Start.")


def _row_parts(row):
    uid = str(row.get("uid") or row.get("user") or "-")
    nick = str(row.get("nickname") or row.get("ingame_name") or row.get("name") or "-")
    return uid, nick


def _row_label(row):
    uid, nick = _row_parts(row)
    return f"{uid}  {nick}".upper()


def _delete_row_line(idx, row):
    """Delete list row: number GOLD, UID ICE, nickname SLATE (plain text same)."""
    uid, nick = _row_parts(row)
    nick = nick.upper()
    if not COLOR:
        return f"  {idx:>5}) {uid}  {nick}"
    return (c(f"  {idx:>5})", _NEO.GOLD, _NEO.B) + " "
            + c(uid, _NEO.ICE, _NEO.B) + "  " + c(nick, _NEO.SLATE))


def _delete_accounts():
    """DELETE ACC: one (1) / list (1,5,8,2) / all -> CONFIRM -> accounts.json se delete."""
    try:
        import gen_accounts as _gen
    except Exception as exc:
        protocol.err(f"Account module load failed: {type(exc).__name__}")
        return
    try:
        rows = _gen.account_rows()
    except Exception as exc:
        protocol.err(f"accounts.json load nahi hui: {type(exc).__name__}: {exc}")
        return
    if not rows:
        protocol.warn("KOI ACCOUNT NAHI HAI DELETE KARNE KE LIYE")
        return

    protocol.hdr(f"DELETE ACC ({len(rows)} ACCOUNTS)")
    per = 20
    page = 0
    while True:
        pages = max(1, (len(rows) + per - 1) // per)
        page = max(0, min(page, pages - 1))
        print(c(f"  PAGE {page + 1}/{pages} · 'N' = NEXT PAGE", _NEO.DIM))
        for i in range(page * per, min((page + 1) * per, len(rows))):
            print(_delete_row_line(i + 1, rows[i]))
        raw = _read(c("  DELETE WHICH? ONE (1) · LIST (1,5,8,2) · ALL (ENTER = CANCEL) ▸ ",
                      _NEO.GOLD, _NEO.B))
        low = raw.lower()
        if not raw or low in ("q", "cancel"):
            protocol.info("DELETE CANCELED")
            return
        if low in ("n", "next"):
            page += 1
            if page >= pages:
                page = 0
            continue
        if low == "all":
            picked = list(range(1, len(rows) + 1))
        else:
            picked = []
            bad = False
            for part in raw.replace(",", " ").split():
                if not part.isdigit() or not (1 <= int(part) <= len(rows)):
                    bad = True
                    break
                if int(part) not in picked:
                    picked.append(int(part))
            if bad or not picked:
                protocol.warn("GALAT INPUT - jaise 1, 1,5,8 dalo · 'all' = sab · Enter = cancel")
                continue

        print()
        if len(picked) == len(rows):
            print(c(f"    ALL {len(rows)} ACCOUNT(S) DELETE HONGE - DHYAAN SE CONFIRM KARO",
                    _NEO.CRIMSON, _NEO.B))
        for n in picked[:20]:
            uid, nick = _row_parts(rows[n - 1])
            print(c(f"    {n}) ", _NEO.CRIMSON, _NEO.B)
                  + c(uid, _NEO.ICE, _NEO.B) + "  " + c(nick, _NEO.SLATE))
        if len(picked) > 20:
            print(c(f"    ... AUR {len(picked) - 20} ACCOUNT(S)", _NEO.CRIMSON, _NEO.B))
        ans = _read(c(f"  CONFIRM TO DELETE {len(picked)} ACCOUNT(S)? [y/N]: ",
                      _NEO.CRIMSON, _NEO.B))
        if ans.lower() not in ("y", "yes"):
            protocol.info("DELETE CANCELED")
            return
        try:
            done = _gen.delete_accounts_by_index(picked)
        except Exception as exc:
            protocol.err(f"DELETE FAILED: {type(exc).__name__}: {exc}")
            return
        protocol.ok(f"{len(done)} ACCOUNT DELETE HO GAYE: {', '.join(done)}")
        protocol.info("Deleted records: accounts_deleted.json | Backup: accounts_before_genrat_*.json")
        return


def _start_match(accounts, map_time, delay_match, map_code, rounds):
    """Returns True if finished normally, False if stopped via Ctrl+C or no accounts."""
    if not accounts:
        protocol.err("YOU HAVE NO ANY GUEST ACCOUNTS")
        protocol.info("Koi valid UID/password account nahi hai. Pehle 1. Generate account chuno.")
        return False

    print()
    protocol.hdr("MATCH START")
    protocol.ok(f"BOTS: {len(accounts)} | ENTER MAP CODE: {map_code}")
    protocol.info(f"MAP TIME: {fmt_num(map_time)}s | "
                  f"DELAY BETWEEN MATCH: {fmt_num(delay_match)}s | MATCHES/BOT: {rounds}")
    protocol.info("Full packet + server logs... Ctrl+C to stop")
    print()

    try:
        asyncio.run(engine.main_async(
            accounts,
            map_code,
            rejoin_delay=delay_match,
            max_matches=len(accounts),
            lifetime=map_time,
            rounds=rounds,
        ))
        return True
    except KeyboardInterrupt:
        protocol.info("Match band ho gaya")
        return False
    except Exception as exc:
        protocol.err(f"MATCH START failed: {type(exc).__name__}: {exc}")
        return True


def _run_autoplay(map_code, map_time, delay_match, rounds):
    """AUTOPLAY=True hone par bina menu ke direct match start karta hai."""
    try:
        engine.parse_map_code(map_code)
    except ValueError as exc:
        protocol.err(f"AUTOPLAY MAP CODE GALAT HAI: {exc}")
        return False

    cycle = 0
    while True:
        cycle += 1
        accounts, account_error = _load_accounts_safe()
        if not accounts:
            protocol.err("AUTOPLAY STOPPED: KOI ACCOUNT NAHI MILA")
            if account_error:
                protocol.warn(account_error)
            return False

        protocol.hdr(f"AUTOPLAY MODE ACTIVE · CYCLE #{cycle}")
        protocol.ok(f"MAP CODE: {map_code} | BOTS: {len(accounts)} | LOOP: {'ON' if AUTOPLAY_LOOP else 'OFF'}")

        finished_ok = _start_match(accounts, map_time, delay_match, map_code, rounds)
        if not finished_ok:
            # User ne Ctrl+C dabaya
            protocol.info("AUTOPLAY roka gaya (Ctrl+C)")
            return True

        if not AUTOPLAY_LOOP:
            protocol.ok("AUTOPLAY complete.")
            return True

        wait_s = max(0.0, float(AUTOPLAY_LOOP_DELAY))
        protocol.info(f"Cycle #{cycle} complete — {fmt_num(wait_s)}s baad next cycle start hoga (Ctrl+C to stop)...")
        try:
            time.sleep(wait_s)
        except KeyboardInterrupt:
            protocol.info("AUTOPLAY roka gaya (Ctrl+C)")
            return True


def _join_guild(accounts, account_error=""):
    """Saare loaded accounts (accounts.json + accounts.txt manual IDs) ko
    ek guild/clan me join request bhejo. Login parallel, live console logs."""
    if not accounts:
        protocol.err("Koi account nahi mila — accounts.txt (uid:pass) ya accounts.json me IDs dalo")
        if account_error:
            protocol.warn(account_error)
        return
    print()
    protocol.hdr("JOIN GUILD")
    clan = str(_read(c("  GUILD / CLAN ID ▸ ", _NEO.GOLD, _NEO.B)) or "").strip()
    if not clan.isdigit():
        protocol.warn("Guild ID sahi nahi hai (sirf digits) — cancel")
        return
    protocol.ok(f"GUILD JOIN: {len(accounts)} account(s) -> clan {clan}")

    import threading
    from concurrent.futures import ThreadPoolExecutor
    _res = {"ok": 0, "fail": 0}
    _lock = threading.Lock()
    _total = len(accounts)

    if pm.USE_PROXIES:
        pm.load_proxies(log_fn=protocol.info)

    def _one(item):
        i, acc = item
        uid = str(acc.get("uid") or acc.get("user") or "")
        pwd = str(acc.get("password") or "")
        reg = str(acc.get("region") or "IND").upper().strip() or "IND"
        tag = f"[{i}/{_total}·{uid}]"
        if not uid or not pwd:
            with _lock:
                _res["fail"] += 1
            protocol.err(f"{tag} UID/password missing — skip")
            return
        dev = pm.generate_device_profile(uid, reg)
        px = pm.acquire_proxy(uid) if pm.USE_PROXIES else None
        try:
            try:
                s = protocol.login(uid, pwd, region=reg, proxy=px, device=dev)
            except Exception as e:
                with _lock:
                    _res["fail"] += 1
                protocol.err(f"{tag} login fail: {type(e).__name__}: {str(e)[:120]}")
                return
            active_px = s.get("proxy") or px
            try:
                code, txt = console_compat.send_clan_join(s["jwt"], clan, reg, proxy=active_px)
            except Exception as e:
                with _lock:
                    _res["fail"] += 1
                protocol.err(f"{tag} join fail: {type(e).__name__}: {str(e)[:120]}")
                return
            if code == 200:
                with _lock:
                    _res["ok"] += 1
                protocol.ok(f"{tag} ♥ guild join sent ({clan}) · {dev['model']} · {pm.mask_proxy(active_px)}")
            else:
                with _lock:
                    _res["fail"] += 1
                protocol.err(f"{tag} join fail HTTP {code}: {str(txt)[:120]}")
        finally:
            pm.release_proxy(uid)

    try:
        with ThreadPoolExecutor(max_workers=max(1, min(8, _total))) as ex:
            list(ex.map(_one, list(enumerate(accounts, 1))))
    except KeyboardInterrupt:
        protocol.info("Guild join roka gaya; bache hue accounts skip")
    protocol.ok(f"GUILD JOIN DONE: OK {_res['ok']} · FAIL {_res['fail']} · clan {clan}")


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    map_time = DEFAULT_MAP_TIME
    delay_match = DEFAULT_DELAY_MATCH
    rounds = DEFAULT_ROUNDS
    map_code = DEFAULT_MAP_CODE

    try:
        import gen_accounts
    except Exception as exc:
        protocol.err(f"Account-gen module load failed: {type(exc).__name__}")
        gen_accounts = None

    if pm.USE_PROXIES:
        pm.load_proxies(log_fn=protocol.info)

    if AUTOPLAY:
        if not AUTOPLAY_SKIP_ANIM:
            _cyber_boot_animation()
        _cyber_banner(animated=not AUTOPLAY_SKIP_ANIM)
        _run_autoplay(map_code, map_time, delay_match, rounds)
        is_tty = bool(getattr(sys.stdin, "isatty", lambda: False)())
        if AUTOPLAY_EXIT_AFTER or not is_tty:
            _cyber_goodbye()
            return 0
        # Agar interactive terminal hai aur AUTOPLAY ruk gaya / finish hua to menu khol do
        _cyber_banner(animated=False)
    else:
        _cyber_boot_animation()
        _cyber_banner(animated=True)

    while True:
        accounts, account_error = _load_accounts_safe()
        _menu(map_time, delay_match, rounds, map_code, len(accounts), account_error)
        choice = _read(c("  SELECT [0-9] ▸ ", _NEO.PINK, _NEO.B))

        if choice == "1":
            if gen_accounts is None:
                protocol.err("Account generator available nahi hai.")
                _cyber_banner()
                continue
            region = ask_generate_region()
            if region is None:
                _cyber_banner()
                continue
            count = ask_int(c("  KITNE ACCOUNTS GENERATE KARNE HAIN? [10]: ", _NEO.PINK, _NEO.B),
                            10, minimum=1)
            _clear_screen()
            protocol.hdr("GENERATE ACCOUNT — guest register / token / MajorRegister / MajorLogin")
            protocol.info(f"Requested: {count} | Region: {region} | Existing accounts preserved")
            print()
            try:
                gen_accounts.generate_rat_accounts(count, region=region, name_prefix="STAR")
            except KeyboardInterrupt:
                protocol.info("Generation stopped. Saved accounts safe hain; menu wapas")
            except Exception as exc:
                protocol.err(f"Generation failed: {type(exc).__name__}: {exc}")
            _cyber_banner()
            continue

        if choice == "2":
            _clear_screen()
            map_code = ask_map_code(map_code)
            _cyber_banner()
            continue

        if choice == "3":
            map_time = ask_float(c(f"  ENTER MAP TIME SECONDS [{fmt_num(map_time)}]: ", _NEO.GOLD, _NEO.B),
                                 map_time, minimum=1.0)
            _cyber_banner()
            continue

        if choice == "4":
            delay_match = ask_float(c(f"  DELAY BETWEEN MATCH SECONDS [{fmt_num(delay_match)}]: ",
                                      _NEO.VIOLET, _NEO.B),
                                    delay_match, minimum=0.0)
            _cyber_banner()
            continue

        if choice == "5":
            rounds = ask_int(c(f"  MATCHES PER ACCOUNT (COUNT) [{rounds}]: ", _NEO.PINK, _NEO.B),
                             rounds, minimum=1)
            _cyber_banner()
            continue

        if choice == "6":
            _clear_screen()
            _start_match(accounts, map_time, delay_match, map_code, rounds)
            _cyber_banner()
            continue

        if choice == "7":
            _clear_screen()
            _join_guild(accounts, account_error)
            _cyber_banner()
            continue

        if choice == "8":
            _clear_screen()
            _show_guest_count(accounts, account_error)
            _cyber_banner()
            continue

        if choice == "9":
            _clear_screen()
            _delete_accounts()
            _cyber_banner()
            continue

        if choice in ("0", "q", "Q", "exit", "EXIT"):
            _cyber_goodbye()
            protocol.info("Exit")
            return 0

        protocol.warn("Galat option; 0-9 dalo")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        protocol.info("Band ho gaya")
        sys.exit(130)