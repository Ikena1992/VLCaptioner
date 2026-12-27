"""Generate character reference descriptions with the configured Ollama model."""
import re
import sqlite3
from contextlib import closing
from itertools import chain
from pathlib import Path

from tqdm import tqdm

from cache_seed import ensure_runtime_cache
from dataset_files import has_image_metadata, iter_images, read_image_metadata
from file_io import file_hash as digest, file_signature
from image_failures import is_skipped
from ollama_client import OllamaClient, OllamaUnavailableError
from runtime_config import load_positive_int, load_setting, pipeline_images

SCRIPT_DIR = Path(__file__).parent.resolve()
IMAGES = pipeline_images()
CACHE = SCRIPT_DIR / "caches" / "danbooru_character_explanationsFromVLM.sqlite3"
CACHE.parent.mkdir(parents=True, exist_ok=True)
OUTPUT = CACHE
PROMPT = (
    "Write exactly one concise paragraph describing only the character's stable "
    "visual identity: hair or fur, eyes, skin or fur color, clothing, accessories, "
    "body type, and distinctive permanent markings. Prefer visible full-body or "
    "upper-body traits, especially the face. Do not describe pose, action, "
    "background, setting, camera angle, composition, emotion, text, temporary "
    "details, or what the character is doing. Do not guess; mention only clearly "
    "visible traits. Output only the paragraph."
)
KEYWORDS = {"nude", "nipples", "pussy", "penis", "anus", "sex", "cum", "lying",
            "multiple views", "bikini", "swimsuit", "undressing", "masturbation",
            "from below", "upside-down", "facial", "one breast out", "lingerie",
            "close-up", "from behind", "spread legs", "2boys", "2girls", "3boys",
            "3girls", "multiple girls", "multiple boys", "comic", "alternate costume",
            "parody", "cosplay"}
INVALID_OUTPUT_TERMS = {
    "maybe", "possibly", "appears to", "standing", "sitting", "lying", "background",
    "in a room", "outdoors", "looking at the viewer", "smiling", "frowning",
    "holding", "doing", "text", "nude", "naked", "bikini", "underwear",
}


def word_pattern(terms):
    return re.compile(r"\b(?:" + "|".join(map(re.escape, terms)) + r")\b", re.IGNORECASE)


EXCLUDED_TAG_TERMS = word_pattern(KEYWORDS)
EXCLUDED_DESCRIPTION_TERMS = word_pattern(INVALID_OUTPUT_TERMS)


def init_db():
    ensure_runtime_cache(CACHE)
    with closing(sqlite3.connect(CACHE)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS character_explanations ("
            "tag TEXT PRIMARY KEY, standard TEXT NOT NULL, "
            "image_hash TEXT NOT NULL, model TEXT NOT NULL)"
        )
        # A rejected model response must not make the same image run again on
        # every pipeline invocation.  Keep attempts scoped to both the model
        # and image content so a changed model or replacement image can still
        # be tried normally.
        db.execute(
            "CREATE TABLE IF NOT EXISTS character_description_attempts ("
            "tag TEXT NOT NULL, image_hash TEXT NOT NULL, model TEXT NOT NULL, "
            "PRIMARY KEY (tag, image_hash, model))"
        )

def read_metadata(path):
    row = read_image_metadata(path)
    return row.get("characters", "").strip(), row.get("general", "").strip()


def normalize_description(description):
    had_multiple_lines = "\n" in description
    description = " ".join(description.split())
    if (not description or had_multiple_lines or len(description.split()) > 100
            or EXCLUDED_DESCRIPTION_TERMS.search(description)):
        return None
    return description


def untried_candidates(tag, images, attempted):
    """Hash fallback images only when the previous candidate did not work."""
    for image in images:
        try:
            signature = file_signature(image)
            image_hash = digest(image)
        except OSError as error:
            tqdm.write(f"Skipping character reference {image.name}: {error}")
            continue
        if (tag, image_hash) not in attempted:
            yield image, image_hash, signature


def main():
    url, _ = load_setting("OLLAMA_URL")
    model, _ = load_setting("OLLAMA_MODEL")
    timeout, _ = load_positive_int("OLLAMA_TIMEOUT_SECONDS", "300")
    client = OllamaClient(url, timeout)
    init_db()
    with closing(sqlite3.connect(CACHE)) as db:
        existing = {row[0] for row in db.execute("SELECT tag FROM character_explanations")}
        attempted = {
            (row[0], row[1])
            for row in db.execute(
                "SELECT tag, image_hash FROM character_description_attempts "
                "WHERE model = ?",
                (model,),
            )
        }
    candidates = {}
    for image in sorted(iter_images(IMAGES)):
        if is_skipped(image):
            continue
        try:
            if not has_image_metadata(image):
                continue
            characters, general = read_metadata(image)
        except Exception as error:
            tqdm.write(f"Skipping character reference {image.name}: {error}")
            continue
        if not characters or "," in characters or characters in existing:
            continue
        tags = general.lower().replace("_", " ")
        if "solo" not in map(str.strip, tags.split(",")) or EXCLUDED_TAG_TERMS.search(tags):
            continue
        candidates.setdefault(characters, []).append(image)
    pending_candidates = {}
    exhausted = 0
    for tag, images in candidates.items():
        # Peek once so an exhausted run never needs to load the model.
        pending = untried_candidates(tag, images, attempted)
        first = next(pending, None)
        if first is None:
            exhausted += 1
            continue
        pending_candidates[tag] = chain((first,), pending)

    tqdm.write(
        f"Character descriptions: {len(existing)} cached, "
        f"{len(pending_candidates)} pending, {exhausted} previously exhausted"
    )
    if pending_candidates:
        client.ensure_model(model, tqdm.write)
    for tag, pending in tqdm(pending_candidates.items(), desc="Character descriptions"):
        for image, image_hash, signature in pending:
            try:
                if file_signature(image) != signature:
                    tqdm.write(f"Skipping changed character reference {image.name}")
                    continue
                raw_description, _ = client.chat(
                    model, PROMPT, image,
                    {"temperature": 0.0, "num_predict": 256, "num_ctx": 4096},
                )
                if file_signature(image) != signature:
                    tqdm.write(f"Discarding description for changed reference {image.name}")
                    continue
            except OllamaUnavailableError:
                raise
            except Exception as error:
                tqdm.write(f"Skipping character reference {image.name}: {error}; trying another candidate")
                continue
            description = normalize_description(raw_description)
            with closing(sqlite3.connect(CACHE)) as db, db:
                db.execute(
                    "INSERT OR IGNORE INTO character_description_attempts "
                    "(tag, image_hash, model) VALUES (?, ?, ?)",
                    (tag, image_hash, model),
                )
                if description is not None:
                    db.execute(
                        "INSERT OR IGNORE INTO character_explanations "
                        "(tag, standard, image_hash, model) VALUES (?, ?, ?, ?)",
                        (tag, description, image_hash, model),
                    )
            if description is None:
                # Another filename in this batch may contain the same image.
                attempted.add((tag, image_hash))
                tqdm.write(
                    f"Skipped unsuitable character description for {image.name}; "
                    "trying another candidate"
                )
                continue
            break
    if exhausted:
        tqdm.write(
            f"Skipped {exhausted} character tag(s) whose eligible images were "
            "already attempted without a usable description"
        )

if __name__ == "__main__":
    main()
