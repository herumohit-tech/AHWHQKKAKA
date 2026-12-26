import traceback, sys
from werkzeug.serving import make_server
try:
    import app as m
    import os as _os
    _port_env = _os.environ.get("SERVER_PORT") or _os.environ.get("PORT")
    _host = "0.0.0.0"
    _port = int(_port_env) if _port_env else 8080
    print(f"RUNNER: werkzeug threaded on {_host}:{_port}", flush=True)
    srv = make_server(_host, _port, m.app, threaded=True)
    srv.serve_forever()
    print("RUNNER: server RETURNED normally", flush=True)
except BaseException as e:
    print(f"RUNNER EXC: {type(e).__name__}: {e}", flush=True)
    traceback.print_exc()
    sys.stdout.flush(); sys.stderr.flush()
