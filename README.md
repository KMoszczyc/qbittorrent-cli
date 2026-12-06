# qbit — qBittorrent CLI

Terminal search and queue script for qBittorrent WebUI (`http://127.0.0.1:8085`), sending selected torrents to configurable destination folders (defaulting to `/media/plex/Movies` and `/media/plex/Series`).

## Configuration

Edit `DESTINATION_PATHS` directly inside `qbit.sh` (near the top of the script) to change destination folders or add more entries—there is no external config file:

```python
# Customize destination folders here (label, path)
DESTINATION_PATHS = [
    ("Movies", "/media/plex/Movies"),
    ("Series", "/media/plex/Series"),
]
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

* `query` — Search string (one or more words, required, e.g. `dune 2024`).
* `-s`, `--sort {seeders,name,size}` — Sort results by `seeders`, `name`, or `size` (default: `seeders`).
* `-n`, `--limit N` — Maximum number of rows to display (default: `20`).
* `-h`, `--help` — Show help message and exit.

## Usage

```bash
qbit dune part two 2160p
qbit -s size -n 10 breaking bad s01
qbit --sort name --limit 5 ubuntu
qbit --help
```