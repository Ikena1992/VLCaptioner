"""Single source of truth for VLTagger pipeline stages."""

from __future__ import annotations

from dataset_files import CONVERSION_EXTENSIONS, iter_images

from dataclasses import dataclass
from pathlib import Path
import re
from source_tag_file import has_source_tags


ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Stage:
    script: str
    label: str
    optional_key: str | None = None


STAGES = (
    Stage("convert_images_to_webp.py", "Convert images to WebP"),
    Stage("fetch_danbooru_tags.py", "Fetch Danbooru / Gelbooru tags"),
    Stage("tag_images_with_wd14.py", "Generate image tags", "wd14"),
    Stage("tag_images_with_lighting.py", "Add lighting tags", "lighting_tags"),
    Stage("fetch_character_explanations.py", "Fetch character explanations"),
    Stage("create_vlm_character_descriptions.py", "Create character descriptions"),
    Stage("generate_torii_captions.py", "Generate Torii captions", "use_torii"),
    Stage("normalize_torii_captions.py", "Normalize Torii captions", "use_torii"),
    Stage("generate_gemma_captions.py", "Generate refined captions and finalize images"),
)


def stage_description(stage, overwrite_danbooru_txt=False, skip_wd14_high_confidence=False,
                      overwrite_caption_cache=False, overwrite_caption_files=False,
                      add_year_tag=False, add_copyright_tags=False, refiner_thinking=None, refiner_json=None,
                      lighting_tags=False, use_torii=False):
    if stage.optional_key == "use_torii" and not use_torii:
        return "Torii analysis is turned off"
    if stage.script == "tag_images_with_lighting.py":
        return "Append missing lighting tags; preserve existing tags" if lighting_tags else "Lighting tagging is turned off"
    if stage.script == "fetch_danbooru_tags.py":
        return "Replace existing source tags from matching posts" if overwrite_danbooru_txt else "Fetch source tags only for images without tags"
    if stage.script == "tag_images_with_wd14.py":
        return "Tag images without tags; keep existing tags" if skip_wd14_high_confidence else "Tag new images; add missing tags at 0.91 confidence"
    if stage.script == "generate_gemma_captions.py":
        text = "Replace caption files" if overwrite_caption_files else "Keep existing caption files"
        text += "; bypass refinement cache" if overwrite_caption_cache else "; reuse refinement cache"
        if refiner_thinking:
            text += "; thinking enabled"
        if refiner_json:
            text += "; regenerate JSON sidecars" if overwrite_caption_cache else "; create missing JSON sidecars"
        if add_year_tag:
            text += "; include upload year"
        if add_copyright_tags:
            text += "; include series tags"
        return text
    return {
        "convert_images_to_webp.py": "Convert supported originals; preserve existing WebP files",
        "fetch_character_explanations.py": "Fetch missing character references",
        "create_vlm_character_descriptions.py": "Generate missing character descriptions",
        "generate_torii_captions.py": "Reuse Torii reports; generate missing reports",
        "normalize_torii_captions.py": "Prepare Torii reports for refinement",
    }.get(stage.script, stage.label)


def stage_skip_reason(stage, image_folder, overwrite_danbooru_txt=False,
                      skip_wd14_high_confidence=False, cancelled=None, **options):
    if stage.optional_key == "use_torii" and not options.get("use_torii", False):
        return "Torii analysis is turned off"
    if stage.script == "tag_images_with_lighting.py" and not options.get("lighting_tags", False):
        return "Lighting tagging is turned off"
    def needs_tags(image):
        try:
            return not has_source_tags(image.with_suffix(".txt"))
        except (OSError, UnicodeError):
            # Let the actual step report and skip an unreadable source file.
            return True

    # Only stages with a file-dependent decision need to enumerate the folder.
    # Recheck after each stage because conversion and tag fetching change it.
    if stage.script == "convert_images_to_webp.py":
        if not any(iter_images(image_folder, CONVERSION_EXTENSIONS)):
            return "No images need WebP conversion"
        return None
    lookup = stage.script == "fetch_danbooru_tags.py"
    if not lookup and not (stage.script == "tag_images_with_wd14.py" and skip_wd14_high_confidence):
        return None
    for image in iter_images(image_folder):
        if cancelled and cancelled():
            return None
        if lookup:
            if not re.fullmatch(r"[0-9a-fA-F]{32}", image.stem):
                continue
            if overwrite_danbooru_txt:
                return None
        if needs_tags(image):
            return None
    if lookup:
        return "No matching image hashes need source-tag lookup"
    return "All images have tags; adding missing tags is turned off"


def stage_command(
    stage: Stage,
    python: str,
    overwrite_danbooru_txt=False,
    overwrite_caption_cache=False,
    skip_wd14_high_confidence=False,
    add_year_tag=False,
    add_copyright_tags=False,
    overwrite_caption_files=False,
    refiner_thinking=None,
    refiner_json=None,
    use_torii=False,
    lighting_tags=False,
):
    command = [python, str(ROOT / "data" / stage.script)]
    if stage.script == "generate_gemma_captions.py":
        if use_torii:
            command.append("--use-torii")
        for flag, enabled in (("refiner-thinking", refiner_thinking), ("refiner-json", refiner_json)):
            if enabled is not None:
                command.append("--" + ("" if enabled else "no-") + flag)
        for enabled, flag in (
            (overwrite_caption_cache, "--overwrite-caption-cache"),
            (overwrite_caption_files, "--overwrite-caption-files"),
            (add_year_tag, "--add-year-tag"),
            (add_copyright_tags, "--add-copyright-tags"),
        ):
            if enabled:
                command.append(flag)
    elif stage.script == "fetch_danbooru_tags.py" and overwrite_danbooru_txt:
        command.append("--overwrite-existing-txt")
    elif stage.script == "tag_images_with_wd14.py" and skip_wd14_high_confidence:
        command.append("--skip-high-confidence-missing-tags")
    return command
