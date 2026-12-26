from file_io import atomic_write as shared_atomic_write
from dataset_files import IMAGE_EXTENSIONS, TXT_METADATA
from runtime_config import pipeline_images
from quality_tags import get_quality_tag, normalize_quality_tag
import os
import csv
import argparse
import requests
from pathlib import Path
from refresh_tags_from_danbooru import post_to_tags, get_period_tag, get_rating_tags
from tqdm import tqdm
from danbooru_client import danbooru_get
from gelbooru_client import lookup_gelbooru
from year_tags import get_year_tag
from source_tag_file import has_source_tags, format_source_tags
from danbooru_cache import TagCategoryCache
from functools import lru_cache
from image_failures import is_skipped, skip_image

# ---------------- CONFIG ----------------
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))  # script location
IMAGE_FOLDER = pipeline_images().as_posix()
IMAGE_FOLDER = os.path.abspath(IMAGE_FOLDER)
os.makedirs(IMAGE_FOLDER, exist_ok=True)

# ---------------- DANBOORU CONFIG ----------------
DANBOORU_API = "https://danbooru.donmai.us/posts.json"

# ---------------- HELPER FUNCTIONS ----------------
def lookup_danbooru(md5_hash):
    """Lookup tags for an image on Danbooru using MD5 hash."""
    params = {"tags": f"md5:{md5_hash}"}
    try:
        r = danbooru_get(DANBOORU_API, params=params, timeout=30)
        if r.status_code == 404:
            return None
        r.raise_for_status()
    except requests.RequestException as error:
        raise RuntimeError(f"Danbooru lookup failed for {md5_hash}: {error}") from error

    results = r.json()
    if isinstance(results, list) and results:
        post = results[0]
        return post_to_tags(post)
    return None

def format_tags(tag_string):
    """Format tag string for saving."""
    tags = str(tag_string or "").strip().split()
    return ", ".join([t.replace("_", " ") for t in tags])


def atomic_write(path, write):
    """Write source tags with the historical CSV/newline settings."""
    shared_atomic_write(path, write, newline="", prefix=".source-tags-")

@lru_cache(maxsize=1)
def category_store():
    return TagCategoryCache(Path(SCRIPT_DIR) / "caches" / "cache_tags.sqlite3")


def save_tags(md5_hash, tags, overwrite_existing_txt=False, image_folder=None, *,
              txt_metadata=None, legacy_folder=None):
    """Write plain tags and keep tag types in the existing category database."""
    folder = IMAGE_FOLDER if image_folder is None else image_folder
    if txt_metadata is None:
        txt_metadata = TXT_METADATA
    csv_path = os.path.join(folder, f"{md5_hash}.csv")
    txt_path = os.path.join(folder, f"{md5_hash}.txt")

    write_txt = overwrite_existing_txt or not has_source_tags(Path(txt_path))
    if txt_metadata and not write_txt:
        return

    score = tags.get("score", 0)
    quality_tag = get_quality_tag(score, tags.get("rating"))

    row = {
        "md5": md5_hash,
        "post_id": tags.get("post_id", ""),
        "post_source": tags.get("post_source", ""),
        **{key: format_tags(tags.get(key, "")) for key in
           ("characters", "copyright", "artists", "general", "meta")},
        "rating": tags.get("rating", ""),
        "safety tags": ", ".join(get_rating_tags(tags.get("rating", ""))),
        "period": get_period_tag(tags.get("created_at", "")),
        "source": tags.get("source", ""),
        "score": score,
        "quality tag": quality_tag,
        "created_at": tags.get("created_at", ""),
        "year tag": get_year_tag(tags.get("created_at", "")),
    }
    # Keep manual fields from legacy downloads without changing their CSV.
    legacy_path = Path(legacy_folder or folder) / f"{md5_hash}.csv"
    if not overwrite_existing_txt and legacy_path.is_file():
        with legacy_path.open(newline="", encoding="utf-8-sig") as handle:
            old = next(csv.DictReader(handle), {})
        row.update({key: value for key, value in old.items() if key and value})
    row["quality tag"] = get_quality_tag(row.get("score"), row.get("rating")) or normalize_quality_tag(row["quality tag"])
    if write_txt:
        if txt_metadata:
            # Only learn from the API, never from user-edited legacy fields.
            category_store().add_missing_categories(
                (tag, category)
                for key, category in (("characters", 4), ("copyright", 3), ("artists", 1),
                                      ("meta", 5), ("general", 0))
                for tag in str(tags.get(key) or "").split()
            )
        content = format_source_tags(row)
        atomic_write(txt_path, lambda handle: handle.write(content))
    if txt_metadata:
        return
    def write_csv(handle):
        writer = csv.DictWriter(handle, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
    atomic_write(csv_path, write_csv)


# ---------------- MAIN ----------------
def main(overwrite_existing_txt=False):

    files = [f for f in os.listdir(IMAGE_FOLDER)
             if f.lower().endswith(IMAGE_EXTENSIONS)]

    for file in tqdm(files, desc="Processing images"):
        if is_skipped(Path(IMAGE_FOLDER) / file):
            continue
        base, ext = os.path.splitext(file)
        md5_hash = base.lower()

        if len(md5_hash) != 32:
            tqdm.write(f"Skipping {file}: not an MD5 hash")
            continue

        txt_path = os.path.join(IMAGE_FOLDER, f"{md5_hash}.txt")
        try:
            if has_source_tags(Path(txt_path)) and not overwrite_existing_txt:
                continue
        except (OSError, UnicodeError) as error:
            skip_image(Path(IMAGE_FOLDER) / file, error)
            continue

        tqdm.write(f"\nProcessing MD5: {md5_hash}")

        try:
            tags = lookup_danbooru(md5_hash)
            if not tags:
                tags = lookup_gelbooru(md5_hash)
        except RuntimeError as error:
            tqdm.write(f"Skipping {md5_hash} after lookup error: {error}")
            continue
        if not tags:
            tqdm.write(f"No tags found for {md5_hash} on Danbooru or Gelbooru.")
            continue

        tqdm.write(f"Found tags on {tags.get('source', '')}, score: {tags.get('score', 0)}")
        try:
            save_tags(md5_hash, tags, overwrite_existing_txt=overwrite_existing_txt)
        except Exception as error:
            skip_image(Path(IMAGE_FOLDER) / file, error)

    print("Done!\n")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fetch Danbooru tags with Gelbooru fallback for image files.")
    parser.add_argument(
        "--overwrite-existing-txt",
        action="store_true",
        help="Fetch tags even when a matching TXT file exists and overwrite that TXT file.",
    )
    args = parser.parse_args()
    main(overwrite_existing_txt=args.overwrite_existing_txt)
