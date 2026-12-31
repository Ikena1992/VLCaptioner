from dataset_files import IMAGE_EXTENSIONS as SUPPORTED_EXTENSIONS, read_image_metadata
from runtime_config import pipeline_images
from source_tag_file import read_source_tags
from pathlib import Path
from contextlib import closing
import sqlite3
import re
from collections import Counter
from tqdm import tqdm  # pip install tqdm
from caption_terminology import NO_SKIN_SHINE, build_detail_check, build_terminology_section
from cache_seed import ensure_runtime_cache
from caption_characters import clean_explanation, display_character_name, normalize_character_key, select_character_tags
from torii_output import sanitize_torii_output

# -------------------------------------------------
# Configuration
# -------------------------------------------------
SCRIPT_DIR = Path(__file__).parent.resolve()
IMAGES_DIR = pipeline_images()

CHARACTER_DB = SCRIPT_DIR / "caches/danbooru_character_explanationsFromVLM.sqlite3"
WIKI_CACHE_DB = SCRIPT_DIR / "caches/cache_wiki.sqlite3"

# Set this to True while testing prompt changes.
OVERWRITE_EXISTING_REQUESTS = False


SIMPLE_BACKGROUND_TAGS = {
    "simple background",
    "white background",
    "black background",
    "grey background",
    "gray background",
    "red background",
    "blue background",
    "green background",
    "yellow background",
    "pink background",
    "purple background",
    "orange background",
    "brown background",
    "aqua background",
    "silver background",
    "gold background",
}

MULTI_CHARACTER_TAGS = {
    "duo", "2girls", "2boys", "3girls", "3boys",
    "4girls", "4boys", "5girls", "5boys",
    "6+girls", "6+boys", "multiple girls", "multiple boys",
}

TEXT_EXACT_TAGS = {
    "speech bubble",
    "thought bubble",
    "artist name",
    "character name",
    "copyright name",
    "company name",
    "commissioner name",
    "name tag",
    "sign",
    "holding sign",
    "road sign",
    "open sign",
    "sign around neck",
}

TEXT_WORDS = {
    "text",
    "writing",
    "username",
    "signature",
}

# -------------------------------------------------
# Helpers
# -------------------------------------------------
def normalize_tag(tag: str) -> str:
    """Normalize Danbooru-style tags for reliable matching."""
    tag = tag.strip().lower().replace("_", " ")
    tag = re.sub(r"\s+", " ", tag)
    return tag


STYLE_PHRASES = {
    "realistic": "in a realistic style",
    "flat color": "flat color",
    "monochrome": "monochrome",
    "greyscale": "grayscale",
    "pixel art": "pixel art",
    "lineart": "line art",
    "sketch": "sketch",
    "spot color": "selective color",
    "chibi": "chibi style",
    "3d": "3D rendering",
    "photorealistic": "photorealistic style",
    "anime coloring": "anime-style coloring",
    "retro artstyle": "retro art style",
    "watercolor (medium)": "watercolor",
    "oil painting (medium)": "oil painting",
    "traditional media": "traditional media",
    "limited palette": "limited color palette",
    "sepia": "sepia tones",
}


def style_key(tag: str) -> str:
    return "greyscale" if tag == "grayscale" else tag.replace(r"\(", "(").replace(r"\)", ")")


def build_style_check(tags: set[str]) -> str:
    styles = {style_key(tag) for tag in tags}
    phrases = []
    if "spot color" in styles and styles.intersection({"monochrome", "greyscale"}):
        base = "grayscale" if "greyscale" in styles else "monochrome"
        phrases.append(f"predominantly {base} with selective color")
        styles.difference_update({"spot color", "monochrome", "greyscale"})
    elif "greyscale" in styles:
        styles.discard("monochrome")
    if "photorealistic" in styles:
        styles.discard("realistic")
    if "3d" in styles and styles.intersection({"realistic", "photorealistic"}):
        rendering = "photorealistic" if "photorealistic" in styles else "realistic"
        phrases.append(f"{rendering} 3D rendering")
        styles.difference_update({"3d", rendering})
    if {"lineart", "sketch"} <= styles:
        phrases.append("sketch-like line art")
        styles.difference_update({"lineart", "sketch"})
    phrases.extend(value for tag, value in STYLE_PHRASES.items() if tag in styles)
    if not phrases:
        return ""
    rule = "Explicitly describe the visual style in the opening sentence. Use "
    rule += ", ".join(f"'{phrase}'" for phrase in phrases) + " naturally. "
    if tags.intersection({"realistic", "photorealistic"}):
        rule += "Do not infer a photograph or a specific medium from realism alone. "
    if tags.intersection({"monochrome", "greyscale", "grayscale", "spot color", "sepia"}):
        rule += "Describe only visible tones and accents without guessing original colors. "
    return rule


def _load_sqlite_explanations(
    database_path: Path,
    table: str,
    explanation_column: str,
) -> dict[str, str]:
    """
    Load character explanations from a SQLite table.

    Uses several lookup keys per character so names can match whether they contain
    underscores, spaces, or parenthetical series labels.
    """
    database_path = ensure_runtime_cache(database_path)
    if not database_path.exists():
        return {}

    data = {}
    with closing(sqlite3.connect(database_path)) as database:
        rows = database.execute(
            f"SELECT tag, {explanation_column} FROM {table}"
        )

        for key, raw_explanation in rows:
            if not key or not raw_explanation:
                continue

            key = key.strip()
            explanation = clean_explanation(raw_explanation.strip())
            if not key or not explanation:
                continue

            lookup_keys = {
                key.lower(),
                normalize_character_key(key),
                display_character_name(key).lower(),
                normalize_character_key(display_character_name(key)),
            }

            for lookup_key in lookup_keys:
                if lookup_key:
                    data[lookup_key] = explanation

    return data


def load_character_explanations(database_path: Path) -> dict[str, str]:
    """Load VLM-generated character references from SQLite."""
    return _load_sqlite_explanations(
        database_path, "character_explanations", "standard"
    )


def load_wiki_explanations(database_path: Path) -> dict[str, str]:
    """Load Danbooru wiki character references from SQLite."""
    return _load_sqlite_explanations(database_path, "wiki_cache", "body")


def lookup_character_explanation(
    raw_name: str,
    display_name: str,
    char_explanations: dict[str, str],
    char_explanations_fallback: dict[str, str],
) -> str:
    lookup_keys = [
        raw_name.lower(),
        normalize_character_key(raw_name),
        display_name.lower(),
        normalize_character_key(display_name),
    ]

    for lookup_key in lookup_keys:
        explanation = char_explanations.get(lookup_key)
        if explanation:
            return explanation

    for lookup_key in lookup_keys:
        explanation = char_explanations_fallback.get(lookup_key)
        if explanation:
            return explanation

    return ""


def load_character_data(
    characters_raw: str,
    char_explanations: dict[str, str],
    char_explanations_fallback: dict[str, str],
) -> tuple[list[str], list[tuple[str, str]]]:
    """
    Returns:
    - character_names: display names used in the short-description instruction
    - character_descriptions: display name + general description pairs
    """
    character_names = []
    character_descriptions = []

    for raw_name in select_character_tags(characters_raw):
        display_name = display_character_name(raw_name)
        character_names.append(display_name)

        explanation = lookup_character_explanation(
            raw_name=raw_name,
            display_name=display_name,
            char_explanations=char_explanations,
            char_explanations_fallback=char_explanations_fallback,
        )

        if explanation:
            character_descriptions.append((display_name, explanation))

    return character_names, character_descriptions


def detect_text(raw_tags_set: set[str]) -> bool:
    return any(
        tag in TEXT_EXACT_TAGS
        or not TEXT_WORDS.isdisjoint(tag.split())
        for tag in raw_tags_set
    )


def get_sentence_rules(
    character_count: int,
    simple_back: bool,
    has_multi: bool,
    raw_tags_set: set[str],
) -> list[str]:

    if character_count == 1 and not has_multi and simple_back:
        return ["Use 1-2 sentences, more only if needed for visible text. "]

    if character_count == 1 and not has_multi:
        return ["Use 1-3 sentences, more only if needed for visible text. "]

    if character_count >= 5:
        return ["Use 4-6 sentences, more only if needed for visible text. "]

    if character_count >= 3:
        return ["Use 3-5 sentences, more only if needed for visible text. "]

    if character_count > 1 and simple_back:
        return ["Use 2-3 sentences, more only if needed for visible text. "]

    if character_count > 1:
        return ["Use 2-4 sentences, more only if needed for visible text. "]

    if "solo" in raw_tags_set and not has_multi and simple_back:
        return ["Use 1-2 sentences, more only if needed for visible text. "]

    if "solo" in raw_tags_set and not has_multi:
        return ["Use 1-3 sentences, more only if needed for visible text. "]

    if has_multi:
        return [
            "Use 2-4 sentences, more only if needed for visible text. ",
            "Use visible features to distinguish between different characters. ",
        ]

    if simple_back:
        return ["Use 1-2 sentences, more only if needed for visible text. "]

    if "no humans" not in raw_tags_set:
        return ["Use 1-3 sentences, more only if needed for visible text. "]

    return []


def build_character_help(character_names: list[str]) -> str:
    if len(character_names) == 1:
        return (
            "Use \"# Scene\" and \"# Characters\" to locate the character. "
            "Name of the character in the image, make sure to use is: "
            f"{', '.join(character_names)}. "
        )

    if len(character_names) > 1:
        return (
            "Use \"# Scene\" and \"# Characters\" to locate the characters. "
            "Here are name tags for the characters in the image, make sure to use them: "
            f"{', '.join(character_names)}. "
            "Start with the characters on the left and go to the right. "
        )

    return (
        "Use \"# Scene\" and \"# Characters\" to locate characters in the image. "
        "Start with the characters on the left and go to the right. "
    )


def build_text_help(raw_tags_set: set[str], has_text: bool) -> str:
    if not has_text:
        return ""

    if "body writing" in raw_tags_set:
        return (
            "Use \"# Text\" to transcribe all image text content "
            "in double quotation marks (\"\"), along with its exact position, like which body part it is written on. "
        )

    return (
        "Use \"# Text\" to transcribe all image text content "
        "in double quotation marks (\"\"), along with its exact position. "
    )


def build_character_descriptions_section(
    character_names: list[str],
    character_descriptions: list[tuple[str, str]],
) -> str:
    if not character_descriptions:
        return ""

    lines = [
        "# Character references\n"
        "Use these descriptions to match names in <ground_truth_characters> "
        "to subjects in the image. Do not introduce other names from these "
        "references. Describe the hairstyle, clothing, accessories, and colors "
        "visible in the image, even when they differ from these descriptions.\n"
    ]

    for character_name, description in character_descriptions:
        lines.append(f"## {character_name}\n")
        lines.append(f"{description}\n\n")

    return "".join(lines)


def build_character_authority_policy(character_names: list[str]) -> str:
    if character_names:
        names = "\n".join(character_names)
        return (
            "# Character names\n"
            "This list is authoritative and contains every permitted "
            "character name. Include each listed name at least once. Preserve "
            "spelling and word order, capitalizing proper names in prose. "
            "A title or alias may belong to the same person. Do not invent "
            "an extra figure to match the number of names. Use these names "
            "for the corresponding subjects:\n"
            "<ground_truth_characters>\n"
            f"{names}\n"
            "</ground_truth_characters>\n"
            "Discard names in the Torii report that are not in this list. "
            "Use generic terms for subjects without a listed name. Match "
            "listed names to subjects using visible traits, spatial position, "
            "and character references when supplied; correct any mismatched "
            "names in the Torii report.\n\n"
        )

    return (
        "# Character names\n"
        "No character names are supplied for this image.\n"
        "<ground_truth_characters>\nNone\n</ground_truth_characters>\n"
        "Discard every character name in the Torii report and describe "
        "subjects using appropriate generic terms. Do not use character "
        "names in the caption.\n\n"
    )


def build_caption_prompts(
    raw_tags: list[str],
    raw_tags_set: set[str],
    character_names: list[str],
    character_descriptions: list[tuple[str, str]],
    simple_back: bool,
    has_multi: bool,
    has_text: bool,
    franchise: str,
    torii_content: str = "",
) -> dict[str, str]:

    # A player title can coexist with named avatars. A wiki example of
    # another avatar's appearance is unreliable for identifying the people.
    count = 2 if "duo" in raw_tags_set else 1 if "solo" in raw_tags_set else None
    if count and len(character_names) > count:
        title = "warrior of light"
        named = [name for name in character_names if name.casefold() != title]
        if len(named) == count:
            character_names = named
            character_descriptions = [
                (name, description) for name, description in character_descriptions
                if name.casefold() != title
            ]

    common_rules = [
        "Write a factual scene description for training an image model. ",
        "Treat the supplied tags in <ground_truth_tags> as authoritative "
        "facts, not a complete list of scene details. A missing tag does "
        "not mean the corresponding detail is absent. "
        "Treat earlier descriptions as fallible. The image decides "
        "framing, visible writing, placement, contact and attachment. ",
        "A tag establishes only what it explicitly states. Theme and role "
        "labels describe context. Never turn them into objects, locations or "
        "events. Co-occurring tags alone establish no physical connection. "
        "Use precise terms in grammatical sentences where they apply. ",
        "Trace each object to its visible point of attachment or support. "
        "Overlap alone does not establish contact. Describe container contents "
        "only when visible inside. If a connection is hidden or unclear, "
        "describe the objects separately and omit the uncertain relationship. ",
        "Use specific verbs and name the actor, action and target. If only a hand "
        "is visible and its owner is unclear, describe the hand by position. "
        "Distinguish holding an object near someone from putting it on them. "
        "Follow straps, cords and chains to their visible endpoints. "
        "Omit unsupported details instead of guessing. ",
        "Use the framing term 'close-up' only when the exact ground-truth tag "
        "'close-up' appears in <ground_truth_tags>. Otherwise, do not use "
        "that term, even if the image or Torii report suggests tight framing. ",
        "Write connected natural prose. Integrate relevant tags into sentences "
        "instead of listing keywords. Keep each attribute attached to the "
        "correct subject and describe spatial and physical relationships clearly. ",
        "Do not use semicolons, except when quoting text visible in the image. ",
        "Describe visible expressions through gaze, eyelids, brows and mouth. "
        "Omit guesses about feelings, age, intent or what happens next. ",
        "State scene facts directly. Do not refer to the tags, metadata, "
        "character references, Torii report, instructions, or source priorities "
        "in the caption. Do not begin with 'The image' or 'This image'. ",
        "Do not call the scene an image, anime, artwork, or illustration. "
        "Omit quality labels such as 'masterpiece', '8k', or 'high-resolution', "
        "subjective praise, emotional interpretation, and flowery language. ",
        "Check the frame edges before describing the crop. Only use full-body "
        "when the entire figure including the feet is visible. Distinguish "
        "check marks from tallies and transcribe each text block separately. "
        "Omit statements about absent text, speech bubbles, logos, props, or "
        "other elements, even if the Torii report includes them. Describe "
        "plain backgrounds and empty space by their visible color and layout. ",
        "Each sentence should add information. Omit repeated facts, concluding "
        "summaries, and statements that nothing else is present. ",
        "Output only the caption, followed by END_CAPTION, then stop. Do not "
        "include headings, bullet lists, Markdown, explanations, notes, or "
        "quotation marks around the whole caption. ",
    ]

    if "shiny skin" not in raw_tags_set:
        common_rules.append(NO_SKIN_SHINE)

    multiple = has_multi or len(character_names) > 1
    if multiple:
        common_rules.append(
            "First silently map each person by position and distinctive features. "
            "Follow each limb back to its shoulder or hip across overlaps. "
            "Check the skin on both sides of each cuff or band. Assign clothing "
            "and markings only to the body they visibly follow. Require separate "
            "evidence before saying both people share a feature. A named "
            "subject may share the scene with an unnamed or cropped person. "
        )

    common_rules.append(
        "Mention writing only when it is visible. If there is none, omit "
        "the topic entirely. Follow the caption task "
        "for how much to include. Quote only legible words in their original "
        "script and spelling. Exclude watermarks, copyright and artist credits. "
        "Describe the viewpoint independently of gaze. Verify left and right "
        "against the frame edges as the viewer sees them. Never mirror the "
        "scene to match a facing subject's own left and right. "
    )

    if not character_names:
        if "furry" in raw_tags_set:
            common_rules.append("Refer to the unnamed character as a furry. ")
        if "loli" in raw_tags_set:
            common_rules.append(
                'The supplied tags include "loli"; use the exact word "loli". '
            )
        if "shota" in raw_tags_set:
            common_rules.append(
                'The supplied tags include "shota"; use the exact word "shota". '
            )

    context = [
        f"<torii_report>\n{torii_content}\n</torii_report>\n\n" if torii_content else "",
        "<ground_truth_tags>\n",
        ", ".join(raw_tags) if raw_tags else "None",
        "\n</ground_truth_tags>\n\n",
        build_character_authority_policy(character_names),
        build_terminology_section(raw_tags),
    ]

    if franchise:
        context.append(f"Ground-truth franchise: {franchise}\n\n")
    context.append(
        build_character_descriptions_section(character_names, character_descriptions)
    )
    context.append("# Caption rules\n")
    context.append("".join(common_rules))
    shared_context = "".join(context)

    short_rules = [
        "Write a new compact paragraph of 40-65 words, at most 85 words. "
        "Include only the scene's essential facts: main subjects, "
        "defining appearance, central action or pose, and the setting and "
        "relationships needed to understand the scene. ",
    ]
    short_rules.extend(
        get_sentence_rules(
            character_count=len(character_names),
            simple_back=simple_back,
            has_multi=has_multi,
            raw_tags_set=raw_tags_set,
        )
    )
    short_rules.append(
        "Condense the long caption in fresh words. Keep the same actor, "
        "recipient and hand type for each contact unless the image clearly "
        "contradicts them. Omit an uncertain contact. Open with the "
        "viewpoint, subject by name if known, pose and main action. Keep defining "
        "anatomical details with their owner. Spend the word budget first on "
        "visual facts: distinctive features, expression, important objects, "
        "and striking light or shadow patterns. Omit secondary clothing details. "
        "Omit dialogue unless essential to the action. If essential, quote "
        "only a few exact words. Use complete sentences. "
    )

    incidental_markings = not has_text and bool(
        raw_tags_set.intersection({"holding gun", "holding shield"})
    )
    long_rules = [
        "Write a thorough, detailed description of the full scene in natural "
        "paragraphs. Include all supported details useful for reconstructing "
        "the subjects and composition. Let scene complexity determine length; "
        "do not compress the description into a summary. ",
        "Open with the subjects, central action or pose and viewpoint. "
        "Then move through the scene in spatial order. Describe each "
        "interaction once, where the participants meet. Use short sentences "
        "when the acting subject changes. Prioritize distinctive visual details "
        "over generic descriptions of skin, lighting or background. ",
        "Describe each subject's hair, face, body traits, clothing layers, "
        "accessories, expression, gaze, pose, body orientation, and limb and "
        "hand placement where supported. Keep each subject's details together "
        "and distinguish subjects by name or visible features. ",
        "Describe actions and relationships precisely: contact, overlap, "
        "occlusion, support, containment, and relative positions. Use the "
        "viewer's left and right for placement in the frame. If referring to "
        "a subject's own left or right, say so explicitly. Use visible relative "
        "sizes and distances without inventing exact measurements. ",
        "Describe held objects, furniture, architecture, landscape, decorations, "
        "effects, lighting, shadows, reflections, and visible writing where "
        "present. Locate each element relative to the frame or a nearby "
        "subject. Describe any strong division between light and shadow, "
        "where the boundary crosses the subject and which side is lit. "
        "For each distinctive object include relevant colors, shapes, orientation, "
        "and count. Describe cropped and partly hidden elements only to the "
        "extent supported by the supplied sources. ",
        "Retain specific anatomy, actions, contact, fluids and related "
        "objects established by the tags or clearly visible in the frame. "
        "A report alone cannot establish a detail. ",
        "Describe equipment markings by location and appearance only. "
        if incidental_markings else
        "Transcribe legible scene text and dialogue exactly, preserving "
        "punctuation, original line breaks and reading order. Describe each "
        "block's position, color and typography. Never guess unreadable text. ",
    ]

    long_rules.append(
        "Cross-check the tags for distinctive features such as pupil shapes, "
        "hairstyle, jewelry and piercing locations. Include each supported "
        "feature even when the report omits it. Detached sleeves alone "
        "do not establish a matching top. Describe visible shapes and "
        "colors in blurred backgrounds without naming an unrecognizable place. "
    )
    final_check = build_detail_check(raw_tags_set, multiple)
    final_check += build_style_check(raw_tags_set)
    if "holding gun" in raw_tags_set:
        final_check += (
            "Locate the gripping hand relative to the trigger guard. Use "
            "plain terms for uncertain parts. Describe the gun's direction in the "
            "frame and whether it projects toward the viewer. "
        )
    if "trigger discipline" in raw_tags_set:
        final_check += (
            "Check the index finger separately from the curled fingers. If it "
            "lies straight along the frame outside the trigger guard, describe "
            "that visible placement in plain language. "
        )
    if incidental_markings:
        final_check += (
            "Describe equipment markings by their location, shape and color. "
            "Do not spell out incidental labels or stencils on weapons and "
            "shields. Remove any such transcriptions from the final caption. "
        )
    if "shield" in raw_tags_set and "sparks" in raw_tags_set:
        final_check += (
            "Locate each distinct burst of sparks relative to the shield edges. "
            "Distinguish bright streaks from surface scratches and drifting debris. "
        )
    if "arm support" in raw_tags_set:
        final_check += (
            "Identify the visible palm or forearm bearing weight and name its "
            "supporting surface. Stop tracing the other arm where it disappears. "
            "Only place a hand behind the head if it is visible there. "
        )
    if "licking lips" in raw_tags_set:
        final_check += (
            "Check how much of the tongue is visible and where it touches "
            "the lip. A small tip at one corner can accompany a closed smile. "
        )
    if "pov" in raw_tags_set and multiple:
        final_check += (
            "Trace arms entering from the frame edges separately from the visible "
            "subject's arms. Pair each hand with its actual contact or grip. "
            "Keep these roles consistent even when sleeves match. "
        )
    if any(tag.startswith("unworn ") or " around one leg" in tag for tag in raw_tags_set):
        final_check += (
            "Check where each garment actually sits. Distinguish worn items "
            "from those held in a hand or slipped down around a limb. "
        )
    if "on table" in raw_tags_set:
        final_check += (
            "The subject is tagged as on a table. When the flat surface is "
            "supported by a table base, name it as a table in the opening "
            "sentence and use that term consistently, even near seating. "
        )
    if "spill" in raw_tags_set:
        final_check += (
            "Group nearby objects by the surface supporting them. Trace spills "
            "to their visible source and distinguish upright from fallen items. "
        )
    if "?" in raw_tags_set or "!" in raw_tags_set:
        final_check += (
            "Describe visible floating punctuation by shape and position in "
            "the prose. Do not turn it into spoken dialogue. "
        )
    if "pov" in raw_tags_set:
        final_check += (
            "The viewpoint participant may be entirely off frame. Describe "
            "ambiguous foreground shapes by color only. "
        )
    if "gradient hair" in raw_tags_set:
        final_check += (
            "Trace the same locks from roots to tips. Name the starting and "
            "ending colors and where they blend. Keep the gradient in the "
            "short description. Check ties and ribbons against the visible "
            "strands rather than assuming a second color on the opposite side. "
        )
    elif raw_tags_set.intersection({"multicolored hair", "two-tone hair", "split-color hair"}):
        final_check += (
            "For split hair, inspect the roots and bangs from the left edge "
            "of the picture to the right. Name the color on the viewer's "
            "left first, then the viewer's right. Match ornaments to the "
            "strand beneath them. Trace loose hair across shoulders and arms "
            "before calling a strip of color a sleeve or strap. "
        )
    if "gradient eyes" in raw_tags_set:
        final_check += (
            "Describe the color transition inside the irises separately "
            "from the pupil color and reflected highlights. "
        )
    if "solo focus" in raw_tags_set and multiple:
        final_check += (
            "Specify where the other figure is cropped. Describe the main "
            "subject's line of sight toward the visible part of that figure. "
            "Trace garment layers to their collars, cuffs and fasteners. "
            "A highlighted droplet on a cheek does not establish drooling. "
        )
    if "shirt lift" in raw_tags_set:
        final_check += (
            "Include the raised shirt in both captions. Identify the lifted "
            "hem and which layers move together. Do not infer a separate vest "
            "from contrasting trim. State who lifts it only if clear. "
        )
    if "erection" in raw_tags_set:
        final_check += (
            "Check the direction from base to tip against the frame edges. "
            "Use rises for an upward orientation, extends for a horizontal "
            "one. If direction is unclear describe position alone. "
        )
    if "top-down bottom-up" in raw_tags_set:
        final_check += (
            "This is a body pose, not a camera direction. Describe the head "
            "and shoulders low against the support and the hips raised above "
            "them. Check which parts touch the surface and which are suspended. "
            "Trace each leg from the hip to the frame edge and each arm from "
            "shoulder to hand. Preserve the raised hips and limb placement in "
            "both lengths. Do not copy the pose tag literally. "
            "Use the room geometry to judge camera height. A surface seen "
            "edge-on at the bottom with ceiling fixtures above usually indicates "
            "a low viewpoint. Keep the same viewpoint in the summary. "
            "Describe each point of support separately. "
        )
    if "upper body" in raw_tags_set:
        final_check += (
            "Start with the subject's gesture or expression. Use natural "
            "framing terms like chest-up when accurate. Check "
            "each hand separately: what passes between the fingers, where "
            "the fingertips rest and how each hand relates to the face. "
            "Check the actual mouth line and iris patterns. Omit tiny marks "
            "unless clearly identifiable. "
        )
    if raw_tags_set.intersection({"upper body", "portrait", "face", "close-up"}) and not any(
        "mole" in tag.split() or "beauty mark" in tag for tag in raw_tags_set
    ):
        final_check += (
            "Locate the nose along the face's own centerline between the eyes "
            "and mouth, accounting for head tilt. A single dot or short stroke "
            "there often represents the nose. Do not invent a mole from that "
            "mark, blush hatching or a small shadow. Omit stylized nose strokes "
            "instead of describing them as separate facial marks. "
        )
    if "hairclip" in raw_tags_set and any(t.endswith("piercing") for t in raw_tags_set):
        final_check += (
            "Separate hair clips fastened across strands from piercings anchored "
            "in skin or cartilage. Check the attachment point before naming each. "
        )
    if "hair ornament" in raw_tags_set:
        final_check += (
            "Count distinct ornament pieces, trace their connection and "
            "describe their shapes, colors and placement relative to the hair. "
        )
    if "closed mouth" in raw_tags_set:
        final_check += (
            "Describe the closed lips in the expression sentence. A tiny "
            "highlight along the lip line is not evidence of teeth or parted "
            "lips. "
        )
    if raw_tags_set.intersection({"smile", "open mouth", "teeth", "tongue out"}):
        final_check += (
            "Check how far the eyelids open, the mouth shape and any "
            "distinctive tooth shapes. "
        )
    eye_colors = sorted(tag for tag in raw_tags_set if tag.endswith(" eyes") and
                        tag.split()[0] in {"red", "orange", "yellow", "green", "blue", "purple",
                                            "pink", "brown", "black", "grey", "white"})
    if "heterochromia" in raw_tags_set and len(eye_colors) > 1:
        final_check += (
            "Match the different iris colors to the visible eyes from the "
            "viewer's left to right. State explicitly that sides are from "
            "the viewer's perspective in either length. "
        )
    elif len(eye_colors) > 1:
        final_check += (
            "Several iris colors are tagged. Match each visible iris to the "
            "image, allowing for gradients. Do not assign colors to hidden eyes. "
        )
    elif eye_colors:
        final_check += "Keep the tagged iris color: " + ", ".join(eye_colors) + ". "
    if "looking back" in raw_tags_set:
        final_check += (
            "Trace the turned head separately from the shoulders. Follow the "
            "forearms to their support and distinguish resting on furniture "
            "from reaching behind the head. Check hair ties on both sides "
            "before naming the hairstyle. "
        )
    if "smartphone" in raw_tags_set:
        final_check += (
            "Check the phone orientation and visible screen layout, including "
            "thumbnails or rows of text. Do not infer the app or its purpose. "
        )
    if has_bag(raw_tags_set):
        final_check += (
            "Bag check: ignore the report's claims about bag contents. Inspect "
            "the opening and sides yourself. For an opaque bag with no clearly "
            "visible contents, describe only its exterior and how it is held. "
            "Trace hanging objects upward to their actual attachment points "
            "on clothing, the body or other supports. Keep them separate from "
            "the bag unless visibly attached to it. Objects alongside a bag "
            "can hang from clothing. If their tops lie outside the bag edges, "
            "describe their position beside the bag without assigning a support. "
        )
    if "body writing" in raw_tags_set:
        final_check += (
            "Read body writing directly from the image. Ignore guessed letters "
            "in the report. Describe groups of strokes as marks unless they "
            "clearly form words. Keep the case and position of separate lines. "
        )
    final_check += (
        "Before answering, silently compare the draft with the image. "
        "Verify each contact, fastening, count and quotation. Describe "
        "distinctive accessories by their actual geometry, including "
        "intersecting lines or repeated shapes. Remove guesses, "
        "claims about absent features and repeated actions. Use active verbs "
        "instead of naming an action after describing it. Capitalize sentences "
        "and names consistently. End on a concrete visible detail. Delete "
        "any final sentence that only labels or summarizes the scene. "
        "Omit content ratings, commentary about mood or emphasis, and "
        "statements about what the scene depicts. "
    )
    if count:
        final_check += "Two main subjects. " if count == 2 else "One main subject. "
        if len(character_names) > count:
            final_check += (
                "There are more labels than people. Use titles as descriptions "
                "of existing subjects only. Never add a bystander. "
            )
    if multiple and "au ra" in raw_tags_set:
        for name, description in character_descriptions:
            if re.search(r"\bau ra\b", description, re.I):
                final_check += (
                    f"Match {name} to the Au Ra using the visible scales, "
                    "horns and dragon tail together. Check this identification "
                    "before assigning either person's actions. "
                )
    if multiple and character_names:
        final_check += (
            "Introduce each named subject by name on first mention. "
            "Required names: " + ", ".join(character_names) + ". "
            "Use the names again for hand ownership and contact targets. "
        )
    if any(tag.endswith((" username", " logo", " watermark")) or tag == "artist name" for tag in raw_tags_set):
        final_check += "Omit artist handles, platform icons and watermarks. "
    if raw_tags_set.intersection({"multicolored hair", "two-tone hair", "split-color hair"}):
        final_check += (
            "Check hair against fabric. Name a garment only if supported by "
            "a clothing tag or clearly visible seams, edges or fastenings. "
        )
    angle = None
    if "looking at viewer" in raw_tags_set and (not multiple or "solo focus" in raw_tags_set):
        gaze = raw_tags_set.intersection({"looking up", "looking down"})
        if len(gaze) == 1:
            angle = "above" if "looking up" in gaze else "below"
    conflict = {"above": "from below", "below": "from above"}
    if angle and conflict[angle] not in raw_tags_set:
        gaze_direction = "up" if angle == "above" else "down"
        final_check += (
            f'Viewpoint: The viewer is {angle} the subject. Start the caption '
            f'with the exact words "From {angle}," and describe the subject '
            f'looking {gaze_direction} at the viewer. Keep this direction throughout. '
        )
    elif raw_tags_set.intersection({"pov", "from above", "from below", "looking up", "looking down"}):
        final_check += (
            "Open with the camera angle in plain words. Check foreshortening "
            "and visible surfaces. Omit the angle if the evidence conflicts. "
        )
    final_check += (
        "Describe only what is present. For a plain background, stop after "
        "its color and shading. Never add a list of missing objects, text, "
        "logos or other elements. Silently delete any such clause. "
    )
    short_rules.append(
        final_check + "Check the word count silently. Return only the new summary "
        "in at most 85 words, followed by END_CAPTION."
    )
    long_rules.append(final_check + "Output only the caption followed by END_CAPTION.")
    return {
        "short": shared_context + "\n# Task\n" + "".join(short_rules),
        "long": shared_context + "\n# Task\n" + "".join(long_rules),
    }


# -------------------------------------------------
# Core Logic
# -------------------------------------------------
def has_bag(tags: set[str]) -> bool:
    return any(tag == "bag" or tag.endswith(" bag") for tag in tags)


def separate_bag_claims(report: str) -> str:
    """Keep candidate items while leaving their placement to the image."""
    return re.sub(
        r"\b(bags?)\s+(?:filled with|full of|containing)\s+",
        r"\1. Check separately in the image for ",
        report, flags=re.IGNORECASE,
    )


def source_visual_cues(image_path: Path, tags: list[str]) -> list[str]:
    """Recover only visual cues that training-tag cleanup intentionally drops."""
    source = image_path.with_suffix(".txt")
    if not source.is_file():
        return []
    visible = read_source_tags(source.read_text(encoding="utf-8-sig"))
    hints = {style_key(normalize_tag(tag)) for tag in visible.split(",")}
    present = {style_key(normalize_tag(tag)) for tag in tags}
    cues = list(STYLE_PHRASES)
    if "solo" in present and "closed mouth" in hints and (present | hints).isdisjoint(
        {"open mouth", "parted lips", "tongue out", "teeth", "grin", "upper teeth only"}
    ):
        cues.append("closed mouth")
    if "teeth" in present and "closed mouth" not in present:
        cues.append("upper teeth only")
    if "spread legs" in present and "legs together" not in present:
        cues.append("wide spread legs")
    if any(tag.endswith(" background") for tag in present):
        cues.append("gradient background")
    return [cue for cue in cues if cue in hints and cue not in present]


def build_gemma_prompts(
    image_path: Path,
    char_explanations: dict[str, str],
    char_explanations_fallback: dict[str, str],
    torii_output: str,
    *,
    metadata: dict[str, str] | None = None,
) -> dict[str, str] | None:
    tag_file = image_path.with_suffix(".tag")
    if not tag_file.exists():
        tag_file = image_path.with_suffix(".txt")

    torii_content = sanitize_torii_output(torii_output)

    raw_tags = []
    if tag_file.exists():
        raw_tags = [
            t.strip()
            for t in (
                tag_file.read_text(encoding="utf-8-sig")
                if tag_file.suffix == ".tag"
                else read_source_tags(tag_file.read_text(encoding="utf-8-sig"))
            ).split(",")
            if t.strip()
        ]

    if tag_file.suffix == ".tag" and raw_tags:
        raw_tags.extend(source_visual_cues(image_path, raw_tags))
        # Training tags are shuffled. Keep prompt order stable for cache reuse.
        raw_tags.sort(key=str.casefold)

    if not raw_tags and not torii_content:
        return None

    raw_tags_normalized = [normalize_tag(t) for t in raw_tags]
    raw_tags_set = set(raw_tags_normalized)
    if has_bag(raw_tags_set):
        torii_content = separate_bag_claims(torii_content)

    if metadata is None:
        metadata = read_image_metadata(image_path)
    character_names, character_descriptions = load_character_data(
        characters_raw=metadata.get("characters") or "",
        char_explanations=char_explanations,
        char_explanations_fallback=char_explanations_fallback,
    )
    franchise = (metadata.get("copyright") or "").strip()
    if "original" in franchise.lower():
        franchise = ""

    has_multi = bool(raw_tags_set & MULTI_CHARACTER_TAGS) or len(
        raw_tags_set & {"1girl", "1boy", "1other"}
    ) > 1
    has_text = detect_text(raw_tags_set)
    simple_back = any(tag in raw_tags_set for tag in SIMPLE_BACKGROUND_TAGS)

    return build_caption_prompts(
        raw_tags=raw_tags,
        raw_tags_set=raw_tags_set,
        character_names=character_names,
        character_descriptions=character_descriptions,
        simple_back=simple_back,
        has_multi=has_multi,
        has_text=has_text,
        franchise=franchise,
        torii_content=torii_content,
    )


# -------------------------------------------------
# Main
# -------------------------------------------------
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--use-torii", action="store_true")
    args = parser.parse_args()
    if not IMAGES_DIR.exists():
        raise FileNotFoundError(f"Images folder not found: {IMAGES_DIR}")

    char_explanations = load_character_explanations(CHARACTER_DB)
    char_explanations_fallback = load_wiki_explanations(WIKI_CACHE_DB)

    image_files = [
        img for img in IMAGES_DIR.iterdir()
        if img.suffix.lower() in SUPPORTED_EXTENSIONS
    ]

    print("Validating Gemma prompts...")

    results = Counter()

    for image in tqdm(image_files, desc="Processing images", unit="image"):
        torii_file = image.with_suffix(".toriiOutput")
        torii_output = (
            torii_file.read_text(encoding="utf-8").strip()
            if args.use_torii and torii_file.exists()
            else ""
        )
        prompts = build_gemma_prompts(
            image,
            char_explanations,
            char_explanations_fallback,
            torii_output,
        )
        results["available" if prompts else "unavailable"] += 1

    created_count = results["available"]
    skipped_count = results["unavailable"]

    print(f"Done! {created_count} Gemma prompt(s) can be generated in memory; skipped {skipped_count}.")

    if skipped_count:
        print("Skip reasons:")
        for reason, count in sorted(results.items()):
            if reason != "available":
                print(f"  {reason}: {count}")
