"""Apple Music (Windows) -> Discord Rich Presence.

Reads the Windows media session (SMTC) that the Apple Music / iTunes app
publishes, looks up cover art + track link via the public iTunes Search API,
and pushes a "Listening to ..." activity to the local Discord client.

Usage:
    python apple_music_presence.py           run
    python apple_music_presence.py --probe   dump what SMTC reports, then exit
"""
from __future__ import annotations

import asyncio
import bisect
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# ── Services ────────────────────────────────────────────────────────────────
from pypresence import ActivityType, AioPresence
from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as MediaManager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlayStatus,
)

# ── Config ──────────────────────────────────────────────────────────────────
CONFIG = {
    # Discord Developer Portal -> New Application -> copy "Application ID".
    # The application NAME is what Discord shows: "Listening to <name>".
    "client_id": os.environ.get("DISCORD_CLIENT_ID", "1571612209388453928"),
    "source_filter": ("applemusic", "itunes"),  # substring of the SMTC app id
    "poll_interval": 1.0,       # seconds between SMTC polls
    "min_update_gap": 15.0,     # Discord rate limit is ~1 update / 15s
    "seek_tolerance": 3.0,      # re-push if timeline drifts more than this
    "clear_on_pause": True,     # False = keep card, show "Paused" w/o timer
    "lookup_artwork": True,     # iTunes Search API (sends title+artist to Apple)
    "storefronts": ("ID", "US", "JP"),  # iTunes Search countries, tried in order
    "show_button": True,        # "Listen on Apple Music" button
    "button_label": "Listen on Apple Music",
    "fallback_image": "apple_music",  # asset key in the dev portal (optional)
    # SMTC doesn't expose audio quality, so this is a fixed label shown on every
    # track. "" disables it. e.g. "Lossless", "Hi-Res Lossless", "Dolby Atmos".
    "quality_label": "Lossless",
    # Synced lyrics from LRCLIB (sends title+artist+duration to lrclib.net).
    # Shown on the 2nd line; artist/quality move to the cover's hover text.
    "show_lyrics": False,
    "lyrics_gap": 6.0,          # min seconds between lyric-only updates (rate limit!)
    "lyrics_offset": 0.5,       # + shows lines earlier, - later
    "reconnect_delay": 5.0,
}


# ── Core ────────────────────────────────────────────────────────────────────
LOG_FILE = os.path.join(os.environ.get("LOCALAPPDATA", "."), "AppleMusicRPC", "log.txt")


def log(*a):
    line = " ".join([time.strftime("%H:%M:%S"), *map(str, a)])
    if sys.stdout is not None:  # None in a --noconsole exe
        print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 200_000:
            os.replace(LOG_FILE, LOG_FILE + ".old")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def split_artist_album(artist: str, album: str) -> tuple[str, str]:
    """Apple Music for Windows often reports 'Artist — Album' in the artist field."""
    for sep in (" — ", " – "):
        if sep in artist:
            a, b = artist.split(sep, 1)
            return a.strip(), (album or b).strip()
    return artist.strip(), album.strip()


def fit(s: str) -> str:
    """Discord wants 2..128 chars for details/state."""
    s = (s or "").strip()[:128]
    return s.ljust(2, "⠀")


async def read_session(mgr, filters):
    """Return a dict for the best matching Apple Music session, or None."""
    best = None
    for s in mgr.get_sessions():
        app = (s.source_app_user_model_id or "").lower()
        if not any(f in app for f in filters):
            continue
        status = s.get_playback_info().playback_status
        if best is None or status == PlayStatus.PLAYING:
            best = (s, status, app)
    if best is None:
        return None
    s, status, app = best
    props = await s.try_get_media_properties_async()
    tl = s.get_timeline_properties()
    artist, album = split_artist_album(props.artist or "", props.album_title or "")
    pos = tl.position.total_seconds()
    end = tl.end_time.total_seconds() - tl.start_time.total_seconds()
    playing = status == PlayStatus.PLAYING
    if playing:  # position is a snapshot taken at last_updated_time
        try:
            pos += (datetime.now(timezone.utc) - tl.last_updated_time).total_seconds()
        except Exception:
            pass
    pos = max(0.0, min(pos, end)) if end > 0 else max(0.0, pos)
    return {
        "app": app, "title": (props.title or "").strip(), "artist": artist,
        "album": album, "playing": playing, "status": str(status),
        "position": pos, "duration": end,
    }


_art_cache: dict[tuple[str, str], tuple[str | None, str | None]] = {}


def _lookup_sync(title: str, artist: str, country: str):
    q = urllib.parse.urlencode(
        {"term": f"{title} {artist}", "entity": "song", "limit": 5, "country": country}
    )
    req = urllib.request.Request(
        f"https://itunes.apple.com/search?{q}", headers={"User-Agent": "am-discord-rpc"}
    )
    with urllib.request.urlopen(req, timeout=6) as r:
        results = json.load(r).get("results", [])
    if not results:
        return None, None
    pick = next(
        (x for x in results if x.get("trackName", "").lower() == title.lower()), results[0]
    )
    art = (pick.get("artworkUrl100") or "").replace("100x100bb", "512x512bb") or None
    return art, pick.get("trackViewUrl")


async def lookup_artwork(title: str, artist: str):
    key = (title.lower(), artist.lower())
    if key not in _art_cache:
        try:
            res = (None, None)
            for cc in CONFIG["storefronts"]:
                res = await asyncio.to_thread(_lookup_sync, title, artist, cc)
                if res[0]:
                    break
            _art_cache[key] = res
        except Exception as e:  # network/parse failure -> no art, don't retry-spam
            log("artwork lookup failed:", e)
            _art_cache[key] = (None, None)
    return _art_cache[key]


_LRC = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
_lyric_cache: dict[tuple[str, str], tuple[list[float], list[str]]] = {}


def parse_lrc(text: str) -> tuple[list[float], list[str]]:
    rows = []
    for raw in text.splitlines():
        stamps = _LRC.findall(raw)
        if stamps:
            words = _LRC.sub("", raw).strip()
            rows += [(int(m) * 60 + float(s), words) for m, s in stamps]
    rows.sort(key=lambda r: r[0])
    return [r[0] for r in rows], [r[1] for r in rows]


def _lyrics_sync(title: str, artist: str, duration: float) -> str:
    def search(t: str) -> list:
        q = urllib.parse.urlencode({"track_name": t, "artist_name": artist})
        req = urllib.request.Request(
            f"https://lrclib.net/api/search?{q}", headers={"User-Agent": "am-discord-rpc"}
        )
        with urllib.request.urlopen(req, timeout=6) as r:
            return [x for x in json.load(r) if x.get("syncedLyrics")]

    clean = re.sub(r"\s*[\(\[].*?[\)\]]", "", title).strip()  # drop "(From ...)" etc.
    for t in dict.fromkeys((title, clean)):
        hits = search(t)
        if hits:
            near = [x for x in hits if abs((x.get("duration") or 0) - duration) <= 3]
            return (near or hits)[0]["syncedLyrics"]
    return ""


async def get_lyrics(tr: dict):
    key = (tr["title"].lower(), tr["artist"].lower())
    if key not in _lyric_cache:
        try:
            text = await asyncio.to_thread(_lyrics_sync, tr["title"], tr["artist"], tr["duration"])
            _lyric_cache[key] = parse_lrc(text)
            log("lyrics:", f"{len(_lyric_cache[key][0])} lines" if text else "not found")
        except Exception as e:
            log("lyrics lookup failed:", e)
            _lyric_cache[key] = ([], [])
    return _lyric_cache[key]


def current_line(lyrics, pos: float) -> str:
    times, texts = lyrics
    i = bisect.bisect_right(times, pos) - 1
    return texts[i] if i >= 0 else ""


# ── Features ────────────────────────────────────────────────────────────────
class Presence:
    """Owns the Discord connection; Unload() is the single teardown path."""

    def __init__(self):
        self.rpc: AioPresence | None = None

    async def ensure(self) -> bool:
        if self.rpc is not None:
            return True
        try:
            rpc = AioPresence(CONFIG["client_id"])
            await rpc.connect()
            self.rpc = rpc
            log("connected to Discord")
            return True
        except Exception as e:  # Discord closed / bad client id
            log("discord not reachable:", type(e).__name__, e)
            return False

    def drop(self):
        rpc, self.rpc = self.rpc, None
        if rpc is not None:
            try:
                rpc.close()
            except Exception:
                pass

    async def push(self, tr: dict, art: str | None, url: str | None):
        lyric = tr.get("lyric") or ""
        meta = " · ".join(filter(None, (tr["artist"] or "Unknown artist", CONFIG["quality_label"])))
        if lyric:  # lyric on line 2, artist/album/quality on cover hover
            who = f"{tr['artist']} — {tr['album']}" if tr["album"] else tr["artist"]
            state = f"♪ {lyric}"
            hover = " · ".join(filter(None, (who, CONFIG["quality_label"])))
        else:
            state, hover = meta, tr["album"] or tr["title"]
        kw = dict(
            activity_type=ActivityType.LISTENING,
            details=fit(tr["title"]),
            state=fit(state),
            large_image=art or CONFIG["fallback_image"],
            large_text=fit(hover),
        )
        if tr["playing"] and tr["duration"] > 0:
            start = time.time() - tr["position"]
            kw["start"] = int(start)
            kw["end"] = int(start + tr["duration"])
        elif not tr["playing"]:
            kw["large_text"] = fit("Paused")
        if CONFIG["show_button"] and url:
            kw["buttons"] = [{"label": CONFIG["button_label"], "url": url}]
        await self.rpc.update(**kw)

    async def clear(self):
        if self.rpc is not None:
            await self.rpc.clear()

    async def Unload(self):
        try:
            await self.clear()
        except Exception:
            pass
        self.drop()


async def loop(pres: Presence):
    mgr = await MediaManager.request_async()
    filters = tuple(f.lower() for f in CONFIG["source_filter"])
    shown_key = None        # what Discord currently shows (None = cleared)
    shown_start = 0.0       # implied start timestamp of that card
    shown_lyric = ""        # lyric line currently on the card
    last_push = 0.0

    while True:
        await asyncio.sleep(CONFIG["poll_interval"])
        try:
            tr = await read_session(mgr, filters)
        except Exception as e:
            log("smtc read failed:", e)
            continue

        want_clear = tr is None or not tr["title"] or (
            not tr["playing"] and CONFIG["clear_on_pause"]
        )
        key = None if want_clear else (tr["title"], tr["artist"], tr["album"], tr["playing"])
        start = 0.0 if want_clear or not tr["playing"] else time.time() - tr["position"]

        lyric = ""
        if key is not None and tr["playing"] and CONFIG["show_lyrics"]:
            lyric = current_line(await get_lyrics(tr), tr["position"] + CONFIG["lyrics_offset"])
        if tr is not None:
            tr["lyric"] = lyric

        changed = key != shown_key
        drifted = (
            key is not None and tr["playing"]
            and abs(start - shown_start) > CONFIG["seek_tolerance"]
        )
        lyric_changed = key is not None and lyric != shown_lyric
        if not (changed or drifted or lyric_changed):
            continue
        gap = CONFIG["min_update_gap"] if (changed or drifted) else CONFIG["lyrics_gap"]
        if time.time() - last_push < gap:
            continue
        if not await pres.ensure():
            await asyncio.sleep(CONFIG["reconnect_delay"])
            continue

        try:
            if key is None:
                await pres.clear()
                log("cleared")
            else:
                art, url = (None, None)
                if CONFIG["lookup_artwork"]:
                    art, url = await lookup_artwork(tr["title"], tr["artist"])
                await pres.push(tr, art, url)
                log("now", "playing" if tr["playing"] else "paused", "->",
                    tr["title"], "-", tr["artist"])
            shown_key, shown_start, shown_lyric, last_push = key, start, lyric, time.time()
        except Exception as e:  # pipe closed, rate-limited, etc.
            log("update failed:", type(e).__name__, e)
            pres.drop()  # force reconnect next tick


# ── UI / Cleanup ────────────────────────────────────────────────────────────
async def probe():
    mgr = await MediaManager.request_async()
    sessions = list(mgr.get_sessions())
    if not sessions:
        print("no media sessions - start playing something in Apple Music")
    for s in sessions:
        props = await s.try_get_media_properties_async()
        tl = s.get_timeline_properties()
        print({
            "app": s.source_app_user_model_id, "title": props.title,
            "artist": props.artist, "album": props.album_title,
            "status": str(s.get_playback_info().playback_status),
            "pos": tl.position.total_seconds(), "end": tl.end_time.total_seconds(),
            "updated": str(tl.last_updated_time),
        })


async def main():
    if "--probe" in sys.argv:
        return await probe()
    if CONFIG["client_id"].startswith("YOUR_"):
        sys.exit("Set DISCORD_CLIENT_ID (env var) or CONFIG['client_id'] first.")
    if single_instance_taken():
        log("already running, exiting")
        return
    pres = Presence()
    tray = start_tray(asyncio.get_running_loop(), asyncio.current_task())
    try:
        await loop(pres)
    finally:
        await pres.Unload()
        if tray is not None:
            tray.stop()
        log("unloaded")


def single_instance_taken() -> bool:
    import ctypes
    global _mutex
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\AppleMusicDiscordRPC")
    return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def start_tray(loop_, task):
    """System tray icon with a Quit item (optional: needs pystray + Pillow)."""
    try:
        import pystray
        from PIL import Image, ImageDraw
    except Exception:
        return None
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill=(250, 45, 72, 255))
    d.ellipse((16, 38, 32, 52), fill="white")           # note head
    d.ellipse((34, 32, 50, 46), fill="white")
    d.rectangle((28, 16, 32, 46), fill="white")         # stems
    d.rectangle((46, 12, 50, 40), fill="white")
    d.polygon([(28, 16), (50, 12), (50, 20), (28, 24)], fill="white")  # beam
    for base in (getattr(sys, "_MEIPASS", ""), os.path.dirname(os.path.abspath(__file__))):
        try:  # prefer the real icon.ico (same as the exe icon); keep drawn one as fallback
            img = Image.open(os.path.join(base, "icon.ico")).convert("RGBA")
            break
        except Exception:
            pass
    icon = pystray.Icon(
        "AppleMusicRPC", img, "Apple Music → Discord",
        menu=pystray.Menu(pystray.MenuItem(
            "Quit", lambda *_: loop_.call_soon_threadsafe(task.cancel))),
    )
    icon.run_detached()
    return icon


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
