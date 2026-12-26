"""Exact Danbooru terminology anchors for natural-language captions.

Use precise terms for visible details and keep contextual labels out of prose.
"""

import re


NO_SKIN_SHINE = (
    "Exception to the missing-tag rule: omit any shine, sheen, gloss, or glistening "
    "on skin, even if suggested by the image, Torii report, or long caption. "
    "Keep reflections on hair, clothing, and other objects distinct from skin. "
)

_SHINE = r"(?:shiny|shining|glossy|glisten(?:s|ing|ed)?|glister(?:s|ing|ed)?|lustrous|gleaming|shimmering)"
_SKIN = r"skin\b(?![- ]tight\b)"
_SKIN_SHINE = re.compile(
    rf"\b(?:{_SHINE}(?:[,\s]+(?:and|pale|smooth|soft|bare|exposed|tan|tanned|fair|dark|light|white|pink|wet))*[ -]+{_SKIN}"
    rf"|{_SKIN}\s+(?:(?:is|looks|appears|seems|was|that|slightly|very|wet|visibly)\s+)*(?:{_SHINE}|shines|gleams|shimmers)\b"
    rf"|{_SKIN}\s+(?:has|with|shows|carries)\s+(?:(?:a|an|slight|faint|subtle|glossy|oily|wet)\s+)*(?:sheen|shine|gloss)\b"
    rf"|(?:sheen|shine|gloss)\s+(?:on|across|over|of)\s+(?:(?:her|his|their|the|bare|exposed)\s+)*{_SKIN})",
    re.IGNORECASE,
)


def unsupported_skin_shine(text, prompt):
    return NO_SKIN_SHINE in prompt and bool(_SKIN_SHINE.search(text))


# Source: https://danbooru.donmai.us/wiki_pages/tag_group%3Asex_acts
# Source revision checked: 2026-07-27. Broad appearance and identity labels
# from the page are intentionally excluded; this list covers acts and act states.
EXACT_CAPTION_TERMS = frozenset(
    line.strip()
    for line in """
presenting own body
take your pick
footjob
double footjob
implied footjob
cooperative footjob
footjob with footwear
footjob with shoes
footjob with boots
footjob with sandals
footjob with legwear
two-footed footjob
reverse footjob
footjob from behind
female footjob
footjob under table
simulated footjob
after footjob
licking foot
foot worship
smelling feet
frottage
armpit sex
pussyjob
backjob
buttjob
cooperative pussyjob
kneepit sex
legjob
paizuri
autopaizuri
cooperative paizuri
handsfree paizuri
naizuri
paizuri over clothes
paizuri on lap
paizuri under clothes
pecjob
perpendicular paizuri
stealth paizuri
straddling paizuri
sideways perpendicular paizuri
thigh sex
glansjob
cloth glansjob
groping
grabbing another's ass
grabbing another's breast
guided breast grab
pectoral grab
guided pectoral grab
nipple tweak
crotch grab
guided crotch grab
grabbing own breast
torso grab
hairjob
handjob
caressing testicles
double handjob
cooperative handjob
nursing handjob
cuddling handjob
reverse nursing handjob
reach-around
two-handed handjob
masturbation
crotch rub
building sex
pillow humping
teddy bear sex
table humping
female masturbation
futanari masturbation
implied masturbation
male masturbation
masturbation through clothes
masturbation under clothes
mutual masturbation
stealth masturbation
tail masturbation
tail insertion
tailjob
oral
anilingus
rusty trombone
breast sucking
cunnilingus
autocunnilingus
implied cunnilingus
fellatio
autofellatio
cum swap
deepthroat
implied fellatio
irrumatio
cooperative fellatio
multiple penis fellatio
69
upright 69
hug and suck
licking testicle
sitting on face
testicle sucking
licking armpit
group sex
oral sandwich
daisy chain (sex)
gangbang
double penetration
triple penetration
love train
cooperative breast smother
orgy
reverse spitroast
spitroast
teamwork (sexual)
threesome
mmf threesome
ffm threesome
mmm threesome
fff threesome
fdd threesome
mdd threesome
ffd threesome
mmd threesome
ddd threesome
mfd threesome
mmc threesome
ffc threesome
mcc threesome
ccc threesome
mmo threesome
ffo threesome
oof threesome
oom threesome
mfo threesome
foursome
fivesome
animal insertion
cervical penetration
covered penetration
deep penetration
food insertion
cum inflation
enema
large insertion
stomach bulge
male penetrated
multiple insertions
nipple penetration
nosejob
object insertion
vaginal object insertion
anal object insertion
urethral insertion
sounding
fingering
anal fingering
prostate milking
fingering through clothes
fingering through panties
implied fingering
fisting
anal fisting
self fisting
double fisting
sex
after sex
after anal
after buttjob
after fellatio
after fingering
after frottage
after insertion
after masturbation
after oral
after paizuri
after rape
after urethral
after vaginal
afterglow
clothed after sex
anal
double anal
imminent anal
pegging
triple anal
multiple anal
clothed sex
guided penetration
happy sex
imminent penetration
implied sex
navel sex
rough sex
sex from behind
skull fucking
ear sex
eye sex
tentacle sex
underwater sex
vaginal
double vaginal
imminent vaginal
triple vaginal
bulges touching
penises touching
testicles touching
tribadism
breast smother
lactation
breastfeeding
lactation through clothes
milking machine
breast pump
strangling
bondage
breast bondage
shibari
shibari over clothes
shibari under clothes
suspension
body writing
public use
spanked
clitoris torture
nipple torture
nipple clamps
nipple pull
ball busting
tickle torture
fire play
ice play
wax play
cum
bukkake
cumdump
cum bath
cumdrip
cum pool
cum in ass
cum in clothes
cum in cup
cum in mouth
cum in throat
cum on tongue
cum in pussy
cum in urethra
cum on body
cum on armpits
cum on ass
cum on back
cum on breasts
cum on chest
cum on feet
cum on fingers
cum on hair
cum on pectorals
cum on pussy
cum on stomach
cum in navel
cum on clothes
cum on eyewear
cum on food
ejaculation
ejaculating while penetrated
pull out
facial
autofacial
felching
gokkun
public indecency
public nudity
public vibrator
stealth bondage
stealth sex
rape
assisted rape
imminent rape
molestation
sleep molestation
chikan
compensated molestation
internal cumshot
used condom on penis
condom left inside
used condom
defloration
female ejaculation
pussy juice
glory hole
glory wall
mating (animal)
giving birth
impregnation
unbirthing
consensual tentacles
tentacle gagged
tentacle on penis
tentacles under clothes
tentacles on male
versatile slime penetration
scat
peeing
drinking pee
golden shower
peeing on viewer
peeing self
doggystyle
cowgirl position
reverse cowgirl position
standing sex
butt plug
""".splitlines()
    if line.strip()
)

# Explicit anatomy and censorship tags that must retain the same vocabulary as
# the tag caption. These complement the acts sourced from the Danbooru group.
ANATOMY_TERMS = frozenset({
    "anus",
    "breasts",
    "cervix",
    "clitoris",
    "nipples",
    "penis",
    "pussy",
    "rectum",
    "urethra",
    "vagina",
    "vulva",
})

EXACT_CAPTION_TERMS |= ANATOMY_TERMS | frozenset({
    "bar censor",
    "censored",
    "clitoris leash",
    "erection",
    "mosaic censoring",
    "sex toy",
})


def build_detail_check(tags: set[str], multiple: bool) -> str:
    """Keep tag-specific requirements near the end of both caption tasks."""
    rules = []
    upcoming = sorted(tag.removeprefix("imminent ") for tag in tags if tag.startswith("imminent "))
    if upcoming:
        rules.append(
            "Explicitly describe the following as about to happen: "
            + ", ".join(upcoming) + ". Describe the preparatory pose. "
            "Do not invent contact, participants or off-frame details. "
        )
    unworn = sorted(tag.removeprefix("unworn ") for tag in tags if tag.startswith("unworn "))
    if unworn:
        rules.append(
            "Include these unworn items even at the edge of the frame: "
            + ", ".join(unworn) + ". Verify the shape of the garment before "
            "giving its position or color. Do not identify it from dark fabric alone. "
        )
    anatomy = sorted(ANATOMY_TERMS & tags)
    if anatomy:
        rules.append(
            "Required anatomical terms: " + ", ".join(anatomy) + ". "
            "Include every listed term in natural prose, even in a short summary. "
            "Keep these structures distinct. Do not invent visibility or contact. "
        )
    if tags.intersection({"from behind", "looking back", "upside-down", "top-down bottom-up"}):
        rules.append(
            "Separate camera direction, torso orientation and gaze. Locate "
            "the head and hips in the frame before describing the pose. "
            "A turned head does not establish which side of the torso faces "
            "the viewer. For rotated poses, use frame landmarks for position. "
        )
    if "breast press" in tags:
        rules.append(
            "Breast press describes compression. Identify the visible source "
            "of pressure before attributing it to a hand. A nearby hand "
            "alone does not establish a second grab. "
        )
    if "peeing" in tags:
        rules.append(
            "Describe the visible path of the urine with a verb such as "
            "flows, drips or sprays. Mention the action only once. "
        )
    if "clitoris leash" in tags:
        rules.append(
            "The clitoris leash attaches to the clitoris. State this connection "
            "explicitly. A collar is a separate accessory, not its attachment point. "
        )
    if multiple:
        rules.append(
            "Trace each hand from fingertips through wrist, elbow and shoulder. "
            "Match gloves, claws, scales, cuffs and sleeves to the same person "
            "across overlaps. Distinguish the hand's owner from the person touched. "
            "Check each contact independently. One person may perform multiple "
            "actions. Do not invent a reciprocal action. Name actor and "
            "recipient for each. Omit left or right "
            "unless the anatomical side is clear. "
        )
        if "paw gloves" in tags:
            rules.append(
                "Identify who wears the paw gloves. Count the visible paws, "
                "including idle paws in the foreground. Distinguish paw-shaped "
                "feet by following the ankles. For each grab, inspect the "
                "fingers indenting the skin. Are those fingertips bare or "
                "fur-covered? A paw overlapping the area may be resting nearby. "
                "In a duo with one person wearing two solid mittens, group "
                "both bare hands under the other person's name. Describe "
                "what that person does with one hand and with the other "
                "in the same sentence, then describe the paws separately. "
                "Keep each person to two hands. "
            )
    return "".join(rules)

# Danbooru uses "another" and "own" as abstract relationship placeholders.
# They should not be copied literally into natural language when the visible
# participant can be named or referred to with a pronoun.
RELATIONAL_CAPTION_TERMS = {
    "grabbing another's ass": (
        "{actor} grabbing {target_possessive} ass",
        ("grabbing", "ass"),
    ),
    "grabbing another's breast": (
        "{actor} grabbing {target_possessive} breast",
        ("grabbing", "breast"),
    ),
    "grabbing another's arm": (
        "{actor} grabbing {target_possessive} arm",
        ("grabbing", "arm"),
    ),
    "grabbing another's hair": (
        "{actor} grabbing {target_possessive} hair",
        ("grabbing", "hair"),
    ),
    "grabbing another's twintails": (
        "{actor} grabbing {target_possessive} twintails",
        ("grabbing", "twintails"),
    ),
    "holding another's hair": (
        "{actor} holding {target_possessive} hair",
        ("holding", "hair"),
    ),
    "hand on another's shoulder": (
        "{actor_possessive} hand on {target_possessive} shoulder",
        ("hand", "shoulder"),
    ),
    "hand on another's ass": (
        "{actor_possessive} hand on {target_possessive} ass",
        ("hand", "ass"),
    ),
    "grabbing own ass": (
        "{actor} grabbing {actor_possessive} own ass",
        ("grabbing", "own", "ass"),
    ),
    "grabbing own breast": (
        "{actor} grabbing {actor_possessive} own breast",
        ("grabbing", "own", "breast"),
    ),
    "hand on own ass": (
        "{actor_possessive} hand on {actor_possessive} own ass",
        ("hand", "own", "ass"),
    ),
    "hand on own thigh": (
        "{actor_possessive} hand on {actor_possessive} own thigh",
        ("hand", "own", "thigh"),
    ),
}

# Relational tags are governed by templates, never by verbatim phrase matching.
EXACT_CAPTION_TERMS -= RELATIONAL_CAPTION_TERMS.keys()


def normalize_tag(tag: str) -> str:
    return " ".join(tag.strip().lower().replace("_", " ").split())


CONTEXT_ONLY_TERMS = frozenset({"cumdump", "public use"})


def required_caption_terms(raw_tags: list[str]) -> list[str]:
    """Return unique exact caption terms in source-tag order."""
    terms = []
    seen = set()
    for tag in raw_tags:
        normalized = normalize_tag(tag)
        if normalized in EXACT_CAPTION_TERMS and normalized not in CONTEXT_ONLY_TERMS and normalized not in seen:
            terms.append(normalized)
            seen.add(normalized)
    return terms


def build_terminology_section(raw_tags: list[str]) -> str:
    """Return terminology anchors for important ground-truth act tags."""
    terms = required_caption_terms(raw_tags)
    normalized_tags = {normalize_tag(tag) for tag in raw_tags}
    if "peeing" in normalized_tags:
        terms = [term for term in terms if term != "peeing"]
    # More specific tags already describe these concepts. Retain the source
    # tags but avoid asking the model for an additional literal phrase.
    if normalized_tags.intersection({"mosaic censoring", "bar censor"}):
        terms = [term for term in terms if term != "censored"]
    if normalized_tags.intersection({"butt plug", "anal object insertion", "vaginal object insertion"}):
        terms = [term for term in terms if term != "object insertion"]
    if any(tag.startswith("grabbing ") for tag in normalized_tags):
        terms = [term for term in terms if term != "groping"]
    relational_terms = [
        (tag, *RELATIONAL_CAPTION_TERMS[tag])
        for tag in dict.fromkeys(normalize_tag(tag) for tag in raw_tags)
        if tag in RELATIONAL_CAPTION_TERMS
    ]

    if not terms and not relational_terms:
        return ""

    fact_rules = []

    if {"vaginal", "double penetration"} <= normalized_tags and "anal" not in normalized_tags:
        fact_rules.append(
            "For this tag combination, no anal activity is taking place. "
            "Do not infer anal activity from the double penetration tag or "
            "describe it in the caption."
        )

    if {"sex", "vaginal"} <= normalized_tags:
        fact_rules.append(
            "Describe vaginal sex directly. Distinguish the tagged act "
            "from the anatomy actually visible in the frame."
        )
    if {"sex", "anal"} <= normalized_tags:
        fact_rules.append(
            "Describe anal sex directly. Distinguish the tagged act "
            "from the anatomy actually visible in the frame."
        )
    if "sex from behind" in normalized_tags:
        fact_rules.append(
            "State who is having sex from behind with whom; do not merely say "
            "that one character is positioned behind another."
        )
    if "paizuri" in normalized_tags:
        fact_rules.append(
            "State paizuri as a definite act involving a penis between breasts; "
            "do not reduce it to breast stimulation."
        )
    if normalized_tags.intersection({"censored", "mosaic censoring", "bar censor"}):
        fact_rules.append(
            "Mention each censored area once, using the specific method if known. "
            "Identify what the mask covers without describing hidden details as visible."
        )

    fact_section = ""
    if fact_rules:
        fact_section = (
            "<ground_truth_fact_rules>\n"
            + "\n".join(f"- {rule}" for rule in fact_rules)
            + "\n</ground_truth_fact_rules>\n"
        )

    exact_section = ""
    if terms:
        exact_section = (
            "# Required terminology\n"
            "Keep the precise meaning of the terms below in natural prose. "
            "Use verbs for actions and possessives for body parts. Combine "
            "broad and specific tags for the same event into one description. "
            "Never add a second action or a summary sentence just to include "
            "a tag verbatim. Keep anatomical terms precise.\n"
            "<important_terminology_anchors>\n"
            + "\n".join(terms)
            + "\n</important_terminology_anchors>\n"
        )

    relational_section = ""
    if relational_terms:
        lines = []
        for tag, template, required_words in relational_terms:
            lines.append(
                f"{tag} -> template: {template}; preserve words: "
                f"{', '.join(required_words)}"
            )
        relational_section = (
            "# Action relationships\n"
            "In these tags, 'another' and 'own' are relationship placeholders, "
            "not literal caption words. Resolve actor and target from the image, "
            "Torii report, and names in <ground_truth_characters>, following "
            "the source priorities in the caption rules. Replace each "
            "placeholder with a character name or an unambiguous possessive "
            "pronoun. Use the template grammatically and preserve its listed "
            "action/body-part words. Never write 'another's' when the target "
            "can be identified. For example, render 'grabbing another's ass' "
            "as 'a man grabbing her ass' or 'a man grabbing the woman's ass'. "
            "Never output braces, placeholder names, 'template:', or "
            "'preserve words:' in the caption.\n"
            "<relational_ground_truth_concepts>\n"
            + "\n".join(lines)
            + "\n</relational_ground_truth_concepts>\n"
        )

    return exact_section + relational_section + fact_section + "\n"
