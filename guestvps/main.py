"""XNF GENERATOR - single main entry point.

Run:  python main.py

Pterodactyl panel:
  PY_FILE = main.py
  REQUIREMENTS_FILE = requirements.txt
  SERVER_PORT = <allocation port>   (optional)

App 0.0.0.0 par SERVER_PORT (ya PORT) par bind hota hai,
dono na ho to 8080.
"""
import os
import sys
import traceback


def _port() -> int:
    env = os.environ.get("SERVER_PORT") or os.environ.get("PORT")
    try:
        return int(env) if env else 8080
    except ValueError:
        return 8080


def main() -> None:
    from werkzeug.serving import make_server

    import app as m

    host = "0.0.0.0"
    port = _port()
    print(f"RUNNER: werkzeug threaded on {host}:{port}", flush=True)
    srv = make_server(host, port, m.app, threaded=True)
    srv.serve_forever()
    print("RUNNER: server RETURNED normally", flush=True)


if __name__ == "__main__":
    try:
        main()
    except BaseException as e:
        print(f"RUNNER EXC: {type(e).__name__}: {e}", flush=True)
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        raise
