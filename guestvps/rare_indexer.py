"""Keep rare-UID vaults in sync with on-disk account shards.

Runs beside the Flask server. The server also writes rare files on save;
this indexer is a safety net that catches accounts saved by an older
process, crashes, or manual JSON edits, and rebuilds the admin-wide
`instance/data/rare/rare_accounts.json` collection.

Single instance via Windows mutex. Other projects are never touched.
"""
import ctypes
import os
import sys
import time

WD = os.path.dirname(os.path.abspath(__file__))
os.environ["AUTO_PROXY"] = "0"
os.environ["NO_DOH"] = "1"
sys.path.insert(0, WD)

import app  # noqa: E402

MUTEX_NAME = "Local\\XNF_GENERATOR_RARE_INDEXER"
POLL_SECONDS = 8
FULL_REBUILD_SECONDS = 300


def log(message):
    print(time.strftime("[%H:%M:%S] ") + str(message), flush=True)


def acquire_single_instance():
    if os.name != "nt":
        lock = os.path.join(WD, ".rare_indexer.lock")
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            return (lock, True)
        except FileExistsError:
            return (lock, False)
        except Exception:
            return (None, True)

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel32.CreateMutexW
    create_mutex.restype = ctypes.c_void_p
    create_mutex.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = ctypes.c_bool

    handle = create_mutex(None, False, MUTEX_NAME)
    if not handle:
        return (None, True)
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        close_handle(ctypes.c_void_p(handle))
        return (None, False)
    return (handle, True)


def release_single_instance(handle, acquired):
    if not acquired or not handle:
        return
    try:
        if os.name != "nt":
            os.remove(handle)
        else:
            import ctypes as ct
            kernel32 = ct.WinDLL("kernel32", use_last_error=True)
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = [ct.c_void_p]
            close_handle.restype = ct.c_bool
            close_handle(ct.c_void_p(handle))
    except Exception:
        pass


def disk_signature():
    """Cheap fingerprint: shard paths + mtimes + sizes, plus users DB."""
    parts = []
    try:
        for root, _dirs, files in os.walk(app.USERS_DIR):
            for name in files:
                if not (name.startswith("account_") and name.endswith(".json")):
                    continue
                path = os.path.join(root, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                parts.append((path, st.st_mtime_ns, st.st_size))
        try:
            st = os.stat(app.DB_PATH)
            parts.append(("__db__", st.st_mtime_ns, st.st_size))
        except OSError:
            pass
    except Exception:
        return None
    parts.sort()
    return tuple(parts)


def main():
    log("rare UID indexer ON")
    last_signature = None
    last_result = None
    last_full = 0.0

    while True:
        try:
            signature = disk_signature()
            due = time.time() - last_full >= FULL_REBUILD_SECONDS
            if signature is not None and (signature != last_signature or due):
                result = app.rebuild_all_rare_vaults()
                if result != last_result:
                    log(f"rare vault rebuilt: {result}")
                    last_result = result
                last_signature = signature
                last_full = time.time()
        except Exception as e:
            log(f"error: {type(e).__name__}: {e}")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    _handle, _acquired = acquire_single_instance()
    if not _acquired:
        print("XNF rare indexer already running; not starting duplicate.",
              flush=True)
        sys.exit(0)
    try:
        main()
    finally:
        release_single_instance(_handle, _acquired)
