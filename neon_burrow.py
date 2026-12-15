#!/opt/homebrew/bin/python3
"""Crawl and index Gopher items while keeping per-attempt evidence.

The crawl and index outputs remain JSON lists. Keep them together with
<output>.retrievals.json (override with --retrieval-output). Use distinct
output paths for each run. The log includes hosts and selectors, which may
contain sensitive information.

In version 1, finished indicates the run ended without interruption, even
if some requests failed or limits skipped selectors. Check each attempt by
kind, host, port and selector. Only a menu status of empty records a complete
terminator-only response. A populated menu can have fewer items_saved than
items_parsed because of the item cap. Errors, malformed or incomplete data,
byte limits and missing records cannot establish absence. Text status received
means bytes arrived, without any assertion about document completeness.
"""

import argparse
import json
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

# Default settings
DEFAULT_MAX_DEPTH = 3
DEFAULT_MAX_ITEMS = 500
DEFAULT_MAX_INDEX_ITEMS = 100  # Limit indexed files for safety
DEFAULT_DELAY = 1.0
DEFAULT_OUTPUT_FILE = "neon_burrow_crawl.json"
DEFAULT_INDEX_FILE = "neon_burrow_index.json"


def start_attempt(attempts, kind, host, port, selector):
    record = {
        "kind": kind,
        "host": host,
        "port": port,
        "selector": selector,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "status": "interrupted",
        "bytes_received": 0,
    }
    if attempts is not None:
        attempts.append(record)
    return record


def save_attempts(path, attempts, complete):
    # Publish a whole JSON document, including when the user interrupted a fetch.
    temp = None
    try:
        with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
            temp = Path(f.name)
            json.dump({"version": 1, "finished": complete, "attempts": attempts}, f, indent=2)
        temp.replace(path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()


# Fetch content from a Gopher server
def fetch_gopher_item(host, port, selector, timeout=10, max_bytes=1024 * 1024, *, record=None):
    if record is None:
        record = {}
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.sendall((selector + "\r\n").encode("utf-8"))
            data = bytearray()
            while len(data) < max_bytes:
                chunk = sock.recv(min(4096, max_bytes - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                record["bytes_received"] = len(data)
            record["status"] = "limit" if len(data) == max_bytes else "received"
            return bytes(data)
    except socket.timeout:
        record["status"] = "timeout"
        print(f"[-] Timeout fetching {host}:{port}{selector}")
    except (OSError, UnicodeError) as e:
        record["status"] = "socket_error"
        print(f"[-] Socket error fetching {host}:{port}{selector}: {e}")
    return None


# Decode text content safely
def safe_decode(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1", errors="replace")


# Parse a Gopher menu
def parse_menu(data, *, record=None):
    lines = data.split("\n")
    entries = []
    malformed = False
    terminated = False
    for position, line in enumerate(lines):
        if line.endswith("\r"):
            line = line[:-1]
        if line == ".":
            terminated = position < len(lines) - 1
            if terminated and (position != len(lines) - 2 or lines[-1]):
                malformed = True
            break
        parts = line.split("\t")
        if len(parts) < 4 or not parts[0]:
            malformed = True
            continue
        try:
            port = int(parts[3])
            if not 0 <= port <= 65535 or not parts[2] or "\x00" in parts[2]:
                malformed = True
                continue
        except ValueError:
            malformed = True
            continue
        item_type = parts[0][0]
        display_text = parts[0][1:].strip()
        selector, host = parts[1], parts[2]
        entries.append(
            {
                "item_type": item_type,
                "display_text": display_text,
                "selector": selector,
                "host": host,
                "port": port,
            }
        )
    if record is not None:
        record["items_parsed"] = len(entries)
        if record["status"] == "received":
            if not terminated:
                record["status"] = "incomplete"
            elif malformed:
                record["status"] = "malformed"
            elif any(entry["item_type"] == "3" for entry in entries):
                record["status"] = "menu_error"
            else:
                record["status"] = "populated" if entries else "empty"
    return entries


# Recursive crawl function
def crawl_gopher(
    host, port, selector, depth, max_depth, max_items, delay, visited, results, attempts=None
):
    if len(results) >= max_items or depth > max_depth:
        return

    key = (host, port, selector)
    if key in visited:
        return

    visited.add(key)
    print(f"[+] Crawling: gopher://{host}:{port}{selector} (Depth: {depth})")

    record = start_attempt(attempts, "menu", host, port, selector)
    record["items_saved"] = 0
    data = fetch_gopher_item(host, port, selector, record=record)
    if data is None:
        return

    entries = parse_menu(safe_decode(data), record=record)
    for entry in entries:
        entry["parent_selector"] = selector
        results.append(entry)
        record["items_saved"] += 1
        if len(results) >= max_items:
            return

    for entry in entries:
        if entry["item_type"] == "1":
            time.sleep(delay)
            crawl_gopher(
                entry["host"],
                entry["port"],
                entry["selector"],
                depth + 1,
                max_depth,
                max_items,
                delay,
                visited,
                results,
                attempts,
            )


# Index text files (item_type '0')
def index_text_files(entries, max_index_items, delay, attempts=None):
    indexed_count = 0
    for entry in entries:
        if indexed_count >= max_index_items:
            print("[!] Maximum indexed file limit reached.")
            break
        if entry["item_type"] == "0":
            print(f"[i] Indexing file: gopher://{entry['host']}:{entry['port']}{entry['selector']}")
            target = entry["host"], entry["port"], entry["selector"]
            record = start_attempt(attempts, "text", *target)
            content_bytes = fetch_gopher_item(*target, record=record)
            if record["status"] == "received" and not content_bytes:
                record["status"] = "no_data"
            if content_bytes:
                entry["content"] = safe_decode(content_bytes)
                print(f"[+] Indexed: {entry['display_text']} ({len(entry['content'])} bytes)")
            else:
                entry["content"] = ""
                print(f"[-] Failed to index: {entry['display_text']}")
            indexed_count += 1
            time.sleep(delay)


# Main entry point
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Neon-Burrow Gopher Crawler & Indexer")
    parser.add_argument("--host", default="gopher.floodgap.com", help="Gopher host")
    parser.add_argument("--port", type=int, default=70, help="Gopher port")
    parser.add_argument("--selector", default="/", help="Initial selector path")
    parser.add_argument("--max-depth", type=int, default=DEFAULT_MAX_DEPTH, help="Max crawl depth")
    parser.add_argument(
        "--max-items", type=int, default=DEFAULT_MAX_ITEMS, help="Max items to crawl"
    )
    parser.add_argument(
        "--max-index-items",
        type=int,
        default=DEFAULT_MAX_INDEX_ITEMS,
        help="Max text files to index",
    )
    parser.add_argument(
        "--delay", type=float, default=DEFAULT_DELAY, help="Delay between requests (seconds)"
    )
    parser.add_argument("--output", default=DEFAULT_OUTPUT_FILE, help="Crawl output file")
    parser.add_argument("--index-output", default=DEFAULT_INDEX_FILE, help="Index output file")
    parser.add_argument("--retrieval-output", help="Attempt log (default: OUTPUT.retrievals.json)")
    args = parser.parse_args()
    log = Path(args.retrieval_output or args.output + ".retrievals.json")
    outputs = [Path(args.output), Path(args.index_output), log]
    existing = [p.stat() for p in outputs if p.exists()]
    if len({p.resolve() for p in outputs}) != len(outputs) or len(
        {(st.st_dev, st.st_ino) for st in existing}
    ) != len(existing):
        parser.error("crawl, index and retrieval paths must be distinct")
    attempts = []
    finished = True

    visited, results = set(), []

    # Crawling Phase
    print("[*] Starting crawl phase...")
    try:
        crawl_gopher(
            args.host,
            args.port,
            args.selector,
            0,
            args.max_depth,
            args.max_items,
            args.delay,
            visited,
            results,
            attempts,
        )
    except KeyboardInterrupt:
        finished = False
        print("[!] Crawl interrupted by user.")

    # Invalidate any previous log before overwriting either legacy list.
    save_attempts(log, attempts, False)
    # Save crawl results
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print(f"[✓] Crawl completed: {len(results)} items saved to {args.output}")

    # Indexing Phase
    print("[*] Starting indexing phase (retrieving text files)...")
    try:
        index_text_files(results, args.max_index_items, args.delay, attempts)
    except KeyboardInterrupt:
        finished = False
        print("[!] Indexing interrupted by user.")

    # Save indexing results
    with open(args.index_output, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print(f"[✓] Indexing completed. Data saved to {args.index_output}")
    save_attempts(log, attempts, finished)
