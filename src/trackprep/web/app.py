"""The review page: processed tracks newest first, each one fixed with a tap.

Every change is written into the mp3 at once (see `corrections`), marks the track
confirmed, and refits the shared mood model in the background so the next track the
pipeline processes is guessed with it. Tracks are addressed by id only.
"""
from __future__ import annotations

import ipaddress
import logging
import statistics
from datetime import datetime
from typing import Callable, Literal
from urllib.parse import urlencode, urlsplit

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response,
)
from jinja2 import Environment, PackageLoader
from mutagen import MutagenError
from pydantic import BaseModel

from trackprep import playlist, preview, status
from trackprep.analysis import ANALYSIS_SR, load_audio
from trackprep.cues import (COLORS, HOT_NAMES, MODEL_VERSION, SERATO_COLORS, START_PAD, UNSURE,
                            groups, palette, short_name, standard_name)
from trackprep.recue import Recuer
from trackprep.structure import kept_stems, stems_folder
from trackprep.energy import band_changes, bar_bands
from trackprep.artwork import embedded_art
from trackprep.camelot import mixes_with, to_camelot
from trackprep.config import Settings
from trackprep.moods import MoodModel
from trackprep.progress import Progress
from trackprep.lyrics import Lyricist, vocal_bars
from trackprep.store import Store
from trackprep.tailnet import TailnetName
from trackprep.web.corrections import (
    FILE_GONE, FILE_STALE, NO_SUCH_CUE, NO_SUCH_TRACK, CorrectionError, Corrections, Gone, Invalid,
    NotFound, Refitter, display_name,
)

log = logging.getLogger(__name__)

EVERY_TRACK = -1
# How the review page can be ordered (R116), in the order the choices show.
SORTS = {"new": "Newest", "old": "Oldest", "bpm": "BPM", "key": "Key", "energy": "Energy",
         "name": "Name"}
NO_PLAYLIST = "No playlist is set in the config file."
NO_SUCH_PAIR = "That song or file is no longer there. Reload the page."
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_templates = Environment(loader=PackageLoader("trackprep.web", "templates"), autoescape=True)
_templates.globals["FILE_GONE"] = FILE_GONE
_templates.globals["FILE_STALE"] = FILE_STALE

SAFE_METHODS = ("GET", "HEAD")
NO_HOST = "Missing Host header."
WRONG_HOST = ("This page answers only at localhost, at this computer's IP address, or at its "
              "Tailscale name.")
WRONG_ORIGIN = "Changes are accepted only from this page itself."


class EnergyChange(BaseModel):
    delta: Literal[1, -1]


class NewWord(BaseModel):
    word: str


class Rename(BaseModel):
    to: str


class NewName(BaseModel):
    artist: str
    title: str
    version: str | None = None


class NewKey(BaseModel):
    key: str


class CuePlace(BaseModel):
    seconds: float  # where the cue is to go
    was: float  # where the page showed it
    name: str  # what the page called it


class NewCue(BaseModel):
    seconds: float
    name: str


class CueChange(BaseModel):
    was: float  # where the page showed the cue it means
    name: str  # what the page called it
    to: str | int | None = None  # a new name (rename) or a pad (swap)


class CueColor(BaseModel):
    name: str
    color: str


class NewLoop(BaseModel):
    start: float  # seconds
    end: float  # seconds
    bars: float | None = None  # how long he asked for, for its name; None when set by In and Out


class ShownLoop(BaseModel):
    start: float  # where the page showed the loop it means


class MovedLoop(BaseModel):
    was: float  # where the page showed the loop it means
    start: float
    end: float
    bars: float | None = None


class PairAnswer(BaseModel):
    key: str  # the playlist entry
    file: str  # the file as the status page names it
    same: bool


def refresh_playlist(settings: Settings, store: Store,
                     read: Callable[[str], list] = playlist.fetch) -> int:
    """Read the playlist and add what it holds to the store's record. Returns how many
    entries it has now. Raises PlaylistError; the saved record is then left as it was."""
    if not settings.playlist:
        raise playlist.PlaylistError(NO_PLAYLIST)
    entries = read(settings.playlist)
    store.save_playlist(entries, datetime.now().isoformat(timespec="seconds"))
    return len(entries)


def create_app(settings: Settings, store: Store, mood_model: MoodModel,
               read_playlist: Callable[[str], list] = playlist.fetch,
               progress: Progress | None = None, embedder=None,
               tailnet_name: TailnetName | None = None) -> FastAPI:
    """The review page on `store`. Corrections refit `mood_model`, the pipeline's own model.
    `read_playlist` reads the playlist for the status page. `progress` is the running
    pipeline's own progress, or None when nothing is being processed (pages only)."""
    app = FastAPI(title="trackprep", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.store = store
    app.state.mood_model = mood_model
    fixes = Corrections(store)
    refit = Refitter(store, mood_model)
    tailnet = tailnet_name if tailnet_name is not None else TailnetName()  # R110
    # With the mood model at hand (`trackprep run`), a worker keeps every track's cues on
    # the current cue model in the background. The caller starts it: `app.state.recuer`.
    recuer = None
    if embedder is not None:
        recuer = Recuer(store, fixes.lock, embedder, settings=settings,
                        busy=lambda: bool(progress and progress.snapshot()["current"]))
    app.state.recuer = recuer
    # Every track's preview and waveform outline are made ahead of time in the background
    # (R101). The caller starts it: `app.state.preparer`.
    preparer = preview.Preparer(store, settings.db_path.parent / preview.FOLDER,
                                busy=lambda: bool(progress and progress.snapshot()["current"]))
    app.state.preparer = preparer
    # Lyrics, timed from each track's vocals stem, in the background (R111). Only with the
    # models at hand (`trackprep run`). The caller starts it: `app.state.lyricist`.
    lyricist = None
    if embedder is not None:
        lyricist = Lyricist(store, settings,
                            busy=lambda: bool(progress and progress.snapshot()["current"]))
    app.state.lyricist = lyricist

    @app.middleware("http")
    async def same_site_only(request: Request, call_next):
        """Refuse requests a page from another site could make: any request addressed to a
        host name other than localhost (DNS rebinding), and changes from another origin."""
        host = request.headers.get("host")
        if not host:
            return PlainTextResponse(NO_HOST, status_code=400)
        here = _host_and_port(host, request.url.scheme)
        # Asking the Tailscale app (at most once a minute) runs off the page's own thread.
        if here is None or not (_local_or_ip(here[0])
                                or await run_in_threadpool(tailnet.matches, here[0])):
            return PlainTextResponse(WRONG_HOST, status_code=403)
        origin = request.headers.get("origin")
        if request.method not in SAFE_METHODS and origin is not None:
            parts = urlsplit(origin)
            if _host_and_port(parts.netloc, parts.scheme) != here:
                return PlainTextResponse(WRONG_ORIGIN, status_code=403)
        return await call_next(request)

    @app.exception_handler(CorrectionError)
    async def refused(request: Request, exc: CorrectionError) -> JSONResponse:
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    @app.get("/", response_class=HTMLResponse)
    def review_page(show: Literal["all", "flagged", "unchecked"] = "all",
                    sort: Literal["new", "old", "bpm", "key", "energy", "name"] = "new",
                    word: str = "") -> HTMLResponse:
        """Every track on one page (Jason asked for no older and newer pages; the covers
        load as they scroll into view), newest first unless another order is picked, and
        only those with one mood word when one is picked (R116)."""
        every = [_row(store, t) for t in store.recent_tracks(limit=EVERY_TRACK)]
        counts = {"all": len(every), "flagged": sum(bool(r["flags"]) for r in every),
                  "unchecked": sum(not r["confirmed"] for r in every)}
        if show == "flagged":
            every = [r for r in every if r["flags"]]
        elif show == "unchecked":
            every = [r for r in every if not r["confirmed"]]
        word_counts = {}
        for r in every:
            for w in r["words"]:
                word_counts[w] = word_counts.get(w, 0) + 1
        if word:
            every = [r for r in every if word in r["words"]]
        every = sort_rows(every, sort)

        def url(**change) -> str:
            now = {"show": show, "sort": sort, "word": word, **change}
            kept = {k: v for k, v in now.items()
                    if v and v != {"show": "all", "sort": "new"}.get(k)}
            return "/?" + urlencode(kept) if kept else "/"

        # Not kept by the browser: back from the settings page, the mood words are current.
        return HTMLResponse(_render(rows=every, vocabulary=store.vocabulary(), show=show,
                                    counts=counts, cue_names=list(HOT_NAMES), sort=sort,
                                    sorts=SORTS, word=word, url=url,
                                    word_counts=sorted(word_counts.items())),
                            headers={"Cache-Control": "no-cache"})

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page() -> str:
        """Cue colors by name, and the mood words (R109)."""
        colors = palette(store.cue_colors())
        names = [{"name": n, "short": short_name(n), "color": colors[n], "ink": _ink(colors[n])}
                 for n in HOT_NAMES]
        return _templates.get_template("settings.html").render(
            names=names, swatches=SERATO_COLORS, vocabulary=store.vocabulary())

    @app.get("/progress")
    def progress_now() -> JSONResponse:
        """What is being processed, what is waiting (in the order it will be taken), and
        how much is done."""
        now = progress.snapshot() if progress is not None else None
        waiting_files = status.queue(settings)
        working = now["current"]["file"] if now and now["current"] else None
        waiting = [name for name in waiting_files if name != working]
        per_track = now["seconds_per_track"] if now else None
        return JSONResponse({
            "running": progress is not None,
            "current": now["current"] if now else None,
            "recent": now["recent"] if now else [],
            "waiting": waiting,
            "finished": len(store.recent_tracks(limit=EVERY_TRACK)),
            "minutes_left": (round(per_track * (len(waiting) + (1 if working else 0)) / 60)
                             if per_track else None),
            "cues": recuer.snapshot() if recuer is not None else None,
            "waveforms": preparer.snapshot(),
            "lyrics": lyricist.snapshot() if lyricist is not None else None,
        })

    @app.get("/tracks/{track_id}/row", response_class=HTMLResponse)
    def one_row(track_id: int) -> str:
        """One track's row as the list shows it, for the page to refresh after the cue
        worker has updated it."""
        return _row_html(store, track_id)

    @app.post("/tracks/{track_id}/name", response_class=HTMLResponse)
    def rename_track(track_id: int, new: NewName) -> str:
        fixes.rename(track_id, new.artist, new.title, new.version)
        return _row_html(store, track_id)

    @app.post("/tracks/{track_id}/key", response_class=HTMLResponse)
    def set_key(track_id: int, new: NewKey) -> str:
        fixes.set_key(track_id, new.key)
        return _row_html(store, track_id)

    @app.get("/tracks/{track_id}/grid")
    def grid(track_id: int) -> JSONResponse:
        """The beats and bar lines of one track, for moving a cue against them."""
        track = _track(store, track_id)
        a = track["analysis"]
        beats, bars = extended_grid(a)
        return JSONResponse({"bpm": a.bpm, "duration": round(a.duration, 3),
                             "beats": [round(b, 3) for b in beats],
                             "bars": [round(d, 3) for d in bars],
                             # The stretch the beats were actually heard in; outside it
                             # the grid is carried on at the same tempo.
                             "heard": [round(a.beats[0], 3), round(a.beats[-1], 3)] if a.beats else None,
                             "stems": kept_stems(settings, track["file_hash"]),
                             # A short wait only: a long write elsewhere must not hold
                             # up a deck that is opening.
                             "loops": fixes.loops(track_id, wait=0.25),
                             # How much voice each bar has, and the lines sung (R111).
                             "voice": [[s, e, lv] for s, e, lv in vocal_bars(a)],
                             "lyrics": store.get_lyrics(track_id)})

    @app.post("/tracks/{track_id}/loops")
    def add_loop(track_id: int, loop: NewLoop) -> JSONResponse:
        """Save a loop Jason set on the deck into the file, as a Serato saved loop."""
        fixes.add_loop(track_id, loop.start, loop.end, loop.bars)
        return JSONResponse({"loops": fixes.loops(track_id)})

    @app.post("/tracks/{track_id}/loops/{slot}/move")
    def move_loop(track_id: int, slot: int, moved: MovedLoop) -> JSONResponse:
        """A saved loop shifted on the deck: it keeps its slot."""
        fixes.move_loop(track_id, slot, moved.was, moved.start, moved.end, moved.bars)
        return JSONResponse({"loops": fixes.loops(track_id)})

    @app.post("/tracks/{track_id}/loops/{slot}/remove")
    def remove_loop(track_id: int, slot: int, shown: ShownLoop) -> JSONResponse:
        fixes.remove_loop(track_id, slot, shown.start)
        return JSONResponse({"loops": fixes.loops(track_id)})

    @app.get("/peaks/{track_id}")
    def peaks(track_id: int) -> FileResponse:
        """The outline of a track's waveform: a (lowest, highest) pair of signed bytes for
        every `preview.PEAK_HOP` samples. Made the first time it is asked for, if the
        background worker has not got to the track yet."""
        track = _track(store, track_id)
        if not track["path"].is_file():
            raise Gone(FILE_GONE)
        made = preview.peaks_for(track["path"], track["file_hash"],
                                 settings.db_path.parent / preview.FOLDER)
        return FileResponse(made, media_type="application/octet-stream")

    @app.get("/stems/{track_id}/{name}")
    def stem_audio(track_id: int, name: Literal["drums", "bass", "vocals", "other"]) -> FileResponse:
        """The small listening copy of one stem of a track, when one was kept."""
        made = stems_folder(settings, _track(store, track_id)["file_hash"]) / f"{name}.ogg"
        if not made.is_file():
            raise NotFound("This track's stems have not been measured yet.")
        return FileResponse(made, media_type=preview.MEDIA_TYPE)

    @app.post("/tracks/{track_id}/cues/{pad}/add", response_class=HTMLResponse)
    def add_cue(track_id: int, pad: int, new: NewCue) -> str:
        fixes.add_cue(track_id, pad, new.seconds, new.name)
        return _row_html(store, track_id)

    @app.post("/tracks/{track_id}/cues/{pad}/rename", response_class=HTMLResponse)
    def rename_cue(track_id: int, pad: int, change: CueChange) -> str:
        fixes.rename_cue(track_id, pad, change.was, change.name, str(change.to or ""))
        return _row_html(store, track_id)

    @app.post("/tracks/{track_id}/cues/{pad}/delete", response_class=HTMLResponse)
    def delete_cue(track_id: int, pad: int, change: CueChange) -> str:
        fixes.delete_cue(track_id, pad, change.was, change.name)
        return _row_html(store, track_id)

    @app.post("/tracks/{track_id}/cues/{pad}/swap", response_class=HTMLResponse)
    def swap_cue(track_id: int, pad: int, change: CueChange) -> str:
        try:
            to = int(change.to)
        except (TypeError, ValueError):
            raise Invalid(NO_SUCH_CUE) from None
        fixes.swap_cue(track_id, pad, change.was, change.name, to)
        return _row_html(store, track_id)

    @app.post("/settings/cue-colors")
    def set_cue_color(choice: CueColor) -> JSONResponse:
        fixes.set_cue_color(choice.name, choice.color)
        return JSONResponse({"colors": palette(store.cue_colors())})

    @app.post("/tracks/{track_id}/cues/{pad}", response_class=HTMLResponse)
    def move_cue(track_id: int, pad: int, place: CuePlace) -> str:
        fixes.move_cue(track_id, pad, place.seconds, place.was, place.name)
        return _row_html(store, track_id)

    @app.delete("/tracks/{track_id}")
    def remove_track(track_id: int, background: BackgroundTasks) -> JSONResponse:
        fixes.remove(track_id, settings.needs_attention)
        background.add_task(refit)
        return JSONResponse({"ok": True})

    @app.get("/status", response_class=HTMLResponse)
    def status_page() -> str:
        return _templates.get_template("status.html").render(v=status.build(settings, store))

    @app.post("/status/refresh")
    def status_refresh() -> JSONResponse:
        try:
            count = refresh_playlist(settings, store, read_playlist)
        except playlist.PlaylistError as e:
            log.warning("playlist not read: %s", e)
            return JSONResponse({"detail": str(e)}, status_code=502 if settings.playlist else 400)
        return JSONResponse({"entries": count})

    @app.post("/status/pair")
    def status_pair(answer: PairAnswer) -> JSONResponse:
        """The owner's word on a "not sure" pair: the same song, or a different one."""
        try:
            status.settle(settings, store, answer.key, answer.file, answer.same)
        except KeyError:
            return JSONResponse({"detail": NO_SUCH_PAIR}, status_code=404)
        return JSONResponse({"ok": True})

    @app.post("/tracks/{track_id}/words/{word:path}", response_class=HTMLResponse)
    def toggle_word(track_id: int, word: str, background: BackgroundTasks) -> str:
        fixes.toggle_word(track_id, word)
        background.add_task(refit)
        return _row_html(store, track_id)

    @app.post("/tracks/{track_id}/energy", response_class=HTMLResponse)
    def nudge_energy(track_id: int, change: EnergyChange, background: BackgroundTasks) -> str:
        fixes.nudge_energy(track_id, change.delta)
        background.add_task(refit)
        return _row_html(store, track_id)

    @app.post("/tracks/{track_id}/confirm", response_class=HTMLResponse)
    def confirm(track_id: int, background: BackgroundTasks) -> str:
        fixes.confirm(track_id)
        background.add_task(refit)
        return _row_html(store, track_id)

    @app.post("/vocabulary")
    def add_word(new: NewWord, background: BackgroundTasks) -> dict:
        fixes.add_word(new.word)
        background.add_task(refit)
        return {"vocabulary": store.vocabulary(), "skipped": []}

    @app.post("/vocabulary/{word:path}/rename")
    def rename_word(word: str, rename: Rename, background: BackgroundTasks) -> dict:
        skipped = fixes.rename_word(word, rename.to)
        background.add_task(refit)
        return {"vocabulary": store.vocabulary(), "skipped": skipped}

    @app.delete("/vocabulary/{word:path}")
    def remove_word(word: str, background: BackgroundTasks) -> dict:
        skipped = fixes.remove_word(word)
        background.add_task(refit)
        return {"vocabulary": store.vocabulary(), "skipped": skipped}

    @app.get("/audio/{track_id}")
    def audio(track_id: int) -> FileResponse:
        path = _track(store, track_id)["path"]
        if not path.is_file():
            raise Gone(FILE_GONE)
        return FileResponse(path, media_type="audio/mpeg")  # answers Range requests itself

    @app.get("/preview/{track_id}")
    def preview_audio(track_id: int, format: Literal["ogg", "wav"] = "ogg") -> FileResponse:
        """A small copy of the track for checking cues, made the first time it is asked for."""
        track = _track(store, track_id)
        if not track["path"].is_file():
            raise Gone(FILE_GONE)
        made = preview.preview_for(track["path"], track["file_hash"],
                                   settings.db_path.parent / preview.FOLDER, format)
        return FileResponse(made, media_type=preview.FORMATS[format][2])

    @app.get("/tracks/{track_id}/cues", response_class=HTMLResponse)
    def cue_page(track_id: int) -> str:
        track = _track(store, track_id)
        if track["analysis"].bar_bands is None and track["path"].is_file():
            # Analysed before the three ranges were kept: measure them now, once.
            try:
                store.set_bar_bands(track_id, bar_bands(
                    load_audio(track["path"]), ANALYSIS_SR, track["analysis"].downbeats))
                track = _track(store, track_id)
            except Exception:
                log.exception("%s: could not measure its low, mid and high levels",
                              track["path"].name)
        return _templates.get_template("cues.html").render(data=_cue_view(store, track))

    @app.get("/art/{track_id}")
    def art(track_id: int) -> Response:
        path = _track(store, track_id)["path"]
        try:
            data = embedded_art(path)
        except (OSError, MutagenError):
            data = None
        if data is None:
            raise NotFound("This track has no cover.")
        mime = "image/png" if data.startswith(_PNG_MAGIC) else "image/jpeg"
        # The page asks for /art/<id>?v=<file modified time>, so a changed cover has a new URL.
        return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=86400"})

    return app


def _host_and_port(netloc: str, scheme: str) -> tuple[str, int] | None:
    """(lower-case hostname without IPv6 brackets, port) from `host[:port]`, or None."""
    try:
        parts = urlsplit("//" + netloc)
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname:
        return None
    return parts.hostname, port if port is not None else (443 if scheme == "https" else 80)


def _local_or_ip(hostname: str) -> bool:
    if hostname == "localhost":
        return True
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return True


def _track(store: Store, track_id: int) -> dict:
    try:
        return store.get_track(track_id)
    except KeyError:
        raise NotFound(NO_SUCH_TRACK) from None


def sort_rows(rows: list[dict], sort: str) -> list[dict]:
    """`rows` (newest first, as the store gives them) in the order `sort` names (R116). Each
    order falls back on newest first between equals; a row with no value goes last."""
    def newest(r):  # date added, then the order they were processed
        return (r["added"] or "", r["id"])

    rows = sorted(rows, key=newest, reverse=True)
    if sort == "old":
        return sorted(rows, key=lambda r: (r["added"] is None, r["added"] or "", r["id"]))
    if sort == "bpm":
        return sorted(rows, key=lambda r: (not r["bpm"], r["bpm"] or 0))
    if sort == "key":
        return sorted(rows, key=lambda r: (r["camelot"] is None, _wheel(r["camelot"]),
                                           r["bpm"] or 0))
    if sort == "energy":
        return sorted(rows, key=lambda r: -(r["energy"] or 0))
    if sort == "name":
        return sorted(rows, key=lambda r: (r["artist"].casefold(), r["title"].casefold()))
    if sort == "new":
        return sorted(rows, key=lambda r: r["added"] is None)  # stable: blanks last
    return rows


def _wheel(code: str | None) -> tuple[int, str]:
    """A Camelot code's place round the wheel: 1A, 1B, 2A, 2B, ... 12B."""
    if not code:
        return (99, "")
    try:
        return (int(code[:-1]), code[-1])
    except ValueError:
        return (99, code)


def _added_label(added: str | None) -> str:
    """`2026-12-05T21:14:03` -> `5 Dec 2026`; blank when not known."""
    if not added:
        return ""
    try:
        when = datetime.fromisoformat(added)
    except ValueError:
        return ""
    return f"{when.day} {when:%b %Y}"


def _row(store: Store, track: dict) -> dict:
    """What one row shows."""
    try:
        words, energy, confirmed = store.get_tags(track["id"])
    except KeyError:  # no tags saved: show the analysed energy, nothing confirmed
        words, energy, confirmed = set(), track["analysis"].energy, False
    path = track["path"]
    try:
        version = path.stat().st_mtime_ns
        missing = False
    except OSError:
        version, missing = 0, True
    code = to_camelot(track["analysis"].key)
    name = track["name"]
    return {"id": track["id"], "name": display_name(name), "artist": name.artist,
            "title": name.title, "version": name.version or "", "words": words,
            "energy": energy, "confirmed": confirmed, "missing": missing, "version": version,
            "stale": track["file_stale"], "key": track["analysis"].key, "camelot": code,
            "mixes_with": mixes_with(code), "bpm": round(track["analysis"].bpm),
            "flags": track["flags"], "duration": round(track["analysis"].duration, 3),
            "cues_behind": track["cue_version"] < MODEL_VERSION,
            "added": track.get("added"), "added_label": _added_label(track.get("added")),
            "wave": _wave(track["analysis"]),
            # What the second key listener heard, when it clearly differs (R114).
            "key2": _second_key(track, code),
            "cues": _pads(store.get_cues(track["id"]))}


def _second_key(track: dict, code: str | None) -> str | None:
    """What the second key listener heard, when it clearly differs from the key the track
    has now and he has not set the key by ear (R114)."""
    from trackprep.checks import relation
    done = track.get("checks") or {}
    theirs = done.get("key")
    if not theirs or done.get("key_relation") == "set":
        return None
    return theirs if relation(code, theirs) in ("other", "none") else None


def _pads(cues) -> list[dict]:
    """The start marker, then pads 1 to 8 in order, as the controller has them (R109). Each
    shows its time under its code, so the time order can be read whatever order the pads
    are in. A pad with no cue is there too, for adding one or dragging one onto it."""
    on = {c.pad: c for c in cues}
    shown = []
    for pad in [START_PAD, *range(1, 9)]:
        c = on.get(pad)
        if c is None:
            if pad != START_PAD:
                shown.append({"pad": pad, "empty": True})
            continue
        shown.append({"short": short_name(c.name), "name": standard_name(c.name), "pad": c.pad,
                      "where": "not on a pad" if c.pad == START_PAD else f"pad {c.pad}",
                      "edited": c.edited, "empty": False, "by": c.by,
                      "seconds": round(c.seconds, 3), "clock": _clock(c.seconds),
                      "color": c.color, "ink": _ink(c.color)})
    return shown


def extended_grid(a) -> tuple[list[float], list[float]]:
    """(beats, bar lines) carried on from where they were heard back to the start of the
    track and on to its end, at the tempo of the nearest beats.

    The section model hears no beats in a beatless opening (54 seconds of one on Gorgon
    City - Tell Me It's True), so there was nothing there to snap a cue to and the start
    could not be moved earlier. Bar lines carry on every fourth beat, counted from the
    first and last ones heard. Nothing here changes the analysis: this is the grid the
    review page draws and snaps to.
    """
    beats = sorted(a.beats)
    if len(beats) < 2:
        return beats, sorted(a.downbeats)
    head = statistics.median(y - x for x, y in zip(beats[:16], beats[1:17]))
    tail = statistics.median(y - x for x, y in zip(beats[-17:], beats[-16:]))
    before, t = [], beats[0] - head
    while head > 0.05 and t > -head / 2:
        before.append(max(0.0, t))
        t -= head
    before.reverse()
    after, t = [], beats[-1] + tail
    while tail > 0.05 and t < a.duration - 0.02:
        after.append(t)
        t += tail
    every = before + beats + after
    bars = sorted(a.downbeats)
    if not bars:
        return every, bars
    first = len(before) + min(range(len(beats)), key=lambda i: abs(beats[i] - bars[0]))
    last = len(before) + min(range(len(beats)), key=lambda i: abs(beats[i] - bars[-1]))
    early = [every[i] for i in range(first - 4, -1, -4)][::-1]
    late = [every[i] for i in range(last + 4, len(every), 4)]
    return every, early + bars + late


def _cue_view(store: Store, track: dict) -> dict:
    """What the cue page draws: the cues, the bar lines and beats they sit on, and where
    the section model heard each section start."""
    a = track["analysis"]
    sections = [{"start": round(start, 3), "kind": name, "color": COLORS.get(kind, "#777777")}
                for start, name, kind in groups(a)]
    return {
        "id": track["id"], "name": display_name(track["name"]), "bpm": round(a.bpm),
        "camelot": to_camelot(a.key), "duration": round(a.duration, 3),
        "missing": not track["path"].is_file(),
        "beats": [round(b, 3) for b in a.beats], "bars": [round(d, 3) for d in a.downbeats],
        "sections": sections,
        "cues": [{"pad": c.pad, "letter": short_name(c.name), "seconds": round(c.seconds, 3),
                  "where": "not on a pad" if c.pad == START_PAD else f"pad {c.pad}",
                  "name": standard_name(c.name), "color": c.color,
                  "unsure": c.name.endswith(UNSURE)}
                 for c in store.get_cues(track["id"])],
        "bands": _band_shades(a.bar_bands or []),
        "band_changes": [{"bar": bar, "band": band, "db": db}
                         for bar, band, db in band_changes(a.bar_bands or [])],
        "preview": f"/preview/{track['id']}", "full": f"/audio/{track['id']}",
    }


BAND_SHADE_DB = 24.0  # a range this far under its own loudest bars is drawn as dark


def _ink(color: str) -> str:
    """Black or white, whichever reads better on `color` ("#RRGGBB")."""
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return "#000" if 0.299 * r + 0.587 * g + 0.114 * b > 140 else "#fff"


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


WAVE_LEVEL_DB = 30.0  # a bar this far under the track's loudest bars is drawn as a sliver


def _wave(a) -> dict | None:
    """The track as one small bar per bar of music, for the list: how tall (its level) and
    what color (its lows, mids and highs), packed as four hex digits a bar. None for a
    track with no bar levels to draw."""
    levels, bands = a.bar_levels or [], a.bar_bands or []
    if len(levels) < 2 or len(levels) != len(bands):
        return None
    top = sorted(level for _, level, _ in levels)[int(0.95 * (len(levels) - 1))]
    digits = []
    for (_, level, _), shade in zip(levels, _band_shades(bands)):
        height = min(1.0, max(0.0, 1 + (level - top) / WAVE_LEVEL_DB))
        digits.append("".join(format(round(15 * v), "x") for v in (height, *shade)))
    steps = sorted(b[0] - a_[0] for a_, b in zip(levels, levels[1:]))
    return {"bars": "".join(digits), "first": round(levels[0][0], 3),
            "step": round(steps[len(steps) // 2], 4)}


def _band_shades(bands: list[tuple[float, float, float, float]]) -> list[list[float]]:
    """For each bar, how strong the low, mid and high ranges are, each from 0 to 1 against
    that range's own loudest bars in this track."""
    if not bands:
        return []
    shades = []
    tops = [sorted(bar[i] for bar in bands)[int(0.95 * (len(bands) - 1))] for i in (1, 2, 3)]
    for bar in bands:
        shades.append([round(min(1.0, max(0.0, 1 + (bar[i + 1] - tops[i]) / BAND_SHADE_DB)), 2)
                       for i in range(3)])
    return shades


def _row_html(store: Store, track_id: int) -> str:
    return _render(row_only=True, t=_row(store, _track(store, track_id)),
                   vocabulary=store.vocabulary())


def _render(**context) -> str:
    return _templates.get_template("review.html").render(**context)
