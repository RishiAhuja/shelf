# Background resource benchmark

Shelf 0.1.0 standalone Apple Silicon build, measured on an Apple M4 with 16 GiB of RAM and macOS 27.0.1. The demo library contains 1,000 text files and 12 JPEGs spread across 24 folders.

## Idle comparison

Both builds ran with the menu closed and the same prebuilt 1,012-file demo index. Each local-only run was sampled for 60 seconds after startup settled.

| Build | Average CPU, one core | Median app memory | Median service memory | Median total memory |
| --- | ---: | ---: | ---: | ---: |
| Previous | 1.72% | 18.2 MiB | 80.3 MiB | 98.5 MiB |
| Optimized | 0.54% | 18.1 MiB | 29.5 MiB | 47.6 MiB |

The optimized build loads cloud SDKs when an AI request needs them. These samples describe local-only use. Memory can rise after a cloud request loads those libraries.

## Original first-run benchmark

| Phase | Duration | Average CPU, one core | Median memory | Peak sampled memory |
| --- | ---: | ---: | ---: | ---: |
| Idle, menu closed | 120.2 s | 1.7% | 99.3 MiB | 99.4 MiB |
| First index and local image analysis | 215.3 s | 88.5% | 99.1 MiB | 159.9 MiB |

During idle sampling, the menu-bar process used about 18 MiB and its service used about 81 MiB. The demo index occupied 8.67 MiB including its SQLite sidecar files. An independent 45-second sample during the idle phase measured 1.74% of one core.

## Reproduce it

Run the resource benchmark in a logged-in macOS session with the packaged build you want to measure. Quit the existing Shelf instance first so the test can use its loopback port.

```sh
uv run --locked python scripts/packaging/benchmark_resources.py dist/Shelf-0.1.0-arm64-test.dmg
```

The script also accepts a standalone `Shelf.app` path. It creates a temporary home for the packaged app, generates 1,000 text files and 12 JPEGs, and starts the real menu-bar process and its bundled service. It waits for the initial scan and local image analysis to finish, gives Shelf five seconds to settle, then samples for two minutes with the menu closed. The test keeps automatic filing off and verifies zero cloud calls.

- **Memory** is the sum of the macOS physical footprint counters for the app and its descendants, sampled every 250 ms. The peak is the highest sample observed. The scan can start short-lived helpers between samples.
- **CPU** is the change in total user and system CPU time divided by elapsed wall time. The script converts Mach clock ticks into nanoseconds before calculating that average. The process tree includes CPU time from its reaped helpers. A value of 100% corresponds to one logical core.
- **Index size** is the combined logical size of the SQLite index and sidecar files after the run.

Initial indexing includes text extraction, image analysis, and app startup. Idle timing starts with the index already populated and falls between scheduled rescans. The workload is synthetic and skewed toward text files. Indexing time can vary with file formats, photo sizes, macOS version, and hardware.

The memory metric comes from Apple's [process resource counters](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/resource.h).
