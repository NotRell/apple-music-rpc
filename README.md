<div align="center">

<img src="source/icon.png" width="96" alt="Apple Music RPC icon" />

# Apple Music RPC

**Show what you're listening to on Apple Music as a Discord "Listening toâ€¦" card.**
Cover art, progress bar, and a one-click "Listen on Apple Music" button. Lives in your tray, no bot, no token.

![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D4?logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)
![Discord](https://img.shields.io/badge/Discord-Rich%20Presence-5865F2?logo=discord&logoColor=white)

</div>

---

## What it looks like

```
 Listening to Apple Music
 â”Œâ”€â”€â”€â”€â”€â”€â”  Song Title
 â”‚ coverâ”‚  Artist Â· Lossless
 â”‚  art â”‚  â–¶ 2:09 â”â”â”â”â”â”â—â”€â”€â”€â”€â”€â”€ 3:49
 â””â”€â”€â”€â”€â”€â”€â”˜  [ Listen on Apple Music ]
```

Hover the cover to see the artist and album.

## Features

- ðŸŽ§ **Real "Listening to" card**, the same style Spotify gets, not "Playing".
- ðŸ–¼ï¸ **Cover art and track link** found automatically via the public iTunes Search API.
- â±ï¸ **Live progress bar** that follows seeking and pausing.
- â¸ï¸ **Pause = card disappears** (switchable), resume = card comes back.
- ðŸ”” **Tray icon** with a Quit item. Single instance, auto-reconnects when Discord restarts.
- ðŸ·ï¸ **Quality label** (e.g. `Lossless`) shown next to the artist, fully configurable.
- ðŸŽ¤ **Optional synced lyrics** on the card via LRCLIB (off by default).
- ðŸ”’ **Local only.** Talks to your Discord desktop app over local IPC. No bot, no login, no account token.

## Requirements

- Windows 10 / 11
- The **Apple Music** app (Microsoft Store) or iTunes, signed in and playing
- **Discord desktop** running, with *Settings â†’ Activity Privacy â†’ Share my activity* on

## Quick start

### Option A: use the exe

[**⬇️ Download AppleMusicRPC.exe**](https://github.com/NotRell/apple-music-rpc/raw/main/AppleMusicRPC.exe) (~29 MB) and double-click it. Look for the red/black music-note icon in the system tray. Right-click â†’ **Quit** to stop.

> The exe is unsigned, so Windows SmartScreen may warn you. Choose **More info â†’ Run anyway**. Unsigned PyInstaller builds commonly trigger this.

To start with Windows: press `Win + R`, run `shell:startup`, and drop a shortcut to the exe there.

### Option B: run from source

```bash
cd source
pip install -r requirements.txt
python apple_music_presence.py
```

## Use your own Discord application

The text after "Listening to" is the **name of your Discord application**.

1. Open the [Discord Developer Portal](https://discord.com/developers/applications) â†’ **New Application**. Name it `Apple Music`.
2. Copy the **Application ID** (you do *not* need a bot).
3. Either set an environment variable:

   ```bash
   set DISCORD_CLIENT_ID=YOUR_APPLICATION_ID
   python apple_music_presence.py
   ```

   or edit `client_id` in `CONFIG` at the top of `apple_music_presence.py`.
4. *(Optional)* In **Rich Presence â†’ Art Assets**, upload an image named `apple_music`. It's used when no cover art is found.

## Configuration

Everything lives in the `CONFIG` dict at the top of [`source/apple_music_presence.py`](source/apple_music_presence.py).

| Key | Default | What it does |
| --- | --- | --- |
| `client_id` | author's app | Discord Application ID (or `DISCORD_CLIENT_ID` env var) |
| `clear_on_pause` | `True` | Remove the card when paused. `False` keeps it and shows "Paused" |
| `lookup_artwork` | `True` | Fetch cover + link from the iTunes Search API |
| `storefronts` | `("ID","US","JP")` | Countries tried, in order, when searching for a track |
| `show_button` | `True` | Show the "Listen on Apple Music" button |
| `quality_label` | `"Lossless"` | Text shown after the artist. `""` to hide |
| `show_lyrics` | `False` | Show the current synced lyric line (see notes below) |
| `lyrics_gap` | `6.0` | Minimum seconds between lyric updates |
| `lyrics_offset` | `0.5` | Shift lyric timing earlier (+) or later (âˆ’) |
| `source_filter` | `applemusic`, `itunes` | Which media apps count as a source |

After changing `CONFIG` in the exe version, rebuild the exe (below).

## Build the exe yourself

```bash
cd source
pip install pyinstaller
python -m PyInstaller --onefile --noconsole --name AppleMusicRPC --icon icon.ico --add-data "icon.ico;." --collect-submodules winrt --hidden-import pystray._win32 apple_music_presence.py
```

The exe appears in `dist/`.

## How it works

1. Apple Music publishes the current track to the **Windows media session** (SMTC). The script reads title, artist, position and play state from it.
2. It looks up cover art and the track link on the **iTunes Search API**.
3. It sends a `Listening` activity to your local Discord client through **Discord IPC** ([pypresence](https://github.com/qwertyquerty/pypresence)).

Updates are rate-limited to what Discord allows, and timestamps are corrected when you seek.

## Privacy

| Data | Sent to | When |
| --- | --- | --- |
| Track title + artist | Apple (iTunes Search API) | Cover art lookup (`lookup_artwork`) |
| Track title + artist + duration | lrclib.net | Only if `show_lyrics` is on |
| Current activity | Your local Discord app | Always (that's the point) |

No Discord token, password or account data is read or stored. A small log is written to `%LOCALAPPDATA%\AppleMusicRPC\log.txt`.

## Known limitations

- **Quality label is static.** Windows doesn't expose whether a track is Lossless, Hi-Res or Atmos, so `quality_label` is shown on every track.
- **Lyrics can't be word-perfect.** Discord limits presence updates, so lines change at most every few seconds and short lines may be skipped.
- **The button is hidden on your own profile.** That's a Discord behavior; other people see it.
- Covers rely on the track existing in the searched storefronts. Add your country to `storefronts` if art is missing.
- Custom status text (the line under your name) can't be set through Rich Presence.

## Troubleshooting

- **Nothing shows up:** check that Discord desktop is open, *Share my activity* is on, and music is actually **playing** (paused clears the card by default).
- **No cover:** add your country code to `storefronts`, or upload an `apple_music` fallback asset.
- **Still stuck:** run from source (`python apple_music_presence.py`) to see logs in the console, or run `python apple_music_presence.py --probe` to print what Windows reports for the current media session.

## Disclaimer

This is an unofficial fan project and is not affiliated with, endorsed by, or sponsored by Apple Inc., Discord Inc., or the Python Software Foundation. Apple Music, Discord and Python are trademarks of their respective owners.
