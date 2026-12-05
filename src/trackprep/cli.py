"""The `trackprep` command: `run`, `page`, `process <file>`, `playlist` and `rewrite-cues`."""
from __future__ import annotations

import os

# Before anything can import huggingface_hub or transformers: never contact huggingface.co
# while preparing tracks, even when the network is up. The models are already in the local
# cache from the install. A value already set (say to "0") is left as it is.
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import argparse  # noqa: E402 -- the two settings above must come first
import hashlib
import logging
import sys
import threading
from pathlib import Path

import uvicorn

from trackprep import serato, status
from trackprep.artwork import embedded_pictures
from trackprep.config import Settings, load_settings
from trackprep.covers import cover_for
from trackprep.lookup import make_identify
from trackprep.models import Cue
from trackprep.analysis import ANALYSIS_SR, estimate_key_scored, load_audio
from trackprep.camelot import to_camelot
from trackprep.cues import (MODEL_VERSION, START_PAD, hot_cues, moved_removals, paint, palette,
                            pick_cues, with_edited)
from trackprep.energy import bar_bands, bar_levels, energy_score
from trackprep.agreement import checked_cues
from trackprep.flags import FLAG_NO_KEY, FLAG_NO_MOODS, UNSURE_CUES_START
from trackprep.loudness import STEP_DB
from trackprep.moods import ModelsUnavailable, MoodModel, baseline_from
from trackprep.pipeline import (Pipeline, ProcessResult, configure_logging, cue_flags,
                                key_flags)
from trackprep.playlist import PlaylistError
from trackprep.progress import Progress
from trackprep.unzip import UnzipRefused, unpack
from trackprep.store import Store
from trackprep.tags import read_start, write_cover, write_key, write_start
from trackprep.structure import STEM_NAMES, get_structure_model, kept_stems, stems_folder
from trackprep.watcher import Watcher

log = logging.getLogger(__name__)

CLAP_NOT_CACHED = ("The mood model is not in the local Hugging Face cache yet, so mood tagging "
                   "cannot start (details in trackprep.log).")
EVERY_TRACK = -1  # SQLite reads a negative LIMIT as no limit

WEB_HOST = "0.0.0.0"  # every interface, so a phone on the home network can open the page
WEB_PORT = 8765
WATCH_INTERVAL = 5.0  # seconds between Inbox polls
WATCHER_THREAD = "trackprep-inbox-watcher"
PLAYLIST_THREAD = "trackprep-playlist-reader"
PLAYLIST_INTERVAL = 6 * 60 * 60.0  # seconds between readings of the playlist while running


class SetupError(Exception):
    """Something the tool needs before it can run is missing. The message is one sentence."""


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:  # argparse exits on --help and on bad arguments
        return e.code if isinstance(e.code, int) else 1
    if args.command is None:
        parser.print_help()
        return 1
    _print_anything()
    settings = load_settings()
    configure_logging(settings)
    return args.handler(settings, args)


def _print_anything() -> None:
    """Never let a track name the console cannot show stop the tool. A Windows console (or
    a log file it is redirected to) often cannot encode every character in a song title;
    such characters are printed as `?` instead of raising."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trackprep", description="Tag, rename and cue mp3s for DJ software.")
    commands = parser.add_subparsers(dest="command", metavar="command")

    run = commands.add_parser("run", help="watch the intake folder and process each new track")
    run.set_defaults(handler=_run)

    page = commands.add_parser(
        "page", help="show the review and status pages only; nothing is processed")
    page.set_defaults(handler=_page)

    process = commands.add_parser("process",
                                  help="process one file that is already in the intake folder")
    process.add_argument("file", help="an mp3 or zip in the intake folder")
    process.set_defaults(handler=_process)

    unzip = commands.add_parser(
        "unzip", help="open every zip in the intake folder now; needs no models")
    unzip.set_defaults(handler=_unzip)

    stems = commands.add_parser(
        "stems",
        help="separate each processed track into drums, bass, vocals and the rest again, "
             "and keep how loud each is bar by bar (slow: a minute or two a track)")
    stems.set_defaults(handler=_stems)

    reguess = commands.add_parser(
        "reguess",
        help="guess mood words and missing keys again for tracks already processed "
             "(tracks you have checked keep their words)")
    reguess.set_defaults(handler=_reguess)

    playlist = commands.add_parser(
        "playlist", help="read the playlist and list the songs that still have no file")
    playlist.set_defaults(handler=_playlist)

    covers = commands.add_parser(
        "covers",
        help="replace the covers trackprep drew with the picture YouTube Music shows for "
             "the song, for tracks that are on the playlist (needs the internet)")
    covers.set_defaults(handler=_covers)

    rewrite = commands.add_parser(
        "rewrite-cues",
        help="put trackprep's saved cues back on the pads that have no cue now "
             "(stop trackprep first)")
    which = rewrite.add_mutually_exclusive_group(required=True)
    which.add_argument("--all", action="store_true", help="every track trackprep has processed")
    which.add_argument("file", nargs="?", help="one processed track")
    rewrite.add_argument("--replace", action="store_true",
                         help="replace every cue in the file with trackprep's saved ones, "
                              "including cues you set by hand (they are lost)")
    rewrite.add_argument("--repick", action="store_true",
                         help="choose the cues again from each track's saved analysis first "
                              "(for after the way cues are chosen has changed)")
    rewrite.add_argument("--yes", action="store_true",
                         help="really do it; without this, only say what would be done")
    rewrite.set_defaults(handler=_rewrite_cues)
    return parser


# -- building the pipeline -----------------------------------------------------------------

def build_pipeline(settings: Settings, store: Store) -> Pipeline:
    """The pipeline with the real models. Raises SetupError when they cannot be loaded."""
    problem = _models_problem()
    if problem is not None:
        raise SetupError(str(problem))
    from trackprep.moods import ClapEmbedder

    try:
        embedder = ClapEmbedder()
    except ModelsUnavailable as e:
        raise SetupError(str(e)) from e
    except RuntimeError as e:
        log.error("%s", e)
        raise SetupError(CLAP_NOT_CACHED) from e
    try:
        structure = get_structure_model(settings)
    except ValueError as e:
        raise SetupError(f"Check structure_package in the config file: {e}.") from e
    mood_model = MoodModel()
    mood_model.fit(store.confirmed_examples(), store.vocabulary())
    return Pipeline(settings, store, structure, embedder, mood_model,
                    identify=make_identify(settings))


def _models_problem() -> ModelsUnavailable | None:
    """None when torch and transformers import, else why not (with the real cause)."""
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except Exception as e:  # not installed, or a broken torch or numpy failing any other way
        return ModelsUnavailable(e)
    return None


# -- run and process -----------------------------------------------------------------------

def _run(settings: Settings, args: argparse.Namespace) -> int:
    settings.ensure_folders()
    with Store(settings.db_path, settings.mood_prompts) as store:
        try:
            pipeline = build_pipeline(settings, store)
        except SetupError as e:
            print(e)
            return 1
        print(f"Watching {settings.inbox} for new tracks.", flush=True)
        print(f"Review page: http://localhost:{WEB_PORT} on this computer, or port {WEB_PORT} "
              "at this computer's address from a phone on the same network. "
              "Press Ctrl+C to stop.", flush=True)
        try:
            serve(settings, pipeline)
        except SetupError as e:
            print(e)
            return 1
        except KeyboardInterrupt:
            pass
    print("Stopped.")
    return 0


def serve(settings: Settings, pipeline: Pipeline) -> None:
    """Everything `trackprep run` keeps running until Ctrl+C: the Inbox watcher on a
    background thread and the review page in this one.

    The page gets its own Store (its own SQLite connection) and the pipeline's MoodModel,
    so a correction on the page changes how the next track is guessed. When the server
    stops, the watcher is told to stop and waited for, so a track being processed is
    finished rather than cut off.
    """
    from trackprep.web.app import create_app

    processing = threading.Event()
    pipeline.progress = Progress()

    def on_ready(path: Path) -> None:
        processing.set()
        try:
            _report(path, pipeline.process(path))
        finally:
            processing.clear()

    stop = threading.Event()
    watcher = threading.Thread(
        target=Watcher(settings.inbox, on_ready, interval=WATCH_INTERVAL).run_forever,
        args=(stop,), name=WATCHER_THREAD, daemon=True)
    with Store(settings.db_path, settings.mood_prompts) as web_store:
        app = create_app(settings, web_store, pipeline.mood_model, progress=pipeline.progress,
                         embedder=pipeline.embedder)
        watcher.start()
        app.state.recuer.start(stop)  # cues follow the cue model in the background (R97)
        app.state.preparer.start(stop)  # previews and waveforms made ahead of time (R101)
        if app.state.lyricist is not None:
            app.state.lyricist.start(stop)  # lyrics from each vocals stem (R111)
        _start_playlist_reader(settings, stop)
        _start_added_backfill(settings)
        try:
            _run_web_server(app)
        finally:
            stop.set()
            if processing.is_set():
                print("Finishing the track being processed...", flush=True)
            watcher.join()


def _start_playlist_reader(settings: Settings, stop: threading.Event) -> None:
    """Read the playlist now and every few hours, on a background thread, when one is set.

    A failed reading (no network, YouTube changed something) is logged and tried again
    next time; the saved list stays as it was and nothing else is affected.
    """
    if not settings.playlist:
        return
    from trackprep.web.app import refresh_playlist

    def loop() -> None:
        with Store(settings.db_path, settings.mood_prompts) as store:
            while not stop.is_set():
                try:
                    refresh_playlist(settings, store)
                except PlaylistError as e:
                    log.warning("playlist not read: %s", e)
                except Exception:
                    log.exception("reading the playlist failed")
                stop.wait(PLAYLIST_INTERVAL)

    threading.Thread(target=loop, name=PLAYLIST_THREAD, daemon=True).start()


def _start_added_backfill(settings: Settings) -> None:
    """Fill in the date added of tracks processed before it was kept (R116), once, on a
    background thread. Reads `Originals`; changes no file."""
    from trackprep import added

    def fill() -> None:
        try:
            with Store(settings.db_path, settings.mood_prompts) as store:
                added.backfill(store, settings.originals)
        except Exception:
            log.exception("filling in the date added failed")

    threading.Thread(target=fill, name="date-added", daemon=True).start()


def _page(settings: Settings, args: argparse.Namespace) -> int:
    """The review and status pages on their own: no watcher and no models, so it starts
    anywhere the core install runs."""
    from trackprep.web.app import create_app

    with Store(settings.db_path, settings.mood_prompts) as store:
        mood_model = MoodModel()
        mood_model.fit(store.confirmed_examples(), store.vocabulary())
        print(f"Pages: http://localhost:{WEB_PORT} (review) and http://localhost:{WEB_PORT}/status "
              "(song status). Nothing is being processed. Press Ctrl+C to stop.", flush=True)
        stop = threading.Event()
        _start_playlist_reader(settings, stop)
        _start_added_backfill(settings)
        app = create_app(settings, store, mood_model)
        app.state.preparer.start(stop)  # previews and waveforms made ahead of time (R101)
        try:
            _run_web_server(app)
        except SetupError as e:
            print(e)
            return 1
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
    print("Stopped.")
    return 0


def _unzip(settings: Settings, args: argparse.Namespace) -> int:
    """Open every zip in the intake folder. A zip that cannot be used is left where it is
    with the reason printed; `trackprep run` would park it in Needs attention."""
    try:
        zips = sorted(p for p in settings.inbox.iterdir()
                      if p.is_file() and p.suffix.lower() == ".zip" and not p.name.startswith("."))
    except OSError as e:
        print(f"Cannot read the intake folder {settings.inbox}: {e}")
        return 1
    if not zips:
        print(f"No zip files in {settings.inbox}.")
        return 0
    failed = 0
    for path in zips:
        try:
            files = unpack(path, settings.inbox)
        except UnzipRefused as e:
            failed += 1
            print(f"{path.name}: left alone -- {e.reason}.", flush=True)
        except Exception as e:
            failed += 1
            log.exception("%s: unpacking failed", path.name)
            print(f"{path.name}: left alone -- could not unpack it ({e}).", flush=True)
        else:
            print(f"{path.name}: unpacked {len(files)} files into the intake folder", flush=True)
    return 1 if failed else 0


def _stems(settings: Settings, args: argparse.Namespace) -> int:
    """Measure the four stems of every processed track that has no stem levels yet.

    Only the stored analysis gains two fields; no music file and no cue is touched. The
    track's own beats and bar lines are kept: the section model is run again only for its
    stems. A track already done is skipped, so this can be stopped and run again.
    """
    structure = get_structure_model(settings)
    if not hasattr(structure, "stem_levels"):
        print("The section model is not installed, so there are no stems to measure.")
        return 1
    done = failed = 0
    with Store(settings.db_path, settings.mood_prompts) as store:
        tracks = list(reversed(store.recent_tracks(limit=EVERY_TRACK)))  # oldest first
        # A track is done when it has the levels and a listening copy of all four stems.
        todo = [t for t in tracks if t["analysis"].sections and t["path"].is_file()
                and (t["analysis"].bar_stems is None
                     or len(kept_stems(settings, t["file_hash"])) < len(STEM_NAMES))]
        print(f"{len(todo)} of {len(tracks)} tracks need their stems measured.", flush=True)
        for n, track in enumerate(todo, start=1):
            a, path = track["analysis"], track["path"]
            try:
                structure.keep_stems_in = stems_folder(settings, track["file_hash"])
                structure.run(path)
                bar_stems, beat_drums = structure.stem_levels(a.beats, a.downbeats)
                if bar_stems is None:
                    raise RuntimeError("the stems could not be read")
                store.set_stems(track["id"], bar_stems, beat_drums)
                done += 1
                print(f"{n}/{len(todo)} {path.name}: stems measured", flush=True)
            except Exception as e:
                log.exception("%s: could not measure its stems", path.name)
                failed += 1
                print(f"{n}/{len(todo)} {path.name}: could not measure its stems: {e}", flush=True)
    print(f"Done. {done} measured, {failed} failed.")
    return 1 if failed else 0


def _reguess(settings: Settings, args: argparse.Namespace) -> int:
    """Listen to every processed track again with the mood model, then guess mood words and
    score energy for the tracks the owner has not checked, and find a key for the tracks
    that have none.

    Nothing the owner has set is changed: a checked track keeps its words and energy, and a
    track that has a key keeps it. Only the genre, the energy comment, the tool's own cover
    and the key tag are written.
    """
    from trackprep.web.corrections import Conflict, Corrections, Gone

    with Store(settings.db_path, settings.mood_prompts) as store:
        try:
            embedder, mood_model = _mood_parts(store)
        except SetupError as e:
            print(e)
            return 1
        fixes = Corrections(store)
        tracks = list(reversed(store.recent_tracks(limit=EVERY_TRACK)))
        print(f"Listening to {len(tracks)} tracks again...", flush=True)
        heard = []
        for track in tracks:
            if not track["path"].is_file():
                print(f"  {track['path'].name}: file not found, skipped", flush=True)
                continue
            try:
                store.save_embedding(track["id"], embedder.audio(track["path"]))
                heard.append(track["id"])
            except Exception as e:
                log.exception("%s: could not be heard again", track["path"].name)
                print(f"  {track['path'].name}: could not be read ({e}), skipped", flush=True)

        prompts, groups, vocabulary = store.prompts(), store.scale_groups(), store.vocabulary()
        baseline = baseline_from(store.all_embeddings(), embedder, prompts)
        worded = keyed = scored = 0
        for track_id in heard:
            track = store.get_track(track_id)
            flags = list(track["flags"])
            try:
                words, energy, confirmed = store.get_tags(track_id)
                samples = load_audio(track["path"])
                # The file is leveled; add back what leveling took off, so it is scored at
                # the level it was mastered at, as a newly processed track is.
                fresh = energy_score(samples, ANALYSIS_SR, bpm=track["analysis"].bpm,
                                     level_offset_db=-STEP_DB * track["gain_steps"])
                store.set_analysed_energy(track_id, fresh)
                if not confirmed:
                    guessed = mood_model.predict(store.get_embedding(track_id), embedder, prompts,
                                                 groups, baseline=baseline)
                    if guessed != words or fresh != energy:
                        fixes._write(track, vocabulary, guessed, fresh)
                        store.set_tags(track_id, guessed, fresh, confirmed=False)
                        worded += guessed != words
                        scored += fresh != energy
                    flags = [f for f in flags if f != FLAG_NO_MOODS]
                    if not guessed:
                        flags.append(FLAG_NO_MOODS)
                if track["analysis"].key is None:
                    key, fit = estimate_key_scored(samples, ANALYSIS_SR)
                    if key is not None:
                        write_key(track["path"], to_camelot(key), track["name"])
                        store.set_key(track_id, key, fit)
                        keyed += 1
                        flags = [f for f in flags if f != FLAG_NO_KEY]
                        flags += key_flags(store.get_track(track_id)["analysis"])
            except (Conflict, Gone, OSError) as e:
                print(f"  {track['path'].name}: not updated ({getattr(e, 'message', e)})", flush=True)
                continue
            store.set_flags(track_id, flags)
    print(f"Done. Mood words changed on {worded} tracks, energy on {scored}, "
          f"a key found for {keyed}.")
    return 0


def _mood_parts(store: Store) -> tuple:
    """(the mood model's embedder, a MoodModel fitted on the confirmed tracks). Raises
    SetupError when the model cannot be loaded."""
    problem = _models_problem()
    if problem is not None:
        raise SetupError(str(problem))
    from trackprep.moods import ClapEmbedder

    try:
        embedder = ClapEmbedder()
    except ModelsUnavailable as e:
        raise SetupError(str(e)) from e
    except RuntimeError as e:
        log.error("%s", e)
        raise SetupError(CLAP_NOT_CACHED) from e
    mood_model = MoodModel()
    mood_model.fit(store.confirmed_examples(), store.vocabulary())
    return embedder, mood_model


def _playlist(settings: Settings, args: argparse.Namespace) -> int:
    from trackprep.web.app import refresh_playlist

    with Store(settings.db_path, settings.mood_prompts) as store:
        try:
            count = refresh_playlist(settings, store)
        except PlaylistError as e:
            print(e)
            return 1
        view = status.build(settings, store)
    print(f"{count} songs on the playlist: {len(view['have'])} have a file, "
          f"{len(view['need'])} still needed, {len(view['unsure'])} not sure.")
    for row in view["need"]:
        print(f"  needed: {row['title']} -- {row['artist']}  {row['url']}")
    for row in view["unsure"]:
        print(f"  not sure: {row['title']} -- {row['artist']}  (closest file: {row['file']})")
    return 0


def _covers(settings: Settings, args: argparse.Namespace) -> int:
    """Give each track that is on the playlist the picture the playlist shows for it.

    Only a cover the tool drew itself is replaced, and only while it is still the file's
    one picture: a cover that came with the file, from the lookup, or that was changed in
    other software is left alone. A track that is not on the playlist keeps its drawn cover.
    """
    from trackprep.web.app import refresh_playlist

    done = failed = kept = 0
    with Store(settings.db_path, settings.mood_prompts) as store:
        try:
            refresh_playlist(settings, store)  # the pictures are read with the playlist
        except PlaylistError as e:
            print(f"{e} Using the playlist as it was last read.")
        for track_id, item in status.paired_tracks(settings, store):
            track = store.get_track(track_id)
            path = track["path"]
            if track["art_source"] != "generated" or not path.is_file():
                kept += 1
                continue
            pictures = embedded_pictures(path)
            if len(pictures) != 1 or hashlib.sha256(pictures[0]).hexdigest() != track["cover_hash"]:
                kept += 1  # not the cover the tool drew: someone changed it
                continue
            cover = cover_for(item.get("thumbnail"), item.get("video_id"))
            if cover is None:
                failed += 1
                print(f"{path.name}: no picture could be fetched")
                continue
            try:
                write_cover(path, cover)
            except Exception as e:
                log.exception("%s: could not write the cover", path.name)
                failed += 1
                print(f"{path.name}: could not write the cover: {e}")
                continue
            store.set_art_source(track_id, "lookup")
            done += 1
            print(f"{path.name}: cover set", flush=True)
    print(f"Done. {done} covers set, {failed} could not be fetched or written, "
          f"{kept} left as they were.")
    return 1 if failed else 0


def _run_web_server(app) -> None:
    """Serve `app` until Ctrl+C. Raises SetupError if the port cannot be opened."""
    server = uvicorn.Server(uvicorn.Config(app, host=WEB_HOST, port=WEB_PORT,
                                           log_level="warning"))
    try:
        server.run()
    except SystemExit as e:  # uvicorn exits this way when it cannot listen on the port
        raise SetupError(f"Could not start the review page on port {WEB_PORT}; is trackprep "
                         "already running, or another program using that port?") from e


def _process(settings: Settings, args: argparse.Namespace) -> int:
    path = Path(args.file).expanduser()
    if not path.is_file():
        print(f"No such file: {path}")
        return 1
    if path.resolve().parent != settings.inbox.resolve():
        print(f"{path.name} is not in the intake folder; move it into {settings.inbox} "
              "and run this again.")
        return 1
    with Store(settings.db_path, settings.mood_prompts) as store:
        try:
            pipeline = build_pipeline(settings, store)
        except SetupError as e:
            print(e)
            return 1
        try:
            result = pipeline.process(path)
        except Exception as e:
            log.exception("%s: processing failed", path.name)
            print(f"{path.name}: could not be processed ({e}); details in trackprep.log.")
            return 1
    _report(path, result)
    return 0 if result.ok else 1


def _report(path: Path, result: ProcessResult) -> None:
    if result.ok and result.unpacked is not None:
        print(f"{path.name}: unpacked {len(result.unpacked)} files into the intake folder",
              flush=True)
    elif result.ok:
        print(f"{path.name}: filed in Set Bucket as {result.final_path.name}", flush=True)
    else:
        print(f"{path.name}: not processed -- {result.reason}. See the Needs attention folder.",
              flush=True)


# -- rewrite-cues --------------------------------------------------------------------------

def _rewrite_cues(settings: Settings, args: argparse.Namespace) -> int:
    """Put the saved cues back. By default only pads with no cue now are filled; a pad that
    has a cue, whoever set it, keeps it. --replace swaps every cue for the saved ones.
    --repick chooses the cues again from the saved analysis and, with --replace --yes,
    writes and saves them. Without --replace it only shows what it would choose: filling
    empty pads with newly chosen cues would leave the file and the record apart."""
    if args.repick and args.yes and not args.replace:
        print("--repick writes only together with --replace. Nothing changed. Run it without "
              "--yes to see what it would choose, or add --replace to write the new cues.")
        return 1
    with Store(settings.db_path, settings.mood_prompts) as store:
        tracks = list(reversed(store.recent_tracks(limit=EVERY_TRACK)))  # oldest first
        if not args.all:
            target = _resolved(Path(args.file))
            tracks = [t for t in tracks if _resolved(t["path"]) == target]
            if not tracks:
                print(f"No track trackprep has processed is at {args.file}.")
                return 1
        embedder = None
        if args.repick and args.yes:  # the check listens to every track, so not on a dry run
            try:
                embedder, _ = _mood_parts(store)
            except SetupError as e:
                print(f"The cues will not be checked against the audio: {e}")
        elif args.repick:
            print("This is a dry run: cues are chosen but not checked against the audio.")
        planned = failed = 0
        for track in tracks:
            path = track["path"]
            before = track["analysis"]
            if (args.repick and args.yes and path.is_file()
                    and (before.bar_levels is None or before.bar_bands is None)):
                # Analysed before these were kept: measure them now, from the file.
                samples = load_audio(path)
                if before.bar_levels is None:
                    store.set_bar_levels(track["id"], bar_levels(
                        samples, ANALYSIS_SR, before.downbeats))
                if before.bar_bands is None:
                    store.set_bar_bands(track["id"], bar_bands(
                        samples, ANALYSIS_SR, before.downbeats))
                track = store.get_track(track["id"])
            if not args.repick:
                cues = store.get_cues(track["id"])
            elif embedder is not None and path.is_file():
                print(f"{path.name}: checking its cues against the audio", flush=True)
                cues = checked_cues(path, track["analysis"], embedder)
            else:
                cues = pick_cues(track["analysis"])
            if args.repick:
                # Read the saved cues now, not when the run began: a cue Jason placed by
                # hand, even one saved a moment ago, stays exactly where he put it.
                bpm = track["analysis"].bpm
                gap = 16 * 60.0 / bpm if bpm > 0 else 4.0
                removed = store.removed_cues(track["id"])
                moved = moved_removals(cues, removed, gap)
                cues = paint(with_edited(store.get_cues(track["id"]), cues, gap, removed),
                             palette(store.cue_colors()))
            if not hot_cues(cues):
                print(f"{path.name}: no saved cues, skipped")
                continue
            if not path.is_file():
                print(f"{path.name}: file no longer exists at {path}, skipped")
                continue
            if not _plan_one(path, cues, args.replace):
                continue
            planned += 1
            if not args.yes:
                continue
            # This track, start to finish, before the next is looked at: the file and the
            # store never sit out of step for longer than one track's write.
            try:
                if args.replace:
                    serato.write_cues(path, cues, replace=True)
                    print(f"{path.name}: wrote {_cue_count(hot_cues(cues))}")
                else:
                    filled = serato.fill_empty_pads(path, cues)
                    start = _start_of(cues)
                    tagged = start is not None and write_start(path, start)
                    done = ([f"filled {_pads(filled)}"] if filled else []) + (
                        ["saved the start marker"] if tagged else [])
                    print(f"{path.name}: {' and '.join(done)}" if done
                          else f"{path.name}: already complete, nothing to do")
                if args.repick and args.replace:
                    store.save_cues(track["id"], cues, moved=moved)
                    store.set_cue_version(track["id"], MODEL_VERSION)
                    flags = [f for f in track["flags"] if not f.startswith(UNSURE_CUES_START)]
                    store.set_flags(track["id"], flags + cue_flags(cues))
            except serato.OldMarkersOnly:
                print(f"{path.name}: {OLD_MARKERS_ONLY}")
            except Exception as e:
                log.exception("%s: could not rewrite cues", path.name)
                print(f"{path.name}: could not write cues: {e}")
                failed += 1

    if not args.yes:
        if not planned:
            print("Nothing to rewrite.")
        elif args.replace:
            print("Nothing changed. Run again with --replace --yes to replace the cues in "
                  "these files; any cue you set by hand in them is lost.")
        else:
            print("Nothing changed. Run again with --yes to fill these pads.")
        return 1
    if failed:
        print(f"{failed} of {planned} files could not be rewritten; details in trackprep.log.")
        return 1
    return 0


OLD_MARKERS_ONLY = ("its cues are only in Serato's older cue block, which trackprep does not "
                    "add to; skipped, nothing changed")


def _plan_one(path: Path, cues: list[Cue], replace: bool) -> bool:
    """Say what would happen to one file; True when it has something to write."""
    try:
        if replace:
            lost = serato.cue_pads(path)
            now = (f"the cues now on {_pads(lost)} would be lost" if lost
                   else "it has no cues now")
            print(f"{path.name}: would replace its cues with the {_cue_count(hot_cues(cues))} trackprep "
                  f"saved; {now}")
            return True
        missing = serato.empty_pads(path, cues)
    except serato.OldMarkersOnly:
        print(f"{path.name}: {OLD_MARKERS_ONLY}")
        return False
    except Exception as e:
        log.exception("%s: could not read its cues", path.name)
        print(f"{path.name}: could not read its cues ({e}), skipped")
        return False
    start = _start_of(cues)
    try:
        needs_start = start is not None and read_start(path) != round(start, 3)
    except Exception:
        needs_start = False  # a tag that cannot be read is reported when the write is tried
    if not missing and not needs_start:
        print(f"{path.name}: already complete, every pad trackprep saved has a cue")
        return False
    would = ([f"fill {_pads([c.pad for c in missing])} with trackprep's saved cues"] if missing
             else []) + (["save the start marker"] if needs_start else [])
    print(f"{path.name}: would {' and '.join(would)}")
    return True


def _start_of(cues: list[Cue]) -> float | None:
    """Where the start marker among `cues` is, or None when there is none."""
    return next((c.seconds for c in cues if c.pad == START_PAD), None)


def _pads(pads: list[int]) -> str:
    """`pad 3`, `pads 3 and 5`, `pads 1, 3 and 5`."""
    names = [str(p) for p in sorted(pads)]
    if len(names) == 1:
        return f"pad {names[0]}"
    return f"pads {', '.join(names[:-1])} and {names[-1]}"


def _cue_count(cues: list[Cue]) -> str:
    return f"{len(cues)} cue" if len(cues) == 1 else f"{len(cues)} cues"


def _resolved(path: Path) -> Path:
    return Path(path).expanduser().resolve()
