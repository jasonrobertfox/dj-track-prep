"""The `trackprep` command: `run`, `process <file>` and `rewrite-cues`."""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

from trackprep import serato
from trackprep.config import Settings, load_settings
from trackprep.models import Cue
from trackprep.moods import MoodModel
from trackprep.pipeline import Pipeline, ProcessResult, configure_logging
from trackprep.store import Store
from trackprep.structure import get_structure_model
from trackprep.watcher import Watcher

log = logging.getLogger(__name__)

MODELS_MISSING = ("Mood tagging needs the 'models' extra, which is not installed: "
                  "pip install 'trackprep[models]'")
CLAP_NOT_CACHED = ("The mood model is not in the local Hugging Face cache yet, so mood tagging "
                   "cannot start (details in trackprep.log).")
EVERY_TRACK = -1  # SQLite reads a negative LIMIT as no limit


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
    if not _models_installed():
        raise SetupError(MODELS_MISSING)
    from trackprep.moods import ClapEmbedder

    try:
        embedder = ClapEmbedder()
    except RuntimeError as e:
        log.error("%s", e)
        raise SetupError(CLAP_NOT_CACHED) from e
    try:
        structure = get_structure_model(settings)
    except ValueError as e:
        raise SetupError(f"Check structure_package in the config file: {e}.") from e
    mood_model = MoodModel()
    mood_model.fit(store.confirmed_examples(), store.vocabulary())
    # The optional title lookup is not wired in yet; the pipeline works without it.
    return Pipeline(settings, store, structure, embedder, mood_model, identify=None)


def _models_installed() -> bool:
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except (ImportError, OSError):  # OSError: a torch build whose native libraries fail to load
        return False
    return True


# -- run and process -----------------------------------------------------------------------

def _run(settings: Settings, args: argparse.Namespace) -> int:
    settings.ensure_folders()
    with Store(settings.db_path) as store:
        try:
            pipeline = build_pipeline(settings, store)
        except SetupError as e:
            print(e)
            return 1
        print(f"Watching {settings.inbox} for new tracks. Press Ctrl+C to stop.", flush=True)
        serve(settings, pipeline)
    print("Stopped.")
    return 0


def serve(settings: Settings, pipeline: Pipeline) -> None:
    """Everything `trackprep run` keeps running until Ctrl+C.

    Only the Inbox watcher for now; the review page is to be started here, alongside it.
    """
    def on_ready(path: Path) -> None:
        _report(path, pipeline.process(path))

    Watcher(settings.inbox, on_ready).run_forever()


def _process(settings: Settings, args: argparse.Namespace) -> int:
    path = Path(args.file).expanduser()
    if not path.is_file():
        print(f"No such file: {path}")
        return 1
    if path.resolve().parent != settings.inbox.resolve():
        print(f"{path.name} is not in the Inbox folder; move it into {settings.inbox} "
              "and run this again.")
        return 1
    with Store(settings.db_path) as store:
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
    with Store(settings.db_path) as store:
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
