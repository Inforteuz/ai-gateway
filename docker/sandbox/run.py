"""Code sandbox: one Python program in, the video it made out (2026-12-26, owner's call).

In their own apps Claude and ChatGPT make a video by running code on a computer the vendor lends them. The
subscriptions behind the gateway do not lend it (the tool is accepted, every run answers "too_many_requests"),
so this is ours. The gateway (app/media_tools.py) sends a program over a Unix socket.

The program is untrusted: a model wrote it, for whoever asked. What holds it is the container, not this file
(docker-compose.motion.yml): no network at all, no secrets, no volume but the socket's, a read-only filesystem,
no capabilities, an unprivileged user, limits on memory, processors and processes. One program per life: after
the answer this process exits, Docker starts the container again, and everything the program left is gone, so
one request never sees another's files or processes.

POST /run {"code": str, "timeout": seconds}
  200 video/mp4 (X-Seconds, X-Size: "1280x720"), or 4xx {"error": {"code", "message", "log"}}
GET /health -> {"ok": true}
"""
from __future__ import annotations

import json
import os
import resource
import shutil
import signal
import socketserver
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

SOCKET = os.getenv("SANDBOX_SOCKET", "/run/sandbox/run.sock")
WORK = Path(os.getenv("SANDBOX_WORK", "/tmp/job"))
MAX_CODE = 200_000
MAX_TIMEOUT = 300
MAX_CLIP = 80_000_000
MAX_LOG = 6000
RUNNING = threading.Lock()


def _limits() -> None:
    resource.setrlimit(resource.RLIMIT_FSIZE, (400_000_000, 400_000_000))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def find_clip(work: Path) -> Path | None:
    """output.mp4 when it is there, else the newest finished MP4 (manim writes under media/)."""
    wanted = work / "output.mp4"
    clips = [p for p in work.rglob("*.mp4") if p.is_file() and not p.is_symlink() and p.stat().st_size
             and "partial_movie_files" not in p.parts]
    return wanted if wanted in clips else max(clips, key=lambda p: p.stat().st_mtime, default=None)


def measure(clip: Path) -> dict | None:
    """The clip's length and size, or None when it is not a video that plays."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "stream=width,height:format=duration", "-of", "json", str(clip)],
                             capture_output=True, timeout=20, check=True).stdout
        found = json.loads(out)
        stream, seconds = found["streams"][0], float(found["format"]["duration"])
        return {"X-Seconds": f"{seconds:.2f}", "X-Size": f"{int(stream['width'])}x{int(stream['height'])}"}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError):
        return None


def run(code: str, timeout: float) -> tuple[int, dict | bytes, str, dict]:
    """(status, the clip or the error, the end of what the program printed, the clip's headers)."""
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / "main.py").write_text(code, encoding="utf-8")
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(WORK), "TMPDIR": "/tmp",
           "LANG": "C.UTF-8", "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(WORK / ".mpl"), "XDG_CACHE_HOME": str(WORK / ".cache"),
           "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    log = WORK / ".log"
    late = False
    with open(log, "wb") as out:
        proc = subprocess.Popen([sys.executable, "main.py"], cwd=WORK, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True, preexec_fn=_limits)
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            late = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
    with open(log, "rb") as f:
        f.seek(max(0, log.stat().st_size - MAX_LOG))
        said = f.read().decode("utf-8", "replace")
    if late:
        return 422, {"code": "timeout", "message": f"The program ran longer than {int(timeout)} s and was stopped."}, said, {}
    if proc.returncode:
        killed = " (killed, most likely out of memory)" if proc.returncode == -signal.SIGKILL else ""
        return 422, {"code": "program_failed", "message": f"The program ended with status {proc.returncode}{killed}."}, said, {}
    clip = find_clip(WORK)
    if clip is None:
        return 422, {"code": "no_video", "message": "The program ended without writing output.mp4."}, said, {}
    if clip.stat().st_size > MAX_CLIP:
        return 422, {"code": "too_large", "message": "The video is too large. Use a lower bitrate or fewer seconds."}, said, {}
    about = measure(clip)
    if about is None:
        return 422, {"code": "bad_video", "message": f"{clip.name} is not a video that plays."}, said, {}
    return 200, clip.read_bytes(), said, about


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def address_string(self) -> str:
        return "gateway"

    def _answer(self, status: int, body: bytes, kind: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()
        self.close_connection = True

    def _error(self, status: int, code: str, message: str, log: str = "") -> None:
        self._answer(status, json.dumps({"error": {"code": code, "message": message, "log": log}}).encode(), "application/json")

    def do_GET(self) -> None:
        self._answer(200, b'{"ok": true}', "application/json")

    def do_POST(self) -> None:
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 < size <= MAX_CODE * 4:
            return self._error(400, "invalid_request", "The program is empty or too long.")
        try:
            body = json.loads(self.rfile.read(size))
            code, timeout = body["code"], min(max(float(body.get("timeout") or MAX_TIMEOUT), 5), MAX_TIMEOUT)
            if not isinstance(code, str) or not code.strip() or len(code) > MAX_CODE:
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            return self._error(400, "invalid_request", "`code` must be a Python program.")
        if not RUNNING.acquire(blocking=False):
            return self._error(503, "busy", "Another program is running.")
        try:
            status, result, said, about = run(code, timeout)
            if isinstance(result, bytes):
                self._answer(status, result, "video/mp4", about)
            else:
                self._error(status, result["code"], result["message"], said)
        finally:
            finished()


def finished() -> None:
    """The next program gets a new container (restart: unless-stopped)."""
    os._exit(0)


def clean(folder: Path) -> None:
    """Empties the socket's folder: it outlives the container, and a program may have left anything there, a
    folder in the socket's place included."""
    for old in folder.iterdir():
        if old.is_dir() and not old.is_symlink():
            old.chmod(0o700)
            for path, dirs, _ in os.walk(old):
                for d in dirs:
                    if not os.path.islink(os.path.join(path, d)):
                        os.chmod(os.path.join(path, d), 0o700)
            shutil.rmtree(old)
        else:
            old.unlink()


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def main() -> None:
    clean(Path(SOCKET).parent)
    with Server(SOCKET, Handler) as server:
        os.chmod(SOCKET, 0o666)
        server.serve_forever()


if __name__ == "__main__":
    main()
