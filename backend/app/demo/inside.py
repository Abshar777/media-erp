"""
The demo inside this server (2026-12-23). A Demo person in Root opens Media ERP and gets the real app, signed in as
Super Admin, on made-up data. Same address, same website, nothing to set up.

How: a second copy of this server, started here the first time a demo person opens it and stopped when nobody has used
it for a while. It listens on this machine alone, on a MongoDB of its own that is filled with invented people at each
start and thrown away with it. It is given only what demo_env builds — no live database, no key, no other system's
address — and cannot connect to anything but that database (child.py). Everything under /api/v1/in-demo is handed to
it whole; nothing else ever is.

One demo for all of this server's processes: gunicorn runs several, and any of them may be asked. The first one asked
starts it and holds a file lock for as long as it runs; the others find the lock taken and read where it listens. If
that process ends, so does the demo, and the next visit starts another. (Several machines or containers would each
have one of their own.)

Who gets in: a pass Root's demo signs for one opening, with a key made from the secret Root and this server already
share. The live sign-in does not take that pass, and the demo does not take a live sign-in.

DEMO_INSIDE=off switches it off.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import platform
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

import httpx
from fastapi.responses import JSONResponse
from jose import JWTError, jwt

from app.config import settings
from app.demo.child import BACKEND, DB_NAME, PREFIX, is_demo_child
from app.demo.session import plain

logger = logging.getLogger("uvicorn.error")

MONGO_VERSION = "8.0.4"
IDLE_S, OLD_S, TOO_OLD_S = 30 * 60, 12 * 3600, 24 * 3600
HOLD_S = 20            # how long one request waits for the demo to start before the page is told to ask again
MAX_BODY = 50_000_000  # one request, a file included


def _derive(secret: str, what: str) -> str:
    return hmac.new(secret.encode(), what.encode(), hashlib.sha256).hexdigest()


def launch_key() -> str:
    """Root's demo makes the same key from its copy of the secret (root-sales-crm, lib/demoApps.ts)."""
    return _derive(settings.root_erp_secret.strip(), "root demo launch")


def _access_key() -> str:
    return _derive(settings.jwt_secret_key, "demo inside: access")


def demo_available() -> bool:
    return (os.name == "posix" and not is_demo_child() and bool(settings.root_erp_secret.strip())
            and settings.demo_inside.strip().lower() != "off")


def is_demo_pass(token: str) -> bool:
    """A pass meant for the demo: the live sign-in never takes one, nor asks anybody about it."""
    try:
        return jwt.get_unverified_claims(token).get("aud") == "portal-demo"
    except JWTError:
        return False


def demo_env(port: int, db_port: int, folder: str) -> dict[str, str]:
    """Everything the demo's process is given, and nothing else is."""
    nowhere = "http://127.0.0.1:9"     # nobody listens there: stands in where the code has a default address
    out = {
        "DEMO_CHILD": "on", "DEMO_PORT": str(port), "DEMO_DIR": folder, "DEMO_LAUNCH_KEY": launch_key(),
        "APP_ENV": "demo", "DEBUG": "false", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "MONGODB_URL": f"mongodb://127.0.0.1:{db_port}", "MONGODB_DB_NAME": DB_NAME,
        "JWT_SECRET_KEY": _access_key(), "ACCESS_TOKEN_EXPIRE_MINUTES": "720", "REFRESH_TOKEN_EXPIRE_DAYS": "1",
        "ENCRYPTION_KEY": _derive(settings.jwt_secret_key, "demo inside: encryption"),
        "PUBLIC_BASE_URL": PREFIX, "FRONTEND_URL": settings.frontend_url,
        "REDIS_URL": "redis://127.0.0.1:9/0", "OLLAMA_BASE_URL": nowhere, "MAIL_SERVER": "127.0.0.1",
        "HTTP_PROXY": nowhere, "HTTPS_PROXY": nowhere, "http_proxy": nowhere, "https_proxy": nowhere,
    }
    for k in ("PATH", "HOME", "TMPDIR", "TZ", "LANG"):
        if os.environ.get(k):
            out[k] = os.environ[k]
    return out


# ── Its database ──────────────────────────────────────────────────────────────

# MongoDB's own published checksums of the files below (fastdl.mongodb.org, *.tgz.sha256).
_SUMS = {
    "linux-x86_64-ubuntu2004": "7b40a5cecbb0f5884c2344247a40ad3961cdeb77eba6e3113a29db967791417e",
    "linux-x86_64-ubuntu2204": "379af0b4faeb8d5263ed4024ff0781021578fbbc0744b368c245fa8045824155",
    "linux-x86_64-ubuntu2404": "ef141c0827e8c39b8635f388e7ed1895b2adef6bb58cc3126ebe7898d18920bb",
    "linux-x86_64-debian12": "ea9accea788f0530eb7405b1457848463a50a037ed83edf50096da73310b3add",
    "linux-x86_64-amazon2023": "14717fb8b2b1b41c203e3a0493b0f24acbd20f1a8b8af08b1da452a4ad78cad6",
    "linux-x86_64-rhel8": "7b52c2b7cc0e47910f824cc24da143d30e5bd2d487196f3e94b9643d9b2af9d1",
    "linux-x86_64-rhel93": "50d8c5ec82ac73fa91e2a21178ca505d29d8a74aba50be75a42102de29aec154",
    "linux-aarch64-ubuntu2004": "47aec583f9fd01249793b1bf9ce75170da6330e8849e566237ee07787f004f01",
    "linux-aarch64-ubuntu2204": "b816bbfe3c5f6413660749768eca495b6410f156341ad5b173fb4f96457a5019",
    "linux-aarch64-ubuntu2404": "21c6c1e097116d98c0c4d9365dbde5645e5d7c0882916437c259cff272a29d15",
    "linux-aarch64-amazon2023": "ff5d4a2cc5cb7af4f94b160972bcac6d730f704bd9037c9a30aa91b873ae9843",
    "linux-aarch64-rhel8": "d145e325dd53273bb8843f10861b53ec30ec2cabaa71d1850f310e5e031c66e3",
    "linux-aarch64-rhel93": "066ef8be84492d6901f1016b7e3e8dfa239e81f4883def189bdca8a399977d5c",
    "macos-x86_64": "61af8722544f5973e9f5a5f5025460921fe97ca460c61a8d7a9ffabae011982a",
    "macos-arm64": "219e3b3d7b31c049ff7bcf7470d38eff704e56df2ac18d4df78425e2985ccf58",
}


def _build(os_release: dict[str, str] | None = None) -> str:
    """Which of MongoDB's builds fits this machine; "" when none does."""
    machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    if sys.platform == "darwin":
        return f"macos-{'arm64' if machine == 'aarch64' else 'x86_64'}"
    try:
        r = os_release or platform.freedesktop_os_release()
    except OSError:
        return ""
    name, version = r.get("ID", ""), r.get("VERSION_ID", "")
    major = int(version.split(".")[0] or 0) if version[:1].isdigit() else 0
    family = f"{name} {r.get('ID_LIKE', '')}"
    if name == "ubuntu":
        flavour = "ubuntu2404" if major >= 24 else "ubuntu2204" if major >= 22 else "ubuntu2004"
    elif name == "debian":
        # MongoDB makes no Debian build for ARM; Ubuntu 22.04's is built on the same libraries.
        flavour = "" if major < 12 else "debian12" if machine == "x86_64" else "ubuntu2204"
    elif name == "amzn":
        flavour = "amazon2023" if major >= 2023 else ""
    elif re.search(r"rhel|centos|fedora", family):
        flavour = "rhel93" if major >= 9 else "rhel8" if major == 8 else ""
    else:
        flavour = ""
    build = f"linux-{machine}-{flavour}"
    return build if build in _SUMS else ""


def _mongod() -> str:
    """The machine's own mongod, else one kept in ~/.cache/mongodb-binaries, else MongoDB's, fetched there once."""
    if own := shutil.which("mongod"):
        return own
    cache = Path.home() / ".cache" / "mongodb-binaries"
    for f in sorted(cache.glob(f"mongod-*-{MONGO_VERSION}")):
        if os.access(f, os.X_OK):
            return str(f)
    build = _build()
    if not build:
        raise RuntimeError("this machine has no mongod, and MongoDB makes none for it")
    cache.mkdir(parents=True, exist_ok=True)
    logger.info("Demo: fetching MongoDB %s for this machine, once", MONGO_VERSION)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        archive, digest = Path(tmp) / "mongodb.tgz", hashlib.sha256()
        url = f"https://fastdl.mongodb.org/{build.replace('macos', 'osx').split('-')[0]}/mongodb-{build}-{MONGO_VERSION}.tgz"
        with httpx.stream("GET", url, timeout=30, follow_redirects=False) as r, open(archive, "wb") as out:
            r.raise_for_status()
            for chunk in r.iter_bytes():
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != _SUMS[build]:
            raise RuntimeError("the MongoDB file fetched is not the one MongoDB published")
        program = Path(tmp) / "mongod"
        with tarfile.open(archive) as tar:
            member = next(m for m in tar if m.isfile() and m.name.endswith("/bin/mongod"))
            with tar.extractfile(member) as src, open(program, "wb") as out:  # type: ignore[union-attr]
                shutil.copyfileobj(src, out)
        program.chmod(0o755)
        kept = cache / f"mongod-{build}-{MONGO_VERSION}"
        program.replace(kept)
    return str(kept)


# mongod runs under a small shell that stops it when the line to this server closes — however this server ends, killed
# outright included — and clears the demo's folder away.
_KEEPER = ('exec 3<&0; "$@" </dev/null 3<&- & p=$!; (cat <&3 >/dev/null; kill "$p" 2>/dev/null) & '
           'wait "$p"; rm -rf "$DEMO_FOLDER"')


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


# ── Starting and stopping it ──────────────────────────────────────────────────

def _state() -> Path:
    """A folder only this user can open, the same for every process of this server and of no other."""
    d = Path(tempfile.gettempdir()) / f"media-demo-{_derive(_access_key(), str(BACKEND))[:20]}"
    try:
        d.mkdir(mode=0o700)
    except FileExistsError:
        pass
    st = d.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise RuntimeError("its state folder belongs to somebody else")
    return d


def _age(f: Path) -> float:
    try:
        return time.time() - f.stat().st_mtime
    except OSError:
        return float("inf")


def _take(shared: bool) -> int | None:
    """The lock the demo's owner holds while it runs; None when somebody has it."""
    import fcntl
    fd = os.open(_state() / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        return None


def running_port() -> int | None:
    """Where the demo listens, whichever of this server's processes started it."""
    fd = _take(shared=True)
    if fd is not None:
        os.close(fd)
        return None
    try:
        return int(json.loads((_state() / "running").read_text())["port"])
    except (OSError, ValueError, KeyError):
        return None                    # still starting


def _run(lock: int) -> None:
    """Starts the demo and stays with it until it ends — in a thread of the process that got the lock."""
    state, folder = _state(), tempfile.mkdtemp(prefix="demo-media-")
    keeper = me = None
    try:
        (state / "running").unlink(missing_ok=True)
        os.makedirs(f"{folder}/db")
        port, db_port = _free_port(), _free_port()
        keeper = subprocess.Popen(
            ["/bin/sh", "-c", _KEEPER, "sh", _mongod(), "--dbpath", f"{folder}/db", "--port", str(db_port),
             "--bind_ip", "127.0.0.1", "--nounixsocket", "--wiredTigerCacheSizeGB", "0.25",
             "--setParameter", "diagnosticDataCollectionEnabled=false", "--quiet"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True,
            env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "DEMO_FOLDER": folder})
        for _ in range(120):
            if keeper.poll() is not None or _answers(db_port):
                break
            time.sleep(0.25)
        if keeper.poll() is not None or not _answers(db_port):
            raise RuntimeError("its database program did not start")
        me = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("run.py"))],
            cwd=folder, env=demo_env(port, db_port, folder), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            start_new_session=True)
        for _ in range(240):
            if me.poll() is not None or _answers(port):
                break
            time.sleep(0.25)
        if me.poll() is not None or not _answers(port):
            raise RuntimeError("it did not start")
        built = time.time()
        (state / "used").touch()
        (state / "running.new").write_text(json.dumps({"port": port}))
        (state / "running.new").replace(state / "running")
        logger.info("Demo: started inside this server — made-up data only")
        while me.poll() is None and keeper.poll() is None:
            idle, age = _age(state / "used"), time.time() - built
            # Nobody there; or yesterday's data and a quiet moment — the next visit gets today's.
            if idle > IDLE_S or (idle > 300 and age > OLD_S) or age > TOO_OLD_S:
                logger.info("Demo: stopped, nobody is using it")
                break
            time.sleep(2)
    except Exception as exc:
        (state / "failed").touch()
        logger.error("Demo: %s", exc)
    finally:
        (state / "running").unlink(missing_ok=True)
        for p in (me, keeper):
            if p is None:
                continue
            try:
                p.stdin.close()        # the line closes: it ends by itself
                p.wait(10)
            except (OSError, subprocess.TimeoutExpired):
                p.kill()
                p.wait()
        shutil.rmtree(folder, ignore_errors=True)
        os.close(lock)


async def _ensure() -> int | None:
    """The demo's port, started now if need be; None while it is still starting. Raises when it cannot be."""
    until = time.monotonic() + HOLD_S
    while True:
        if port := running_port():
            return port
        if _age(_state() / "failed") < 30:
            raise RuntimeError("it could not be started")
        if (lock := _take(shared=False)) is not None:
            threading.Thread(target=_run, args=(lock,), daemon=True, name="demo").start()
        if time.monotonic() > until:
            return None
        await asyncio.sleep(0.3)


# ── The door ──────────────────────────────────────────────────────────────────

def _may_start(headers: dict[bytes, bytes]) -> bool:
    """A pass from Root's demo, or a sign-in the demo itself gave: only those may start it."""
    m = re.match(r"Bearer (.+)$", headers.get(b"authorization", b"").decode("latin1"), re.I)
    for key in (launch_key(), _access_key()) if m else ():
        try:
            jwt.decode(m.group(1), key, algorithms=["HS256"], options={"verify_aud": False})
            return True
        except JWTError:
            pass
    return False


# What a page asks by itself while it sits open: it neither starts the demo nor keeps it going.
_BACKGROUND = re.compile(r"/(chat/ws|chat/unread|chat/groups/unread|notifications|push|uploads)(/|$)", re.I)
# Other systems' ways in: Root, Meta's webhooks, the ad platforms' and Stripe's callbacks. None of them calls a demo.
_NOT_HERE = re.compile(r"/(service|webhooks|billing/webhook|connectors/[^/]+/callback)(/|$)", re.I)
_DROP_IN = {b"host", b"origin", b"cookie", b"connection", b"upgrade", b"expect", b"x-forwarded-for", b"x-forwarded-host"}
_DROP_OUT = re.compile(rb"access-control-.*|connection|keep-alive|transfer-encoding|date|server|set-cookie", re.I)


def _refusal(status: int, message: str) -> JSONResponse:
    return JSONResponse({"success": False, "message": message, "detail": message, "data": None}, status)


class DemoDoor:
    """Everything a demo person's app asks (/api/v1/in-demo/…): handed to the demo as it is, its answer handed back."""

    _http: httpx.AsyncClient | None = None
    _touched = 0.0

    async def __call__(self, scope, receive, send):
        raw = (scope.get("raw_path") or b"").split(b"?")[0]
        path = plain(scope["path"])[len(PREFIX):] or "/"
        live = scope["type"] == "websocket"
        port, no = await self._way_in(scope, path)
        if no is not None:
            if live:
                await receive()
                return await send({"type": "websocket.close", "code": 1013})
            return await no(scope, receive, send)
        # As it was written, less the door's own part of the address.
        rest = raw[len(PREFIX):]
        target = (rest if path.startswith("/uploads/") else b"/api/v1" + rest)
        if scope.get("query_string"):
            target += b"?" + scope["query_string"]
        if live:
            return await self._socket(port, target, receive, send)
        await self._request(port, target, scope, receive, send)

    async def _way_in(self, scope, path: str) -> tuple[int, JSONResponse | None]:
        if (not demo_available() or not path.startswith("/") or _NOT_HERE.match(path)
                or any(p in (".", "..") for p in path.split("/"))
                or not (scope.get("raw_path") or b"").startswith(PREFIX.encode())):
            return 0, _refusal(404, "Not Found")
        background = bool(_BACKGROUND.match(path))
        try:
            port = running_port()
            if not port:
                if background:
                    return 0, _refusal(503, "The demo is asleep")
                if not _may_start(dict(scope["headers"])):
                    return 0, _refusal(401, "The demo has closed. Open it again from Root.")
                port = await _ensure()
                if not port:
                    return 0, _refusal(503, "The demo is starting. Try again in a moment.")
            if not background and time.monotonic() - self._touched > 5:
                DemoDoor._touched = time.monotonic()
                (_state() / "used").touch()
            return port, None
        except Exception as exc:       # whatever is wrong with the demo stays the demo's
            logger.warning("Demo: %s", exc)
            return 0, _refusal(503, "The demo could not be started just now. Try again in a minute.")

    async def _request(self, port: int, target: bytes, scope, receive, send) -> None:
        headers = [(k, v) for k, v in scope["headers"] if k.lower() not in _DROP_IN]
        names = {k.lower(): v for k, v in headers}
        too_big = _refusal(413, "The demo takes files up to 50 MB.")
        if names.get(b"content-length", b"0").isdigit() and int(names.get(b"content-length", b"0")) > MAX_BODY:
            return await too_big(scope, receive, send)

        over = False

        async def body():
            nonlocal over
            size = 0
            while True:
                m = await receive()
                if m["type"] != "http.request":
                    raise httpx.WriteError("the visitor left")
                size += len(m.get("body", b""))
                if size > MAX_BODY:
                    over = True
                    raise httpx.WriteError("too big")
                yield m.get("body", b"")
                if not m.get("more_body"):
                    return

        if DemoDoor._http is None:
            DemoDoor._http = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(60, connect=5),
                                               limits=httpx.Limits(max_connections=100, max_keepalive_connections=0))
        has_body = b"content-length" in names or b"transfer-encoding" in names
        started = False
        try:
            req = self._http.build_request(
                scope["method"], httpx.URL(scheme="http", host="127.0.0.1", port=port, raw_path=target),
                headers=headers, content=body() if has_body else None)
            res = await self._http.send(req, stream=True)
            try:
                out = []
                for k, v in res.headers.raw:
                    if _DROP_OUT.fullmatch(k):
                        continue
                    if k.lower() == b"location":
                        v = v.replace(f"http://127.0.0.1:{port}/api/v1".encode(), PREFIX.encode())
                    out.append((k, v))
                # Visitors' files come back from the site's own address: whatever is in them, it runs as nobody.
                out.append((b"x-content-type-options", b"nosniff"))
                if not res.headers.get("content-type", "").startswith("application/pdf"):
                    out.append((b"content-security-policy", b"sandbox; default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'"))
                await send({"type": "http.response.start", "status": res.status_code, "headers": out})
                started = True
                async for chunk in res.aiter_raw():
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
                await send({"type": "http.response.body", "body": b""})
            finally:
                await res.aclose()
        except httpx.HTTPError as exc:
            if started:
                raise
            if over:
                return await too_big(scope, receive, send)
            logger.warning("Demo: no answer (%s)", type(exc).__name__)
            await _refusal(502, "The demo did not answer. Try again in a minute.")(scope, receive, send)

    async def _socket(self, port: int, target: bytes, receive, send) -> None:
        """The live line (chat, the bell): both ways until either end hangs up."""
        from importlib.metadata import version

        import websockets
        no_proxy = {"proxy": None} if int(version("websockets").split(".")[0]) >= 15 else {}
        await receive()                # websocket.connect
        try:
            up = await websockets.connect(f"ws://127.0.0.1:{port}{target.decode('latin1')}", open_timeout=10, **no_proxy)
        except Exception:
            return await send({"type": "websocket.close", "code": 1013})
        await send({"type": "websocket.accept"})

        async def there() -> None:
            while True:
                m = await receive()
                if m["type"] == "websocket.disconnect":
                    return
                await up.send(m["text"] if m.get("text") is not None else m["bytes"])

        async def back() -> None:
            async for m in up:
                await send({"type": "websocket.send", **({"text": m} if isinstance(m, str) else {"bytes": m})})

        tasks = [asyncio.create_task(there()), asyncio.create_task(back())]
        done, left = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in left:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await up.close()
        if tasks[1] in done:           # the demo hung up: say so, with its own reason
            code = up.close_code
            try:
                await send({"type": "websocket.close", "code": code if code and code not in (1005, 1006) else 1001})
            except RuntimeError:
                pass
