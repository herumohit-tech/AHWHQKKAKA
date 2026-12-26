"""Generate new guest accounts and safely add them to STAR accounts.json.

Uses the STAR guest generator (star_gen), parallel workers.  Existing accounts are preserved;
new accounts are inserted at the front so the first BOTS slots can use them.
Credentials stay local; no third-party activator is called.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import protocol
import console_compat
import star_gen
from console_compat import DEFAULT_BIO

BASE_DIR = Path(__file__).resolve().parent
ACCOUNTS_FILE = BASE_DIR / "accounts.json"
RECOVERY_FILE = BASE_DIR / "accounts_recovery.json"
DELETED_FILE = BASE_DIR / "accounts_deleted.json"

_LOCK = threading.RLock()

# Fields kept for STAR / other FF tools.  We retain any extra fields
# already present on existing records and any extra fields added for generated
# records (open_id/access_token/jwt/etc.); nothing is removed.
_OPTIONAL_FIELDS = (
    "ingame_name", "ingame_uid", "region", "game_uid", "account_id",
    "nickname", "name", "ingame_id", "platform", "honour_score",
    "open_id", "access_token", "jwt", "game_url", "created_at",
)


def _read_raw_accounts(path: Path = ACCOUNTS_FILE) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    if path.is_symlink():
        raise OSError("accounts.json must not be a symlink")
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get("accounts", [])
    if not isinstance(data, list):
        raise ValueError("accounts.json must contain a list or {'accounts': [...]}")
    rows: list[dict[str, Any]] = []
    for row in data:
        if not isinstance(row, dict):
            raise ValueError("every accounts.json entry must be an object")
        rows.append(dict(row))
    if path == ACCOUNTS_FILE:
        # Manual IDs: accounts.txt me ek line per account "uid:pass"
        # (separator :, | ya , chalega). Jo UID json me pehle se hai wo skip.
        _txt = BASE_DIR / "accounts.txt"
        if _txt.is_file():
            try:
                import re as _re
                _seen = {str(r.get("uid") or r.get("user") or "").strip() for r in rows}
                for _line in _txt.read_text(encoding="utf-8", errors="ignore").splitlines():
                    _line = _line.strip()
                    if not _line or _line.startswith("#"):
                        continue
                    _parts = _re.split(r"[:|,]", _line, maxsplit=1)
                    if len(_parts) != 2:
                        continue
                    _uid, _pwd = _parts[0].strip(), _parts[1].strip()
                    if _uid and _pwd and _uid not in _seen:
                        _seen.add(_uid)
                        rows.append({"uid": _uid, "password": _pwd, "region": "IND"})
            except Exception:
                pass
    return rows


def _atomic_write_json(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.is_symlink():
        raise OSError(f"{path.name} must not be a symlink")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _preflight_store() -> None:
    # Validate current JSON and check writability *before* registering a guest.
    with _LOCK:
        _read_raw_accounts(ACCOUNTS_FILE)
        ACCOUNTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".star-accounts-check-", dir=str(ACCOUNTS_FILE.parent))
        os.close(fd)
        os.unlink(name)


def _save_new(uid: str, password: str, region: str) -> None:
    uid = str(uid)
    password = str(password)
    region = str(region or "IND").upper().strip() or "IND"
    with _LOCK:
        rows = _read_raw_accounts(ACCOUNTS_FILE)
        if any(str(row.get("uid") or row.get("user") or "").strip() == uid for row in rows):
            raise ValueError("duplicate UID returned")
        new_row: dict[str, Any] = {
            "uid": uid,
            "password": password,
            "ingame_name": "",
            "ingame_uid": "",
            "region": region,
            "game_uid": "",
            "account_id": "",
            "nickname": "",
            "name": "",
            "ingame_id": "",
            "platform": 4,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        # Keep newly created bots available for the next match run.
        rows.insert(0, new_row)
        _atomic_write_json(ACCOUNTS_FILE, rows)


def _save_recovery(uid: str, password: str, region: str) -> None:
    recovery_rows: list[dict[str, Any]] = []
    if RECOVERY_FILE.exists():
        try:
            recovery_rows = _read_raw_accounts(RECOVERY_FILE)
        except Exception:
            recovery_rows = []
    recovery_rows.insert(0, {
        "uid": str(uid),
        "password": str(password),
        "region": str(region or "IND").upper().strip() or "IND",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    _atomic_write_json(RECOVERY_FILE, recovery_rows)


def _update(uid: str, values: dict[str, Any]) -> None:
    uid = str(uid)
    with _LOCK:
        rows = _read_raw_accounts(ACCOUNTS_FILE)
        for row in rows:
            if str(row.get("uid") or row.get("user") or "").strip() != uid:
                continue
            for key, value in values.items():
                if key == "name":
                    row["name"] = value
                    row["ingame_name"] = value
                    row["nickname"] = value
                elif key == "ingame_id":
                    text = str(value)
                    row["ingame_id"] = text
                    row["ingame_uid"] = text
                    row["account_id"] = text
                    row["game_uid"] = text
                elif key == "region":
                    row["region"] = str(value or "").upper().strip() or row.get("region") or "IND"
                elif key == "platform":
                    row["platform"] = value
                elif key == "open_id":
                    row["open_id"] = value
                elif key == "access_token":
                    row["access_token"] = value
                elif key == "jwt":
                    row["jwt"] = value
                elif key == "game_url":
                    row["game_url"] = value
                else:
                    row[key] = value
            _atomic_write_json(ACCOUNTS_FILE, rows)
            return
        raise KeyError(f"UID {uid} not found in accounts.json")


def account_count() -> int:
    try:
        return len(_read_raw_accounts(ACCOUNTS_FILE))
    except Exception:
        return 0


def account_rows() -> list[dict[str, Any]]:
    """accounts.json ki rows, file ke order me (delete UI isi numbering par)."""
    return _read_raw_accounts(ACCOUNTS_FILE)


def delete_accounts_by_index(numbers: list[int]) -> list[str]:
    """1-based row numbers delete karo.

    Deleted records `accounts_deleted.json` me save hote hain aur
    accounts.json ki timestamped backup bhi banti hai. Returns deleted UIDs.
    """
    nums = {int(n) for n in numbers}
    with _LOCK:
        rows = _read_raw_accounts(ACCOUNTS_FILE)
        drop = {n - 1 for n in nums if 1 <= n <= len(rows)}
        if not drop:
            return []
        deleted = [dict(rows[i]) for i in sorted(drop)]
        keep = [r for i, r in enumerate(rows) if i not in drop]
        backup_accounts_json()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        old: list[dict[str, Any]] = []
        if DELETED_FILE.exists():
            try:
                old = _read_raw_accounts(DELETED_FILE)
            except Exception:
                old = []
        for row in deleted:
            row["deleted_at"] = stamp
        _atomic_write_json(DELETED_FILE, deleted + old)
        _atomic_write_json(ACCOUNTS_FILE, keep)
        return [str(r.get("uid") or r.get("user") or "?") for r in deleted]


def backup_accounts_json() -> Path | None:
    """Create a timestamped local backup before a generation session."""
    if not ACCOUNTS_FILE.exists():
        return None
    # Validate before copying; never replace/mangle a corrupt user file.
    _read_raw_accounts(ACCOUNTS_FILE)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = BASE_DIR / f"accounts_before_genrat_{stamp}.json"
    if backup.exists():
        backup = BASE_DIR / f"accounts_before_genrat_{stamp}_{os.getpid()}.json"
    shutil.copy2(ACCOUNTS_FILE, backup)
    return backup


def _save_generated_result(account: dict[str, Any], region: str) -> dict[str, str]:
    """Merge one star_gen.create_one result into accounts.json."""
    uid = str(account.get("uid") or "").strip()
    password = str(account.get("password") or "").strip()
    if not uid or not password:
        raise ValueError("generator returned missing UID/password")

    nickname = str(account.get("nickname") or account.get("name")
                   or account.get("ingame_name") or "Guest").strip()
    ingame_id = str(account.get("account_id") or account.get("ingame_id")
                    or account.get("ingame_uid") or account.get("game_uid") or "").strip()
    account_region = str(account.get("region") or region or "IND").upper().strip() or region

    _save_new(uid, password, region)
    try:
        _update(uid, {
            "name": nickname or "Guest",
            "ingame_id": ingame_id,
            "region": account_region,
            "platform": 4,
            "created_at": str(account.get("created_at") or time.strftime("%Y-%m-%d %H:%M:%S")),
        })
    except Exception:
        # UID + password are already saved before optional display metadata.
        protocol.warn("Basic account saved; extra metadata update incomplete.")

    return {"uid": uid, "name": nickname or "Guest", "ingame_id": ingame_id}


def _apply_bio(uid: str, password: str, bio_text: str = DEFAULT_BIO,
               region: str = "IND", quiet: bool = False,
               jwt: str = None, server_url: str = None,
               proxy: str = None) -> bool:
    """Naye ID par in-game bio lagao; fail ho to generation ko mat roko.

    JWT pehle se hai (generation wala) to seedha bio post - dobara login nahi,
    isliye fast. Warna OAuth/GetLoginData par 429 (too_many_requests) aa sakta
    hai - isliye backoff + har try par proxy rotation.
    """
    if jwt:
        try:
            if console_compat.set_bio_jwt(jwt, bio_text, region=region, server_url=server_url, proxy=proxy):
                if not quiet:
                    protocol.ok(f"Bio set ✓: {bio_text}")
                return True
        except Exception:
            pass  # neeche login wala purana rasta try hoga
    last = None
    for i in range(2):
        try:
            # Direct pehle (fast ~2s); _oauth fail par khud proxy rotate karega
            if console_compat.set_bio(uid, password, bio_text, region=region, proxy=proxy):
                if not quiet:
                    protocol.ok(f"Bio set ✓: {bio_text}")
                return True
        except Exception as exc:
            last = exc
            msg = f"{type(exc).__name__}: {exc}".lower()
            delay = 2.5 * (i + 1)
            if "429" in msg or "too_many" in msg or "rate" in msg:
                delay = 4.0 * (i + 1)
            if i < 1:
                time.sleep(delay)
    if not quiet:
        protocol.warn(f"Bio set ✘ ({type(last).__name__}: {last}) - account saved hai")
    return False



def generate_rat_accounts(count: int, region: str = "IND",
                          name_prefix: str = "STAR") -> int:
    """Single generator (star_gen) se parallel generation.

    Existing accounts preserved; naye accounts accounts.json me; pehle
    timestamped backup banti hai. Ctrl+C par bane hue accounts safe.
    """
    count = max(1, int(count))
    region = str(region or "IND").upper().strip() or "IND"

    _preflight_store()
    backup = backup_accounts_json()
    if backup is not None:
        protocol.info(f"Backup saved: {backup.name}")

    before = account_count()
    protocol.info(f"{count} new generated account(s) create ho rahe hain...")
    protocol.info(f"Region: {region} | Existing accounts preserved")
    protocol.info(f"BIO: {DEFAULT_BIO}")

    stop_evt = threading.Event()
    try:
        results = star_gen.generate_batch(
            count=count,
            region=region,
            workers=max(1, int(getattr(star_gen, "WORKER_COUNT", 4) or 4)),
            stop_evt=stop_evt,
            prefix=str(name_prefix or "STAR"),
            active_mode=True,
            bio_text=DEFAULT_BIO,
            output_filename=str(ACCOUNTS_FILE),
            callback=lambda msg: protocol.info(msg),
        )
    except KeyboardInterrupt:
        stop_evt.set()
        protocol.info("Account generation stopped. Saved accounts safe hain.")
        results = []

    after = account_count()
    protocol.ok(f"ACCOUNT GENERATED: {len(results)}/{count} ({region}) | "
                f"accounts.json total: {after} (was {before})")
    return len(results)


if __name__ == "__main__":
    raw = input("KITNE ACCOUNTS GENERATE KARNE HAIN? [10]: ").strip()
    n = int(raw) if raw.isdigit() and int(raw) > 0 else 10
    generate_rat_accounts(n)
