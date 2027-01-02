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

Recommended (marks scripts executable, symlinks `~/.local/bin/{qbit,qsubs,qtv}`, checks `ffprobe`, and optionally runs `qsubs --setup`, `qsubs --install-hook`, and `qtv --install-cron`):

```bash
bash setup.sh
```

Pass `--no-prompts` to skip the interactive prompts. If `~/.local/bin` is already on your `$PATH` (default on Debian/Ubuntu), `qbit`, `qsubs`, and `qtv` work immediately with no shell reload.

Manual alternative:

```bash
chmod +x qbit.sh qsubs.sh qtv.sh
mkdir -p ~/.local/bin
ln -sfn "$(pwd)/qbit.sh" ~/.local/bin/qbit
ln -sfn "$(pwd)/qsubs.sh" ~/.local/bin/qsubs
ln -sfn "$(pwd)/qtv.sh" ~/.local/bin/qtv
```

## Arguments

* `query` — Search string (one or more words, e.g. `dune 2024`) or a direct `magnet:` / `http(s)://` torrent link.
* `-A`, `--auto` — Automatically pick, queue, and verify the best torrent (tries up to top 5 candidates; infers `Series` vs `Movies` when `-d` is omitted; falls back to the interactive table on a TTY if all 5 fail).
* `-p`, `--priority {quality,remux,fast,small}` — Scoring priority profile: `quality` (default), `remux`, `fast`, or `small`.
* `-R`, `--remux` — Shorthand for `--priority remux` (40–100 GB lossless movie target, rewards `TrueHD`/`FLAC`/`PCM`).
* `--timeout SECONDS` — Max search wait in seconds before early cutoff (default: `10`; `0` waits for all tracker plugins).
* `-s`, `--sort {seeders,name,size,best}` — Sort the remaining search results below the pinned top 5 by `seeders`, `name`, `size`, or algorithm score `best` (default: `seeders`).
* `-S`, `--season SPEC` — Target TV season(s): e.g. `1`, `1-3`, `1,3`, or `all`.
* `-E`, `--episode SPEC` — Target TV episode(s): e.g. `4`, `1-3`, or `1,3,5`.
* `--episodes` — Prefer assembling TV season(s) from individual episodes over season packs (for both Quick Plans and `-A`/`--auto`).
* `--flat` — Show flat search table (disable TV series grouping and Quick Plans).
* `-n`, `--limit N` — Maximum rows to display (default: `35` for search — `★1`–`★5` pinned plus up to 30 seeded alternatives; unlimited for `--list`).
* `-a`, `--add [URL]` — Add a `magnet:` or `http(s)://` torrent URL directly (prompts you to paste if `URL` is omitted, avoiding shell quoting issues with `&`).
* `-d`, `--dest DEST` — Destination key or label (e.g. `1` or `Movies`) to skip the destination prompt.
* `-l`, `--list` — List torrents in qBittorrent (completed torrents by default, sorted newest-completed first). Pass query words to filter by name (e.g. `qbit lord -l`, `qbit two towers -l --filter all`).
* `--filter {completed,downloading,all}` — Filter used with `--list` (default: `completed`).
* `-w`, `--watch` — Watch active downloads live in the terminal without starting a search.
* `--no-watch` — Queue a torrent from search without opening the live progress view.
* `-v`, `--verbose` — Also print debug logs to stderr.
* `--log-file PATH` — Write diagnostic logs to `PATH` (default: `~/.config/qbit-cli/qbit.log`, rotated at ~1 MB × 3 backups).
* `-h`, `--help` — Show help message and exit.

## How Scoring Works

Searches poll qBittorrent every `0.2s` until all enabled plugins finish or `--timeout` (default `10s`, `0` waits for every plugin) is reached, fetching up to `500` results. If a search hits the timeout while trackers are still running, a note shows which plugins responded and suggests `--timeout 0`. Diagnostic details (poll counts, stop reason, per-plugin result counts, TV grouping) are written to `~/.config/qbit-cli/qbit.log` (override with `--log-file` or `QBIT_LOG_PATH`).

### Table Layout & Tags
* **Columns**: `ID`, `Rec` (`★ 1`–`★ 5`), `Name`, `Tags`, `Size`, `Seeds`, and `Uploaded` (`YYYY-MM-DD` from qBittorrent's `pubDate`, or `-` if a tracker's search plugin does not report upload dates — update plugins via *Search → Search plugins… → Check for updates* in qBittorrent WebUI).
* **Pinned Top 5**: The top 5 non-junk, seeded releases (`★ 1`–`★ 5`) are always pinned at rows `1–5`, followed by a separator line, then up to `30` remaining `>0`-seeder releases sorted by `--sort` (0-seeder rows are hidden unless *every* result has 0 seeders).
* **Tags**: Compact summary of resolution, source, edition (`EXT`/`DC` for Extended / Director's Cut), `RM` for Remastered/`RM4K`/Restored, HDR/DV, bit depth (`10b` explicit, `10b*` inferred from HDR/DV/HLG or 4K BluRay/REMUX, `8b` explicit), video codec, and audio (`DTS!` flags DTS-only releases).

### Priority Profiles (`Quality > Size > Speed` by default)

| Profile | Movie Target (`EXT`/`DC`) | Episode Target | Season Target | Focus & Seeder Cap |
| :--- | :--- | :--- | :--- | :--- |
| `quality` *(default)* | 4K: `18–35 GiB` (`22–48 GiB`)<br>1080p: `9–18 GiB` (`11–24 GiB`) | 4K: `2.5–8 GiB`<br>1080p: `1–4 GiB` | 4K: `22–80 GiB`<br>1080p: `10–40 GiB` | Resolution-aware quality; seed cap `+14` (flattens past ~43 seeds) |
| `remux` (`-R`) | `40–100 GiB` (`45–150 GiB`) | `6–20 GiB` | `50–250 GiB` | Lossless `REMUX` (`+45`) & `TrueHD`/`FLAC`/`PCM` (`+12`); seed cap `+14` |
| `fast` | `4–15 GiB` (`5–18 GiB`) | `0.5–3 GiB` | `6–30 GiB` | Download speed first; `4K` tied with `1080p`; seed cap `+45` |
| `small` | `2.5–8 GiB` (`3.5–10 GiB`) | `0.3–1.5 GiB` | `3–12 GiB` | Compact `1080p` `x265`/`AV1` `10b`; seed cap `+16` |

### Key Point Weights
* **Size curve**: up to `+35` inside target range (ramps down smoothly outside it; `-15` below minimum, down to `-25` far above max).
* **Resolution**: `quality`/`remux` `4K +28`, `1080p +20`, `720p -10`, `480p -30` (`fast`: `4K`/`1080p +22`; `small`: `1080p +24`, `4K +16`).
* **HDR / Dolby Vision**: `DV+HDR +18`, `HDR10+`/`DV`/`HDR +15`, `HLG +10`.
* **Edition & Remaster**: `EXT`/`DC +12`, `RM` (Remastered/Restored) `+6`.
* **Bit depth & Codec**: `10b +12` (`10b* +10`, `8b -8`), `x265 +12`, `AV1 +10` (`+18` each in `small`), `x264 -4` (`-8` in `small`).
* **Source**: `BluRay +10` / `WEB-DL +9` (`REMUX -20` in `quality`, `+45` in `remux`).
* **Audio**: `EAC3`/`AC3`/`FLAC`/`PCM +6`, `AAC +4`, `TrueHD +2` (`+12` in `remux`); **`DTS-only -35`** in all profiles.
* **Starved & SDR 4K penalties**: `-35` for severely starved 4K (`<6 GiB` movie), `-14` for moderately starved 4K (`<12 GiB` movie / `<15 GiB` `EXT`/`DC` in `quality`/`remux`), and `-10` for SDR-only 4K.
* **Hard filters**: `CAM`/`TS`/`SCR`/`3D` junk (`-500`) and 0-seeder results (`-1000`) are excluded from `★1`–`★5` and `--auto`.

### Practical Notes
* **When 1080p beats 4K**: Bitrate-starved 4K (`<12 GiB` movie, `<15 GiB` for 3h+ epics) or 8-bit/SDR 4K often shows near-black macroblocking or waxy denoising on OLED. A clean `10–18 GiB` 1080p BluRay preserves grain and upscales cleanly.
* **20–35 GB 4K 10-bit x265 vs Remux**: On clean digital films, a `20–35 GiB` `x265` encode is ~95–98% transparent to a `50–80 GiB` Remux and often ships native DV Profile 8.1 (whereas TV Plex apps drop raw Remux DV Profile 7 to HDR10). With stereo/2.1 amps (like WiiM Amp Pro), lossless 7.1 `TrueHD` adds gigabytes without audible benefit; Remux mainly pays off for heavy 35mm film grain or dark shadow gradients.

### Dead-Torrent Check & Layout
* **Dead-torrent check**: After queuing, verifies metadata and live swarm seeds (exiting immediately once healthy, ~0.5–2s typical). Dead entries are deleted automatically (pre-existing torrents are never deleted) so `--auto` advances to the next candidate and manual picks re-prompt.
* **Responsive Termux layout**: Terminals narrower than `100` columns switch to a 2-line stacked layout with untruncated release names.

## Usage

```bash
# Search, queue a torrent, and watch live progress automatically
qbit dune part two 2160p
qbit -s best dune part two
qbit -s size -n 10 breaking bad s01

# Auto-pick, queue, and verify using priority profiles (or --remux shorthand)
qbit -A dune part two
qbit -A -R blade runner 2049
qbit -p fast dune part two
qbit -p small --timeout 0 obscure film 1979
qbit -A severance s02e01 --no-watch

# TV series: Quick Plans (A, S1, S1E), grouped view, multi-select (1,3,5 / 1-4), and 'r' for raw flat table
qbit wśród nocnej ciszy
qbit -S 1 wśród nocnej ciszy
qbit -S 1 -E 4 wśród nocnej ciszy
qbit -S 1 --episodes -A wśród nocnej ciszy
qbit --flat wśród nocnej ciszy

# Queue without live progress
qbit --no-watch ubuntu

# Paste a magnet or torrent URL interactively (safe for unquoted '&' in magnets)
qbit -a

# Add a magnet or torrent URL directly with optional destination
qbit "magnet:?xt=urn:btih:..."
qbit -a "https://example.com/file.torrent" -d Movies --no-watch

# Watch currently downloading torrents
qbit -w

# List all downloaded (completed) torrents (optionally filter by name)
qbit -l
qbit lord -l
qbit two towers -l --filter all
qbit -l --filter all
qbit -l --filter downloading -n 10
```

## Subtitles (`qsubs`)

`qsubs.sh` is a zero-dependency (pure Python stdlib) subtitle downloader for English and Polish subtitles with Plex auto-refresh and burn-in avoidance for thin clients (e.g. Dell Wyse 5070):

* **Smart codec check (`ffprobe`)**: Skips a language if an external `.srt` sidecar exists or a safe direct-play text track (`subrip`/`srt`/`webvtt`/`mov_text`) is already embedded. Downloads clean UTF-8 `.srt` sidecars when missing or when only bitmap/styled tracks (`vobsub`, `pgs`, `ass`, `ssa`) exist.
* **Quota-smart providers**:
  * **Polish (`pl`)**: `NapiProjekt` (MD5 file hash, no key needed) → `SubDL` (50/day free key, zip-cached season packs) → `OpenSubtitles.com` (20/day free account).
  * **English (`en`)**: Single file → `OpenSubtitles.com` (hash first) → `SubDL`; Multi-episode season packs → `SubDL` first → `OpenSubtitles.com` fallback.
* **Polish format safety**: Auto-decodes `UTF-8`/`CP1250` and converts `MPL2`, `MicroDVD`, `TMPlayer`, and `WebVTT` to UTF-8 `.srt`.
* **Plex integration**: Sidecars stay next to the video (`English (SRT External)` / `Polish (SRT External)` in Plex, keeping torrent seeding intact), and Plex receives a partial folder scan + item metadata refresh.

### Setup & Hook

`bash setup.sh` installs the `qsubs` symlink in `~/.local/bin` and walks you through both commands below. You can also run them individually anytime:

```bash
# Interactive API key & Plex token setup (saved to ~/.config/qbit-cli/config.json with chmod 600)
qsubs --setup

# Auto-configure qBittorrent "Run external program on torrent finished" hook
qsubs --install-hook

# Test connectivity to qBittorrent, ffprobe, subtitle APIs, and Plex (zero download quota used)
qsubs test
```

Environment variable overrides are also supported: `QSUBS_OPENSUBTITLES_API_KEY`, `QSUBS_OPENSUBTITLES_USER`, `QSUBS_OPENSUBTITLES_PASS`, `QSUBS_SUBDL_API_KEY`, `QSUBS_PLEX_URL`, `QSUBS_PLEX_TOKEN`, `QSUBS_LANGUAGES`, and `QSUBS_LOG_PATH`.

Manual qBittorrent hook command (if you prefer pasting it into WebUI *Options → Downloads*):

```bash
python3 "/path/to/qbittorrent-cli/qsubs.sh" --hook "%F"
```

### Usage

```bash
# Pick from completed torrents interactively
qsubs

# Download subs for matching completed torrent(s)
qsubs lord of the rings
qsubs --all

# Download subs directly for a local file or folder
qsubs /media/plex/Movies/Dune.2024.2160p/

# Preview what would be downloaded without touching providers
qsubs dune --dry-run

# Interactively choose from ranked candidates (useful if a sub is out of sync)
qsubs dune -i

# Force re-download or restrict languages
qsubs dune -l pl -f
```

## Auto-Tracking TV Seasons (`qtv`)

`qtv.sh` is a stateless, zero-API-key auto-tracker for a single TV or anime season, designed for mobile terminals and a quiet 15-minute `cron` job (no background daemon).

* **Schedule sources**: **TVmaze** (Western/Polish/streaming) + **AniList GraphQL** (`airingSchedule` exact timestamps for anime) + daily unscheduled polling fallback, re-synced every 24h to catch delayed/shifted episodes.
* **Smart quality waiting (wait-once, download-once, floor `>=1080p`)**:
  * **Live-action**: Auto-calibrates 4K availability from prior episodes (for brand-new `S01`, adapts after `E01–E02`). Waits up to **18h** after the first clean `1080p` appears before stepping down to `1080p`.
  * **Anime**: Matches `S01E05`, `[Group] Show - 05`, and absolute numbering with a 24-min 1080p size curve (`0.4–2.0 GiB`). Prefers `Dual-Audio > English Dub > Jap+Sub`, waiting up to **6h** for same-day Dual-Audio/Dub (or indefinitely with `--dub`).
* **Plex-friendly paths**: Downloads are saved into `<Series>/<Show Name>/Season XX` so filenames stay intact for seeding and `qsubs --hook` while Plex always matches the season.
* **Backoff & idle speed**: State lives in `~/.config/qbit-cli/tracked.json`. Idle cron ticks exit in `<20ms` with zero network calls. Active episodes back off `15m → 30m → 1h → 3h → 6h → 12h`.
* **Completion**: Backfills missing aired episodes (preferring a healthy season pack when the entire season already aired), marks `[Done]` after the season ends (or 21 days quiet after finale), and shows `[Done]` entries for 7 days before archiving them to `qtv --all`.

```bash
# Show active tracked seasons (plus [Done] from the last 7 days)
qtv
qtv --all

# Track a single season (auto-picks airing/latest if omitted) and catch up immediately
qtv severance s2
qtv frieren --dub
qtv dune prophecy -S 1 --res 2160p
qtv slow horses -i

# Manual sync, untrack, and cron management
qtv sync
qtv rm 1
qtv --install-cron
qtv --uninstall-cron
```
