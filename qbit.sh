#!/usr/bin/env python3
import argparse
import http.cookiejar
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

QBIT_URL = "http://127.0.0.1:8085"
DESTINATIONS = {
    "1": ("Movies", "/media/plex/Movies"),
    "2": ("Series", "/media/plex/Series"),
}

COOKIE_JAR = http.cookiejar.CookieJar()
OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(COOKIE_JAR))


def extract_search_id(raw_json: str):
    payload = json.loads(raw_json)
    if isinstance(payload, list) and payload:
        return payload[0].get("id")
    if isinstance(payload, dict):
        return payload.get("id")
    raise ValueError(f"Unexpected search start response: {raw_json}")


def api_get(path: str, params: dict) -> str:
    query = urllib.parse.urlencode(params)
    req = urllib.request.Request(
        f"{QBIT_URL}{path}?{query}",
        headers={"Referer": f"{QBIT_URL}/"},
        method="GET",
    )
    with OPENER.open(req, timeout=15) as resp:
        return resp.read().decode("utf-8", errors="replace")


def api_post(path: str, data: dict) -> str:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        QBIT_URL + path,
        data=body,
        headers={"Referer": f"{QBIT_URL}/"},
        method="POST",
    )
    with OPENER.open(req, timeout=15) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fmt_size(num_bytes: int) -> str:
    size = float(num_bytes or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024


def truncate(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: width - 1] + "…"


def search_torrents(query: str) -> list[dict]:
    start_raw = api_post(
        "/api/v2/search/start",
        {"pattern": query, "plugins": "all", "category": "all"},
    )
    search_id = extract_search_id(start_raw)
    if search_id is None:
        raise ValueError(f"Missing search id in response: {start_raw}")

    try:
        while True:
            time.sleep(0.5)
            status_list = json.loads(api_get("/api/v2/search/status", {"id": search_id}))
            if not status_list or status_list[0].get("status") != "Running":
                break
        results_data = json.loads(
            api_get("/api/v2/search/results", {"id": search_id, "limit": 200, "offset": 0})
        )
        return results_data.get("results", [])
    finally:
        for cleanup_path in ("/api/v2/search/stop", "/api/v2/search/delete"):
            try:
                api_post(cleanup_path, {"id": search_id})
            except urllib.error.URLError:
                pass


def sort_results(results: list[dict], sort_by: str) -> list[dict]:
    if sort_by == "name":
        return sorted(results, key=lambda r: (r.get("fileName") or "").lower())
    if sort_by == "size":
        return sorted(results, key=lambda r: int(r.get("fileSize") or 0), reverse=True)
    return sorted(results, key=lambda r: int(r.get("nbSeeders") or 0), reverse=True)


def print_table(results: list[dict], limit: int) -> list[dict]:
    shown = results[:limit]
    name_w = 64
    print(f"\n{'#':>3}  {'Name':<{name_w}}  {'Size':>9}  {'Seeds':>6}  {'Leeches':>7}")
    print("-" * (3 + 2 + name_w + 2 + 9 + 2 + 6 + 2 + 7))
    for idx, item in enumerate(shown, 1):
        name = truncate(str(item.get("fileName") or "Unknown"), name_w)
        size = fmt_size(int(item.get("fileSize") or 0))
        seeds = int(item.get("nbSeeders") or 0)
        leeches = int(item.get("nbLeechers") or 0)
        print(f"{idx:>3}  {name:<{name_w}}  {size:>9}  {seeds:>6}  {leeches:>7}")
    print()
    return shown


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="qbit",
        description="Search torrents via qBittorrent WebUI and send to Movies or Series.",
    )
    parser.add_argument("query", nargs="+", help="Search string (e.g. qbit dune 2024)")
    parser.add_argument(
        "-s",
        "--sort",
        choices=["seeders", "name", "size"],
        default="seeders",
        help="Sort results by seeders, name, or size (default: seeders)",
    )
    parser.add_argument(
        "-n",
        "--limit",
        type=int,
        default=20,
        help="Max rows to display (default: 20)",
    )
    args = parser.parse_args()
    query_str = " ".join(args.query)

    print(f"Searching for '{query_str}' (sorted by {args.sort})...")
    try:
        raw_results = search_torrents(query_str)
    except (urllib.error.URLError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error connecting to qBittorrent at {QBIT_URL}: {exc}", file=sys.stderr)
        sys.exit(1)

    if not raw_results:
        print("No results found.")
        return

    sorted_results = sort_results(raw_results, args.sort)
    shown = print_table(sorted_results, args.limit)

    pick = input("Select torrent # to download (Enter to quit): ").strip()
    if not pick.isdigit() or not (1 <= int(pick) <= len(shown)):
        print("Cancelled.")
        return

    chosen = shown[int(pick) - 1]
    download_url = chosen.get("fileUrl") or chosen.get("descrLink")
    if not download_url:
        print("Selected item has no download URL.", file=sys.stderr)
        sys.exit(1)

    print("\nDestination:")
    print("  1) /media/plex/Movies")
    print("  2) /media/plex/Series")
    dest_choice = input("Choose 1 or 2: ").strip()
    if dest_choice not in DESTINATIONS:
        print("Invalid destination. Cancelled.")
        return

    _, save_path = DESTINATIONS[dest_choice]
    try:
        resp = api_post(
            "/api/v2/torrents/add",
            {
                "urls": download_url,
                "savepath": save_path,
                "autoTMM": "false",
            },
        )
    except urllib.error.URLError as exc:
        print(f"Failed to add torrent: {exc}", file=sys.stderr)
        sys.exit(1)

    if resp.strip().upper() == "OK.":
        print(f"Queued -> {save_path}")
    else:
        print(f"qBittorrent response: {resp}")


if __name__ == "__main__":
    main()
EOF