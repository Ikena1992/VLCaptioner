from runtime_config import pipeline_images
from dataset_files import iter_images, read_optional_text
from image_failures import is_skipped, skip_image
from source_tag_file import read_source_tags
from year_tags import is_year_tag
import os
import re
import logging
import sqlite3
from contextlib import closing
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from requests.adapters import HTTPAdapter, Retry
from tqdm import tqdm
from danbooru_client import category_from_response, configure_danbooru_session
from danbooru_cache import TagCategoryCache, normalize_cache_key
from lighting_tags import LIGHTING_TAGS
from cache_seed import ensure_runtime_cache

# -------------------------------
# CONFIG
# -------------------------------
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
INPUT_FOLDER = pipeline_images().as_posix()

CACHE_FOLDER = os.path.join(SCRIPT_DIR, "caches")
os.makedirs(CACHE_FOLDER, exist_ok=True)

API_TAG_URL = "https://danbooru.donmai.us/tags.json"
API_WIKI_URL = "https://danbooru.donmai.us/wiki_pages.json"

CACHE_TAG_DB = os.path.join(CACHE_FOLDER, "cache_tags.sqlite3")
CACHE_WIKI_DB = os.path.join(CACHE_FOLDER, "cache_wiki.sqlite3")
API_FAILURE_LOG = os.path.join(CACHE_FOLDER, "danbooru_api_failures.log")

logger = logging.getLogger("danbooru_character_explanations")
logger.setLevel(logging.WARNING)
logger.addHandler(logging.FileHandler(API_FAILURE_LOG, encoding="utf-8"))

# This is I/O-bound. Override with DANBOORU_WORKERS when tuning for a slower
# connection or stricter API rate limits.
# Danbooru rate-limits aggressively. A small number of long-lived connections
# is usually faster than flooding the API and spending time retrying 429s.
MAX_WORKERS = int(os.environ.get("DANBOORU_WORKERS", "4"))
REQUEST_TIMEOUT = 10
REQUEST_INTERVAL_SECONDS = float(
    os.environ.get("DANBOORU_REQUEST_INTERVAL", "1.0")
)

# -------------------------------
# Session with retries
# -------------------------------
def make_session():
    session = requests.Session()
    retries = Retry(
        total=3,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"]
    )
    adapter = HTTPAdapter(max_retries=retries, pool_connections=20, pool_maxsize=20)
    session.mount("https://", adapter)
    return configure_danbooru_session(session)

_thread_state = threading.local()
_request_lock = threading.Lock()
_next_request_time = 0.0


def get_session():
    """Return a connection-pooled session dedicated to the current worker."""
    worker_session = getattr(_thread_state, "session", None)
    if worker_session is None:
        worker_session = make_session()
        _thread_state.session = worker_session
    return worker_session


def api_get(url, **kwargs):
    """Serialize requests enough to stay below Danbooru's rate limit."""
    global _next_request_time
    with _request_lock:
        wait_seconds = _next_request_time - time.monotonic()
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        _next_request_time = time.monotonic() + max(0.0, REQUEST_INTERVAL_SECONDS)
    return get_session().get(url, **kwargs)

cache_tags = TagCategoryCache(CACHE_TAG_DB)


def initialize_wiki_cache():
    ensure_runtime_cache(CACHE_WIKI_DB)
    with closing(sqlite3.connect(CACHE_WIKI_DB)) as database, database:
        database.execute("PRAGMA journal_mode=WAL")
        database.execute(
            "CREATE TABLE IF NOT EXISTS wiki_cache ("
            "tag TEXT PRIMARY KEY, body TEXT NOT NULL)"
        )


def get_cached_wiki(tag):
    tag = normalize_cache_key(tag)
    with closing(sqlite3.connect(CACHE_WIKI_DB)) as database:
        row = database.execute(
            "SELECT body FROM wiki_cache WHERE tag = ?", (tag,)
        ).fetchone()
    return None if row is None else row[0]


def cache_wiki_result(tag, body):
    tag = normalize_cache_key(tag)
    with closing(sqlite3.connect(CACHE_WIKI_DB)) as database, database:
        database.execute(
            "INSERT OR REPLACE INTO wiki_cache(tag, body) VALUES (?, ?)",
            (tag, body),
        )


def wiki_cache_contains(tag):
    return bool(cached_wiki_keys([tag]))


def cached_wiki_keys(tags):
    """Read only matching keys, including entries for confirmed empty pages."""
    keys = list(dict.fromkeys(normalize_cache_key(tag) for tag in tags))
    cached = set()
    if not keys:
        return cached
    with closing(sqlite3.connect(CACHE_WIKI_DB)) as database:
        for offset in range(0, len(keys), 500):
            batch = keys[offset:offset + 500]
            placeholders = ",".join("?" for _ in batch)
            cached.update(row[0] for row in database.execute(
                f"SELECT tag FROM wiki_cache WHERE tag IN ({placeholders})", batch
            ))
    return cached


initialize_wiki_cache()

# -------------------------------
# Tag extraction
# -------------------------------
def load_tags_from_folder(folder):
    tags = set()
    # Unrelated TXT files and orphaned captions must never become API queries.
    for image in iter_images(folder):
        if is_skipped(image):
            continue
        try:
            content = read_optional_text(image.with_suffix(".txt"))
            tags.update(t.strip() for t in read_source_tags(content).split(",") if t.strip())
        except (OSError, UnicodeError) as error:
            skip_image(image, error)
    return sorted(tags)

# -------------------------------
# Cleaning
# -------------------------------
def clean_character_body(text):
    lower = text.lower()
    for marker in ("h4. costumes", "h4. appearance"):
        idx = lower.find(marker)
        if idx != -1:
            text = text[:idx]
            break

    text = re.sub(r'\[\[([^|\]]+)\|([^\]]+)\]\]', r'\2', text)
    text = re.sub(r'\[\[([^\]]+)\]\]', r'\1', text)
    text = re.sub(r'\[[^\]]*\]', '', text)
    text = re.sub(r'\[/?i\]', '', text)
    text = re.sub(r'^!.*$', '', text, flags=re.MULTILINE)

    return " ".join(text.split())

# -------------------------------
# API calls
# -------------------------------
def get_tag_category(tag):
    cached_category = cache_tags.get(tag, None)
    if cached_category is not None:
        return cached_category

    try:
        resp = api_get(
            API_TAG_URL,
            params={"search[name]": normalize_cache_key(tag).replace(" ", "_")},
            timeout=REQUEST_TIMEOUT
        )
        if not resp.ok:
            logger.warning("Category lookup failed for %r: HTTP %s", tag, resp.status_code)
            return None

        data = resp.json()
        if data == []:
            # A confirmed negative may be reused. A malformed response must
            # remain retryable and must not overwrite a concurrent cache fill.
            cache_tags.add_missing_categories([(tag, 0)])
            return None
        category = category_from_response(data)
        if category is None:
            logger.warning("Category lookup returned no usable result for %r", tag)
            return None
        cache_tags.add_missing_categories([(tag, category)])
        return category
    except Exception as error:
        logger.warning("Category lookup failed for %r: %s", tag, error)
        return None

def fetch_character_wiki(tag):
    cached_body = get_cached_wiki(tag)
    if cached_body is not None:
        return cached_body

    try:
        resp = api_get(
            API_WIKI_URL,
            params={"search[title]": normalize_cache_key(tag).replace(" ", "_")},
            timeout=REQUEST_TIMEOUT
        )
        if not resp.ok:
            logger.warning("Wiki lookup failed for %r: HTTP %s", tag, resp.status_code)
            return None

        data = resp.json()
        if data == []:
            body = ""
        elif isinstance(data, list) and isinstance(data[0], dict) and isinstance(data[0].get("body"), str):
            body = clean_character_body(data[0]["body"])
        else:
            logger.warning("Wiki lookup returned an invalid response for %r", tag)
            return None
    except Exception as error:
        logger.warning("Wiki lookup failed for %r: %s", tag, error)
        return None

    # Cache empty wiki pages too; otherwise every run repeats the same lookup.
    cache_wiki_result(tag, body)
    return body

# -------------------------------
# Worker
# -------------------------------
def process_tag(tag):
    if get_tag_category(tag) != 4:
        return None
    body = fetch_character_wiki(tag)
    if body is None:
        return None
    return tag, body

# -------------------------------
# Main
# -------------------------------
def main():
    all_tags = [tag for tag in load_tags_from_folder(INPUT_FOLDER) if not is_year_tag(tag)]
    categories = cache_tags.get_many(all_tags)
    candidates = {}
    for tag in all_tags:
        key = normalize_cache_key(tag)
        default = 0 if key.replace(" ", "_") in LIGHTING_TAGS else 4
        if categories.get(tag, default) == 4:
            candidates.setdefault(key, tag)
    cached = cached_wiki_keys(candidates)
    tags = [tag for key, tag in candidates.items() if key not in cached]

    print(f"{len(tags)} tags to process...")

    with ThreadPoolExecutor(
        max_workers=max(1, MAX_WORKERS),
        thread_name_prefix="danbooru",
    ) as executor, tqdm(total=len(tags), desc="Fetching") as progress:
        # Bound outstanding futures on large imports. The results are already
        # persisted by each worker, so completed wiki bodies can be released.
        for offset in range(0, len(tags), 128):
            pending = [executor.submit(process_tag, tag) for tag in tags[offset:offset + 128]]
            for future in as_completed(pending):
                future.result()
                progress.update()

    print("Done!\n")

if __name__ == "__main__":
    main()
