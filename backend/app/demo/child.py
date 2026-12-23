"""
The demo's own copy of this server (2026-12-23, inside.py): loaded first, before any setting is read. In the live
server it only answers "no, this is not the demo". In the demo's process it refuses to go on with a database that is
not the demo's own, and refuses every connection that would leave it — so nothing a visitor presses can send a
message, publish a post or reach another system, whatever the code behind the button does.
"""
import os
import re
import sys
from pathlib import Path

PREFIX = "/api/v1/in-demo"
DB_NAME = "demo-media"
BACKEND = Path(__file__).resolve().parents[2]

# Libraries that open connections in C, where the hook below cannot see them. This app works without them.
_NATIVE = {"grpc", "uvloop", "pycares", "aiodns", "pycurl", "curl_cffi"}


def is_demo_child() -> bool:
    return os.environ.get("DEMO_CHILD") == "on"


def uploads_dir() -> Path:
    """Where files kept on this disk go: the demo has a throwaway folder of its own."""
    folder = (Path(os.environ["DEMO_DIR"]) if is_demo_child() else BACKEND) / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


ISSUED: set[str] = set()          # file names the demo gave an upload address for


class _NoNative:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in _NATIVE:
            raise ImportError(f"{name} is not used in the demo")
        return None


def _close_the_way_out(db_port: int) -> None:
    import socket

    def refused(to) -> OSError:
        return ConnectionRefusedError(f"The demo reaches no other system ({to})")

    def hook(event: str, args: tuple) -> None:
        if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
            to = args[1]
            # Its own database is the one place it may reach: not even this machine's other servers.
            if to is not None and not (isinstance(to, tuple) and to[0] == "127.0.0.1" and to[1] == db_port):
                raise refused(to[0] if isinstance(to, tuple) else "local")
        elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo"):
            host = args[0]
            if isinstance(host, tuple):
                host = host[0]
            if isinstance(host, bytes):
                host = host.decode("latin1")
            if host not in (None, "", "127.0.0.1", "localhost"):
                raise socket.gaierror(socket.EAI_NONAME, f"The demo reaches no other system ({host})")
        elif event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty", "pty.spawn"):
            raise PermissionError("The demo starts no other program")
        elif event == "open" and isinstance(args[0], (str, bytes)):
            path = os.path.abspath(os.fsdecode(args[0]))
            if os.path.basename(path).startswith(".env"):
                raise PermissionError("The demo reads no settings file")
            if (args[2] or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT) and path.startswith(f"{BACKEND}{os.sep}"):
                raise PermissionError("The demo writes nothing here")

    sys.meta_path.insert(0, _NoNative())
    sys.addaudithook(hook)


def _end_with_the_live_server() -> None:
    """Started by the live server and gone with it, however that ends: the line between them closes."""
    import threading

    def watch() -> None:
        try:
            while os.read(0, 1024):
                pass
        finally:
            os._exit(0)

    threading.Thread(target=watch, daemon=True, name="demo-line").start()


def lock_down() -> None:
    """Called once by run.py, before anything of the app is imported."""
    m = re.fullmatch(r"mongodb://127\.0\.0\.1:(\d+)", os.environ.get("MONGODB_URL", ""))
    if not (is_demo_child() and m and os.environ.get("MONGODB_DB_NAME") == DB_NAME):
        print("Demo: not started — its database is not the demo's own", file=sys.stderr, flush=True)
        os._exit(1)
    _close_the_way_out(int(m.group(1)))
    _end_with_the_live_server()
