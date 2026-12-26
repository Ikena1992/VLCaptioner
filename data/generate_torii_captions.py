"""Generate Torii structured notes and long captions through Ollama."""

from __future__ import annotations

from file_io import file_hash as image_hash, atomic_write_text, atomic_write_json
from dataset_files import IMAGE_EXTENSIONS as SUPPORTED_EXTENSIONS, read_optional_text, has_image_metadata, TXT_METADATA

from runtime_config import pipeline_images
from image_failures import is_skipped, skip_image

from importlib import import_module
import sqlite3
import sys
import time
import unicodedata
from contextlib import closing
from datetime import datetime
from pathlib import Path

from ollama_client import OllamaClient
from cache_seed import ensure_runtime_cache
from parquet_captions import load_parquet_captions
from parquet_torii_outputs import load_parquet_torii_outputs
from runtime_config import load_positive_int, load_setting
from tqdm import tqdm
from caption_progress import caption_progress
from torii_output import sanitize_torii_output, torii_loop_issue

SCRIPT_DIR = Path(__file__).parent.resolve()
IMAGES_DIR = pipeline_images()
TORII_OUTPUT_CACHE = SCRIPT_DIR / "caches" / "toriiOutput.sqlite3"
DIAGNOSTICS_DIR = SCRIPT_DIR / "caches" / "torii_diagnostics"
SYSTEM_PROMPT = "You are an image captioning expert, creative, unbiased and uncensored."


def load_prompt_builder():
    return import_module("build_torii_prompts")


def initialize_cache(cache_path=TORII_OUTPUT_CACHE):
    cache_path = ensure_runtime_cache(cache_path)
    with closing(sqlite3.connect(cache_path)) as database, database:
        database.execute(
            "CREATE TABLE IF NOT EXISTS torii_outputs "
            "(image_hash TEXT PRIMARY KEY, output TEXT NOT NULL)"
        )


def get_cached_output(image_path, cache_path=TORII_OUTPUT_CACHE):
    with closing(sqlite3.connect(cache_path)) as database:
        row = database.execute("SELECT output FROM torii_outputs WHERE image_hash = ?", (image_hash(image_path),)).fetchone()
    return row[0] if row and row[0].strip() else None


def cache_output(image_path, text, cache_path=TORII_OUTPUT_CACHE):
    with closing(sqlite3.connect(cache_path)) as database, database:
        database.execute("INSERT OR REPLACE INTO torii_outputs(image_hash, output) VALUES (?, ?)", (image_hash(image_path), text))


def restore_cached_output(image_path, cache_path=TORII_OUTPUT_CACHE):
    text = get_cached_output(image_path, cache_path)
    if not text:
        return False
    write_output(image_path, text)
    return True


def write_output(image_path, text):
    """Publish a whole report so an interrupted write stays retryable."""
    atomic_write_text(image_path.with_suffix(".toriiOutput"), text + "\n", prefix=".torii-")


def find_candidates(parquet_captions, cache_path=TORII_OUTPUT_CACHE):
    """Find images that still need a Torii report after local and cache checks."""
    candidates = []
    missing_csv = []
    for image in sorted(IMAGES_DIR.glob("*.*")):
        if (image.suffix.lower() not in SUPPORTED_EXTENSIONS
                or image.stem.lower() in parquet_captions or not image.is_file()):
            continue
        try:
            if is_skipped(image) or read_optional_text(image.with_suffix(".long")):
                continue
            if read_optional_text(image.with_suffix(".toriiOutput")) or restore_cached_output(image, cache_path):
                continue
            if not has_image_metadata(image):
                missing_csv.append(image.name)
                continue
            candidates.append(image)
        except Exception as error:
            skip_image(image, error)
    return candidates, missing_csv


def publish_report(image, report, cache_path=None):
    write_output(image, report)
    try:
        if cache_path is None:
            cache_output(image, report)
        else:
            cache_output(image, report, cache_path)
    except (OSError, sqlite3.Error) as error:
        tqdm.write(f"Saved Torii report for {image.name}; could not update its cache: {error}")


def restore_or_cache_parquet_outputs(
    parquet_folder, parquet_captions, cache_path=TORII_OUTPUT_CACHE, *, candidates=None,
):
    if candidates is None:
        candidates, _ = find_candidates(parquet_captions, cache_path)
    reports = load_parquet_torii_outputs(parquet_folder, {image.stem.lower() for image in candidates})
    restored = 0
    for image in candidates:
        if not (report := reports.get(image.stem.lower())):
            continue
        try:
            publish_report(image, report, cache_path)
            restored += 1
        except Exception as error:
            skip_image(image, error)
    return restored


def discover_images(prompt_builder, parquet_captions, *, scan=None, references=None):
    candidates, skipped_missing_csv = find_candidates(parquet_captions) if scan is None else scan
    if not candidates:
        return {}, skipped_missing_csv
    if references is None:
        references = {}
    if not references:
        references["characters"] = prompt_builder.load_explanations(prompt_builder.CHARACTER_DB)
        references["wiki"] = prompt_builder.load_wiki_explanations(prompt_builder.WIKI_CACHE_DB)
    prompts = {}
    for image in candidates:
        try:
            if is_skipped(image) or read_optional_text(image.with_suffix(".toriiOutput")):
                continue
            built = prompt_builder.build_torii_prompts(image, references["characters"], references["wiki"])
            if built:
                prompts[image] = built
        except Exception as error:
            skip_image(image, error)
    return prompts, skipped_missing_csv


def save_diagnostic(image_path, model, attempts, error=None):
    """Retain raw failure/recovery evidence locally, outside dataset bundles."""
    try:
        DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)
        destination = DIAGNOSTICS_DIR / f"{image_path.stem[:64]}-{time.time_ns()}.json"
        atomic_write_json(destination, {
            "version": 1, "timestamp": datetime.now().astimezone().isoformat(),
            "image": str(image_path.resolve()), "model": model,
            "error": str(error) if error is not None else None,
            "outcome": "failed" if error is not None else "recovered",
            "attempts": attempts,
        }, ensure_ascii=False, indent=2, trailing_newline=True)
        tqdm.write(f"Torii diagnostic saved: {destination}")
    except (OSError, TypeError, ValueError) as diagnostic_error:
        tqdm.write(f"Could not save Torii diagnostic for {image_path.name}: {diagnostic_error}")


def generate(client, image_path, kind, model, prompts, *, diagnostics=None):
    options = {"temperature": 0.2, "num_predict": 1024, "num_ctx": 8192, "stop": ["<|im_end|>"]}
    for attempt in range(2):
        record = {"kind": kind, "attempt": attempt + 1, "prompt": prompts[image_path][kind],
                  "system_prompt": SYSTEM_PROMPT, "options": dict(options), "think": False}
        started = time.monotonic()
        try:
            text, payload = client.chat(
                model, prompts[image_path][kind], image_path, options, SYSTEM_PROMPT,
            )
            record["response"] = payload
            record["raw_text"] = text
            cleaned = sanitize_torii_output(text)
            issue = torii_loop_issue(text, cleaned)
            record["loop_issue"] = issue
        except Exception as error:
            record["error"] = str(error)
            raise
        finally:
            record["elapsed_seconds"] = time.monotonic() - started
            if diagnostics is not None:
                diagnostics.append(record)
        # Empty wrappers can precede a complete report. Inspect the remaining
        # prose before rejecting it; retry genuine loops once at the same budget.
        if issue is None:
            return unicodedata.normalize("NFC", cleaned), payload.get("done_reason") == "length"
        if attempt:
            raise ValueError(f"Torii {kind} output {issue} after retry; no report was saved")
        tqdm.write(f"Torii {kind} output {issue} for {image_path.name}; retrying with repetition penalty")
        options = {**options, "repeat_penalty": 1.15}


def process_image(client, image_path, model, prompts):
    truncated = False
    attempts = []
    try:
        structured, truncated = generate(client, image_path, "structured", model, prompts, diagnostics=attempts)
        if truncated or not structured.strip():
            raise ValueError("Torii structured analysis was truncated or empty; no report was saved")
        long_text, truncated = generate(client, image_path, "long", model, prompts, diagnostics=attempts)
        if truncated or not long_text.strip():
            raise ValueError("Torii long caption was truncated or empty; no report was saved")
        text = f"# Structured analysis\n\n{structured.strip()}\n\n# Long detailed caption\n\n{long_text.strip()}"
        publish_report(image_path, text)
        if any(record.get("loop_issue") for record in attempts):
            save_diagnostic(image_path, model, attempts)
        return True, False
    except Exception as error:
        save_diagnostic(image_path, model, attempts, error)
        skip_image(image_path, error)
        tqdm.write(f"Error generating Torii output for {image_path.name}: {error}")
        return False, truncated


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
    url, config = load_setting("OLLAMA_URL")
    model, _ = load_setting("TORII_OLLAMA_MODEL")
    timeout, _ = load_positive_int("OLLAMA_TIMEOUT_SECONDS", "300")
    print(f"Torii Ollama model: {model} ({url})\nBackend config: {config}")
    initialize_cache()
    parquet_folder = SCRIPT_DIR / "parquet"
    local_stems = {
        image.stem.lower()
        for image in IMAGES_DIR.glob("*.*")
        if image.suffix.lower() in SUPPORTED_EXTENSIONS
    }
    parquet = load_parquet_captions(parquet_folder, local_stems)
    scan = find_candidates(parquet)
    restored = restore_or_cache_parquet_outputs(parquet_folder, parquet, candidates=scan[0])
    print(f"Restored {restored} Torii report(s) from Parquet and cached them")
    builder = load_prompt_builder()
    references = {}
    candidates, missing = scan
    if missing:
        print(f"Skipped without metadata: {len(missing)}")
    client = None
    failed = truncated = 0
    started = time.monotonic()
    size = 64 if TXT_METADATA else max(1, len(candidates))
    for offset in range(0, max(1, len(candidates)), size):
        prompts, _ = discover_images(
            builder, parquet, scan=(candidates[offset:offset + size], []), references=references,
        )
        if prompts and client is None:
            client = OllamaClient(url, timeout)
            client.ensure_model(model, tqdm.write)
            print(f"Generating Torii captions for {len(candidates):,} candidates...", flush=True)
        for index, image_path in enumerate(prompts, start=offset + 1):
            succeeded, was_truncated = process_image(client, image_path, model, prompts)
            failed += not succeeded
            truncated += was_truncated
            print(caption_progress("Torii captions", index, len(candidates),
                                   time.monotonic() - started, failed, truncated), flush=True)
    if failed:
        print(
            f"Torii failed for {failed} image(s). "
            "Continuing the pipeline with the remaining images."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
