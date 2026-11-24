"""The `trackprep` command: `run`, `process <file>` and `rewrite-cues`."""
from __future__ import annotations

import os

# Before anything can import huggingface_hub or transformers: never contact huggingface.co
# while preparing tracks, even when the network is up. The models are already in the local
# cache from the install. A value already set (say to "0") is left as it is.
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import argparse  # noqa: E402 -- the two settings above must come first
import logging
import threading
from pathlib import Path

import uvicorn

from trackprep import serato
from trackprep.config import Settings, load_settings
from trackprep.lookup import make_identify
from trackprep.models import Cue
from trackprep.moods import ModelsUnavailable, MoodModel
from trackprep.pipeline import Pipeline, ProcessResult, configure_logging
from trackprep.store import Store
from trackprep.structure import get_structure_model
from trackprep.watcher import Watcher

log = logging.getLogger(__name__)

CLAP_NOT_CACHED = ("The mood model is not in the local Hugging Face cache yet, so mood tagging "
                   "cannot start (details in trackprep.log).")
EVERY_TRACK = -1  # SQLite reads a negative LIMIT as no limit

WEB_HOST = "0.0.0.0"  # every interface, so a phone on the home network can open the page
WEB_PORT = 8765
WATCH_INTERVAL = 5.0  # seconds between Inbox polls
WATCHER_THREAD = "trackprep-inbox-watcher"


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
    settings = load_settings()
    configure_logging(settings)
    return args.handler(settings, args)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trackprep", description="Tag, rename and cue mp3s for DJ software.")
    commands = parser.add_subparsers(dest="command", metavar="command")

    run = commands.add_parser("run", help="watch the Inbox folder and process each new track")
    run.set_defaults(handler=_run)

    process = commands.add_parser("process", help="process one file that is already in Inbox")
    process.add_argument("file", help="an mp3 in the Inbox folder")
    process.set_defaults(handler=_process)

    rewrite = commands.add_parser(
        "rewrite-cues",
        help="put trackprep's saved cues back into files, replacing the cues they hold now")
    which = rewrite.add_mutually_exclusive_group(required=True)
    which.add_argument("--all", action="store_true", help="every track trackprep has processed")
    which.add_argument("file", nargs="?", help="one processed track")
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
        app = create_app(settings, web_store, pipeline.mood_model)
        watcher.start()
        try:
            _run_web_server(app)
        finally:
            stop.set()
            if processing.is_set():
                print("Finishing the track being processed...", flush=True)
            watcher.join()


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
        print(f"{path.name} is not in the Inbox folder; move it into {settings.inbox} "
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
    if result.ok:
        print(f"{path.name}: filed in Set Bucket as {result.final_path.name}", flush=True)
    else:
        print(f"{path.name}: not processed -- {result.reason}. See the Needs attention folder.",
              flush=True)


# -- rewrite-cues --------------------------------------------------------------------------

def _rewrite_cues(settings: Settings, args: argparse.Namespace) -> int:
    with Store(settings.db_path, settings.mood_prompts) as store:
        tracks = list(reversed(store.recent_tracks(limit=EVERY_TRACK)))  # oldest first
        if not args.all:
            target = _resolved(Path(args.file))
            tracks = [t for t in tracks if _resolved(t["path"]) == target]
            if not tracks:
                print(f"No track trackprep has processed is at {args.file}.")
                return 1
        plan: list[tuple[Path, list[Cue]]] = []
        for track in tracks:
            path, cues = track["path"], store.get_cues(track["id"])
            if not cues:
                print(f"{path.name}: no saved cues, skipped")
            elif not path.is_file():
                print(f"{path.name}: file no longer exists at {path}, skipped")
            else:
                print(f"{path.name}: will replace its cues with the {_cue_count(cues)} "
                      "trackprep saved")
                plan.append((path, cues))

    if not args.yes:
        if plan:
            print("Nothing changed. Run again with --yes to replace the cues in these files.")
        else:
            print("Nothing to rewrite.")
        return 1

    failed = 0
    for path, cues in plan:
        try:
            serato.write_cues(path, cues, replace=True)
        except Exception as e:
            log.exception("%s: could not rewrite cues", path.name)
            print(f"{path.name}: could not write cues: {e}")
            failed += 1
        else:
            print(f"{path.name}: wrote {_cue_count(cues)}")
    if failed:
        print(f"{failed} of {len(plan)} files could not be rewritten; details in trackprep.log.")
        return 1
    return 0


def _cue_count(cues: list[Cue]) -> str:
    return f"{len(cues)} cue" if len(cues) == 1 else f"{len(cues)} cues"


def _resolved(path: Path) -> Path:
    return Path(path).expanduser().resolve()
