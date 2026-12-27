# Shelf architecture

## Code layout

- `app/Sources/Shelf/App` defines window and menu-bar navigation. `Features` contains Search, Activity, Details, Status, and Settings. `Data` owns the local API contract and shared app state. `Platform` owns process supervision, notifications, and Quick Look.
- `app/Sources/ShelfVision` is the native image and PDF helper. It reads OCR, capture metadata, image thumbnails, and embedded PDF text without a Homebrew dependency.
- `shelfd/daemon.py` composes the service. `shelfd/runtime` holds the authenticated HTTP boundary, download watcher, and resumable index worker.
- `shelfd/core.py` coordinates indexing and reversible filing. `shelfd/db.py` stores the SQLite index, file-move journal, notes, and usage. `shelfd/search.py` handles discovery and optional reranking. Local eligibility rules sit in `privacy.py` and `rules.py`.
- `shelfd/backup` copies chosen folders to a Keeps library. `keeps.py` is the client, `store.py` holds the state of each file, and `service.py` scans, checks for private content, and uploads. See [backup](backup.md).
- `app/Sources/ShelfFinder` is the Finder extension. It runs in Apple's sandbox, asks the local service for the state of each file, and never opens the files.
- `shelfd/ai` holds shared prompts and response schemas, the provider factory and adapters, Keychain access, settings validation, and workload measurement. `scripts/packaging` builds and checks the standalone bundle.

Shelf loads cloud SDKs and response schemas when an AI request needs them. With all Shelf windows closed, the app checks the latest filing activity ID. It refreshes status and recent activity when a window opens or a new event arrives.

## Adding a model or provider

Add a preset to the catalog for an existing protocol. The displayed rates are USD per million tokens and retain a link to the provider's documentation. A custom model ID or Foundry deployment can be entered through Settings. Availability and text/image support depend on the chosen account and deployment.

For a new protocol, implement the provider's structured inference interface, register a factory, add settings validation, and test request/response mapping with fixtures. The service layer owns retries, validation, and usage. Keep Shelf's prompt construction and privacy gates at the task boundary. Credentials should travel in authentication headers and stay out of configuration files and error responses.

Existing Foundry settings and the old description toggle are migrated in place. Changing a provider, deployment, or saved API key turns off queued descriptions until the user enables them again. A generation check prevents already selected background work from being handed to the replacement connection. Requests already sent may finish under the previous connection, and a provider change does not invalidate indexed descriptions.

## Estimating cost and time

Usage records billable tokens, provider, model, task, and elapsed time for calls that return usage. Values saved by earlier versions are retained as historical. Unknown rates produce unpriced calls instead of an assumed zero cost. Pricing overrides apply to future calls and forecasts.

The workload estimate groups indexed files by kind, sums source bytes, counts queued descriptions and local OCR work, and estimates input and output tokens for the queued descriptions. It prefers measured samples for the configured model, then historical samples, then the default baselines. Source bytes describe the indexed library. Provider requests use bounded excerpts, metadata, and resized JPEGs.

The per-1,000 comparison applies reference rates to an identical token workload. A provider can tokenize inputs differently. Azure regional or contractual pricing, cache details, retries, and account limits can also affect billing. The duration range is approximate and excludes local OCR time. The benchmark sends one fictional text example and one generated image with known features and reports token counts, response time, estimated price, and a small keyword check.

The local smoke test covers a fresh install, search, workload reporting, and lack of cloud requests. Unit tests cover file moves and recoveries, search, provider request mapping, key handling boundaries, and migration. A pilot on clean user accounts should verify macOS Downloads permission, login registration, and each provider with a real key.
