"""Share per-image failures between subprocesses in one pipeline run."""
from file_io import atomic_write_json, file_signature
from functools import lru_cache
import json
import os
from pathlib import Path
import tempfile

ENV_KEY = "VLCAPTIONER_RUN_FAILURES"


def reset_failures():
    folder = Path(__file__).resolve().parent / "caches"
    folder.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix="run_failures_", suffix=".json", dir=folder)
    with os.fdopen(handle, "w", encoding="utf-8") as output:
        output.write("{}")
    return name


def failures(path=None):
    path = path or os.environ.get(ENV_KEY)
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else {}


def image_key(image):
    return str(Path(image).resolve().with_suffix("")).casefold()


@lru_cache(maxsize=1)
def _failure_keys(path, signature):
    # Stages publish updates via atomic replacement. Keep only the keys from
    # the current revision, never the mutable records used by writers.
    return frozenset(failures(path))


def is_skipped(image):
    report = os.environ.get(ENV_KEY)
    if not report:
        return False
    path = Path(report)
    keys = _failure_keys(path, file_signature(path))
    return bool(keys) and image_key(image) in keys


def skip_image(image, error):
    from ollama_client import OllamaUnavailableError
    cause = error
    seen = set()
    while isinstance(cause, BaseException) and id(cause) not in seen:
        if isinstance(cause, OllamaUnavailableError):
            raise cause
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    path = os.environ.get(ENV_KEY)
    if path:
        records = failures(path)
        records[image_key(image)] = str(error)
        target = Path(path)
        atomic_write_json(target, records)
    print(f"Skipped image: {Path(image).name}: {error}. Continuing with remaining images.", flush=True)
