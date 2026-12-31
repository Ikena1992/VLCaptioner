"""Generate final long and short captions with the configured Ollama model."""

from __future__ import annotations

from caption_terminology import unsupported_skin_shine
from file_io import file_hash, file_signature, atomic_write_text, read_optional_bytes, rollback_sidecar
from dataset_files import (
    TXT_METADATA, companion_paths, has_image_metadata, iter_images,
    read_image_metadata, read_optional_text,
)

from runtime_config import load_bool, pipeline_images
from image_failures import is_skipped, skip_image

import argparse
import hashlib
import json
from functools import cached_property
from importlib import import_module
import os
import random
import re
import sqlite3
import sys
import time
import unicodedata
from pathlib import Path

from ollama_client import OllamaClient, OllamaUnavailableError
from cache_seed import ensure_runtime_cache
from parquet_captions import load_parquet_captions
from runtime_config import load_positive_int, load_setting
from tqdm import tqdm
from caption_progress import caption_progress
from check_caption_quality import caption_text_issues

import create_clean_tag_files as tag_files
import finalize_caption_dataset as finalizer

SCRIPT_DIR = Path(__file__).parent.resolve()
IMAGES_DIR = pipeline_images()
CAPTION_CACHE = SCRIPT_DIR / "caches" / "captionResultsCache.sqlite3"
CAPTION_MAX_NEW_TOKENS = {"short": 384, "long": 1536}
DEFAULT_CAPTION_CONTEXT_SIZE = 65536


class CaptionReviewError(RuntimeError):
    def __init__(self, kind, text, issues):
        super().__init__("; ".join(issues))
        self.kind = kind
        self.text = text


class LazyModelClient:
    """Check or pull an explicit model only when inference is actually needed."""
    def __init__(self, client):
        self.client = client
        self.ready_models = set()

    def chat(self, model, *args, **kwargs):
        if model not in self.ready_models:
            self.client.ensure_model(model, tqdm.write)
            self.ready_models.add(model)
        return self.client.chat(model, *args, **kwargs)


_CLOSING_COMMENTARY = re.compile(
    r"(?<=[.!?])\s+The overall (?:composition|scene) "
    r"(?:focuses on|emphasizes|highlights|is centered on|is explicit\b)"
    r'[^.!?"“”]*[.!?]\Z',
    re.IGNORECASE,
)


# Match only generic absence commentary, leaving scene-specific negatives
# (e.g. "a sign with no lettering on its back") and quoted dialogue intact.
_ABSENT_ITEMS = (
    r"(?:(?:other|visible|additional|legible) )*"
    r"(?:text|writing|lettering|logos?|watermarks?|objects?|elements?|props?)"
)
_ABSENT_LIST = _ABSENT_ITEMS + rf"(?:(?:, |,? (?:or|and) ){_ABSENT_ITEMS})*"
_ABSENCE_COMMENT = re.compile(
    rf'(?P<quote>"[^"]*"|“[^”]*”|‘[^’]*’)|'
    rf'(?P<sentence>(?:^|(?<=[.!?]) )(?:there (?:is|are) )?no {_ABSENT_LIST}'
    rf'(?:(?: is| are)? (?:visible|present|shown|depicted|seen))?'
    rf'(?: (?:in the (?:background|image|scene|frame)|anywhere))?\.(?= |$))|'
    rf'(?P<clause>,? (?:with no|without(?: any)?) (?:{_ABSENT_LIST}|other visible details?)'
    rf'(?: (?:visible|present|shown))?(?=\.(?: |$)|$))',
    re.IGNORECASE,
)


def omit_absence_commentary(text):
    return _ABSENCE_COMMENT.sub(lambda m: m.group("quote") or "", text).strip()


def validate_caption(text, kind, payload=None, *, prompt="", reference=""):
    normalized = normalize_caption_output(text)
    if prompt and kind in {"long", "short"}:
        normalized = omit_absence_commentary(normalized)
    issues = caption_text_issues(normalized, f".{kind}")
    if not normalized:
        issues = [f"{kind.capitalize()} caption was empty after normalization"]
    if kind == "long" and prompt and not issues:
        # Restrict cleanup to a standalone final sentence, never a quoted block.
        normalized = _CLOSING_COMMENTARY.sub("", normalized)
    if kind == "short" and normalized:
        body = caption_reference(normalized)
        count = len(body.split())
        if count > 85:
            issues.append(f"Short caption has {count} words. Rewrite in 40-65 words, maximum 85")
        if reference and body.casefold().split() == reference.casefold().split():
            issues.append("Short caption repeats the long caption. Write a new concise summary")
    if unsupported_skin_shine(normalized, prompt):
        issues.append("Omit skin shine because the shiny_skin tag is absent")
    if payload and payload.get("done_reason") == "length":
        issues.append(f".{kind} response truncated at the token limit")
    if issues:
        raise CaptionReviewError(kind, normalized, issues)
    return normalized


def send_caption_to_review(image_path, error):
    sources = [image_path, *companion_paths(image_path)]
    finalizer.publish_files(sources, {
        image_path.with_suffix(f".{error.kind}").name: error.text,
        image_path.with_suffix(".review.json").name: json.dumps(
            {"reason": str(error), "caption_kind": error.kind}, ensure_ascii=False),
    }, review_issues=[str(error)])
    tqdm.write(f"REVIEW {image_path.name}: {error}")


def is_context_size_error(error):
    return "exceeds the available context size" in str(error).casefold()


def is_token_repeat_error(error):
    return "token repeat limit reached" in str(error).casefold()


def load_prompt_builder():
    return import_module("build_gemma_prompts")


def initialize_cache(cache_path=CAPTION_CACHE):
    cache_path = ensure_runtime_cache(cache_path)
    database = sqlite3.connect(cache_path)
    try:
        database.execute(
            "CREATE TABLE IF NOT EXISTS captions (cache_key TEXT PRIMARY KEY, "
            "image_hash TEXT NOT NULL, caption_kind TEXT NOT NULL, model TEXT NOT NULL, "
            "prompt TEXT NOT NULL, caption TEXT NOT NULL)"
        )
        database.execute(
            "CREATE INDEX IF NOT EXISTS captions_by_image "
            "ON captions(image_hash, caption_kind, model)"
        )
        database.commit()
    finally:
        database.close()


def caption_reference(text, artist_names=()):
    """Remove sidecar attribution without normalizing literal scene writing."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return strip_artist_prefix(text, artist_names)


def canonical_cache_prompt(prompt):
    """Ignore presentation differences without dropping scene data or rules."""
    prompt = prompt.replace("\r\n", "\n").replace("\r", "\n")
    # Removing a standalone Torii thinking heading used to leave extra blank
    # lines after this report heading. No literal scene text is changed here.
    prompt = re.sub(r"(<torii_report>\n# Structured analysis[ \t]*\n)(?:[ \t]*\n)+",
                    r"\1\n", prompt)
    prompt = re.sub(r"(\n\n# Long caption to summarize\n<long_caption>\n)(.*?)"
                    r"(\n</long_caption>\nSummarize this caption using the short-caption task "
                    r"and source priorities above\.)(?=\nRefiner thinking mode: enabled\.\Z|\Z)",
                    lambda match: match[1] + caption_reference(match[2]) + match[3],
                    prompt, flags=re.DOTALL)
    prompt = re.sub(
        r"(\nOriginal caption reference:\n)(.*?)(\nRefiner thinking mode: (?:True|False))\Z",
        lambda match: match[1] + caption_reference(match[2]) + match[3],
        prompt, flags=re.DOTALL,
    )
    return prompt


def _cache_key(image_digest, caption_kind, model, prompt):
    digest = hashlib.sha256()
    digest.update(bytes.fromhex(image_digest))
    digest.update(f"\0{caption_kind}\0{model}\0{prompt}".encode("utf-8"))
    return digest.hexdigest()


def caption_cache_key(image_path, caption_kind, model, prompt):
    return _cache_key(file_hash(image_path), caption_kind, model,
                      canonical_cache_prompt(prompt))


class _RefinementImage:
    """Share one lazy digest across the outputs of a single refinement."""

    def __init__(self, path):
        self.path = Path(path)
        self.identity = self._identity()
        self._digest = None
        self._published = []

    def _identity(self):
        try:
            return file_signature(self.path)
        except FileNotFoundError:
            return None

    @cached_property
    def artist_names(self):
        return load_artist_names(self.path)

    def check(self):
        if self._identity() != self.identity:
            # A checkpoint or pair written before the next request belongs to
            # the previous image. Keep unrelated user edits to those files.
            while self._published:
                path, published, previous = self._published.pop()
                rollback_sidecar(path, published, previous)
            raise ValueError("Image changed during refinement. Retry the image.")

    def digest(self):
        self.check()
        if self._digest is None:
            self._digest = file_hash(self.path)
            self.check()
        return self._digest

    def write_caption(self, path, text, *, newline=None):
        self.check()
        previous = read_optional_bytes(path)
        atomic_write_text(path, text, newline=newline)
        return self.record_output(path, text, previous, newline)

    def record_output(self, path, text, previous, newline=None):
        published = text.replace("\n", newline or os.linesep).encode()
        self._published.append((path, published, previous))
        self.check()
        return published, previous


def get_cached_caption(image_path, caption_kind, model, prompt, cache_path=CAPTION_CACHE, *, _snapshot=None):
    image_digest = (_snapshot or _RefinementImage(image_path)).digest()
    canonical = canonical_cache_prompt(prompt)
    database = sqlite3.connect(cache_path)
    try:
        row = None
        keys = [_cache_key(image_digest, caption_kind, model, canonical)]
        if canonical != prompt:
            keys.append(_cache_key(image_digest, caption_kind, model, prompt))
        for key in keys:
            # Check stored inputs as well as the hash: previous normalizers
            # could collapse meaningful spacing or line breaks in references.
            candidate = database.execute(
                "SELECT image_hash, caption_kind, model, prompt, caption "
                "FROM captions WHERE cache_key = ?", (key,),
            ).fetchone()
            if (candidate is not None and candidate[:3] == (image_digest, caption_kind, model)
                    and isinstance(candidate[3], str) and isinstance(candidate[4], str)
                    and candidate[4].strip()
                    and canonical_cache_prompt(candidate[3]) == canonical):
                row = (candidate[4],)
                break
        if row is None:
            candidates = database.execute(
                "SELECT prompt, caption FROM captions "
                "WHERE image_hash = ? AND caption_kind = ? AND model = ? ORDER BY rowid DESC",
                (image_digest, caption_kind, model),
            )
            for cached_prompt, caption in candidates:
                if (isinstance(cached_prompt, str) and isinstance(caption, str)
                        and caption.strip()
                        and canonical_cache_prompt(cached_prompt) == canonical):
                    row = (caption,)
                    break
    finally:
        database.close()
    return row[0] if row else None


def save_cached_caption(image_path, caption_kind, model, prompt, caption, cache_path=CAPTION_CACHE, *, _snapshot=None):
    if caption_kind == "json":
        from PIL import Image, ImageOps
        from refiner_json import validate_json
        with Image.open(image_path) as image:
            width, height = ImageOps.exif_transpose(image).size
        caption = validate_json(caption, width, height)
    else:
        caption = validate_caption(caption, caption_kind, prompt=prompt)
    image_digest = (_snapshot or _RefinementImage(image_path)).digest()
    database = sqlite3.connect(cache_path)
    try:
        database.execute(
            "INSERT OR REPLACE INTO captions(cache_key, image_hash, caption_kind, model, prompt, caption) VALUES (?, ?, ?, ?, ?, ?)",
            (_cache_key(image_digest, caption_kind, model, canonical_cache_prompt(prompt)),
             image_digest, caption_kind, model, prompt, caption),
        )
        database.commit()
    finally:
        database.close()


def normalize_caption_output(text):
    text = unicodedata.normalize("NFC", text.strip())
    text = text.split("END_CAPTION", 1)[0].strip()
    text = re.sub(r"^\s*</?format>\s*$", "", text, flags=re.MULTILINE)
    text = re.sub(
        r"(?im)^\s*#+\s*(?:[12]\.\s*)?(?:Short|Long|Detailed) (?:description|caption)\s*:?\s*$",
        "", text,
    )
    text = re.sub(r"(?m)^\s*>\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        text = text[1:-1].strip()
    return text


def load_artist_names(image_path):
    """Read the comma-separated artist tags from the image's metadata."""
    row = read_image_metadata(image_path)
    raw_artists = row.get("artists") or row.get("artist") or ""
    return [artist.strip() for artist in raw_artists.split(",") if artist.strip()]


def add_artist_prefix(caption, artist_names):
    """Replace leading artist attribution with one canonical metadata-derived prefix."""
    formatted_artists = [
        artist if artist.startswith("@") else f"@{artist}"
        for artist in artist_names
        if artist.strip()
    ]
    if not formatted_artists:
        return caption

    caption = strip_artist_prefix(caption, artist_names)
    prefix = f"Drawn by {', '.join(formatted_artists)}. "
    return prefix + caption


def strip_artist_prefix(caption, artist_names=()):
    # Recognize known CSV credits first, including dots followed by spaces in
    # artist names. Legacy credits without @ require a metadata match so scene
    # prose such as "Drawn by two horses, a carriage ..." stays intact.
    names = [name.strip().lstrip("@") for name in artist_names if name.strip()]
    credits = names + [", ".join(names)] if names else []
    credits += ["@" + name for name in names]
    if names:
        credits.append(", ".join("@" + name for name in names))
    credits.sort(key=len, reverse=True)
    while True:
        match = None
        for credit in credits:
            match = re.match(r"\s*Drawn\s+by\s+" + re.escape(credit) + r"\.(?:\s+|$)",
                             caption, flags=re.IGNORECASE)
            if match:
                break
        if match is None:
            match = re.match(r"\s*Drawn\s+by\s+([^\r\n]*?)\.(?:\s+|$)",
                             caption, flags=re.IGNORECASE)
            if not match or not all(name.strip().startswith("@") and len(name.strip()) > 1
                                    for name in match[1].split(",")):
                return caption
        caption = caption[match.end():]


def write_result(image_path, short_text, long_text, artist_names=None, preserve_existing_long=False, *, _snapshot=None):
    """Write both results; the SQLite request cache is managed separately."""
    short_text = normalize_caption_output(short_text)
    long_text = normalize_caption_output(long_text)
    if not short_text or not long_text:
        raise RuntimeError("One or both generated captions were empty")
    artist_names = artist_names or []
    short_text = add_artist_prefix(short_text, artist_names)
    long_text = add_artist_prefix(long_text, artist_names)
    short_path = image_path.with_suffix(".short")
    image = _snapshot or _RefinementImage(image_path)
    published, previous = image.write_caption(short_path, short_text + "\n", newline="\n")
    if not preserve_existing_long:
        try:
            image.write_caption(image_path.with_suffix(".long"), long_text + "\n")
        except BaseException:
            rollback_sidecar(short_path, published, previous)
            raise


def ordered_images(parquet_captions, images=None):
    return sorted(
        iter_images(IMAGES_DIR) if images is None else images,
        key=lambda image: (image.stem.lower() not in parquet_captions, image.name.lower()),
    )


def discover_images(prompt_builder, parquet_captions, overwrite_caption_cache=False, overwrite_caption_files=False, prepare_tags=None, create_json=False, use_torii=False, *, images=None, references=None):
    if references is None:
        references = {}
    prompts = {}
    parquet_cache_prompts = {}
    skipped = {"missing_csv": [], "no_prompt": [], "complete": []}
    if images is None:
        images = ordered_images(parquet_captions)
    for image in images:
        try:
            if not image.is_file() or is_skipped(image):
                continue
            if not has_image_metadata(image):
                skipped["missing_csv"].append(image.name)
                continue
            short_path, long_path = image.with_suffix(".short"), image.with_suffix(".long")
            complete = (
                not overwrite_caption_files
                and all(read_optional_text(path) for path in (short_path, long_path))
            )
            metadata = prepare_tags(image) if prepare_tags is not None else None
            uses_parquet = image.stem.lower() in parquet_captions
            needs_json = create_json and (overwrite_caption_cache or not image.with_suffix(".json").exists())
        except Exception as error:
            skip_image(image, error)
            continue

        # Database failures affect the whole run, not an individual image.
        if (not complete or uses_parquet) and not references:
            references["characters"] = prompt_builder.load_character_explanations(prompt_builder.CHARACTER_DB)
            references["wiki"] = prompt_builder.load_wiki_explanations(prompt_builder.WIKI_CACHE_DB)
        try:
            if not complete or uses_parquet:
                torii_output = "" if uses_parquet or not use_torii else read_optional_text(image.with_suffix(".toriiOutput"))
                built = prompt_builder.build_gemma_prompts(
                    image, references["characters"], references["wiki"], torii_output,
                    metadata=metadata,
                )
                if built and uses_parquet:
                    parquet_cache_prompts[image] = built["long"]
                if not complete:
                    if built:
                        prompts[image] = built
                    else:
                        skipped["no_prompt"].append(image.name)
                    continue
            if needs_json:
                prompts[image] = {}  # JSON refinement reads the existing long caption.
            else:
                skipped["complete"].append(image.name)
        except Exception as error:
            skip_image(image, error)
    return prompts, skipped, parquet_cache_prompts


def cache_parquet_long_captions(
    parquet_captions,
    cache_prompts,
    model,
    overwrite=False,
    cache_path=CAPTION_CACHE,
):
    """Archive matching Parquet captions under the normal long-caption keys."""
    cached = 0
    for image_path, prompt in cache_prompts.items():
        try:
            image = _RefinementImage(image_path)
            if not overwrite and get_cached_caption(
                image_path, "long", model, prompt, cache_path, _snapshot=image
            ):
                continue
            save_cached_caption(
                image_path,
                "long",
                model,
                prompt,
                parquet_captions[image_path.stem.lower()],
                cache_path,
                _snapshot=image,
            )
            cached += 1
        except CaptionReviewError as error:
            tqdm.write(f"Not caching invalid Parquet caption for {image_path.name}: {error}")
        except Exception as error:
            skip_image(image_path, error)
    return cached


def refiner_request(client, model, prompt, image_path, options, thinking=False,
                    response_format=None, *, _snapshot=None):
    """Give reasoning a second budget when it consumes the first generation."""
    kwargs = {"think": thinking}
    if response_format is not None:
        kwargs["response_format"] = response_format

    def request(budget):
        try:
            return client.chat(model, prompt, image_path, budget, **kwargs)
        finally:
            if _snapshot is not None:
                _snapshot.check()

    text, payload = request(options)
    if thinking and (payload.get("done_reason") == "length" or not text.strip()):
        tqdm.write(f"Retrying {image_path.name}: thinking returned no final answer or exhausted the token budget")
        text, payload = request({**options, "num_predict": options["num_predict"] * 2})
    return text, payload


def generate_json_sidecar(client, image_path, model, thinking=False,
                          overwrite_caption_cache=False,
                          context_size=DEFAULT_CAPTION_CONTEXT_SIZE,
                          cache_path=CAPTION_CACHE, *, _snapshot=None):
    from refiner_json import PROMPT, validate_json, compile_layout, write_sidecar
    destination = image_path.with_suffix(".json")
    if destination.exists() and not overwrite_caption_cache:
        return
    source = _snapshot or _RefinementImage(image_path)

    from PIL import Image, ImageOps
    with Image.open(image_path) as image:
        width, height = ImageOps.exif_transpose(image).size
    reference_path = image_path.with_suffix(".long")
    reference = (caption_reference(reference_path.read_text(encoding="utf-8-sig"), source.artist_names)
                 if reference_path.exists() else "")
    with OllamaClient.inference_image(image_path) as preview:
        preview_size = preview.size
    pw, ph = preview_size
    prompt = PROMPT.replace('"width":800,"height":400', f'"width":{pw},"height":{ph}')
    prompt = prompt.replace('"bbox":[0,0,100,100]', f'"bbox":[0,0,{pw},{ph}]')
    prompt += f"\nInference preview canvas: width={pw}, height={ph} pixels.\n"
    prompt += "Coordinate recipe: preview-to-original-v2-exact-edges. Return all boxes in preview pixels.\n"
    prompt += "Original caption reference:\n" + reference
    prompt += f"\nRefiner thinking mode: {thinking}"
    source.check()
    cached = None if overwrite_caption_cache else get_cached_caption(
        image_path, "json", model, prompt, cache_path, _snapshot=source
    )
    source.check()
    text = None
    if cached:
        try:
            text = validate_json(cached, width, height)
            tqdm.write(f"Cache hit: {destination.name}")
        except (ValueError, TypeError):
            tqdm.write(f"Ignoring invalid cached JSON for {image_path.name}")
    if text is None:
        tqdm.write(f"Cache {'bypass' if overwrite_caption_cache else 'miss'}: {destination.name}; generating")
        request_prompt = prompt
        for attempt in range(2):
            raw, payload = refiner_request(client, model, request_prompt, image_path,
                {"temperature": 0.0, "num_predict": 16384 if thinking else 8192, "num_ctx": context_size},
                thinking=thinking, response_format="json", _snapshot=source)
            try:
                if payload.get("done_reason") == "length":
                    raise ValueError("Truncated refiner JSON")
                text = compile_layout(raw, width, height, preview_size=preview_size)
                break
            except (ValueError, TypeError) as error:
                if attempt:
                    raise
                request_prompt = prompt + f"\nPrevious output was invalid: {error}. Return a complete corrected JSON object."
        save_cached_caption(image_path, "json", model, prompt, text, cache_path, _snapshot=source)
    source.check()
    previous = read_optional_bytes(destination) if overwrite_caption_cache else None
    if write_sidecar(destination, text, overwrite=overwrite_caption_cache):
        source.record_output(destination, text + "\n", previous)
    else:
        source.check()


def generate_caption(
    client,
    image_path,
    kind,
    model,
    prompts,
    long_caption=None,
    overwrite_caption_cache=False,
    cache_path=CAPTION_CACHE,
    context_size=DEFAULT_CAPTION_CONTEXT_SIZE,
    thinking=False,
    *,
    _snapshot=None,
):
    source = _snapshot or _RefinementImage(image_path)
    prompt = prompts[image_path][kind]
    reference = ""
    if kind == "short" and long_caption:
        reference = caption_reference(long_caption, source.artist_names)
        # Keep the short task last so the model finishes reading the constraints
        # rather than continuing the long reference text.
        context, separator, task = prompt.rpartition("\n# Task\n")
        if separator:
            prompt = f"{context}\n<long_caption>\n{reference}\n</long_caption>\n{separator}{task}"
        else:
            prompt += (
                "\n\n# Long caption to summarize\n<long_caption>\n"
                f"{reference}\n</long_caption>\n"
                "Summarize this caption using the short-caption task and source priorities above."
            )
    if thinking:
        prompt += "\nRefiner thinking mode: enabled."
    cached = None
    if not overwrite_caption_cache:
        cached = get_cached_caption(image_path, kind, model, prompt, cache_path, _snapshot=source)
        source.check()
    if cached:
        try:
            text = validate_caption(cached, kind, prompt=prompt, reference=reference)
            tqdm.write(f"Cache hit: {image_path.with_suffix('.' + kind).name}")
            return text
        except CaptionReviewError:
            tqdm.write(f"Ignoring invalid cached {kind} caption for {image_path.name}")
    tqdm.write(f"Cache {'bypass' if overwrite_caption_cache else 'miss'}: {image_path.with_suffix('.' + kind).name}; generating")
    options = {
        "temperature": 0.0,
        "num_predict": CAPTION_MAX_NEW_TOKENS[kind] + (8192 if thinking else 0),
        "num_ctx": context_size,
        "repeat_last_n": 256,
        # Penalizing normal repeated prose words can force Qwen into endless
        # synonym chains. Keep this neutral and validate actual repetition.
        "repeat_penalty": 1.0,
        "stop": ["END_CAPTION"],
    }
    if thinking:
        # A model can mention END_CAPTION while reasoning. Server stop tokens
        # apply to reasoning too, so normalize the final marker locally instead.
        options.pop("stop", None)
    request_prompt = prompt
    for attempt in range(2):
        # A fresh sample can escape a degenerate greedy response. Neutralize
        # repetition penalties on recovery: forced word avoidance can turn this
        # model's prose into endless synonym chains. Share one retry budget
        # with server repetition errors.
        request_options = options if not attempt else {
            **options, "temperature": 0.7, "repeat_penalty": 1.0,
        }
        try:
            text, payload = refiner_request(client, model, request_prompt, image_path,
                                           request_options, thinking=thinking, _snapshot=source)
            text = validate_caption(text, kind, payload, prompt=prompt, reference=reference)
            break
        except CaptionReviewError as error:
            if attempt:
                raise
            tqdm.write(f"Retrying {image_path.name} ({kind}): {error}")
            if kind == "short":
                request_prompt = prompt + (
                    f"\n\nPrevious response rejected: {error}. Rewrite from scratch in "
                    "two or three short sentences. Keep the main action and subjects, "
                    "drop minor details and commentary, then finish with END_CAPTION."
                )
                continue
            request_prompt = prompt + (
                f"\n\nPrevious response was rejected: {error}. "
                "Write a fresh, complete caption from the supplied sources. "
                "Use finite sentences describing supported scene details. "
                "Do not continue the previous response or pad with word chains, "
                "repetition, commentary, or reasoning. Follow the requested "
                "caption length and finish with END_CAPTION."
            )
        except RuntimeError as error:
            if attempt or not is_token_repeat_error(error):
                raise
            tqdm.write(f"Retrying {image_path.name} ({kind}): token repeat limit reached")
    save_cached_caption(image_path, kind, model, prompt, text, cache_path, _snapshot=source)
    return text


def process_image(
    client,
    image_path,
    model,
    prompts,
    parquet_captions,
    overwrite_caption_cache=False,
    context_size=DEFAULT_CAPTION_CONTEXT_SIZE,
    overwrite_caption_files=False,
    thinking=False,
    create_json=False,
    cache_path=CAPTION_CACHE,
):
    source = _RefinementImage(image_path)
    options = dict(
        overwrite_caption_cache=overwrite_caption_cache, context_size=context_size,
        thinking=thinking, cache_path=cache_path, _snapshot=source,
    )
    try:
        _process_caption_pair(client, source, model, prompts, parquet_captions,
                              overwrite_caption_files, options)
        if create_json:
            generate_json_sidecar(client, image_path, model, **options)
    finally:
        # Also cover a replacement that causes a decode or filesystem error
        # before the next request or cache lookup.
        source.check()


def _process_caption_pair(client, source, model, prompts, parquet_captions,
                          overwrite_caption_files, options):
    image_path = source.path
    long_path = image_path.with_suffix(".long")
    long_text = short_text = ""
    if not overwrite_caption_files:
        long_text = read_optional_text(long_path)
        short_text = read_optional_text(image_path.with_suffix(".short"))
    if long_text and short_text:
        return
    preserve_long = bool(long_text)
    artist_names = source.artist_names
    if preserve_long:
        # Resumed files may already contain the published artist credit.
        long_text = validate_caption(caption_reference(long_text, artist_names), "long")
    else:
        parquet_text = parquet_captions.get(image_path.stem.lower())
        if parquet_text:
            try:
                long_text = validate_caption(parquet_text, "long", prompt=prompts.get(image_path, {}).get("long", ""))
            except CaptionReviewError as error:
                tqdm.write(f"Ignoring invalid Parquet caption for {image_path.name}: {error}")
    if not long_text:
        long_text = generate_caption(client, image_path, "long", model, prompts, **options)
        long_text = validate_caption(long_text, "long")
    if not preserve_long and not overwrite_caption_files and not short_text:
        # A stale short caption must not make an unfinished pair look complete.
        # Use final formatting so a resumed run can preserve this file as-is.
        source.write_caption(long_path, add_artist_prefix(long_text, artist_names) + "\n")
        preserve_long = True
    short_text = generate_caption(client, image_path, "short", model, prompts, long_text, **options)
    write_result(
        image_path, short_text, long_text, artist_names,
        preserve_existing_long=preserve_long,
        _snapshot=source,
    )


def build_image_finalizer(add_year_tag=False, add_copyright_tags=False):
    """Return a per-image finisher that reuses the tagger's run-level RNG state."""
    tag_rng = random.Random(tag_files.RANDOM_SEED)
    dropout_rng = random.Random(tag_files.DROPOUT_SEED)
    dropout_protected_tags = {
        tag_files.normalize_clean_tag(tag)
        for tag in tag_files.JAVA_100_DROPOUT_PROTECT_TAGS
    }
    dropout_protected_tags.update(
        tag_files.normalize_clean_tag(tag)
        for tag in tag_files.EXTRA_DROPOUT_PROTECT_TAGS
    )
    dropout_protected_tags.discard("")

    prepared = set()
    options = dict(
        rng=tag_rng, dropout_rng=dropout_rng, dropout_protected_tags=dropout_protected_tags,
        report_success=False, add_year_tag=add_year_tag, add_copyright_tags=add_copyright_tags,
    )

    def prepare_tags(image_path):
        if image_path in prepared:
            return
        fields = None
        if TXT_METADATA:
            fields = read_image_metadata(image_path)
            written = tag_files.process_metadata(image_path, fields, **options)
        else:
            written = tag_files.process_csv(image_path.with_suffix(".csv"), **options)
        if not written:
            raise RuntimeError(f"Could not create tag file for {image_path.name}")
        prepared.add(image_path)
        return fields

    def finish(image_path):
        prepare_tags(image_path)
        prepared.discard(image_path)
        if not finalizer.process_caption_pair(
            image_path.with_suffix(".short"), report_success=False
        ):
            raise RuntimeError(f"Could not finalize {image_path.name}")

    finish.prepare_tags = prepare_tags
    return finish


def refinement_progress(processed, total, elapsed, skipped=0):
    return caption_progress("Refining captions", processed, total, elapsed, skipped)


def refinement_work(images, parquet, model, args, finish_image, create_json):
    """Prepare TXT prompts just before use, sharing only the reference tables."""
    builder = load_prompt_builder()
    references = {}
    cached = missing = no_prompt = 0
    # A previous image can take minutes. Avoid preparing tags and prompts for
    # later images that may change before their turn. Keep legacy CSV ordering.
    batch_size = 1 if TXT_METADATA else max(1, len(images))
    for offset in range(0, max(1, len(images)), batch_size):
        batch = images[offset:offset + batch_size]
        prompts, skipped, archives = discover_images(
            builder, parquet, args.overwrite_caption_cache, args.overwrite_caption_files,
            prepare_tags=finish_image.prepare_tags, create_json=create_json,
            use_torii=args.use_torii, images=batch, references=references,
        )
        cached += cache_parquet_long_captions(
            parquet, archives, model, overwrite=args.overwrite_caption_cache,
        )
        missing += len(skipped["missing_csv"])
        no_prompt += len(skipped["no_prompt"])
        for index, name in enumerate(skipped["complete"], start=offset + 1):
            image = IMAGES_DIR / name
            if not is_skipped(image):
                yield index, image, None
        for index, image in enumerate(prompts, offset + len(skipped["complete"]) + 1):
            if not is_skipped(image):
                yield index, image, prompts
    print(f"Cached {cached} matching Parquet long caption(s).")
    if missing or no_prompt:
        print(f"Skipped without metadata: {missing}, without usable prompt: {no_prompt}")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--overwrite-caption-cache",
        action="store_true",
        help="Bypass long, short and JSON caches; regenerate existing JSON when --refiner-json is enabled. Existing long/short files are controlled separately.",
    )
    parser.add_argument(
        "--overwrite-caption-files",
        action="store_true",
        help="Replace existing .long and .short files; caption cache use is controlled separately.",
    )
    parser.add_argument("--add-year-tag", action="store_true", help="Add post upload year to .tag files.")
    parser.add_argument("--add-copyright-tags", action="store_true", help="Add copyright/series tags to .tag files.")
    parser.add_argument("--use-torii", action="store_true", help="Include available Torii reports in refinement.")
    parser.add_argument("--refiner-thinking", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--refiner-json", action=argparse.BooleanOptionalAction, default=None)
    args = parser.parse_args(argv)
    thinking = args.refiner_thinking if args.refiner_thinking is not None else load_bool("REFINER_THINKING")[0]
    create_json = args.refiner_json if args.refiner_json is not None else load_bool("REFINER_JSON")[0]
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
    url, config = load_setting("OLLAMA_URL")
    configured_model, _ = load_setting("OLLAMA_MODEL")
    timeout, _ = load_positive_int("OLLAMA_TIMEOUT_SECONDS", "300")
    context_size, _ = load_positive_int(
        "OLLAMA_CONTEXT_SIZE", str(DEFAULT_CAPTION_CONTEXT_SIZE)
    )
    client = OllamaClient(url, timeout)
    model = client.running_model() if configured_model.lower() == "auto" else configured_model
    print(f"Ollama model: {model} ({url})\nBackend config: {config}")
    initialize_cache()
    finalizer.recover_finalizations()
    finish_image = build_image_finalizer(args.add_year_tag, args.add_copyright_tags)
    images = list(iter_images(IMAGES_DIR))
    parquet = load_parquet_captions(SCRIPT_DIR / "parquet", {image.stem.lower() for image in images})
    images = ordered_images(parquet, images)
    work = refinement_work(images, parquet, model, args, finish_image, create_json)
    failed_other = 0
    failed_context = 0
    failed_repeat = 0
    reviewed = 0
    if configured_model.lower() != "auto":
        client = LazyModelClient(client)
    refinement_started = time.monotonic()
    print(f"Refining captions for {len(images):,} image(s)...", flush=True)
    for index, image_path, prompts in work:
        try:
            if prompts is not None:
                process_image(
                    client,
                    image_path,
                    model,
                    prompts,
                    parquet,
                    args.overwrite_caption_cache,
                    context_size,
                    args.overwrite_caption_files,
                    thinking=thinking, create_json=create_json,
                )
            finish_image(image_path)
        except OllamaUnavailableError:
            # A missing server/model is shared by the remaining batch. Stop
            # promptly rather than repeating a failed model check per image.
            raise
        except CaptionReviewError as error:
            try:
                send_caption_to_review(image_path, error)
                reviewed += 1
            except Exception as publication_error:
                failed_other += 1
                skip_image(image_path, publication_error)
        except Exception as error:
            skip_image(image_path, error)
            if is_token_repeat_error(error):
                failed_repeat += 1
                tqdm.write(f"Skipping {image_path.name}: repetition persisted after retry ({error})")
            elif is_context_size_error(error):
                failed_context += 1
                tqdm.write(
                    f"Skipping {image_path.name}: request exceeds "
                    f"OLLAMA_CONTEXT_SIZE={context_size} ({error})"
                )
            else:
                failed_other += 1
        print(refinement_progress(
            index, len(images), time.monotonic() - refinement_started,
            failed_context + failed_repeat + failed_other,
        ), flush=True)
    if failed_context or failed_repeat or failed_other:
        print(
            f"Refinement completed with {failed_context} context-size failure(s) "
            f"and {failed_repeat} token-repetition failure(s), plus {failed_other} other image failure(s). "
            "Retry the pipeline to process skipped images. For context-size "
            "failures, increase OLLAMA_CONTEXT_SIZE first."
        )
    if reviewed:
        print(f"Sent {reviewed} image(s) to captionReview for invalid or truncated captions.")
    print("\nDone!\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
