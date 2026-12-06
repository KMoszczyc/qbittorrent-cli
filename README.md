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
* `-a`, `--add [URL]` — Add a `magnet:` or `http(s)://` torrent URL directly (prompts you to paste if `URL` is omitted, avoiding shell quoting issues with `&`).
* `-d`, `--dest DEST` — Destination key or label (e.g. `1` or `Movies`) to skip the destination prompt.
* `-s`, `--sort {seeders,name,size}` — Sort search results by `seeders`, `name`, or `size` (default: `seeders`).
* `-n`, `--limit N` — Maximum rows to display (default: `20` for search, unlimited for `--list`).
* `-l`, `--list` — List torrents in qBittorrent (completed torrents by default, sorted newest-completed first).
* `--filter {completed,downloading,all}` — Filter used with `--list` (default: `completed`).
* `-w`, `--watch` — Watch active downloads live in the terminal without starting a search.
* `--no-watch` — Queue a torrent from search without opening the live progress view.
* `-h`, `--help` — Show help message and exit.

## Usage

```bash
# Search, queue a torrent, and watch live progress automatically
qbit dune part two 2160p
qbit -s size -n 10 breaking bad s01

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
