<p align="center"><img src="assets/palantreel.svg" width="128" alt="Palantreel"></p>

# Palantreel

> **One stone to find them all, and in the library bind them.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Web UI and background services that turn an **Xtream Codes** provider into a tidy movie and TV library: `.strm` sync, downloads, a playback proxy and duration checks, with optional **Emby**, **Jellyfin** and **Silo** integration.

Formerly *Xtream VOD Downloader*. The container, folders and settings keep their old names.

**Languages:** English · [Italiano](README.it.md) (switch in Settings → General)

---

## Features

| Mode | Description |
|------|-------------|
| **Manual** | Browse Xtream VOD/series catalog, search, pick titles, download with progress bar |
| **Automatic** | Watches Emby and/or Jellyfin playback; queues subsequent `.strm` episodes; pauses download while you stream from the same Xtream host |

Additional capabilities:

- **`.strm` library sync**: writes the provider's movies and series as `.strm` files, on demand or every night
- **Playback proxy** (port 8510): the `.strm` files point at this computer, so provider credentials are not written in them and the provider address can change
- **Cinema-recording filter**: holds back movies that look recorded in a cinema until you decide or a good version arrives
- **Required audio language** (off by default): skips movies that are not available in your language
- **One connection at a time**: requests to the provider take turns, and pause when it blocks the address
- **Duration check**, subtitles search and intro skipping
- **Emby, Jellyfin and Silo**, one or more at the same time
- **Traffic-light status** — see at a glance which servers are actively monitored on Home
- **Connection test** — verify Emby/Jellyfin URL, API key, and username before saving
- Download progress bar (manual and automatic modes)
- Live watcher dashboard (playback, queue, cooldown, logs)
- Recent playback & download history
- Pause automatic downloads during `.strm` playback; resume when finished
- Optional prompt to delete local files when a series is fully watched
- Hidden category filters for large catalogs
- **English / Italian** UI

---

## Where to find things

| Section | Pages |
|---------|-------|
| **Home** | Server status, running jobs, series to free up, latest titles |
| **Catalog** | Movies, Series: searchable grid and manual download |
| **Library** | `.strm` sync, Complete seasons, Local movies, Duration check |
| **Automation** | Automatic download, Intro and subtitles, Request subtitles |
| **Settings** | Connections, General, Playback proxy, Maintenance |

Options that affect a single feature live in the **Options** panel of its page. Accounts, servers, keys and shared options live in **Settings**.

## Quick start (Docker)

You need Docker with Compose, on an Intel/AMD or ARM computer.

### 1. Download one file

```bash
mkdir palantreel && cd palantreel
curl -LO https://github.com/memnos/Palantreel/releases/latest/download/docker-compose.yml
```

### 2. Choose the folders (optional)

Without changes, everything stays in this folder. To use other folders, write them in a file named `.env` next to `docker-compose.yml`:

```bash
TZ=Europe/Rome
PUID=1000
PGID=1000
MOVIES_PATH=/path/to/movies
TV_PATH=/path/to/tv
STRM_MOVIES_PATH=/path/to/strm/movies
STRM_SERIES_PATH=/path/to/strm/series
```

### 3. Start

```bash
docker compose up -d
```

Open **http://localhost:8501**

### 4. First-time setup

The first time you open the page, a six-step setup asks for:

1. Language and an optional password for the web page.
2. Your **Xtream** provider account, which is tested before going on.
3. Your media server: **Silo**, **Jellyfin** or **Emby** (optional).
4. A free [TMDB](https://www.themoviedb.org/settings/api) key (optional) and the audio language you require, if any.
5. The name or IP your players use to reach this computer.
6. The categories to keep, then the first sync.

Every value can be changed later in **Settings**. When it is finished, add the `.strm` folders to your media server as libraries. To download the next episodes automatically, turn it on in **Automation → Automatic download → Options**.

**Home** shows a green dot when a server is enabled, configured, the watcher is running, and automatic download is on. A grey dot means that server is not being monitored.

> **Media server on the same machine:** `network_mode: host` in `docker-compose.yml` lets the container use `http://localhost:8096`.  
> **Media server on another PC:** use its LAN IP, e.g. `http://192.168.1.10:8096`.  
> Emby and Jellyfin often use different ports — set each URL accordingly.

### Updating

```bash
docker compose pull && docker compose up -d
```

Reload the page with Ctrl+F5. What changed is in [CHANGELOG.md](CHANGELOG.md). To stay on one version, add for example `PALANTREEL_VERSION=3.5.0` to `.env`.

### Building from the source code

```bash
git clone https://github.com/memnos/Palantreel.git
cd Palantreel
cp .env.example .env
docker compose up -d --build
```

This uses the container name `xtream-downloader` and keeps its data in `.data`. After a `git pull`, run the last command again.

---

## Project layout

```
├── app.py              # Page map and navigation
├── ui_*.py             # One module per page or section
├── i18n.py             # English / Italian strings
├── core.py             # Xtream API, yt-dlp, paths, config
├── emby_watcher.py     # Emby/Jellyfin session watcher & download queue
├── watcher_daemon.py   # Background watcher process
├── deletion.py         # Series completion cleanup prompts
├── docker-compose.yml
├── Dockerfile
├── .data/              # Runtime data (gitignored — created on first run)
└── config/examples/    # Sample config files (no secrets)
```

### Data stored locally (not in git)

| File | Purpose |
|------|---------|
| `.data/xtream_credentials.json` | Xtream login (optional “remember”) |
| `.data/auto_download.json` | Watcher settings (Emby + Jellyfin) |
| `.data/watcher_status.json` | Live watcher state for the UI |
| `.data/playback_history.json` | Last 10 played items |
| `.data/download_history.json` | Last 20 completed downloads |

Copy `config/examples/auto_download.json.example` to `.data/auto_download.json` only if you prefer file-based setup before opening the UI.

---

## Automatic download behaviour

1. Polls active sessions on every **enabled** media server (Emby and/or Jellyfin).
2. When an episode ends, finds later episodes in the library that are `.strm` files.
3. Matches Xtream URLs (from `.strm` content or catalog name).
4. Downloads one episode at a time to `/download/tv` (or second TV path).
5. Waits a cooldown (default 90s) after each episode unless download was paused for playback.
6. Pauses active yt-dlp download if you play a `.strm` from the same Xtream domain.

If both servers are enabled, playback on either triggers downloads. A failure on one server does not stop monitoring on the other.

---

## Development (without Docker)

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

export DATA_DIR=./.data
mkdir -p .data downloads/movies downloads/tv

python watcher_daemon.py &
python stream_proxy.py &
streamlit run app.py
```

Requires **ffmpeg** and **yt-dlp** on `PATH`.

---

## Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `UI_LANG` | `en` | Interface language (`en` or `it`) |
| `UI_PASSWORD` | — | Password for the web UI (empty = none) |
| `STREAM_PROXY_HOST` | — | Name or IP that players use to reach this computer |
| `TMDB_API_KEY` | — | TMDB key, for titles, years and release dates |
| `TMDB_LANGUAGE` | `en-US` | Language of TMDB titles |
| `OPENSUBTITLES_API_KEY` | — | Key for the subtitles search |
| `DATA_DIR` | `/app/.data` | Config and state directory |
| `PUID` / `PGID` | `1000` | File ownership for downloads |
| `EMBY_URL` | — | Optional default Emby URL |
| `EMBY_API_KEY` | — | Optional default Emby API key |
| `EMBY_USERNAME` | — | Optional default Emby user |
| `JELLYFIN_URL` | — | Optional default Jellyfin URL |
| `JELLYFIN_API_KEY` | — | Optional default Jellyfin API key |
| `JELLYFIN_USERNAME` | — | Optional default Jellyfin user |

See `.env.example` for Docker volume paths.

---

## Security notes

- **Do not expose ports 8501 and 8510 to the internet.** Use a VPN such as Tailscale to reach them from outside.
- The web UI has no password until you set one in the first-time setup or in **Settings → General** (`UI_PASSWORD` in `.env` takes precedence). Only a hash is stored. If you forget it, set `"password": ""` in `app_settings.json`, in the data folder. It travels unencrypted, so it only protects from other people on your network.
- The playback proxy never asks for a password, because players could not answer: anyone who can reach port 8510 can play your library.
- Never commit `.data/`, `.env`, or real credentials.

## Legal

Palantreel contains no movies, series, channels or subscriptions, and does not suggest where to get them. It only works with a provider account you already have. Use it only with content you are entitled to access. It is not affiliated with Xtream Codes, Emby, Jellyfin, Silo, TMDB or OpenSubtitles.

---

## Support

If this project saves you time, you can buy me a beer:

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20A%20Coffee-support-yellow?logo=buy-me-a-coffee&logoColor=white)](https://buymeacoffee.com/memnos)

---

## License

MIT — see [LICENSE](LICENSE).
