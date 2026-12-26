"""Readable tag list with an optional lossless booru metadata record."""

import json
import re

MARKER = "# VLTagger metadata: "


def has_source_tags(path):
    if not path.exists():
        return False
    if not path.is_file():
        raise IsADirectoryError(f"Tag-file path is not a file: {path}")
    return bool(read_source_tags(path.read_text(encoding="utf-8-sig")).strip(" ,\r\n\t"))


# Match a whole line prefix, including metadata-only files and Windows newlines.
_RECORD = re.compile(r"(?m)^[ \t]*" + re.escape(MARKER.rstrip()) + r"[ \t]*")


def split_source_record(content):
    """Keep the original newline and record intact when editing visible tags."""
    match = _RECORD.search(content)
    if not match:
        return content, ""
    end = match.start()
    if not end:
        return "", "\n" + content
    end -= 2 if content[:end].endswith("\r\n") else 1
    return content[:end], content[end:]


def read_source_tags(content):
    """Return only visible tags, accepting comma and line separators."""
    return split_source_record(content)[0].strip().replace("\r\n", "\n").replace("\n", ",")


def read_source_metadata(content):
    match = _RECORD.search(content)
    if not match:
        return None
    # Parse the full suffix so a truncated record or accidental second record
    # cannot silently discard tags. JSON strings may contain Unicode line breaks.
    value = json.loads(content[match.end():])
    if not isinstance(value, dict):
        raise ValueError("Invalid source tag metadata")
    return value


def format_source_tags(row):
    """Write one readable tag line. Never serialize the source post."""
    columns = ("characters", "copyright", "artists", "general", "meta",
               "safety tags", "quality tag", "period", "year tag")
    tags = (tag.strip() for key in columns
            for tag in str(row.get(key) or "").replace("\n", ",").replace("\r", ",").split(","))
    return ", ".join(dict.fromkeys(tag for tag in tags if tag)) + "\n"
