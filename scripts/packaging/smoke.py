"""Exercise a frozen daemon from outside the checkout using an isolated Downloads folder."""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def smoke(app: Path) -> None:
    daemon = app / "Contents/Helpers/ShelfRuntime.app/Contents/MacOS/ShelfRuntime"
    with tempfile.TemporaryDirectory(prefix="shelf-smoke-") as directory:
        home = Path(directory)
        state = home / "Library/Application Support/Shelf"
        state.mkdir(parents=True)
        downloads = home / "Downloads"
        downloads.mkdir()
        fixture = downloads / "alpine-observatory.txt"
        fixture.write_text("The Alpine Observatory calibrates precision telescopes.", encoding="utf-8")
        port = free_port()
        (state / "settings.json").write_text(json.dumps({"port": port}))
        env = {"HOME": directory, "PATH": "/usr/bin:/bin",
               "SHELF_VISION_BIN": str(app / "Contents/MacOS/ShelfVision")}
        process = subprocess.Popen([str(daemon), "run"], cwd=directory, env=env)
        try:
            token_path = state / "token"

            def get(route: str):
                request = Request(f"http://127.0.0.1:{port}/api/{route}",
                                  headers={"X-Shelf-Token": token_path.read_text().strip()})
                with urlopen(request, timeout=3) as response:
                    return json.load(response)

            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    status = get("status")
                    if status["counts"]["indexed"] == 1 and status["index"]["scan"]["state"] == "ready":
                        break
                except (FileNotFoundError, URLError):
                    pass
                time.sleep(0.15)
            else:
                logs = home / "Library/Logs/Shelf/shelfd.log"
                detail = logs.read_text() if logs.exists() else f"Exit code: {process.poll()}"
                raise RuntimeError(f"The bundled daemon did not index the test file.\n{detail}")

            assert status["paused"] and not status["index"]["descriptions"]["available"]
            assert status["index"]["visuals"]["available"]
            assert get("ai")["configuration"]["provider"] == "local"
            assert get("activity") == {"last_event_id": 0}
            assert get("estimates")["files"] == 1
            assert get("search?q=alpine&details=1")["results"][0]["name"] == fixture.name
            assert fixture.exists()
            with sqlite3.connect(state / "shelf.db") as connection:
                assert connection.execute("SELECT count(*) FROM usage").fetchone()[0] == 0
            rss = subprocess.check_output(["/bin/ps", "-o", "rss=", "-p", str(process.pid)], text=True)
            print(f"Bundled daemon RSS after indexing one test file: {int(rss.strip()) / 1024:.1f} MiB.")
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
    print("Packaged app passed isolated startup, search, workload and local-only checks.")


if __name__ == "__main__":
    smoke(Path(sys.argv[1]).resolve())
