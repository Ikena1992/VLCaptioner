"""Clean Torii reasoning wrappers and identify repeated report output."""

import html
import re
from collections import Counter

from check_caption_quality import repetition_issue, character_repetition_issue, numeric_sequence_issue


def sanitize_torii_output(text: str) -> str:
    """Remove model-control/reasoning wrappers before using a Torii report."""
    text = html.unescape(text).replace("\\<", "<").replace("\\>", ">")
    text = text.replace("{", "").replace("}", "")
    parts = []
    depth = 0
    previous = 0
    for marker in re.finditer(r"</?think\s*>", text, flags=re.IGNORECASE):
        if depth == 0:
            parts.append(text[previous:marker.start()])
        if marker.group().startswith("</"):
            depth = max(0, depth - 1)
        else:
            depth += 1
        previous = marker.end()
    if depth == 0:
        parts.append(text[previous:])
    text = "".join(parts)
    text = re.sub(r"(?m)^[ \t]*\\?#+[ \t]*\r?$", "", text)
    return text.strip()


def torii_loop_issue(raw: str, cleaned: str) -> str | None:
    if not cleaned and len(re.findall(r"<think>\s*</think>", raw, flags=re.IGNORECASE)) >= 3:
        return "repeated empty thinking blocks"
    # A model can increment section numbers forever while repeating one word.
    # Ordinary word-loop checks see the changing numbers as different content.
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    headings = [re.sub(r"^#+\s*(?:\d+[.)]?\s*)+", "", line).casefold()
                for line in lines if re.match(r"^#+\s*\d", line)]
    repeated = sum(count for _, count in Counter(headings).most_common(3) if count >= 4)
    if repeated >= 12 and repeated >= len(lines) * 0.6:
        return "repeated numbered headings"
    # Word splitting cannot see loops inside unspaced CJK text, emoji, or
    # combining/variation marks. Ignore ordinary Markdown decoration.
    return character_repetition_issue(cleaned) or numeric_sequence_issue(cleaned) or repetition_issue(cleaned)
