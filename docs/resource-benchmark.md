# Background resource benchmark

Shelf 0.1.0 Preview 1 on an Apple M4 with 16 GiB of RAM and macOS 27.0.1. The app and bundled service ran with the menu closed for 60 seconds after startup settled. The local-only demo index contained 1,000 text files and 12 JPEGs.

<img src="images/background-footprint.png" width="760" alt="Shelf used 47.6 MiB of median idle memory, split between 18.1 MiB for the menu-bar app and 29.5 MiB for the background service. Average CPU use was 0.54% of one core.">

| Idle metric | Measurement |
| --- | ---: |
| Median total memory | 47.6 MiB |
| Highest memory sample | 47.7 MiB |
| Average CPU | 0.54% of one logical core |
| Total CPU time | 0.33 seconds over one minute |

## Measurement

Memory is the combined physical footprint of the app and its descendants, sampled every 250 ms. CPU use is the total user and system CPU time divided by elapsed wall time. The sample falls between scheduled rescans. Cloud SDKs load on demand, so memory can rise after an AI request. [Apple’s process resource counters](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/resource.h)

## Run the benchmark

Use a logged-in macOS session and quit Shelf first. Pass the preview disk image or a standalone `Shelf.app` bundle to the benchmark script.

```sh
uv run --locked python scripts/packaging/benchmark_resources.py /path/to/Shelf-0.1.0-preview.1-arm64.dmg --idle-seconds 60
```

The script creates a separate local-only library in a temporary folder. It reports the first scan and image analysis, then samples the settled app with the menu closed.
