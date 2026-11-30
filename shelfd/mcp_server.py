"""MCP server so Claude can find files for you: `python -m shelfd.mcp_server` (stdio).

It talks to the running Shelf service on 127.0.0.1 with the local token, so it sees the same index the
menu bar app does. Everything is read-only except approve_inbox_item and undo_filing, which move files
inside ~/Downloads (and can themselves be undone).
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .config import ROOT, api_token, load_settings

PORT = load_settings().port
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
MOVE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)

server = MCPServer(
    "shelf",
    instructions=(
        "Shelf indexes every file in the user's ~/Downloads (sorted into Career, College, Research, Travel, "
        "Work, Personal, Media ... folders) with titles, AI summaries, tags and text. Use search_files for "
        "names or exact words and ask_files for descriptive questions ('the paper about X I got last week'). "
        "Give the user the full path of what you find. recent_downloads says where new downloads were filed."
    ),
)


def _call(path: str, body: dict | None = None):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Shelf-Token": api_token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(json.loads(e.read() or b"{}").get("error", f"HTTP {e.code}")) from e
    except urllib.error.URLError as e:
        raise RuntimeError("The Shelf service isn't running (start the Shelf app from ~/Applications).") from e


def _fmt(rows: list[dict], with_why: bool = False) -> str:
    if not rows:
        return "No matching files."
    out = []
    for r in rows:
        when = time.strftime("%Y-%m-%d", time.localtime(r.get("mtime") or 0))
        line = f"- {r['path']}  (modified {when})"
        if r.get("title"):
            line += f"\n  title: {r['title'][:160]}"
        if with_why and r.get("why"):
            line += f"\n  why: {r['why']}"
        elif r.get("summary"):
            line += f"\n  summary: {r['summary'][:240]}"
        out.append(line)
    return "\n".join(out)


@server.tool(annotations=READ)
def search_files(query: str, limit: int = 15) -> str:
    """Fast keyword search over file names, titles, AI summaries, tags, first-page text and source URLs
    of everything in ~/Downloads. Best for names, course codes, people, venues or exact words."""
    q = urllib.parse.quote(query)
    return _fmt(_call(f"/api/search?q={q}&limit={max(1, min(limit, 40))}"))


@server.tool(annotations=READ)
def ask_files(question: str) -> str:
    """Find files from a plain-language description, e.g. 'my Germany visa travel insurance' or 'the paper
    about longer context hurting time series forecasting'. An AI expands the question into search terms
    and ranks the matches (takes a few seconds)."""
    return _fmt(_call("/api/ask", {"q": question}), with_why=True)


@server.tool(annotations=READ)
def recent_downloads(limit: int = 15) -> str:
    """What Shelf did with recent downloads: where each was filed, what is waiting in the Inbox, and undos.
    Each line starts with an event id (usable with undo_filing)."""
    evs = _call(f"/api/events?limit={max(1, min(limit, 60))}")
    if not evs:
        return "Nothing filed yet."
    lines = []
    for e in evs:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["ts"]))
        dest = e["moves"][-1][1] if e["moves"] else ""
        undone = " [undone]" if e["undone"] else ""
        lines.append(f"[{e['id']}] {when} {e['kind']}{undone}: {e['message']}" + (f"\n    now at: {dest}" if dest else ""))
    return "\n".join(lines)


@server.tool(annotations=READ)
def inbox() -> str:
    """Downloads Shelf was not sure about, waiting in ~/Downloads/_Inbox, with its suggested folder and name.
    Each starts with an id (usable with approve_inbox_item)."""
    rows = _call("/api/inbox")
    if not rows:
        return "The Inbox is empty."
    return "\n".join(
        f"[{r['id']}] {r['path']}\n    suggested: {r.get('suggested_folder') or '(none)'}/"
        f"{r.get('suggested_name') or r['name']}  ({(r.get('confidence') or 0):.0%})\n    reason: {r.get('reason') or ''}"
        for r in rows)


@server.tool(annotations=READ)
def file_details(path: str) -> str:
    """Everything Shelf knows about one file: title, summary, tags, kind, where it was downloaded from."""
    p = Path(path).expanduser()
    rows = _call(f"/api/search?q={urllib.parse.quote(p.stem)}&limit=40")
    for r in rows:
        if Path(r["path"]) == p:
            return json.dumps({k: r.get(k) for k in ("path", "title", "summary", "tags", "kind", "source_url",
                                                      "status")}, indent=2)
    return f"{p} is not in the index." if p.exists() else f"{p} does not exist."


@server.tool(annotations=READ)
def reveal_in_finder(path: str) -> str:
    """Open a Finder window with this file selected (files inside ~/Downloads only)."""
    p = Path(path).expanduser().resolve()
    if ROOT.resolve() not in p.parents or not p.exists():
        return "Only existing files inside ~/Downloads can be revealed."
    subprocess.run(["open", "-R", str(p)], check=False)
    return f"Showing {p} in Finder."


@server.tool(annotations=MOVE)
def approve_inbox_item(item_id: int, folder: str = "", name: str = "") -> str:
    """File an Inbox item. Leave folder/name empty to accept Shelf's suggestion, or pass a folder relative to
    ~/Downloads (e.g. 'Research/Papers-to-Read/Time-Series') and/or a new file name. Confirm with the user
    before calling this."""
    body: dict = {"id": item_id}
    if folder:
        body["folder"] = folder
    if name:
        body["name"] = name
    r = _call("/api/approve", body)
    return f"Filed: {r.get('message', '')}\nNow at: {r.get('path', '')}"


@server.tool(annotations=MOVE)
def undo_filing(event_id: int) -> str:
    """Undo one filing event from recent_downloads: moves the file (and any archived older version) back.
    Confirm with the user before calling this."""
    r = _call("/api/undo", {"event_id": event_id})
    return "Undone." + (" Problems: " + "; ".join(r["problems"]) if r.get("problems") else "")


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
