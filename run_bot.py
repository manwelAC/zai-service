"""
Zai Service Unified Launcher (Local & Render.com Free Tier Ready).
Runs a lightweight HTTP /health endpoint (for Render health checks & UptimeRobot 24/7 keep-alive)
and supervises src/bot.py with exponential restart backoff (including exit code 42 for Discord 429s).
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

PYTHON_EXE = sys.executable
BOT_SCRIPT = ROOT / "src" / "bot.py"


class HealthHandler(BaseHTTPRequestHandler):
    def do_HEAD(self) -> None:  # noqa: N802
        if self.path in {"/", "/health", "/api/v1/health"}:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self.path in {"/", "/health", "/api/v1/health"}:
            body = json.dumps({"status": "ok", "service": "zai-service"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # Suppress noisy access logs from UptimeRobot pings
        return


def _start_health_server() -> ThreadingHTTPServer:
    cloud_port = os.getenv("PORT", "").strip()
    host = "0.0.0.0" if cloud_port else os.getenv("HEALTH_HOST", "127.0.0.1")
    port = int(cloud_port or os.getenv("HEALTH_PORT", "8000"))

    server = ThreadingHTTPServer((host, port), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="health-http")
    thread.start()
    print(f"[1/2] Health server listening on http://{host}:{port}/health")
    return server


def main() -> None:
    os.environ["PYTHONUTF8"] = "1"

    print("=" * 64)
    print(" [Zai Service] Starting Zai Service Discord Bot")
    print("=" * 64)

    health_server = _start_health_server()

    if not os.getenv("DISCORD_BOT_TOKEN", "").strip():
        print("[ERROR] DISCORD_BOT_TOKEN is missing in .env / environment variables.")
        health_server.shutdown()
        sys.exit(1)

    print("[2/2] Launching Zai Service bot ...")
    proc: subprocess.Popen | None = subprocess.Popen([PYTHON_EXE, "-u", str(BOT_SCRIPT)], cwd=str(ROOT))
    started_at = time.time()
    backoff = 5.0
    next_restart_at = 0.0

    print("\n[OK] Zai Service is online! Press Ctrl+C to stop.\n")
    try:
        while True:
            now = time.time()
            if proc is not None and proc.poll() is not None:
                uptime = now - started_at
                if uptime >= 120.0:
                    backoff = 5.0
                # Exit code 42 signals a Discord 429 IP block; enforce longer cooldown
                if proc.returncode == 42:
                    backoff = max(backoff, 60.0)
                delay = backoff
                print(
                    f"[WARN] Bot exited with code {proc.returncode} "
                    f"(uptime {uptime:.0f}s). Restarting in {delay:.0f}s..."
                )
                proc = None
                next_restart_at = now + delay
                backoff = min(delay * 2.0, 600.0)
            elif proc is None and now >= next_restart_at:
                print("[INFO] Restarting Zai Service bot ...")
                proc = subprocess.Popen([PYTHON_EXE, "-u", str(BOT_SCRIPT)], cwd=str(ROOT))
                started_at = now
                next_restart_at = 0.0
            time.sleep(3.0)
    except KeyboardInterrupt:
        print("\nShutting down Zai Service...")
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        health_server.shutdown()


if __name__ == "__main__":
    main()
