"""The review page: processed tracks newest first, each one fixed with a tap.

Every change is written into the mp3 at once (see `corrections`), marks the track
confirmed, and refits the shared mood model in the background so the next track the
pipeline processes is guessed with it. Tracks are addressed by id only.
"""
from __future__ import annotations

from typing import Literal

from fastapi import BackgroundTasks, FastAPI, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from jinja2 import Environment, PackageLoader
from mutagen import MutagenError
from pydantic import BaseModel

from trackprep.artwork import embedded_art
from trackprep.config import Settings
from trackprep.moods import MoodModel
from trackprep.store import Store
from trackprep.web.corrections import (
    FILE_GONE, NO_SUCH_TRACK, CorrectionError, Corrections, Gone, NotFound, Refitter,
    display_name,
)

TRACKS_PER_PAGE = 50
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_templates = Environment(loader=PackageLoader("trackprep.web", "templates"), autoescape=True)
_templates.globals["FILE_GONE"] = FILE_GONE


class EnergyChange(BaseModel):
    delta: Literal[1, -1]


class NewWord(BaseModel):
    word: str


class Rename(BaseModel):
    to: str


def create_app(settings: Settings, store: Store, mood_model: MoodModel) -> FastAPI:
    """The review page on `store`. Corrections refit `mood_model`, the pipeline's own model."""
    app = FastAPI(title="trackprep", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.store = store
    app.state.mood_model = mood_model
    fixes = Corrections(store)
    refit = Refitter(store, mood_model)

    @app.exception_handler(CorrectionError)
    async def refused(request: Request, exc: CorrectionError) -> JSONResponse:
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    @app.get("/", response_class=HTMLResponse)
    def review_page(page: int = Query(1, ge=1)) -> str:
        tracks = store.recent_tracks(limit=TRACKS_PER_PAGE + 1,
                                     offset=(page - 1) * TRACKS_PER_PAGE)
        rows = [_row(store, t) for t in tracks[:TRACKS_PER_PAGE]]
        return _render(rows=rows, vocabulary=store.vocabulary(), page=page,
                       has_next=len(tracks) > TRACKS_PER_PAGE)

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


def _track(store: Store, track_id: int) -> dict:
    try:
        return store.get_track(track_id)
    except KeyError:
        raise NotFound(NO_SUCH_TRACK) from None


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
    return {"id": track["id"], "name": display_name(track["name"]), "words": words,
            "energy": energy, "confirmed": confirmed, "missing": missing, "version": version}


def _row_html(store: Store, track_id: int) -> str:
    return _render(row_only=True, t=_row(store, _track(store, track_id)),
                   vocabulary=store.vocabulary())


def _render(**context) -> str:
    return _templates.get_template("review.html").render(**context)
