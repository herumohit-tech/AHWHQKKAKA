"""STAR Guest Account Generator Wrapper (FAAH OB56 + ZX Fallback)."""

import asyncio
import json
import os
from pathlib import Path
from typing import Callable, Optional

import star_faah as faah

BASE_DIR = Path(__file__).resolve().parent
ACCOUNTS_FILE = BASE_DIR / "accounts.json"

ALL_SERVERS = list(getattr(faah, "ALL_SERVERS", ["IND", "BD", "BR", "USA", "SG", "ID", "TH", "VN", "ME", "PK", "SAC", "TW"]))
DEFAULT_BIO = getattr(faah, "BIO_TEXT", "[b]IG:[FF3333]@STAR__GAMER067.[00BFFF]TG:@STAR_GMR")


def load_accounts(path: Optional[Path] = None):
    fp = Path(path) if path else ACCOUNTS_FILE
    if not fp.exists():
        return []
    try:
        data = json.loads(fp.read_text(encoding="utf-8", errors="replace") or "[]")
    except Exception:
        return []
    if isinstance(data, dict):
        data = data.get("accounts", [])
    return data if isinstance(data, list) else []


def save_accounts(rows, path: Optional[Path] = None):
    fp = Path(path) if path else ACCOUNTS_FILE
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, fp)


def generate_accounts(
    count: int = 1,
    region: str = "IND",
    name_prefix: str = "STAR",
    bio_text: Optional[str] = None,
    output_filename: Optional[str] = None,
    stop_evt=None,
    callback: Optional[Callable[[str], None]] = None,
    workers: int = 4,
):
    """Generate guest accounts using STAR FAAH OB56 generator (with ZX fallback)."""
    reg = str(region or "IND").upper().strip() or "IND"
    pfx = str(name_prefix or "STAR").upper().strip() or "STAR"
    bio = bio_text if bio_text is not None else DEFAULT_BIO
    out_path = Path(output_filename) if output_filename else ACCOUNTS_FILE

    def _cb(msg: str):
        if callback:
            try:
                callback(str(msg))
            except Exception:
                pass

    try:
        res = faah.generate_batch(
            count=max(1, int(count)),
            region=reg,
            workers=max(1, min(8, int(workers or 4))),
            stop_evt=stop_evt,
            prefix=pfx,
            active_mode=True,
            bio_text=bio,
            output_filename=str(out_path),
            callback=_cb,
        )
        return res if isinstance(res, list) else []
    except Exception as e:
        _cb(f"[WARN] FAAH generator error: {e} -> trying ZX fallback...")
        try:
            import star_zx_gen as zx_gen
            zx_gen.ACCOUNTS_FILE = str(out_path)
            res = asyncio.run(
                zx_gen.auto_generate_accounts(
                    count=max(1, int(count)),
                    region=reg,
                    name_prefix=pfx,
                )
            )
            return res if isinstance(res, list) else []
        except Exception as e2:
            _cb(f"[ERR] Fallback generator failed: {e2}")
            return []
