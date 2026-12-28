"""YouTube / SoundCloud / Mixcloud links: read the tracks of a mix, playlist or single song.

LinkReader.read() finds a tracklist on the page and in public databases; LinkReader.identify()
listens to the audio instead. Both use mixgrab's detection code (slsk_reborn/mixgrab), imported on
first use because yt-dlp and shazamio are slow to load.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shutil
import threading
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from .tracklist import VERSION_WORDS, Track, norm

log = logging.getLogger("slsk_reborn")

HOSTS = ("youtube.com", "youtu.be", "soundcloud.com", "mixcloud.com")
LONG = 15 * 60          # a playlist entry this long is a mix, and a shorter upload with no tracklist is a song
MAX_ENTRIES = 500       # playlist entries read from one link
SC_BATCH = 50           # SoundCloud track ids per request
TAG_RE = re.compile(r"\s*\[([^\]]*)\]|\s*\((re-?master[^)]*)\)", re.I)
UNNAMED = {"id", "unknown", "?", "??", "???", "tba", "unreleased"}


class LinkError(Exception):
    """Reading or identifying failed; the message is meant for the user."""


@dataclass(eq=False)
class Found:
    """One track of a link."""
    artist: str
    title: str
    start: Optional[int] = None   # seconds into the mix
    length: Optional[int] = None
    source: str = ""              # "listed", "playlist", "audio"
    url: str = ""                 # playlist entries: the entry's own page
    is_mix: bool = False          # a long playlist entry: open it as a link of its own
    sure: bool = True             # False: heard only once, or "Artist - ID"
    index: int = 0

    def __post_init__(self) -> None:
        bare = re.sub(r"\s*[\[(][^\])]*[\])]", "", self.title).strip().lower()
        if bare in UNNAMED:
            self.sure = False
        self.on = self.sure and not self.is_mix

    @property
    def label(self) -> str:
        return f"{self.artist} - {self.title}"

    @property
    def track(self) -> Track:
        """For searching: without "[RECORD LABEL]" and "(Remastered)", which file names rarely carry."""
        def keep(m: re.Match) -> str:
            words = set(norm(m[1] or "").split())
            return m[0] if words & (VERSION_WORDS | {"mix", "version"}) else ""
        return Track(self.index, self.artist, TAG_RE.sub(keep, self.title).strip() or self.title, self.start)


@dataclass
class Mix:
    url: str
    title: str
    found_in: str = ""
    tracks: list[Found] = field(default_factory=list)
    duration: Optional[int] = None
    incomplete: bool = False      # no tracklist, or one with gaps: worth identifying from the audio
    playlist: bool = False
    note: str = ""


def as_link(text: str) -> Optional[str]:
    """The URL if text is a link this app can read, else None."""
    text = text.strip()
    if not text or re.search(r"\s", text):
        return None
    parts = urlsplit(text if "://" in text else "https://" + text)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not any(host == h or host.endswith("." + h) for h in HOSTS):
        return None
    if not parts.path.strip("/"):
        return None
    q = parse_qs(parts.query)
    if "v" in q and q.get("list", [""])[0].startswith("RD"):
        # YouTube's endless auto-generated "Mix" next to a video: the video itself is what was meant
        rest = {k: v for k, v in q.items() if k not in ("list", "start_radio", "index")}
        parts = parts._replace(query=urlencode(rest, doseq=True))
    return urlunsplit(parts._replace(scheme="https"))


def other_url(text: str) -> bool:
    """A web address as_link() doesn't support (so it isn't sent to the network as a search)."""
    return bool(re.match(r"https?://\S+$", text.strip(), re.I))


async def in_thread(fn: Callable, *args):
    """asyncio.to_thread on a daemon thread, so a slow site never keeps the app from quitting."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    def finish(result, error) -> None:
        if fut.done():
            return
        if error is not None:
            fut.set_exception(error)
        else:
            fut.set_result(result)

    def run() -> None:
        result, error = None, None
        try:
            result = fn(*args)
        except Exception as e:
            error = e
        except SystemExit as e:      # mixgrab's "ffmpeg not found"
            error = LinkError(str(e))
        try:
            loop.call_soon_threadsafe(finish, result, error)
        except RuntimeError:
            pass                     # the app has quit

    threading.Thread(target=run, name="link", daemon=True).start()
    return await fut


class _YdlLog:
    """Keeps yt-dlp off the terminal; its errors also arrive as exceptions."""
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m, **k): log.debug("yt-dlp: %s", m)
    def error(self, m): log.debug("yt-dlp: %s", m)


class LinkReader:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.mixgrab_home = Path(os.environ.get("MIXGRAB_HOME", Path.home() / ".mixgrab"))
        self._conf: Optional[dict] = None

    # ------------------------------------------------------------------ setup
    def _setup(self) -> dict:
        """Point yt-dlp at saved cookies; read recognizer keys. Both are shared with mixgrab if installed."""
        from .mixgrab import tracklist as mg
        try:
            conf = tomllib.loads((self.mixgrab_home / "config.toml").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            conf = {}
        yt = conf.get("youtube") if isinstance(conf.get("youtube"), dict) else {}
        files = [self.data_dir / "youtube-cookies.txt"]
        if yt.get("cookies"):
            files.append(Path(str(yt["cookies"])).expanduser())
        files.append(self.mixgrab_home / "youtube-cookies.txt")
        cookies = next((str(f) for f in files if f.is_file()), None)
        mg.use_cookies(file=cookies, browser=None if cookies else yt.get("cookies_from_browser"))
        mg.YDL_EXTRA["logger"] = _YdlLog()
        self._conf = conf
        return conf

    def explain(self, e: BaseException) -> str:
        """A yt-dlp error as something the user can act on."""
        s = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()
        low = s.lower()
        if ("confirm you" in low and "bot" in low) or "failed to extract any player response" in low:
            return ("YouTube refused, as it does for some networks and VPNs. Export your YouTube cookies to "
                    f"{self.data_dir / 'youtube-cookies.txt'} and press r.")
        if "getaddrinfo" in low or "name resolution" in low or "nodename nor servname" in low:
            return "No internet connection, or the site's address couldn't be looked up."
        if "private" in low:
            return "This link is private."
        if "404" in low or "unavailable" in low or "not found" in low:
            return "Nothing there: the link is wrong, or it was removed."
        if "requested format is not available" in low or "only images are available" in low:
            return "YouTube gave no audio. It needs Deno (deno.com) or Node.js installed."
        first = s.splitlines()[0] if s else type(e).__name__
        return re.sub(r"^\[[^\]]+\]\s*(?:[\w-]+:\s*)?", "", first)[:160]

    # ------------------------------------------------------------------ reading
    async def read(self, url: str, say: Callable[[str], None] = lambda m: None) -> Mix:
        """Everything the page (and the tracklist databases) say about the link's tracks."""
        loop = asyncio.get_running_loop()

        def tell(m: str) -> None:
            try:
                loop.call_soon_threadsafe(say, m)
            except RuntimeError:
                pass

        try:
            return await in_thread(self._read, url, tell)
        except LinkError:
            raise
        except Exception as e:
            log.debug("reading a link failed", exc_info=True)
            raise LinkError(self.explain(e)) from e

    def _read(self, url: str, say: Callable[[str], None]) -> Mix:
        self._setup()
        from .mixgrab import tracklist as mg
        with mg._ydl({"extract_flat": "in_playlist", "playlistend": MAX_ENTRIES}) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                raise LinkError("Couldn't read anything from that link.")
            if info.get("_type") == "playlist":
                info["entries"] = [e for e in info.get("entries") or [] if isinstance(e, dict)]
                say("Reading the playlist…")
                _name_soundcloud(ydl, info["entries"])
                return playlist_mix(url, info)

        total = info.get("duration")
        if info.get("extractor_key") == "Youtube" and not total:
            if info.get("live_status") in ("is_live", "is_upcoming"):
                raise LinkError("This is a live stream that hasn't ended yet.")
            if not info.get("description"):      # a refused request still gives the page's title
                raise LinkError(self.explain(Exception("failed to extract any player response")))
        if total and total < LONG and (song := single_song(info)):
            return Mix(url, info.get("title") or url, "the upload itself", [song], int(total))

        tl = None
        if info.get("extractor_key") == "Mixcloud":
            try:
                tl = mg._from_mixcloud(info)
            except Exception:
                log.debug("Mixcloud tracklist failed", exc_info=True)
        if tl is None:
            try:
                say("Reading the description and comments…")
                tl = mg._from_youtube(url, info, lambda m: None)
            except Exception as e:   # the comments wouldn't load; the databases and the audio are left
                log.debug("reading comments failed: %s", e)
                tl = mg.Tracklist(info.get("title") or url, "nothing found", [], total)
        if tl.looks_incomplete():
            from .mixgrab.lookup import lookup
            better = lookup(info, lambda m: say(m.replace("...", "…")))
            if better and (len(better.tracks) > len(tl.tracks)
                           or (getattr(better, "verified", False) and len(better.tracks) >= 0.6 * len(tl.tracks))
                           or (len(better.tracks) == len(tl.tracks) and better.unknown < tl.unknown)):
                tl = better
        own = norm(info.get("title") or "")     # descriptions often open with the mix's own title
        mix = Mix(url, info.get("title") or url, tl.found_in,
                  [Found(t.artist, t.title, t.start, t.length, "listed") for t in tl.tracks
                   if norm(t.label) != own],
                  int(total) if total else None, tl.looks_incomplete())
        return number(mix)

    # ------------------------------------------------------------------ listening
    async def identify(self, mix: Mix, on_audio: Callable[[int, int], None], on_clips: Callable[..., None],
                       on_found: Callable[[], None]) -> bool:
        """Fingerprint clips of the audio (Shazam) and add the songs to mix.tracks as they are recognised.
        False when Shazam didn't answer for all of it; running it again carries on."""
        loop = asyncio.get_running_loop()
        if self._conf is None:
            await in_thread(self._setup)
        mg = await in_thread(_import_identify)
        if not mg.find_ffmpeg(required=False):
            import sys
            hint = mg.FFMPEG_HINT.get(sys.platform, "sudo apt install ffmpeg")
            raise LinkError(f"Listening to the audio needs ffmpeg: {hint}")
        if not mix.duration:
            raise LinkError("Can't tell how long this is, so the audio can't be sampled.")
        ic = self._conf.get("identify") if isinstance(self._conf.get("identify"), dict) else {}
        root = self.data_dir / "mix-audio"
        work = root / hashlib.sha256(mix.url.encode()).hexdigest()[:16]
        stop = threading.Event()

        def progress(done: int, total: int) -> None:
            if stop.is_set():
                raise RuntimeError("stopped")
            try:
                loop.call_soon_threadsafe(on_audio, done, total)
            except RuntimeError:
                pass

        def download() -> str:
            _drop_audio(root, older_than=86400)      # left behind when the app was closed half-way
            try:
                return mg.download_audio(mix.url, str(work), progress)
            finally:
                if stop.is_set():
                    _drop_audio(work)

        heard: dict[str, list] = {}
        asked = 0

        def clips(done: int, total: int, matches: int, wait: int = 0) -> None:
            nonlocal asked
            asked = total
            on_clips(done, total, matches, wait)

        def add(artist: str, title: str, at: int, sure: bool = True) -> None:
            f = Found(artist, title, at, None, "audio", sure=sure)
            if not any(mg.same_song(f, t) for t in mix.tracks):
                mix.tracks = mg.merge(mix.tracks, [f])

        def on_hit(h) -> None:
            hs = heard.setdefault(h.key, [])
            hs.append(h)
            if len(hs) == 2:                         # one match can be a fluke, two rarely are
                add(h.artist, h.title, min(x.at for x in hs))
                on_found()

        try:
            audio = await in_thread(download)
            _, complete = await mg.scan(
                audio, mix.duration, 90, progress=clips, fallbacks=mg.recognizers(ic),
                cache=str(work / "clips.json"), skip=mg.listed_spans([t for t in mix.tracks if t.sure]),
                on_hit=on_hit)
            # scan() passes over clips that failed; clips.json has only the ones that were answered
            answered = len(mg._load_cache(str(work / "clips.json")))
            if asked and not answered:
                raise LinkError("Shazam couldn't be reached.")
            complete = complete and answered >= 0.8 * asked
            for hs in heard.values():
                if len(hs) == 1:
                    add(hs[0].artist, hs[0].title, hs[0].at, sure=False)
            number(mix)
            on_found()
            if complete:
                shutil.rmtree(work, ignore_errors=True)
                mix.incomplete = False
            return complete
        except LinkError:
            raise
        except Exception as e:
            log.debug("identifying a link failed", exc_info=True)
            raise LinkError(self.explain(e)) from e
        finally:
            stop.set()
            _drop_audio(work)                        # the answers in clips.json stay, for carrying on


def _import_identify():
    from .mixgrab import identify
    return identify


def _drop_audio(folder: Path, older_than: float = 0) -> None:
    """Delete downloaded mix audio at or one level below folder."""
    for pattern in ("mixaudio.*", "*/mixaudio.*"):
        for f in folder.glob(pattern):
            try:
                if not older_than or time.time() - f.stat().st_mtime > older_than:
                    f.unlink()
            except OSError:
                pass


def number(mix: Mix) -> Mix:
    for i, t in enumerate(mix.tracks, 1):
        t.index = i
    return mix


# ---------------------------------------------------------------------- pages

def _artist_title(title: str, by: str, artist: str = "") -> Optional[tuple[str, str]]:
    """Artist and title of one upload, from its title, the credited artist and who uploaded it."""
    from .mixgrab.tracklist import VIDEO_JUNK_RE, parse_line
    clean = VIDEO_JUNK_RE.sub("", title or "").strip()
    if not clean:
        return None
    if by.endswith(" - Topic"):          # YouTube Music's own channels: the title is only the title
        return by[:-len(" - Topic")], clean
    if (p := parse_line(title)):
        return p[0], p[1]
    who = artist or by
    return (who, clean) if who else None


def single_song(info: dict) -> Optional[Found]:
    """A short upload as one song; None when it has a timed tracklist of its own."""
    from .mixgrab.tracklist import _good, parse_block
    for text in ("\n".join(f"0:00 {c.get('title') or ''}" for c in info.get("chapters") or []),
                 info.get("description") or ""):
        if _good([t for t in parse_block(text) if t.start is not None]):
            return None
    credited = info.get("artist") or ", ".join(info.get("artists") or [])
    if info.get("track") and credited:
        named = (credited, info["track"])
    else:
        named = _artist_title(info.get("title") or "", info.get("channel") or info.get("uploader") or "", credited)
    return Found(*named, None, int(info["duration"]), "listed", index=1) if named else None


def playlist_mix(url: str, info: dict) -> Mix:
    mix = Mix(url, info.get("title") or url, "the playlist", playlist=True)
    skipped = 0
    for e in info["entries"]:
        named = _artist_title(e.get("title") or "", e.get("channel") or e.get("uploader") or "", e.get("artist") or "")
        if named is None:                # deleted and private entries have no name
            skipped += 1
            continue
        length = int(e["duration"]) if e.get("duration") else None
        long = bool(length and length >= LONG)
        if long:                         # a mix: its own title says more than a guessed artist
            named = (e.get("channel") or e.get("uploader") or named[0], e["title"])
        mix.tracks.append(Found(*named, None, length, "playlist", e.get("url") or "", is_mix=long))
    notes = []
    if skipped:
        notes.append(f"{skipped} deleted or private left out")
    if len(info["entries"]) >= MAX_ENTRIES:
        notes.append(f"only the first {MAX_ENTRIES} were read")
    mix.note = ", ".join(notes)
    return number(mix)


def _name_soundcloud(ydl, entries: list[dict]) -> None:
    """SoundCloud lists a set's tracks by id only; ask its API for the names, many at a time."""
    bare = {str(e.get("id")): e for e in entries
            if e.get("ie_key") == "Soundcloud" and e.get("id") and not (e.get("title") and e.get("uploader"))}
    if not bare:
        return
    ie = ydl.get_info_extractor("SoundcloudSet")
    ids = list(bare)
    for i in range(0, len(ids), SC_BATCH):
        found = ie._call_api(ie._API_V2_BASE + "tracks", None, "tracks",
                             query={"ids": ",".join(ids[i:i + SC_BATCH])}, headers=ie._HEADERS)
        for t in found or []:
            if (e := bare.get(str(t.get("id")))) is None:
                continue
            e["title"] = t.get("title")
            e["uploader"] = (t.get("user") or {}).get("username")
            e["artist"] = (t.get("publisher_metadata") or {}).get("artist")
            e["duration"] = (t.get("full_duration") or t.get("duration") or 0) / 1000
            e["url"] = t.get("permalink_url") or e.get("url")
