"""Name normalization and the six candidate-email patterns.

Pattern table (the exact order used by the tool):

    #  key             template                 "John Doe" example
    1  first           {first}                  john
    2  flastname       {first_initial}{last}    jdoe
    3  first.last      {first}.{last}           john.doe
    4  firstname       {first}{last}            johndoe
    5  last            {last}                   doe
    6  lastnamefirst   {last}{first}            doejohn

Ordered by observed acceptance rate in the collected runs (first 45%,
flastname 14%, first.last 7%, firstname 3.5%); the two newer forms follow.

Two earlier patterns (lastfirstname `djohn`, last.first `doe.john`) are no
longer probed.  They are still recognised as owner-address forms when they
appear in a supplied email address, so such addresses are verified as supplied
rather than discarded.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Dict, List, Tuple

TITLES = {
    "mr",
    "mrs",
    "ms",
    "miss",
    "mx",
    "dr",
    "prof",
    "professor",
    "sir",
    "dame",
    "lord",
    "lady",
    "rev",
}

SUFFIXES = {
    "jr",
    "sr",
    "ii",
    "iii",
    "iv",
    "v",
    "phd",
    "md",
    "mba",
    "cpa",
    "esq",
    "dds",
    "dmd",
    "rn",
    "pe",
    "cfa",
    "msc",
    "bsc",
    "ma",
    "ba",
    "jd",
    "llm",
}

PATTERNS: Tuple[Tuple[int, str, str, str], ...] = (
    (1, "first", "{first}", "First name only"),
    (2, "flastname", "{first_initial}{last}", "First initial + last name"),
    (3, "first.last", "{first}.{last}", "First name + dot + last name"),
    (4, "firstname", "{first}{last}", "First name + last name concatenated"),
    (5, "last", "{last}", "Last name only"),
    (6, "lastnamefirst", "{last}{first}", "Last name + first name concatenated"),
)

# Recognised when supplied in a lead email, but never generated as guesses.
LEGACY_OWNER_PATTERNS: Tuple[Tuple[int, str, str, str], ...] = (
    (7, "lastfirstname", "{last_initial}{first}", "Last initial + first name"),
    (8, "last.first", "{last}.{first}", "Last name + dot + first name"),
)

OWNER_MATCH_PATTERNS = PATTERNS + LEGACY_OWNER_PATTERNS

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def strip_accents(value: str) -> str:
    """Convert José -> Jose, Müller -> Muller."""
    normalized = unicodedata.normalize("NFKD", value or "")
    return normalized.encode("ascii", "ignore").decode("ascii")


def normalize_token(value: str) -> str:
    """Lowercase and reduce a name token to ASCII letters/digits."""
    value = strip_accents(value or "").lower()
    value = _NON_ALNUM.sub("", value)
    return value


def _clean_tokens(raw: str) -> List[str]:
    tokens = []
    for token in re.split(r"\s+", (raw or "").strip()):
        token = token.strip(" \t,.;:()[]{}\"'")
        if token:
            tokens.append(token)
    return tokens


def parse_person_name(raw: str) -> Tuple[str, str]:
    """Parse an owner name into (first, last).

    Handles titles, suffixes, "Last, First", hyphens, apostrophes, and
    multi-part surnames.  For a multi-part surname such as "van der Berg" the
    final token is used as the last name (a common convention for email
    pattern generation).
    """
    raw = (raw or "").strip()
    if not raw:
        return "", ""

    # "Doe, John" / "Doe, John Jr."
    if "," in raw:
        left, right = raw.split(",", 1)
        left_tokens = _clean_tokens(left)
        right_tokens = _clean_tokens(right)
        if left_tokens and right_tokens:
            # Strip a suffix that ended up on the right side.
            while right_tokens and normalize_token(right_tokens[-1]) in SUFFIXES:
                right_tokens.pop()
            while left_tokens and normalize_token(left_tokens[0]) in TITLES:
                left_tokens.pop(0)
            if left_tokens and right_tokens:
                first = normalize_token(right_tokens[0])
                last = normalize_token(left_tokens[-1])
                return first, last

    tokens = _clean_tokens(raw)
    while tokens and normalize_token(tokens[0]) in TITLES:
        tokens.pop(0)
    # Only strip a trailing suffix when at least first + last remain. This
    # keeps surnames such as "Ma" (which is also a degree abbreviation) intact.
    while len(tokens) > 2 and normalize_token(tokens[-1]) in SUFFIXES:
        tokens.pop()

    if not tokens:
        return "", ""

    first = normalize_token(tokens[0])
    last = normalize_token(tokens[-1]) if len(tokens) > 1 else ""
    if len(tokens) > 1 and len(last) == 1:
        # A trailing single letter ("Nicole G.", "Jose S.") is a last-name
        # initial, not a surname.  Treat the name as incomplete so we do not
        # generate surname-based guesses from an initial.
        last = ""
    return first, last


_TRAILING_DIGITS = re.compile(r"\d+$")

# Name-derived mailboxes the owner may already have.  These are only used to
# recognise an address supplied in the input file, never to generate guesses.
_GENERATIONAL_SUFFIXES = ("sr", "jr")


def _strip_digits(value: str) -> str:
    return _TRAILING_DIGITS.sub("", value)


# Common given-name variants.  Only used to recognise a mailbox already
# supplied in the input file (e.g. Steve for Stephen); guessing still uses the
# owner's name exactly as written.
_NICKNAME_GROUPS = (
    ("alexander", "alex", "al", "xander"),
    ("andrew", "andy", "drew"),
    ("anthony", "tony"),
    ("benjamin", "ben", "benny"),
    ("bradley", "brad"),
    ("charles", "charlie", "chuck", "chas"),
    ("christopher", "chris", "topher"),
    ("daniel", "dan", "danny"),
    ("david", "dave", "davey"),
    ("donald", "don", "donnie"),
    ("douglas", "doug"),
    ("edward", "ed", "eddie", "ted", "teddy"),
    ("elizabeth", "liz", "lizzie", "beth", "betty", "eliza"),
    ("eugene", "gene"),
    ("frances", "fran", "frannie"),
    ("francis", "frank", "fran"),
    ("frederick", "fred", "freddy"),
    ("gabriel", "gabe"),
    ("gerald", "jerry", "gerry"),
    ("gregory", "greg"),
    ("harold", "hal", "harry"),
    ("henry", "hank", "harry"),
    ("isabella", "bella", "izzy"),
    ("jacob", "jake"),
    ("james", "jim", "jimmy", "jamie"),
    ("janet", "jan"),
    ("jeffrey", "jeff"),
    ("jennifer", "jen", "jenny"),
    ("jessica", "jess", "jessie"),
    ("john", "jon", "johnny"),
    ("jonathan", "jon", "jonny"),
    ("joseph", "joe", "joey"),
    ("joshua", "josh"),
    ("judith", "judy"),
    ("katherine", "kathy", "kate", "katie", "kat"),
    ("kathleen", "kathy", "kate", "katie"),
    ("kenneth", "ken", "kenny"),
    ("kimberly", "kim"),
    ("lawrence", "larry"),
    ("leonard", "leo", "len", "lenny"),
    ("margaret", "maggie", "meg", "peggy", "margie"),
    ("matthew", "matt", "matty"),
    ("michael", "mike", "mikey", "mick", "mickey"),
    ("michelle", "shelly", "micki"),
    ("nathan", "nate"),
    ("nicholas", "nick", "nicky"),
    ("nicole", "nikki"),
    ("oliver", "ollie"),
    ("patricia", "pat", "patty", "trish", "tricia"),
    ("patrick", "pat", "paddy"),
    ("peter", "pete"),
    ("philip", "phil"),
    ("phillip", "phil"),
    ("raymond", "ray"),
    ("rebecca", "becky", "becca"),
    ("richard", "rick", "rich", "richie", "ricky", "dick"),
    ("robert", "rob", "bob", "bobby", "robbie", "bert"),
    ("ronald", "ron", "ronnie"),
    ("samantha", "sam", "sammy"),
    ("samuel", "sam", "sammy"),
    ("sandra", "sandy"),
    ("stephanie", "steph", "stevie"),
    ("stephen", "steve", "stevie"),
    ("steven", "steve", "stevie"),
    ("susan", "sue", "susie", "suzy"),
    ("teresa", "terry", "tess", "terri"),
    ("theresa", "terry", "tess", "terri"),
    ("thomas", "tom", "tommy"),
    ("timothy", "tim", "timmy"),
    ("victoria", "vicky", "tori"),
    ("vincent", "vince", "vinny"),
    ("virginia", "ginny"),
    ("walter", "walt", "wally"),
    ("william", "will", "bill", "billy", "willy", "willie"),
)

_NAME_VARIANTS = {}
for _group in _NICKNAME_GROUPS:
    for _name in _group:
        _NAME_VARIANTS.setdefault(_name, set()).update(_group)


def first_name_variants(first: str) -> set:
    """First name plus common short forms/nicknames (stephen -> steve)."""
    normalized = normalize_token(first)
    if not normalized:
        return set()
    return set(_NAME_VARIANTS.get(normalized, {normalized}))


def owner_address_localparts(first: str, last: str) -> set:
    """Normalized local parts that look like the owner's own address."""
    first_variants = first_name_variants(first)
    last = normalize_token(last)
    if not first_variants:
        return set()
    localparts = set()
    for variant in first_variants:
        values = {
            "first": variant,
            "last": last,
            "first_initial": variant[:1],
            "last_initial": last[:1] if last else "",
        }
        for _, _, template, _ in OWNER_MATCH_PATTERNS:
            if "{last" in template and not last:
                continue
            local = template.format(**values)
            if local:
                localparts.add(_strip_digits(normalize_token(local)))
        # Possessive / "Lana's" style and generational ("pierresr@") forms.
        localparts.add(variant + "s")
        for suffix in _GENERATIONAL_SUFFIXES:
            localparts.add(variant + suffix)
        if last:
            # Surname-only mailbox (danko@) and first/last-initial forms
            # (adamc@, smithj@) that are common but outside the guessing table.
            localparts.add(last)
            localparts.add(variant + last[:1])
            localparts.add(last + variant[:1])
    return {localpart for localpart in localparts if localpart}


def localpart_matches_owner(localpart: str, first: str, last: str) -> bool:
    """True when an email local part is one of the owner's own name forms.

    Dots, underscores, hyphens and capitalization are ignored, and a trailing
    number is tolerated (``jdoe77@`` matches ``jdoe``).  Beyond the six
    guessing patterns (and the two legacy patterns) it also recognises clear
    owner forms such as a surname
    only (``danko@``), first + last initial (``adamc@``), possessive
    (``lanas@``), generational suffix (``pierresr@``) and common given-name
    nicknames (``steve@`` for Stephen).  Role words such as ``info``,
    ``sales``, ``hello`` or another person's name do not match.
    """
    normalized = _strip_digits(normalize_token(localpart))
    if not normalized:
        return False
    return normalized in owner_address_localparts(first, last)


def make_provided_candidate(email: str) -> Dict:
    """Wrap an address supplied in the input file as a single candidate."""
    email = (email or "").strip()
    if email.lower().startswith("mailto:"):
        email = email[7:]
    email = email.strip().strip("<>").strip().lower()
    localpart = email.rsplit("@", 1)[0] if "@" in email else email
    return {
        "order": 1,
        "key": "provided",
        "localpart": localpart,
        "email": email,
        "template": "{provided}",
        "description": "Address supplied in the input file",
    }


def generate_candidates(first: str, last: str, domain: str) -> List[Dict]:
    """Generate the six candidate addresses, in order, without duplicates."""
    first = normalize_token(first)
    last = normalize_token(last)
    domain = (domain or "").strip().lower()
    if not first or not domain:
        return []

    values = {
        "first": first,
        "last": last,
        "first_initial": first[:1],
        "last_initial": last[:1] if last else "",
    }

    candidates: List[Dict] = []
    seen = set()
    for order, key, template, description in PATTERNS:
        if "{last" in template and not last:
            continue
        localpart = template.format(**values)
        if not localpart or localpart in seen:
            continue
        seen.add(localpart)
        candidates.append(
            {
                "order": order,
                "key": key,
                "localpart": localpart,
                "email": "%s@%s" % (localpart, domain),
                "template": template,
                "description": description,
            }
        )
    return candidates
