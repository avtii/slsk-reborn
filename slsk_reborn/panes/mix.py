"""An opened YouTube / SoundCloud / Mixcloud link: its tracks, to search for or download."""
from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import DataTable, Static
from textual.worker import Worker

from ..mixlink import Found, LinkError, Mix
from ..tracklist import queries_for

COLS = [("", "on", 2), ("#", "n", 3), ("At", "at", 8), ("Track", "track", 30), ("Length", "len", 8),
        ("Found in", "src", 18)]


def clock(sec: Optional[int]) -> str:
    if sec is None:
        return ""
    h, rest = divmod(int(sec), 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class MixView(Vertical):
    """One ♪ tab in Search: a row per track of the link."""

    BINDINGS = [
        Binding("enter", "search", "Search track"),
        Binding("d", "download", "Find & download ticked"),
        Binding("space", "tick", "Tick"),
        Binding("a", "tick_all", "All/none"),
        Binding("i", "identify", "Identify audio"),
        Binding("x", "stop", "Stop"),
        Binding("r", "reload", "Read again"),
        Binding("ctrl+w", "close", "Close tab"),
    ]

    def __init__(self, url: str, **kw):
        super().__init__(**kw)
        self.url = url
        self.mix: Optional[Mix] = None
        self.running = True      # for the tab label
        self.busy = ""           # what is going on; empty when idle
        self.problem = ""
        self.job: Optional[Worker] = None

    @property
    def label(self) -> str:
        return "♪ " + (self.mix.title if self.mix else "link")

    @property
    def tracks(self) -> list[Found]:
        return self.mix.tracks if self.mix else []

    @property
    def hits(self) -> list[Found]:  # tab label count
        return self.tracks

    def compose(self) -> ComposeResult:
        yield Static(classes="mix-summary")
        yield DataTable(cursor_type="row", zebra_stripes=True, classes="results")

    def on_mount(self) -> None:
        self.table = self.query_one(DataTable)
        for title, key, w in COLS:
            self.table.add_column(title, key=key, width=w)
        self.job = self.load()

    def on_resize(self) -> None:
        from textual.widgets.data_table import ColumnKey
        col = self.table.columns.get(ColumnKey("track"))
        if col is not None:
            fixed = sum(w for _, k, w in COLS if k != "track") + 2 * len(COLS) + 2
            col.width, col.auto_width = max(20, self.size.width - fixed), False
            self.table.refresh()

    # ------------------------------------------------------------------ work
    @work(exclusive=True)
    async def load(self) -> None:
        self.problem = ""
        self._say("Reading the link…")
        try:
            self.mix = await self.app.links.read(self.url, self._say)
        except LinkError as e:
            self.problem = str(e)
            return
        finally:
            self._say("")
        self._fill()
        self.app.query_one("SearchPane").refresh_tab_label(self)
        if self.mix.incomplete:
            await self._listen()

    @work(exclusive=True)
    async def listen(self) -> None:
        await self._listen()

    async def _listen(self) -> None:
        def audio(done: int, total: int) -> None:
            self._say("Getting the audio… " + (f"{done / total:.0%}" if total else f"{done / 1e6:.0f} MB"))

        def clips(done: int, total: int, matches: int, wait: int = 0) -> None:
            self._say(f"Listening… {done}/{total} clips, {matches} recognised"
                      + (f" (Shazam asks to wait {wait}s)" if wait else ""))

        self.problem = ""
        self._say("Getting the audio…")
        try:
            if not await self.app.links.identify(self.mix, audio, clips, self._fill):
                self.problem = "Shazam is refusing more requests for now. Press i later to carry on."
        except LinkError as e:
            self.problem = f"Couldn't identify the audio. {e}"
        finally:
            self._say("")

    # ------------------------------------------------------------------ display
    def _say(self, what: str) -> None:
        self.busy = what
        self._summary()

    def _cells(self, t: Found) -> tuple:
        dim = "" if t.on or t.sure else "dim"
        src = {"listed": "tracklist", "playlist": "mix · enter opens" if t.is_mix else "playlist",
               "audio": "audio" if t.sure else "audio, heard once"}.get(t.source, t.source)
        return (Text("✔", "bold #39ff14") if t.on else Text("·", "dim"), Text(str(t.index), "dim"),
                Text(clock(t.start), "#00e5ff"), Text(t.label, dim), Text(clock(t.length), "dim"),
                Text(src, "#ffd23f" if t.is_mix else "#ff2bd6" if t.source == "audio" and t.sure else "dim"))

    def _fill(self) -> None:
        """Redraw the rows, keeping the cursor on its track while new ones are added around it."""
        if not self.is_attached:
            return
        for i, t in enumerate(self.tracks, 1):
            t.index = i
        at = self.current()
        self.table.clear()
        self._rows = list(self.tracks)
        for t in self._rows:
            self.table.add_row(*self._cells(t))
        if at in self._rows:
            self.table.move_cursor(row=self._rows.index(at))
        self._summary()
        self.app.query_one("SearchPane").refresh_tab_label(self)

    _rows: list[Found] = []

    def _summary(self) -> None:
        if not self.is_attached:
            return
        s = Text(no_wrap=True, overflow="ellipsis")
        s.append(f" ♪ {self.mix.title if self.mix else self.url} ", "bold reverse")
        s.append("\n ")
        if self.mix:
            n = len(self.tracks)
            s.append(f"{n} track{'' if n == 1 else 's'}", "bold")
            if n:
                where = [] if self.mix.found_in == "nothing found" else [self.mix.found_in]
                if any(t.source == "audio" for t in self.tracks):
                    where.append("the audio")
                s.append(" from " + " and ".join(where))
                s.append(f"   ✔ {sum(t.on for t in self.tracks)} ticked", "#39ff14")
            if self.mix.note:
                s.append(f"   {self.mix.note}", "dim")
            s.append("   ")
        if self.busy:
            s.append(self.busy, "#00e5ff")
        elif self.problem:
            s.append(self.problem, "bold #ff4d6d")
        elif self.mix and self.mix.incomplete:
            s.append("may be incomplete: i identifies the rest from the audio", "#ffd23f")
        s.append("\n enter: search this track · d: find & download the ticked ones · space: tick · a: all/none", "dim")
        self.query_one(".mix-summary", Static).update(s)

    # ------------------------------------------------------------------ actions
    def current(self) -> Optional[Found]:
        i = self.table.cursor_row
        return self._rows[i] if 0 <= i < len(self._rows) else None

    @on(DataTable.RowSelected)
    def _selected(self, e: DataTable.RowSelected) -> None:
        e.stop()
        self.action_search()

    def action_search(self) -> None:
        if (t := self.current()) is None:
            return
        pane = self.app.query_one("SearchPane")
        if t.is_mix and t.url:
            pane.open_link(t.url)
        else:
            pane.new_search((queries_for(t.track) or [t.label])[0])

    def action_download(self) -> None:
        picked = [t.track for t in self.tracks if t.on]
        if not picked:
            self.notify("Tick some tracks first (space, or a for all)", severity="warning")
            return
        for i, t in enumerate(picked, 1):   # rows of the ♫ tab are numbered and looked up by index
            t.index = i
        self.app.query_one("SearchPane").open_tracklist(picked, True, self.mix.title[:24])

    def _redraw(self, t: Found) -> None:
        from textual.coordinate import Coordinate
        row = self._rows.index(t)
        for col, cell in enumerate(self._cells(t)):
            self.table.update_cell_at(Coordinate(row, col), cell)

    def action_tick(self) -> None:
        if (t := self.current()) is None:
            return
        if t.is_mix:
            self.notify("That's a whole mix: enter opens it", severity="warning")
            return
        t.on = not t.on
        self._redraw(t)
        self.table.action_cursor_down()
        self._summary()

    def action_tick_all(self) -> None:
        """Every track worth searching for, or none if they are all ticked."""
        good = [t for t in self.tracks if t.sure and not t.is_mix]
        on_ = not all(t.on for t in good)
        for t in self.tracks:
            t.on = on_ and t in good
            self._redraw(t)
        self._summary()

    def action_identify(self) -> None:
        if self.busy or self.mix is None:
            return
        if self.mix.playlist:
            self.notify("The playlist already names its tracks. Press enter on a mix in it to open that.",
                        severity="warning")
            return
        self.job = self.listen()

    def action_reload(self) -> None:
        if not self.busy:
            self.job = self.load()

    def action_stop(self) -> None:
        if self.busy and self.job is not None:
            self.job.cancel()
            self.problem = "Stopped." + (" Press i to carry on." if self.mix else " Press r to read it again.")

    def stop(self) -> None:
        """The tab is closing."""
        if self.job is not None:
            self.job.cancel()

    def action_close(self) -> None:
        self.app.query_one("SearchPane").close_search(self)
