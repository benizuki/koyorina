"""Fixed entry point for bwrap probes. Only run inside the job's offline sandbox."""
import contextlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

UNAVAILABLE = 75
QUIET = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
PORT = 18931


@contextlib.contextmanager
def child(command, env):
    process = subprocess.Popen(command, env=env, **QUIET)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def ready(process, check, timeout=25):
    deadline = time.monotonic() + timeout
    while process.poll() is None and time.monotonic() < deadline:
        try:
            if check():
                return True
        except OSError:
            pass
        time.sleep(.2)
    return False


def healthy(secret):
    conn = HTTPConnection("127.0.0.1", PORT, timeout=2)
    try:
        conn.request("GET", "/healthz", headers=identity(secret))
        response = conn.getresponse()
        return response.status == 200 and isinstance(json.loads(response.read(16384)), dict)
    except (ValueError, UnicodeError):
        return False
    finally:
        conn.close()


def identity(secret):
    return {"X-Forge-Auth": secret, "X-Forge-User-Email": "probe@example.invalid",
            "X-Forge-User-Id": "00000000-0000-4000-8000-000000000001", "X-Forge-User-Admin": "false"}


def serve():
    # Same ASGI lifespan and API as preview, with the compiled SPA in front of it.
    import uvicorn
    from starlette.responses import HTMLResponse
    from starlette.staticfiles import StaticFiles
    sys.path.insert(0, str(Path.cwd()))
    from backend.main import app
    static = StaticFiles(directory="frontend/dist")
    headers = [(key.lower().encode(), value.encode()) for key, value in identity(os.environ["APP_FORWARD_SECRET"]).items()]

    async def preview(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        path = scope["path"]
        if path.startswith("/api/") or path == "/healthz":
            scope["headers"] = [(k, v) for k, v in scope["headers"] if not k.startswith(b"x-forge-")] + headers
            return await app(scope, receive, send)
        if path == "/" or "." not in path.rsplit("/", 1)[-1]:
            page = Path("frontend/dist/index.html").read_text(encoding="utf-8")
            observer = """<script>
            let probeError = false;
            addEventListener('error', () => probeError = true);
            addEventListener('unhandledrejection', () => probeError = true);
            addEventListener('load', () => setTimeout(() => {
              const root = document.querySelector('#app');
              const visible = root && root.getBoundingClientRect().height > 0 &&
                (root.innerText.trim() || root.querySelector('canvas,svg,img,input,button'));
              document.documentElement.dataset.koyorinaProbe = visible && !probeError ? 'ok' : 'failed';
            }, 1500));
            </script>"""
            return await HTMLResponse(page.replace("<head>", "<head>" + observer, 1))(scope, receive, send)
        return await static(scope, receive, send)

    uvicorn.run(preview, host="127.0.0.1", port=PORT, lifespan="on", access_log=False)


def browser(tmp, env):
    binary = shutil.which("chromium-headless-shell") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not binary:
        return UNAVAILABLE
    result = subprocess.run([binary, "--headless", "--disable-gpu", "--disable-dev-shm-usage",
                             "--no-first-run", "--disable-background-networking", f"--user-data-dir={tmp}/chrome",
                             "--virtual-time-budget=4000", "--dump-dom", f"http://127.0.0.1:{PORT}/"],
                            env=env, stderr=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=25)
    if result.returncode or not result.stdout:
        return UNAVAILABLE
    if b'data-koyorina-probe="failed"' in result.stdout:
        return 1
    return 0 if b'data-koyorina-probe="ok"' in result.stdout else UNAVAILABLE


def api_scenario(steps, secret):
    # Only the local disposable server receives synthetic data. Never follow redirects.
    for index, step in enumerate(steps, 1):
        conn = HTTPConnection("127.0.0.1", PORT, timeout=4)
        try:
            conn.request(step["operation"], step["target"], body=step["body"].encode() or None,
                         headers={**identity(secret), "Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status in (404, 405) and response.status != step["status"]:
                return UNAVAILABLE  # The model may have guessed a route.
            if response.status != step["status"]:
                return 20 + index
            if step["contains"]:
                body = response.read(262145)
                if len(body) > 262144:
                    return UNAVAILABLE
                text = body.decode("utf-8", "replace")
                if step["contains"] not in text:
                    return 20 + index
        finally:
            conn.close()
    return 20


def probe(mode, tmp, stack):
    env = dict(PATH="/usr/local/bin:/usr/bin:/bin", HOME=str(tmp), TMPDIR=str(tmp),
               APP_FORWARD_SECRET=secrets.token_hex(32), APP_SESSION_SECRET=secrets.token_hex(32),
               APP_BASE_PATH="/", APP_ORIGIN=f"http://127.0.0.1:{PORT}", PYTHONDONTWRITEBYTECODE="1")
    db = tmp / "test.db"
    if mode == "postgres":
        pg = next(Path("/usr/libexec").glob("postgresql*/initdb"), None)
        init = str(pg) if pg else shutil.which("initdb")
        if not init:
            return UNAVAILABLE
        bindir = Path(init).resolve().parent
        env.update(PGDATA=str(tmp / "pg"), PGHOST=str(tmp), PGUSER="probe", PGDATABASE="postgres")
        if subprocess.run([init, "-U", "probe", "--no-locale", "-E", "UTF8", "--auth-local=trust",
                           "--auth-host=reject"], env=env, **QUIET).returncode:
            return UNAVAILABLE
        server = stack.enter_context(child([str(bindir / "postgres"), "-k", str(tmp), "-h", "",
                                            "-c", "shared_buffers=16MB", "-c", "max_connections=16"], env))
        if not ready(server, lambda: subprocess.run(["pg_isready", "-t", "1"], env=env, **QUIET).returncode == 0):
            return UNAVAILABLE
        env["DATABASE_URL"] = f"postgresql+psycopg://probe@/postgres?host={tmp}"
    else:
        env["DATABASE_URL"] = f"sqlite+pysqlite:///{db}"
    python = ".venv/bin/python"
    if mode in ("browser", "dom", "test-dom"):
        command = [python, "-I", __file__, "serve"]
    else:
        command = [python, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1",
                   "--port", str(PORT), "--lifespan", "on"]
    with child(command, env) as app:
        if not ready(app, lambda: healthy(env["APP_FORWARD_SECRET"])):
            return 2
        if mode == "test-api":
            return api_scenario(json.load(sys.stdin)["steps"], env["APP_FORWARD_SECRET"])
        if mode == "test-dom":
            result = subprocess.run(["node", "--disallow-code-generation-from-strings",
                                     "/opt/koyorina-dom/probe.mjs", "test"], input=sys.stdin.buffer.read(),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, timeout=16)
            return result.returncode if 20 <= result.returncode <= 24 else UNAVAILABLE
        if mode == "browser":
            return browser(tmp, env)
        if mode == "dom":
            result = subprocess.run(["node", "--disallow-code-generation-from-strings",
                                     "/opt/koyorina-dom/probe.mjs"], env=env, **QUIET, timeout=15)
            return 0 if result.returncode == 0 else UNAVAILABLE
        if mode == "postgres":
            query = "SELECT 1 FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version' LIMIT 1"
            result = subprocess.run(["psql", "-XAtc", query], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            return 0 if result.returncode == 0 and result.stdout.strip() == b"1" else 3
        if mode == "sqlite":
            if not db.exists():
                return 3
            with contextlib.closing(sqlite3.connect(db)) as conn:
                query = "SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name <> 'alembic_version'"
                return 0 if conn.execute(query).fetchone() else 3
        return 0


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve()
    else:
        try:
            with tempfile.TemporaryDirectory(dir="/tmp") as folder, contextlib.ExitStack() as stack:
                sys.exit(probe(sys.argv[1], Path(folder), stack))
        except (OSError, subprocess.SubprocessError):
            sys.exit(UNAVAILABLE)
