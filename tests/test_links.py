"""YouTube / SoundCloud links: recognising them, reading tracks, identifying audio, the ♪ tab (no network)."""
import asyncio

import pytest

from slsk_reborn.app import SlskApp
from slsk_reborn.config import Config
from slsk_reborn.mixgrab import identify as mg_identify
from slsk_reborn.mixgrab import lookup as mg_lookup
from slsk_reborn.mixgrab import tracklist as mg
from slsk_reborn.mixlink import Found, LinkError, LinkReader, Mix, as_link, other_url
from slsk_reborn.panes.mix import MixView
from slsk_reborn.panes.search import ResultsView
from slsk_reborn.panes.tracklist import TracklistView
from slsk_reborn.tracklist import queries_for


def test_as_link():
    assert as_link(" youtube.com/watch?v=abc ") == "https://youtube.com/watch?v=abc"
    assert as_link("https://youtu.be/abc?t=5") == "https://youtu.be/abc?t=5"
    assert as_link("https://m.soundcloud.com/a/sets/b") == "https://m.soundcloud.com/a/sets/b"
    # the auto-generated Mix beside a video means the video; a real playlist stays one
    assert as_link("https://www.youtube.com/watch?v=abc&list=RDabc&start_radio=1") == \
        "https://www.youtube.com/watch?v=abc"
    assert as_link("https://www.youtube.com/watch?v=abc&list=PL1").endswith("v=abc&list=PL1")
    for text in ("burial archangel", "youtube.com", "https://example.com/x", "notyoutube.com/watch?v=a",
                 "youtube.com.evil.net/x", "soundcloud", "ftp://youtube.com/x", ""):
        assert as_link(text) is None, text
    assert other_url("https://example.com/x") and not other_url("burial archangel")


def test_search_terms_leave_out_label_and_remaster_tags():
    q = lambda title: queries_for(Found("Hot Since 82", title).track)[0]
    assert q("Good Love [KNEE DEEP IN SOUND]") == "hot since 82 good love"
    assert q("World On Fire (Re-Mastered)") == "hot since 82 world on fire"
    assert q("Burning [Bicep Remix]") == "hot since 82 burning bicep remix"


class FakeIE:
    _API_V2_BASE, _HEADERS = "https://api/", {}

    def __init__(self, tracks):
        self.tracks, self.calls = tracks, []

    def _call_api(self, url, *a, query, **k):
        ids = query["ids"].split(",")
        self.calls.append(len(ids))
        return [t for t in self.tracks if str(t["id"]) in ids]


class FakeYdl:
    def __init__(self, info, ie=None):
        self.info, self.ie = info, ie

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def extract_info(self, url, download):
        if isinstance(self.info, Exception):
            raise self.info
        return self.info

    def get_info_extractor(self, name):
        return self.ie


@pytest.fixture
def read(tmp_path, monkeypatch):
    monkeypatch.setenv("MIXGRAB_HOME", str(tmp_path / "none"))
    monkeypatch.setattr(mg_lookup, "lookup", lambda info, log: None)

    async def run(info, ie=None):
        monkeypatch.setattr(mg, "_ydl", lambda opts: FakeYdl(info, ie))
        return await LinkReader(tmp_path).read("https://youtu.be/x")
    return run


async def test_youtube_playlist(read):
    mix = await read({"_type": "playlist", "title": "Faves", "entries": [
        {"title": "Burial - Archangel (Official Video)", "channel": "Hyperdub", "duration": 240, "url": "u1"},
        {"title": "Bohemian Rhapsody - Remastered 2011", "channel": "Queen - Topic", "duration": 355, "url": "u2"},
        {"title": "[Deleted video]", "channel": None, "duration": None, "url": "u3"},
        {"title": "Dub Techno - Two Hours", "channel": "Some DJ", "duration": 7200, "url": "u4"}, None]})
    assert [t.label for t in mix.tracks] == ["Burial - Archangel", "Queen - Bohemian Rhapsody - Remastered 2011",
                                             "Some DJ - Dub Techno - Two Hours"]
    assert [(t.on, t.is_mix) for t in mix.tracks] == [(True, False), (True, False), (False, True)]
    assert mix.tracks[2].url == "u4" and "1 deleted" in mix.note and not mix.incomplete


async def test_soundcloud_set_names_are_fetched_in_batches(read):
    tracks = [{"id": i, "title": f"Song {i}", "user": {"username": "dj"}, "duration": 200_000,
               "publisher_metadata": {"artist": "Real Artist"} if i == 0 else None} for i in range(60)]
    ie = FakeIE(tracks)
    mix = await read({"_type": "playlist", "title": "Set", "entries": [
        {"id": str(i), "ie_key": "Soundcloud", "url": "x"} for i in range(60)]}, ie)
    assert ie.calls == [50, 10]
    assert len(mix.tracks) == 60
    assert mix.tracks[0].label == "Real Artist - Song 0" and mix.tracks[1].label == "dj - Song 1"


async def test_mix_with_a_tracklist_and_one_without(read):
    text = "Some DJ - Live 2026\n0:00 Burial - Archangel [HYPERDUB]\n5:00 Aphex Twin - Xtal\n9:00 ID - ID\n"
    info = {"title": "Some DJ - Live 2026", "duration": 1000, "description": text}
    mix = await read(info)
    assert [(t.label, t.start) for t in mix.tracks] == [("Burial - Archangel [HYPERDUB]", 0),
                                                        ("Aphex Twin - Xtal", 300)]
    assert mix.incomplete  # it lists an ID
    empty = await read({"title": "Live", "duration": 3600, "description": "enjoy"})
    assert empty.tracks == [] and empty.incomplete


async def test_single_song(read):
    mix = await read({"title": "Burial - Archangel (Official Audio)", "channel": "Hyperdub", "duration": 240,
                      "description": "More music:\nKode9 - Black Sun\nZomby - Tarantula\nIkonika - Idiot"})
    assert [t.label for t in mix.tracks] == ["Burial - Archangel"] and not mix.incomplete


async def test_errors_say_what_to_do(read):
    with pytest.raises(LinkError, match="youtube-cookies.txt"):
        await read(Exception("ERROR: [youtube] x: Sign in to confirm you're not a bot"))
    with pytest.raises(LinkError, match="youtube-cookies.txt"):  # refused: only the title came through
        await read({"extractor_key": "Youtube", "title": "Some Mix", "description": ""})
    with pytest.raises(LinkError, match="removed"):
        await read(Exception("ERROR: [soundcloud] x: Unable to download JSON metadata: HTTP Error 404: Not Found"))


@pytest.fixture
def listening(tmp_path, monkeypatch):
    """A LinkReader whose audio download and Shazam answers are faked."""
    monkeypatch.setenv("MIXGRAB_HOME", str(tmp_path / "none"))
    monkeypatch.setattr(mg_identify, "find_ffmpeg", lambda required=True: "ffmpeg")

    def download(url, work, progress):
        import os
        os.makedirs(work, exist_ok=True)
        with open(os.path.join(work, "mixaudio.m4a"), "wb") as f:
            f.write(b"x")
        progress(1, 1)
        return f.name
    monkeypatch.setattr(mg_identify, "download_audio", download)
    return LinkReader(tmp_path)


async def test_identify_adds_songs_heard_twice(listening, tmp_path, monkeypatch):
    async def scan(audio, duration, step, on_hit, **k):
        for at, a, t in ((400, "Daft Punk", "Digital Love"), (490, "Daft Punk", "Digital Love"),
                         (10, "Burial", "Archangel"), (100, "Burial", "Archangel"), (700, "Fluke", "Atom Bomb")):
            on_hit(mg_identify.Hit(at, a, t))
        return [], True
    monkeypatch.setattr(mg_identify, "scan", scan)
    mix = Mix("https://youtu.be/x", "Live", tracks=[Found("Burial", "Archangel", 0, source="listed")],
              duration=900, incomplete=True)
    seen = []
    assert await listening.identify(mix, lambda *a: None, lambda *a: None, lambda: seen.append(len(mix.tracks)))
    assert [(t.index, t.label, t.on) for t in mix.tracks] == [
        (1, "Burial - Archangel", True), (2, "Daft Punk - Digital Love", True), (3, "Fluke - Atom Bomb", False)]
    assert seen[0] == 2 and not mix.incomplete                 # shown while the scan was still going
    assert not list((tmp_path / "mix-audio").iterdir())


async def test_identify_stopped_half_way_deletes_the_audio(listening, tmp_path, monkeypatch):
    started = asyncio.Event()

    async def scan(audio, *a, **k):
        started.set()
        await asyncio.sleep(60)
    monkeypatch.setattr(mg_identify, "scan", scan)
    mix = Mix("https://youtu.be/x", "Live", duration=900, incomplete=True)
    job = asyncio.create_task(listening.identify(mix, lambda *a: None, lambda *a: None, lambda: None))
    await asyncio.wait_for(started.wait(), 10)
    assert list((tmp_path / "mix-audio").glob("*/mixaudio.*"))
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert not list((tmp_path / "mix-audio").glob("*/mixaudio.*"))


async def test_identify_says_when_shazam_is_unreachable(listening, monkeypatch):
    async def scan(audio, duration, step, progress, **k):
        progress(10, 10, 0)
        return [], True                                        # what mixgrab returns when every request failed
    monkeypatch.setattr(mg_identify, "scan", scan)
    mix = Mix("https://youtu.be/x", "Live", duration=900, incomplete=True)
    with pytest.raises(LinkError, match="couldn't be reached"):
        await listening.identify(mix, lambda *a: None, lambda *a: None, lambda: None)
    assert mix.incomplete


async def test_identify_without_ffmpeg(listening, monkeypatch):
    monkeypatch.setattr(mg_identify, "find_ffmpeg", lambda required=True: None)
    with pytest.raises(LinkError, match="needs ffmpeg"):
        await listening.identify(Mix("u", "t", duration=900), None, None, None)


# ------------------------------------------------------------------------------ the ♪ tab

@pytest.fixture
def cfg(tmp_path):
    return Config(path=tmp_path / "config.toml", username="tester", password="x", download_dir=str(tmp_path / "dl"))


async def _wait(pilot, cond, timeout=10.0):
    for _ in range(int(timeout / 0.1)):
        if cond():
            return
        await pilot.pause(0.1)
    raise AssertionError("condition not met in time")


async def _open(app, pilot, url) -> MixView:
    await _wait(pilot, lambda: app.engine.connected)
    n = len(app.query(MixView))
    box = app.query_one("#search-input")
    box.focus()
    box.value = url
    await pilot.press("enter")
    await _wait(pilot, lambda: len(app.query(MixView)) > n)
    view = app.query(MixView).last()
    await _wait(pilot, lambda: view.mix is not None and not view.busy)
    return view


async def test_mix_tab_identifies_searches_and_downloads(cfg, monkeypatch):
    import slsk_reborn.panes.tracklist as tl
    monkeypatch.setattr(tl, "SEARCH_WAIT", 1.0)
    app = SlskApp(cfg, demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        view = await _open(app, pilot, "https://soundcloud.com/demo/mix")
        assert not app.query(ResultsView)                       # the link itself was not searched
        assert [t.on for t in view.tracks] == [True, True, False, True, False, True]
        assert view.table.row_count == 6
        view.table.focus()
        view.table.move_cursor(row=1)
        await pilot.press("space")                              # untick Xtal
        assert not view.tracks[1].on
        await pilot.press("d")
        await _wait(pilot, lambda: app.query(TracklistView))
        rows = app.query_one(TracklistView).rows
        assert [r.track.title for r in rows] == ["Archangel", "Angel", "Digital Love"]
        await _wait(pilot, lambda: all(r.hit for r in rows), 30)

        await _open_again(app, pilot, view)
        view.table.move_cursor(row=0)
        await pilot.press("enter")
        await _wait(pilot, lambda: app.query(ResultsView))
        assert app.query_one(ResultsView).query_text == "burial archangel"


async def _open_again(app, pilot, view):
    """The same link goes back to its open tab."""
    tabs = app.query_one("#search-tabs")
    box = app.query_one("#search-input")
    box.focus()
    box.value = view.url
    await pilot.press("enter")
    await _wait(pilot, lambda: tabs.active == view.parent.id and app.focused is view.table)
    assert len(app.query(MixView)) == 1


async def test_playlist_tab_opens_the_mixes_in_it(cfg):
    app = SlskApp(cfg, demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        view = await _open(app, pilot, "youtube.com/playlist?list=PL1")
        assert [t.on for t in view.tracks] == [True, True, False]
        await pilot.press("a")
        assert not any(t.on for t in view.tracks)
        await pilot.press("a")
        assert [t.on for t in view.tracks] == [True, True, False]
        view.table.move_cursor(row=2)
        await pilot.press("enter")
        await _wait(pilot, lambda: len(app.query(MixView)) == 2)
        await pilot.press("ctrl+w")
        await _wait(pilot, lambda: len(app.query(MixView)) == 1)


async def test_failed_link_and_stop(cfg):
    app = SlskApp(cfg, demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await _wait(pilot, lambda: app.engine.connected)
        good = app.links.read

        async def broken(url, say):
            raise LinkError("This link is private.")
        app.links.read = broken
        box = app.query_one("#search-input")
        box.value = "https://youtu.be/x"
        await pilot.press("enter")
        await _wait(pilot, lambda: app.query(MixView) and app.query_one(MixView).problem)
        view = app.query_one(MixView)
        assert "private" in str(view.query_one(".mix-summary").render())

        async def forever(*a):
            await asyncio.sleep(60)
        app.links.read, app.links.identify = good, forever
        await pilot.press("r")
        await _wait(pilot, lambda: view.mix and "audio" in view.busy)
        await pilot.press("x")
        await _wait(pilot, lambda: not view.busy)
        assert view.problem.startswith("Stopped") and view.table.row_count == 4

        box.focus()
        box.value = "https://example.com/x"
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert box.value and not app.query(ResultsView)


async def test_brackets_in_titles_are_text_not_markup(cfg):
    app = SlskApp(cfg, demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await _wait(pilot, lambda: app.engine.connected)

        async def read(url, say):
            return Mix(url, "[/x] [LIVE]", "description", [Found("Burial", "Archangel [/x] [VIP Mix]")])
        app.links.read = read
        view = await _open(app, pilot, "https://youtu.be/x")
        tabs = app.query_one("#search-tabs")
        assert tabs.get_tab(view.parent.id).label.plain == "♪ [/x] [LIVE] (1)"
        await pilot.press("d")
        await _wait(pilot, lambda: app.query(TracklistView))
        cell = app.query_one(TracklistView).query_one("DataTable").get_row_at(0)[1]
        assert cell.plain == "Burial - Archangel [VIP Mix]"


async def test_long_lists_wait_for_the_search_limit(cfg, monkeypatch):
    import slsk_reborn.panes.tracklist as tl
    monkeypatch.setattr(tl, "SEARCH_WAIT", 0.5)
    monkeypatch.setattr(tl, "PACE", tl.Pace(limit=2, window=60))
    app = SlskApp(cfg, demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await _wait(pilot, lambda: app.engine.connected)
        sent = []
        search = app.engine.search

        async def counted(q):
            sent.append(q)
            return await search(q)
        app.engine.search = counted
        app.query_one("SearchPane").open_tracklist([tl.Track(i, "Nobody", f"Song {i}") for i in range(1, 6)], True, "x")
        await _wait(pilot, lambda: app.query(TracklistView))
        view = app.query_one(TracklistView)
        await _wait(pilot, lambda: any(r.note == "limit" for r in view.rows))
        await pilot.pause(1.0)
        assert len(sent) == 2
        view.action_stop()                                      # stops the waiting rows too
        await pilot.pause(0.3)
        assert all(r.state in ("skipped", "not found") for r in view.rows) and len(sent) == 2
