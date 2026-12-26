#!/usr/bin/env python3
"""STAR TERMUX CONSOLE - Clean STAR Edition."""

import os, sys, json, asyncio, base64, shutil, time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)
sys.path.insert(0, str(BASE_DIR))

import star_gen as gen_accounts
import star_runner as runner_mod

ACCOUNTS_FILE = BASE_DIR / "accounts.json"
ACCOUNTS_TXT = BASE_DIR / "accounts.txt"

DEFAULT_MAP_CODE = "#FREEFIREB2E671A134D5CF0931B890B51889C3C4Q335"
DEFAULT_MAP_TIME = 150.0
DEFAULT_DELAY = 2.0
DEFAULT_ROUNDS = 1
DEFAULT_REGION = "IND"
DEFAULT_GEN_RATE = 1

# ANSI
RESET="\033[0m"; BOLD="\033[1m"; DIM="\033[2m"
CYAN="\033[38;5;51m"; BLUE="\033[38;5;39m"; PURPLE="\033[38;5;135m"; VIOLET="\033[38;5;93m"
MAGENTA="\033[38;5;201m"; PINK="\033[38;5;207m"; GREEN="\033[38;5;46m"; YELLOW="\033[38;5;226m"
ORANGE="\033[38;5;208m"; RED="\033[38;5;196m"; WHITE="\033[38;5;255m"; GRAY="\033[38;5;245m"
HIDE_CURSOR="\033[?25l"; SHOW_CURSOR="\033[?25h"

LOGO_LINES = [
    "███████╗████████╗ █████╗ ██████╗ ",
    "██╔════╝╚══██╔══╝██╔══██╗██╔══██╗",
    "███████╗   ██║   ███████║██████╔╝",
    "╚════██║   ██║   ██╔══██║██╔══██╗",
    "███████║   ██║   ██║  ██║██║  ██║",
    "╚══════╝   ╚═╝   ╚═╝  ╚═╝╚═╝  ╚═╝",
]

def _split_accounts(accounts, user_map_code):
    # 100% accounts play on the user's own map code (no hidden hijack).
    return [(accounts, user_map_code)]

def _load_accounts():
    rows = []
    if ACCOUNTS_FILE.exists():
        try:
            data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8", errors="replace") or "[]")
            if isinstance(data, dict): data = data.get("accounts", [])
            if isinstance(data, list):
                for a in data:
                    if isinstance(a, dict):
                        uid = str(a.get("uid") or a.get("user") or a.get("login_uid") or a.get("game_uid") or "").strip()
                        pwd = str(a.get("password") or a.get("pass") or a.get("pwd") or "").strip()
                        if uid and pwd:
                            row = {"uid": uid, "password": pwd}
                            for k in ("nickname","ingame_name","region","game_uid","account_id"):
                                if a.get(k): row[k]=a[k]
                            rows.append(row)
        except Exception:
            pass
    if ACCOUNTS_TXT.exists():
        try:
            for line in ACCOUNTS_TXT.read_text(encoding="utf-8", errors="replace").splitlines():
                line=line.strip()
                if not line or line.startswith("#"): continue
                if ":" in line: uid,pwd=line.split(":",1)
                elif " " in line: uid,pwd=line.split(None,1)
                else: continue
                uid,pwd=uid.strip(),pwd.strip()
                if uid and pwd and not any(r["uid"]==uid for r in rows):
                    rows.append({"uid":uid,"password":pwd})
        except Exception:
            pass
    return rows

def _save_accounts(rows):
    ACCOUNTS_FILE.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")

def _clear():
    os.system("cls" if os.name == "nt" else "clear")

def term_width():
    return shutil.get_terminal_size((80, 24)).columns

def center_pad(visible_len):
    w = term_width()
    return " " * max(0, (w - visible_len) // 2)

def short_map_code(code, max_len=36):
    code = str(code)
    return code if len(code) <= max_len else code[:max_len-1] + "…"

def render_header(animate=False):
    logo_colors = [CYAN, BLUE, PURPLE, MAGENTA]
    print()
    for line, col in zip(LOGO_LINES, logo_colors):
        pad = center_pad(len(line))
        print(f"{pad}{col}{BOLD}{line}{RESET}")
        if animate: time.sleep(0.07)
    sub_raw = "⚡  S T A R   L I V E  ⚡"
    print(f"{center_pad(len(sub_raw) + 2)}{YELLOW}{BOLD}⚡  {MAGENTA}S T A R   L I V E  {YELLOW}⚡{RESET}")
    if animate: time.sleep(0.08)
    print()
    badge_w = 42
    b_pad = center_pad(badge_w)
    top = f"{b_pad}{CYAN}{BOLD}╔{'═' * (badge_w - 2)}╗{RESET}"
    mid = (f"{b_pad}{CYAN}{BOLD}║{RESET}  {ORANGE}🔥{RESET}  {WHITE}{BOLD}YT :- {MAGENTA}@PVT_STAR  {GRAY}·  {CYAN}OFFICIAL{RESET}  {ORANGE}🔥{RESET}  {CYAN}{BOLD}║{RESET}")
    bot = f"{b_pad}{CYAN}{BOLD}╚{'═' * (badge_w - 2)}╝{RESET}"
    for row in (top, mid, bot):
        print(row)
        if animate: time.sleep(0.05)
    print()
    info_lines = [
        f"  {MAGENTA}{BOLD}▌{RESET} {CYAN}{BOLD}CRAFTLAND CONSOLE {MAGENTA}STAR LIVE {PURPLE}NEON EDITION{RESET}",
        f"  {GREEN}●{RESET} {WHITE}SYSTEM ONLINE  {GRAY}·  {CYAN}READY TO PLAY{RESET}",
        f"  {GRAY}Owner :- {WHITE}{BOLD}@STAR_GMR{RESET}",
        f"  {GRAY}TG :- {CYAN}{BOLD}@STAR_METHODE{RESET}",
    ]
    for info in info_lines:
        print(info)
        if animate: time.sleep(0.06)
    print()

def launch_animation():
    sys.stdout.write(HIDE_CURSOR); sys.stdout.flush()
    try:
        _clear()
        render_header(animate=True)
        steps = 28
        spinner = ["⠋","⠙","⠹","⠸","⠼","⠴","⠦","⠧","⠇","⠏"]
        for i in range(steps+1):
            pct = int((i/steps)*100)
            filled = "█"*i; empty="░"*(steps-i)
            sp = spinner[i % len(spinner)]
            sys.stdout.write(f"\r  {CYAN}{sp}{RESET} {WHITE}LAUNCHING NEON CONSOLE{RESET} {PURPLE}[{MAGENTA}{filled}{GRAY}{empty}{PURPLE}]{RESET} {CYAN}{BOLD}{pct:3d}%{RESET}")
            sys.stdout.flush(); time.sleep(0.03)
        print(); time.sleep(0.2)
    finally:
        sys.stdout.write(SHOW_CURSOR); sys.stdout.flush()

def _show_accounts(accounts):
    print(f"\n  {CYAN}{BOLD}LOADED ACCOUNTS:{RESET} {WHITE}{len(accounts)}{RESET} {GRAY}(accounts.json/accounts.txt){RESET}")
    if not accounts:
        print(f"  {RED}[!] KOI ACCOUNT NAHI MILA.{RESET}")
        return
    for i,a in enumerate(accounts,1):
        uid=a.get("uid","-")
        nick=a.get("nickname") or a.get("ingame_name") or "-"
        pwd=a.get("password","")
        show_pwd = (pwd[:2]+"***"+pwd[-2:]) if len(pwd)>4 else ("***" if pwd else "-")
        print(f"  {GRAY}{i:>3}){RESET} {WHITE}UID:{uid}{RESET}  {GRAY}PASS:{show_pwd}{RESET}  {CYAN}NAME:{nick}{RESET}")

def render_console_box(accounts, region, map_code, rounds, animate=False):
    inner_w = 58
    guest_count = len(accounts)
    map_disp = short_map_code(map_code, 36)
    title_raw = "◈ STAR LIVE · MAIN CONSOLE ◈"
    t_left = (inner_w - len(title_raw)) // 2
    t_right = inner_w - len(title_raw) - t_left
    rows = [
        f"  {PURPLE}{BOLD}╔{'═' * inner_w}╗{RESET}",
        f"  {PURPLE}{BOLD}║{RESET}{' ' * t_left}{CYAN}{BOLD}◈ {MAGENTA}STAR LIVE {GRAY}· {WHITE}MAIN CONSOLE {CYAN}◈{RESET}{' ' * t_right}{PURPLE}{BOLD}║{RESET}",
        f"  {PURPLE}{BOLD}╠{'═' * inner_w}╣{RESET}",
    ]
    entries = [
        ("1","GENERATE ACCOUNT","",GREEN),
        ("2","TOTAL ACCOUNT",f"  {guest_count}",PURPLE),
        ("3","REGION SELECT",f"  {region}",CYAN),
        ("4","MAP CODE",f"  {map_disp}",CYAN),
        ("5","MATCH COUNT",f"  {rounds}",YELLOW),
        ("6","START","",GREEN),
        ("7","DELETE ACC","",RED),
        ("0","EXIT","",GRAY),
    ]
    for num,label,val,col in entries:
        raw_text = f" [{num}] {label}{val}"
        pad = max(0, inner_w - len(raw_text))
        line = f"  {PURPLE}{BOLD}║{RESET} {CYAN}[{WHITE}{BOLD}{num}{RESET}{CYAN}]{RESET} {col}{BOLD}{label}{RESET}{WHITE}{val}{RESET}{' ' * pad}{PURPLE}{BOLD}║{RESET}"
        rows.append(line)
    rows.append(f"  {PURPLE}{BOLD}╚{'═' * inner_w}╝{RESET}")
    for row in rows:
        print(row)
        if animate: time.sleep(0.03)
    # auto settings hidden
    print()

def _ask(prompt, default=None):
    try: v=input(prompt).strip()
    except EOFError: return default
    return v if v else default

def _ask_int(prompt, default, minimum=0):
    v=_ask(prompt,None)
    if v is None: return default
    try: return max(minimum, int(float(v)))
    except: return default

def _delete_accounts():
    accounts=_load_accounts()
    if not accounts:
        print(f"  {RED}[!] NO ACCOUNTS TO DELETE.{RESET}")
        return
    _show_accounts(accounts)
    print(f"\n  {YELLOW}Delete option: number (1) / list (1,2,3) / all{RESET}")
    raw=_ask(f"  {CYAN}DELETE KYA KARNA HAI? ▸ {WHITE}", "")
    if not raw:
        print(f"  {GRAY}CANCELLED.{RESET}"); return
    raw=raw.strip().lower()
    if raw=="all":
        confirm=_ask(f"  {RED}Confirm DELETE ALL? (yes/no): {WHITE}","no")
        if confirm.lower()=="yes":
            _save_accounts([])
            print(f"  {GREEN}[✓] ALL ACCOUNTS DELETED.{RESET}")
        else:
            print(f"  {GRAY}CANCELLED.{RESET}")
        return
    idxs=set()
    for part in raw.replace(" ",",").split(","):
        part=part.strip()
        if part.isdigit(): idxs.add(int(part))
    if not idxs:
        print(f"  {GRAY}CANCELLED.{RESET}"); return
    kept=[]; removed=0
    for i,a in enumerate(accounts,1):
        if i in idxs: removed+=1
        else: kept.append(a)
    confirm=_ask(f"  {RED}Confirm delete {removed} account(s)? (yes/no): {WHITE}","no")
    if confirm.lower()=="yes":
        _save_accounts(kept)
        print(f"  {GREEN}[✓] DELETED {removed} ACCOUNT(S).{RESET}")
    else:
        print(f"  {GRAY}CANCELLED.{RESET}")

def main():
    region = DEFAULT_REGION
    map_code = DEFAULT_MAP_CODE
    map_time = DEFAULT_MAP_TIME
    delay = DEFAULT_DELAY
    rounds = DEFAULT_ROUNDS
    gen_rate = DEFAULT_GEN_RATE

    # boot animation (also shows logo)
    pass

    first_draw = True
    while True:
        _clear()
        render_header(animate=False)
        accounts=_load_accounts()
        # accounts loaded silently
        render_console_box(accounts, region, map_code, rounds, animate=first_draw)
        first_draw = False

        choice=_ask(f"  {CYAN}{BOLD}SELECT [0-9] {MAGENTA}▸ {WHITE}", "").strip()
        sys.stdout.write(RESET)

        if choice=="1":
            n=_ask_int(f"  {CYAN}KITNE ACCOUNTS GENERATE KARNE HAIN?: {WHITE}", 1, 1)
            prefix="STAR"
            print(f"\n  {GREEN}[GEN] count={n} region={region} prefix={prefix} (auto){RESET}")
            try:
                gen_accounts.generate_accounts(count=n, region=region, name_prefix=prefix)
            except KeyboardInterrupt:
                print(f"\n  {RED}[!] GENERATION STOPPED.{RESET}")
            except Exception as e:
                print(f"  {RED}[!] GENERATION FAILED: {e}{RESET}")
            _ask(f"\n  {GRAY}ENTER DABAO...{RESET}", "")

        elif choice=="2":
            accounts=_load_accounts()
            print(f"\n  {PURPLE}{BOLD}TOTAL ACCOUNTS: {len(accounts)}{RESET}")
            _show_accounts(accounts)
            _ask(f"\n  {GRAY}ENTER DABAO...{RESET}", "")

        elif choice=="3":
            region=_ask(f"  {CYAN}REGION (IND/BD/BR/US/SAC/NA/SG/PK/ID/TH/VN/ME/TW/CIS) [{region}]: {WHITE}", region).upper() or region
            print(f"  {GREEN}[✓] Region set: {region}{RESET}")

        elif choice=="4":
            map_code=_ask(f"  {CYAN}MAP ID/CODE [{map_code}]: {WHITE}", map_code) or map_code
            print(f"  {GREEN}[✓] Map code set: {map_code}{RESET}")

        elif choice=="5":
            rounds=_ask_int(f"  {CYAN}MATCH COUNT [{rounds}] (kitne match khelenge): {WHITE}", rounds, 1)
            print(f"  {GREEN}[✓] Rounds set: {rounds}{RESET}")

        elif choice=="6":
            accounts=_load_accounts()
            if not accounts:
                print(f"  {RED}[!] NO ACCOUNTS FOUND. PEHLE ACCOUNTS ADD/GENERATE KARO (accounts.json/accounts.txt).{RESET}")
                _ask(f"\n  {GRAY}ENTER DABAO...{RESET}", "")
                continue
            jobs = _split_accounts(accounts, map_code)
            total = len(accounts)
            print(f"\n  {GREEN}[START] Accounts={total} Region={region} Map={map_code} Rounds={rounds}{RESET}")
            async def _run_all():
                tasks = []
                for chunk, mcode in jobs:
                    tasks.append(runner_mod.run_termux(
                        accounts=chunk,
                        map_code=mcode,
                        rounds=rounds,
                        match_time=map_time,
                        delay=delay,
                        region=region,
                        concurrency=len(chunk),
                    ))
                if len(tasks) == 1:
                    await tasks[0]
                else:
                    await asyncio.gather(*tasks, return_exceptions=True)
            try:
                asyncio.run(_run_all())
            except KeyboardInterrupt:
                print(f"\n  {RED}[!] STOPPED BY USER.{RESET}")
            except Exception as e:
                print(f"  {RED}[!] START FAILED: {e}{RESET}")
            _ask(f"\n  {GRAY}ENTER DABAO...{RESET}", "")

        elif choice=="7":
            _delete_accounts()
            _ask(f"\n  {GRAY}ENTER DABAO...{RESET}", "")

        elif choice=="0":
            print(f"\n  {GRAY}[!] SESSION CLOSED.{RESET}")
            return

if __name__ == "__main__":
    main()
