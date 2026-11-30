"""Measure a packaged Shelf process tree against a temporary local-only library on macOS."""

from __future__ import annotations

import argparse
import ctypes
import errno
import json
import os
import platform
import plistlib
import signal
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from urllib.error import URLError
from urllib.request import Request, urlopen

PORT = 47321
MIB = 1024**2
SAMPLE_INTERVAL = 0.25
DUMMY_IMAGE = Path(__file__).resolve().parents[2] / "shelfd/data/benchmark.jpg"


class MachTimebase(ctypes.Structure):
    _fields_ = [("numerator", ctypes.c_uint32), ("denominator", ctypes.c_uint32)]


class RUsage(ctypes.Structure):
    """Darwin SDK's struct rusage_info_v1, from sys/resource.h."""

    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64) for name in (
            "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins",
            "wired_size", "resident_size", "phys_footprint", "proc_start_abstime", "proc_exit_abstime",
            "child_user_time", "child_system_time", "child_pkg_idle_wkups", "child_interrupt_wkups",
            "child_pageins", "child_elapsed_abstime",
        )
    ]

    @property
    def cpu_ticks(self) -> int:
        return self.user_time + self.system_time + self.child_user_time + self.child_system_time


@dataclass(frozen=True)
class Sample:
    timestamp: float
    cpu_ns: int
    app_bytes: int
    service_bytes: int

    @property
    def tree_bytes(self) -> int:
        return self.app_bytes + self.service_bytes


class Sampler:
    def __init__(self):
        # Darwin returns CPU time in Mach ticks. The tick frequency varies by architecture.
        self.timebase = MachTimebase()
        mach_timebase_info = ctypes.CDLL(None).mach_timebase_info
        mach_timebase_info.argtypes = (ctypes.POINTER(MachTimebase),)
        mach_timebase_info.restype = ctypes.c_int
        if mach_timebase_info(ctypes.byref(self.timebase)) or self.timebase.denominator == 0:
            raise RuntimeError("The benchmark couldn’t read the Mach timebase.")
        self.lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        self.lib.proc_listchildpids.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_int)
        self.lib.proc_listchildpids.restype = ctypes.c_int
        self.lib.proc_pid_rusage.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
        self.lib.proc_pid_rusage.restype = ctypes.c_int

    def to_nanoseconds(self, ticks: int) -> int:
        return ticks * self.timebase.numerator // self.timebase.denominator

    def children(self, pid: int) -> list[int]:
        buffer = (ctypes.c_int * 64)()
        count = self.lib.proc_listchildpids(pid, buffer, ctypes.sizeof(buffer))
        if count >= len(buffer):
            raise RuntimeError("Too many subprocesses to sample this benchmark.")
        return list(buffer[:max(0, count)])

    def read(self, pid: int) -> RUsage | None:
        usage = RUsage()
        return usage if self.lib.proc_pid_rusage(pid, 1, ctypes.byref(usage)) == 0 else None

    def sample(self, process: subprocess.Popen) -> Sample:
        if process.poll() is not None:
            raise RuntimeError(f"Shelf exited during the benchmark (status {process.returncode}).")
        root = self.read(process.pid)
        if root is None:
            raise RuntimeError("The benchmark couldn’t read background process usage.")
        cpu_ticks = root.cpu_ticks
        service = 0
        children = self.children(process.pid)
        while children:
            pid = children.pop()
            usage = self.read(pid)
            if usage is not None:
                cpu_ticks += usage.cpu_ticks
                service += usage.phys_footprint
                children.extend(self.children(pid))
        return Sample(time.monotonic(), self.to_nanoseconds(cpu_ticks), root.phys_footprint, service)


def packaged_app(path: Path, work: Path) -> Path:
    if path.suffix != ".dmg":
        return path
    mount = work / "mount"
    mount.mkdir()
    subprocess.run(
        ["/usr/bin/hdiutil", "attach", "-quiet", "-readonly", "-nobrowse", "-mountpoint", str(mount), str(path)],
        check=True,
    )
    try:
        app = work / "Shelf.app"
        subprocess.run(["/usr/bin/ditto", str(mount / "Shelf.app"), str(app)], check=True)
        return app
    finally:
        subprocess.run(["/usr/bin/hdiutil", "detach", "-quiet", str(mount)], check=True)


def check_port() -> None:
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", PORT))
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
            raise SystemExit("Quit Shelf before running the isolated benchmark. Port 47321 is already in use.") from None


def generate_library(home: Path, documents: int, images: int) -> Path:
    downloads = home / "Downloads"
    folders = [downloads / f"Project-{n:02d}" for n in range(24)]
    for folder in folders:
        folder.mkdir(parents=True)
    for n in range(documents):
        content = (
            f"Observatory field report {n}. Calibrate the telescope and log the serial number. "
            "Record weather, observations, and equipment for the next group.\n"
        )
        (folders[n % len(folders)] / f"Field-Report-{n:05d}.txt").write_text(content * 18, encoding="utf-8")
    if images:
        image = DUMMY_IMAGE.read_bytes()
        for n in range(images):
            # Unique JPEG comments prevent content-hash reuse while keeping the synthetic pixels.
            comment = f"Synthetic fixture {n}".encode()
            photo = image[:2] + b"\xff\xfe" + (len(comment) + 2).to_bytes(2) + comment + image[2:]
            (folders[n % len(folders)] / f"Photo-{n:05d}.jpg").write_bytes(photo)
    return downloads


def library_status(state: Path) -> dict | None:
    try:
        token = (state / "token").read_text().strip()
        request = Request(f"http://127.0.0.1:{PORT}/api/status", headers={"X-Shelf-Token": token})
        with urlopen(request, timeout=4) as response:
            return json.load(response)
    except (FileNotFoundError, URLError, TimeoutError):
        return None


def measure(samples: list[Sample], *, cpu_start: int | None = None,
            started: float | None = None) -> dict:
    first, last = samples[0], samples[-1]
    seconds = last.timestamp - (first.timestamp if started is None else started)
    cpu_seconds = (last.cpu_ns - (first.cpu_ns if cpu_start is None else cpu_start)) / 1e9
    if seconds <= 0 or cpu_seconds < 0:
        raise RuntimeError("Process timings reset during the benchmark.")
    return {
        "seconds": round(seconds, 2),
        "samples": len(samples),
        "average_cpu_one_core_percent": round(cpu_seconds / seconds * 100, 3),
        "cpu_seconds": round(cpu_seconds, 3),
        "median_tree_footprint_mib": round(median(s.tree_bytes for s in samples) / MIB, 2),
        "peak_sampled_tree_footprint_mib": round(max(s.tree_bytes for s in samples) / MIB, 2),
        "median_app_footprint_mib": round(median(s.app_bytes for s in samples) / MIB, 2),
        "median_service_footprint_mib": round(median(s.service_bytes for s in samples) / MIB, 2),
    }


def scan_and_sample(process: subprocess.Popen, sampler: Sampler, state: Path, count: int,
                    images: int, start: float, timeout: float) -> tuple[list[Sample], dict]:
    samples = []
    next_status = start
    last_status = None
    while time.monotonic() - start < timeout:
        sample = sampler.sample(process)
        samples.append(sample)
        if sample.timestamp >= next_status:
            next_status = sample.timestamp + 1
            status = library_status(state)
            if status is not None:
                last_status = status
                scan = status["index"]["scan"]
                visuals = status["index"]["visuals"]
                if scan["state"] == "error":
                    raise RuntimeError(f"Shelf couldn’t scan the demo library: {scan['error']}")
                if status["root"] != str(state.parents[2] / "Downloads") or not status["paused"]:
                    raise RuntimeError("Shelf did not start with the isolated local-only library.")
                if (scan["state"] == "ready" and status["counts"]["indexed"] == count
                        and visuals["remaining"] == 0 and visuals["completed"] + visuals["failed"] == images):
                    samples.append(sampler.sample(process))
                    return samples, status
        time.sleep(SAMPLE_INTERVAL)
    if last_status is None:
        raise RuntimeError("The packaged app did not respond before the benchmark timed out.")
    indexed = last_status["counts"]["indexed"]
    remaining = last_status["index"]["visuals"]["remaining"]
    raise RuntimeError(f"Shelf indexed {indexed} of {count} demo files with {remaining} image jobs remaining "
                       "before the benchmark timed out.")


def benchmark(app: Path, work: Path, args: argparse.Namespace) -> dict:
    executable = app / "Contents/MacOS/Shelf"
    runtime = app / "Contents/Helpers/ShelfRuntime.app/Contents/MacOS/ShelfRuntime"
    with (app / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if "ShelfRepoPath" in info or not runtime.is_file():
        raise RuntimeError("Use a standalone Shelf release bundle or disk image for this benchmark.")

    home = (work / "home").resolve()
    downloads = generate_library(home, args.text_files, args.images)
    state = home / "Library/Application Support/Shelf"
    # Set only the child process home. The normal Downloads folder and app settings are untouched.
    environment = dict(os.environ, HOME=str(home), CFFIXED_USER_HOME=str(home))
    sampler = Sampler()
    total = args.text_files + args.images
    print(f"Indexing {total:,} synthetic files with the packaged app…", file=sys.stderr, flush=True)
    start = time.monotonic()
    with (work / "app.log").open("wb") as log:
        process = subprocess.Popen([str(executable)], cwd=home, env=environment, stdout=log, stderr=log,
                                   start_new_session=True)
        try:
            active, status = scan_and_sample(process, sampler, state, total, args.images, start, args.timeout)
            visuals = status["index"]["visuals"]
            if not visuals["available"] or visuals["failed"] or status["index"]["descriptions"]["available"]:
                raise RuntimeError("The local image fixture failed or a cloud provider was unexpectedly enabled.")
            print(f"Sampling packaged app and service for {args.idle_seconds:g}s with the menu closed…",
                  file=sys.stderr, flush=True)
            time.sleep(5)
            idle = [sampler.sample(process)]
            deadline = idle[0].timestamp + args.idle_seconds
            while idle[-1].timestamp < deadline:
                time.sleep(SAMPLE_INTERVAL)
                idle.append(sampler.sample(process))
            final = library_status(state)
            if final is None or final["usage_total"]["calls"] != 0 or final["index"]["scan"]["state"] != "ready":
                raise RuntimeError("The idle run could not be verified.")
            sqlite_bytes = sum(path.stat().st_size for path in state.glob("shelf.db*"))
        except Exception:
            details = [work / "app.log", home / "Library/Logs/Shelf/shelfd.log",
                       home / "Library/Logs/Shelf/shelfd.stderr.log"]
            for path in details:
                if path.is_file():
                    print(path.read_text(errors="replace")[-3000:], file=sys.stderr)
            raise
        finally:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
    return {
        "shelf_version": info["CFBundleShortVersionString"],
        "chip": subprocess.check_output(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip(),
        "macos": platform.mac_ver()[0],
        "architecture": platform.machine(),
        "text_files": args.text_files,
        "images": args.images,
        "source_mib": round(sum(file.stat().st_size for file in downloads.rglob("*") if file.is_file()) / MIB, 2),
        "sqlite_mib_including_wal": round(sqlite_bytes / MIB, 2),
        "sample_interval_seconds": SAMPLE_INTERVAL,
        "active": measure(active, cpu_start=0, started=start),
        "idle": measure(idle),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path, help="The packaged Shelf.app or a release DMG")
    parser.add_argument("--idle-seconds", type=float, default=120)
    parser.add_argument("--text-files", type=int, default=1000)
    parser.add_argument("--images", type=int, default=12)
    parser.add_argument("--timeout", type=float, default=480, help="Maximum time for initial indexing")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("This benchmark requires macOS.")
    if args.text_files < 1 or args.images < 0 or min(args.idle_seconds, args.timeout) <= 0:
        parser.error("Provide positive durations and at least one text file.")
    check_port()
    with tempfile.TemporaryDirectory(prefix="shelf-resource-benchmark-") as directory:
        work = Path(directory).resolve()
        app = packaged_app(args.package.resolve(strict=True), work)
        print(json.dumps(benchmark(app, work, args), indent=2))


if __name__ == "__main__":
    main()
