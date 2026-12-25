# qbit — qBittorrent CLI

Terminal search, live progress monitor, and download list script for qBittorrent WebUI (`http://127.0.0.1:8085`), sending selected torrents to configurable destination folders (defaulting to `/media/plex/Movies` and `/media/plex/Series`).

## Configuration

Edit `QBIT_URL` and `DESTINATIONS` directly inside `qbit.sh` (near the top of the script) to change the WebUI address, destination folders, or add more entries—there is no external config file:

```python
QBIT_URL = "http://127.0.0.1:8085"
DESTINATIONS = {
    "1": ("Movies", "/media/plex/Movies"),
    "2": ("Series", "/media/plex/Series"),
}
```

## Setup

Make `qbit.sh` executable:

```bash
chmod +x qbit.sh
```

Add the `qbit` alias to `~/.bashrc` using `$(pwd)` from the project directory:

```bash
echo "alias qbit='$(pwd)/qbit.sh'" >> ~/.bashrc
source ~/.bashrc
```

## Arguments

* `query` — Search string (one or more words, e.g. `dune 2024`) or a direct `magnet:` / `http(s)://` torrent link.
* `-A`, `--auto` — Automatically pick, queue, and verify the best torrent (tries up to top 3 candidates; infers `Series` vs `Movies` when `-d` is omitted; falls back to the interactive table on a TTY if all 3 fail).
* `-R`, `--remux` — Switch quality scoring to high-bitrate `REMUX` releases (`40–100 GB` movie target, rewards `TrueHD`/`FLAC`/`PCM`).
* `-s`, `--sort {seeders,name,size,best}` — Sort search results by `seeders`, `name`, `size`, or algorithm score `best` (default: `seeders`).
* `-n`, `--limit N` — Maximum rows to display (default: `20` for search, unlimited for `--list`).
* `-a`, `--add [URL]` — Add a `magnet:` or `http(s)://` torrent URL directly (prompts you to paste if `URL` is omitted, avoiding shell quoting issues with `&`).
* `-d`, `--dest DEST` — Destination key or label (e.g. `1` or `Movies`) to skip the destination prompt.
* `-l`, `--list` — List torrents in qBittorrent (completed torrents by default, sorted newest-completed first).
* `--filter {completed,downloading,all}` — Filter used with `--list` (default: `completed`).
* `-w`, `--watch` — Watch active downloads live in the terminal without starting a search.
* `--no-watch` — Queue a torrent from search without opening the live progress view.
* `-h`, `--help` — Show help message and exit.

## Search Scoring & Display

* **Columns**: `Rec` (`★1`–`★3` top recommendations), `Name`, `Tags`, `Size`, `Seeds`, and `Year` (tracker upload year from qBittorrent `pubDate`, or `-` if unavailable).
* **Tags**: Compact summary of resolution, source, edition (`EXT`/`DC` for Extended / Director's Cut), HDR/DV, bit depth (`10b` explicit, `10b*` inferred from HDR/DV/HLG or 4K BluRay/REMUX, `8b` explicit), video codec, and audio (`DTS!` flags DTS-only releases).
* **Scoring**: Optimized for everyday `10–20 GB` movies (auto-scaled for TV episodes/seasons, and widened for `EXT`/`DC` movies), preferring `2160p` HDR/DV `x265` 10-bit when bitrate is healthy, favoring Extended / Director's Cut editions over theatrical cuts of comparable quality, penalizing bitrate-starved 4K rips and DTS-only releases, and hard-skipping `CAM`/`TS`/`SCR`/`3D` and 0-seeder results in `--auto`.
* **Dead-torrent check**: After queuing, verifies metadata and live swarm seeds (exiting immediately once healthy, ~0.5–2s typical). Dead entries are deleted automatically (pre-existing torrents are never deleted) so `--auto` advances to the next candidate and manual picks re-prompt.
* **Responsive Termux layout**: Terminals narrower than `100` columns switch to a 2-line stacked layout with untruncated release names.

## Usage

```bash
# Search, queue a torrent, and watch live progress automatically
qbit dune part two 2160p
qbit -s best dune part two
qbit -s size -n 10 breaking bad s01

# Auto-pick, queue, and verify the best everyday release (or --remux for 40-100 GB)
qbit -A dune part two
qbit -A -R blade runner 2049
qbit -A severance s02e01 --no-watch

# Queue without live progress
qbit --no-watch ubuntu

# Paste a magnet or torrent URL interactively (safe for unquoted '&' in magnets)
qbit -a

# Add a magnet or torrent URL directly with optional destination
qbit "magnet:?xt=urn:btih:..."
qbit -a "https://example.com/file.torrent" -d Movies --no-watch

# Watch currently downloading torrents
qbit -w

# List all downloaded (completed) torrents
qbit -l
qbit -l --filter all
qbit -l --filter downloading -n 10
```
