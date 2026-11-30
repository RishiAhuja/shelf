# Shelf

Files new downloads automatically and makes everything in `~/Downloads` searchable by meaning.

- **Menu bar app** (`app/`, SwiftUI): Search, Recent (with Undo), Inbox (files it wasn't sure about), Status.
- **Background service** (`shelfd/`, Python): watches `~/Downloads`, decides where each new file goes, moves
  and renames it, archives older versions into `_old-versions/`, tags it in Finder, and keeps a search index.
  The app starts the service and restarts it if it stops; a LaunchAgent keeps the app running from login.

## How a download is filed

1. A new file appears at the top of `~/Downloads`. Shelf waits until the download has finished and then
   a grace period (5 min by default, so you can open it first). "File waiting downloads now" skips the wait.
2. It reads the file locally: first pages of text (PDF, Word, slides, sheets), the source URL macOS records,
   and the capture date. Claude receives source domains for filing.
3. Shelf uses local rules to recognise IDs, bank/tax/salary documents, health reports and keys by name and
   content and file them under `Personal/`. Files flagged as sensitive and files in `Personal/` stay out
   of requests for AI descriptions and candidate ranking.
   Screenshots, WhatsApp media, camera photos, AI images and installers also use local rules.
4. Everything else goes to **Claude Haiku 5.5 on the Azure Foundry resource** with the folder tree and
   possibly related existing files. It returns a folder, a clean name, a summary, tags and a confidence.
   The Azure key is read from the `az` CLI at run time and kept only in memory.
5. Confident (≥ 0.7): moved, renamed, tagged in Finder, and a notification says where it went (Open /
   Show in Finder). Replacing a current document requires matching text and a newer revision number or date
   in the original filename. The old version moves to `_old-versions/`.
   Uncertain filing and replacement suggestions go to `~/Downloads/_Inbox` for review.
6. Every move is logged and can be undone from the Recent tab.

## Search

- Typing runs local full-text search over names, titles, AI summaries, tags, text and source URLs, with exact
  filename and title matches first among current files. Original download names remain searchable after filing.
- Return or **Ask AI** searches with your wording and related terms, then ranks promising candidates with
  folder paths, matched excerpts, tags and dates. Local search results are available when AI finds no match
  or is unavailable.
- Search terms such as `Germany photos August 2026` and `PDFs last week` apply explicit file type and date
  filters. Photo location and date filters use indexed capture metadata. A plain topic query can still
  find place names written in filenames, folders, and recognized text.
- Press Down from the search field to select results, Space for Quick Look, or Return to open a selected file.
  **Details** shows the original name, match evidence, description, and your note. Turn on **Keep on this Mac**
  there to exclude the file from future Claude requests while keeping it searchable locally.
- Finder tags and comments are written too, so Spotlight finds files by topic as well.

Use **Add context** on a filed item in Recent or from a search result’s context menu to save a note with
details you’ll remember later. The note is searchable as soon as it is saved. Shelf prioritizes the next
Claude description for that file and includes the note with the usual evidence. This refreshes search
metadata without moving the file. Notes flagged as private are used for local search.

### Images and scanned PDFs

Shelf uses Apple Vision on this Mac to recognize text in images and the first three pages of PDFs with little
embedded text. It also indexes scene labels, original capture dates where available, and countries from embedded
GPS. Search for `photos` with a place, month, year, or subject. A photo with no GPS can still match a named folder,
visible text, or a caption. Capture dates can narrow the shortlist without assigning a location to the photo.

Image rows show thumbnails and a short description when there is enough visual evidence. The local image index
and OCR run automatically and show progress in Status. With Claude descriptions enabled, Shelf also sends resized
copies of eligible images with embedded camera metadata removed. It supplies the indexed country, capture date,
and relevant OCR as separate search context.

Shelf can reuse local image analysis for byte-identical copies while giving each copy its own file metadata and notes.
The offline country lookup uses [Natural Earth 1:110m country boundaries](https://www.naturalearthdata.com/downloads/110m-cultural-vectors/),
v5.1.2, distributed under its [public-domain terms](https://www.naturalearthdata.com/about/terms-of-use/).

## Building the search index

Shelf scans Downloads locally on startup and periodically while it runs. Status shows scan progress and
the number of searchable files. **Claude descriptions** enrich eligible files and images with a searchable title,
summary, and tags. Claude can use a document excerpt or a resized image along with filename and folder context.
Other formats, including audio and video, can be described from their indexed metadata.

Enable Claude descriptions in Status to include the existing library and automatically enrich new and edited
files after indexing. Shelf saves each finished result and resumes the queue after a restart. Pause and retry
are available in Status. Files flagged as private remain searchable locally.

## Commands

```bash
./scripts/install.sh                  # build the app, install to ~/Applications, start at login
./scripts/uninstall.sh                # remove app and LaunchAgent (index kept)
uv run python -m shelfd classify FILE # where would this file go? (doesn't move it)
uv run python -m shelfd ask "the paper about long context in time series"
uv run python -m shelfd backfill          # scan existing files locally
```

State: `~/Library/Application Support/Shelf/` (index `shelf.db`, `settings.json`, API token).
Logs: `~/Library/Logs/Shelf/`. Local API: `127.0.0.1:47321`, token required.

Cost: about $0.0015 per filed download and $0.0003 per document described (Haiku 5.5 list prices).
