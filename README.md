<p align="center">
  <img src="app/Icon/icon_1024.png" width="112" height="112" alt="Shelf app icon">
</p>

<h1 align="center">Shelf</h1>

<p align="center">Search and organize your Downloads from the macOS menu bar.</p>

<p align="center">
  <a href="#get-shelf">Get Shelf</a> · <a href="#what-you-can-do">Features</a> · <a href="#privacy-and-ai">Privacy and AI</a>
</p>

Maybe you remember the topic of a PDF, the words on a screenshot, or the country where you took a photo. Shelf lets you search Downloads using those clues. It can also file new downloads into folders, with an Inbox for anything that needs your judgment.

<p align="center">
  <img src="docs/images/search.png" width="400" alt="Shelf search results showing why each file matched">
  <img src="docs/images/status.png" width="400" alt="Shelf Status showing indexing progress and switches for automatic filing and AI descriptions">
</p>

## Get Shelf

**Apple Silicon · macOS 15 or later.** [Download Shelf 0.2.0 Preview 1](https://github.com/RishiAhuja/shelf/releases/tag/v0.2.0-preview.1).

The preview uses an ad hoc signature. macOS Gatekeeper may block the app when you first open it. [Apple’s guide to opening downloaded apps](https://support.apple.com/en-us/102445)

1. Open the `.dmg` and drag **Shelf.app** into **Applications**.
2. Open Shelf from Applications and allow it to access Downloads when macOS asks.
3. Click the **Shelf** icon in your menu bar and start searching. Shelf indexes Downloads locally. Automatic filing and AI descriptions start off.

To launch Shelf automatically when you sign in, turn on **Settings → General → Open Shelf at login**.

## What you can do

- **Find a file by what you remember.** Shelf searches filenames, folder names, extracted document text, text recognized in images, and notes you add. Try `coffee grinder manual`, `Iceland photos July 2024`, or `PDFs last week`. For photos, Shelf reads the capture date and uses available GPS data to match the country.
- **See why a file matched.** Look for clues like **Schedule text** or **Your note** in the results. Open **Details** for the original filename, the description, and a place to add context. Use Quick Look to check a match before opening it.
- **File new downloads automatically.** Turn on **File new downloads** in **Status** and choose how long Shelf should wait. Review uncertain destinations in **Inbox**. See where files went in **Recent**, with **Undo** for available moves.
- **Add context a filename can’t capture.** Optional AI descriptions add searchable titles, summaries, and tags. Add a note with a detail you’ll remember, such as which workshop a photo came from. Use **Ask AI** to interpret a longer query and rank possible matches.
- **Check what’s happening.** **Status** shows indexing and description progress, files that need text extraction review, and a manual rescan. **Settings → Costs & Workload** shows the size of your library, the description queue, and estimated AI usage costs.

- **Back up to your own cloud library.** Shelf can keep a one-way copy of Downloads and Screenshots in a [Keeps](docs/backup.md) library that you run. Badges in Finder show what is backed up. Backup is off until you connect it.

### Search shortcuts

| Key | Action |
| --- | --- |
| ↓ | Select the first result from the search field |
| Space | Preview the selected file with Quick Look |
| Return | Open the selected file |
| ⌘Return | Run Ask AI |

## Privacy and AI

Local search and text recognition work on your Mac. You can opt into AI under **Settings → AI Provider** with your own API key, which Shelf stores in macOS Keychain. When you use AI, eligible file details such as excerpts, notes, or resized images may be sent to your chosen provider. Turn on **Keep on this Mac** in a file’s Details to exclude it from future AI requests.

Backup is separate from AI and starts off. When you connect a Keeps library, Shelf uploads the files in the folders you choose. Files that look private stay on your Mac, including identity and bank documents, keys, your Personal folder, and anything set to **Keep on this Mac**. So do pictures and PDFs that Shelf can’t read. This check runs on your Mac and can miss some files. [How backup works](docs/backup.md)

## Background footprint

With the menu closed, Shelf and its background service used **48 MiB** of memory and averaged **0.54% of one CPU core** in a one-minute local-only test on an Apple M4 with 16 GiB of RAM. [Benchmark results and test conditions](docs/resource-benchmark.md)
