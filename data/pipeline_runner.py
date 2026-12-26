"""Command-line runner for the shared VLTagger pipeline."""

import argparse
import subprocess
import sys
import os
from contextlib import ExitStack
import caption_queue
from image_failures import ENV_KEY, reset_failures, failures
from runtime_config import pipeline_images

from pipeline import ROOT, STAGES, stage_command, stage_skip_reason, stage_description


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--skip-wd14",
        action="store_true",
        help="Skip adding high-confidence WD14 tags to existing TXT files.",
    )
    parser.add_argument("--overwrite-danbooru-txt", action="store_true")
    parser.add_argument("--overwrite-caption-cache", action="store_true")
    parser.add_argument("--overwrite-caption-files", action="store_true")
    parser.add_argument("--add-year-tag", action="store_true")
    parser.add_argument("--add-copyright-tags", action="store_true")
    parser.add_argument("--use-torii", action="store_true", help="Generate and use optional Torii reports.")
    parser.add_argument("--refiner-thinking", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--refiner-json", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--lighting-tags", action="store_true", help="Append Booru Lighting Tagger tags.")
    args = parser.parse_args()
    with ExitStack() as locks:
        for acquire, message in (
            (caption_queue.worker_lock, "Another caption worker or file transfer is active."),
            (caption_queue.downloader_lock, "Wait for downloads to finish before starting CLI captioning."),
        ):
            handle = acquire()
            if handle is None:
                print(message, file=sys.stderr)
                return 1
            locks.enter_context(handle)
        return run_pipeline(args)


def run_pipeline(args):
    """Run stages while main holds both dataset-operation locks."""
    images = pipeline_images()
    images.mkdir(parents=True, exist_ok=True)
    os.environ[ENV_KEY] = reset_failures()
    options = dict(overwrite_danbooru_txt=args.overwrite_danbooru_txt,
                   overwrite_caption_cache=args.overwrite_caption_cache,
                   skip_wd14_high_confidence=args.skip_wd14,
                   add_year_tag=args.add_year_tag, add_copyright_tags=args.add_copyright_tags,
                   overwrite_caption_files=args.overwrite_caption_files,
                   refiner_thinking=args.refiner_thinking, refiner_json=args.refiner_json,
                   lighting_tags=args.lighting_tags, use_torii=getattr(args, "use_torii", False))
    for stage in STAGES:
        reason = stage_skip_reason(stage, images, **options)
        if reason:
            print(f"Skipped {stage.label}: {reason}", flush=True)
            continue
        print(f"\n=== {stage.label} ===", flush=True)
        print(stage_description(stage, **options), flush=True)
        result = subprocess.run(
            stage_command(
                stage,
                sys.executable,
                args.overwrite_danbooru_txt,
                args.overwrite_caption_cache,
                args.skip_wd14,
                args.add_year_tag,
                args.add_copyright_tags,
                args.overwrite_caption_files,
                args.refiner_thinking, args.refiner_json, use_torii=options["use_torii"],
            ),
            cwd=ROOT,
            env={**os.environ, "VLCAPTIONER_TXT_METADATA": "1"},
        )
        if result.returncode:
            return result.returncode
    print(f"\nRun finished. Skipped images: {len(failures())}. Originals are kept for retry.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
