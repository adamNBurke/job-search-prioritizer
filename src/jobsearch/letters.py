"""Own-words cover letter: the folder beside a ranked role, the word count, the save.

Purpose: the README promises at least 80% of a letter body is the user's own words, and that the
tool never adds a fact the user did not give. This module makes the 80% checkable. letter-start makes
applications/<role key>/ and letter-check saves letter.md only when the changed words plus joins are
at most EDIT_SHARE_MAX percent of the draft body's words.
Logic: role_key turns a role id into a folder name that is valid on Windows and never shared by
two ids. start_letter finds the role in the newest ranked JSON (marks.load_ranked_role), writes
role.json and posting.txt (a saved posting.txt is kept when the posting is no longer found), and
touches nothing the user or the letter skill wrote. changed_words counts, for every body sentence,
the words that are not the user's: a word is the user's when it sits in a run of 3 or more words
in a row that appears in order inside one sentence of a source (answers.md or a writing sample),
compared without case, quote style or punctuation. Reordering whole sentences and cutting words cost
nothing; an added or swapped word costs one, and so does each join, a place inside one body sentence
where two runs meet that come from two different source sentences, or from one source sentence out
of order. When a run could come from more than one place, the reading with the fewest joins counts.
A run that drops a negation does not
count (not, no, never, without, cannot, nothing, neither, nor, none, or a word ending in n't, before the run in its source
sentence, unless a new clause, started by a comma, dash or and, but, so, yet or then before I, we,
my or our, sits between the negator and the run). In a writing sample a negator also reaches the
lines wrapped after it in the same sentence, as it would on one line. A sentence of under 3 words is the user's only as
a whole sentence of a source. Markdown headings of answers.md are never a source. The body leaves
out a draft line that matches a line of at most FRAME_MAX_WORDS words among the first 2 non-empty lines under "## Greeting" and the first 5
under "## Sign-off" in answers.md; every line under those headings is the picked opening and closing
and is never a source. borrowed_lines lists
draft lines that share a run of 8 or more words with the posting. check_letter runs the
count, the tone gate and the posting check, writes check.md, and writes letter.md only when the
count is within the limit; the tone gate and the posting check advise and never block the save.
Saved writing samples (profile/samples, .md and .txt) are sources equal to the answers. An
approved typo fix in fixes.json lets one corrected word count as the user's: load_fixes
accepts only single-word, edit-distance 1 or 2 changes of a word that is in a source, and refuses a
change of a number or a negative word. A letter.md
that differs from the one being saved is kept as letter-v<N>.md first.
Guardrails: user files are read through fsio.read_user_file (inside the data folder, byte cap before
the read, utf-8-sig, LF). Every write goes through fsio. start_letter never changes answers.md,
draft.md or fixes.json. A refusal writes no letter.md. A draft with no body words, and a check past
CHECK_STEPS_MAX steps, are refused before anything is written. The share is integer math, so the percent
shown and the save decision always agree. Posting text is data: it passes output.clean_text, and
report excerpts pass output.md_escape. The code counts words, not facts; the skill forbids a new
fact and the user reads the letter before sending it.
QA checklist: tests/test_letter.py holds the positive tests and a negative test for the 20% limit
and its boundary, a join, the tie rule, a changed word, a heading-only sentence, a dropped
negation, a tiny piece and a frame line over 8 words; docs/data-files.md "Letter files" documents every file
named here.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, replace
from pathlib import Path

from jobsearch import fsio, marks, output, paths, roles_store, tone_gate
from jobsearch.errors import UserError

ROLE_KEY_MAX = 60
DRAFT_MAX_BYTES = 40000
ANSWERS_MAX_BYTES = 200000
POSTING_MAX_CHARS = 20000
POSTING_READ_MAX_BYTES = 100000
SAMPLE_MAX_BYTES = 100000
SAMPLES_MAX_FILES = 20
SAMPLE_SUFFIXES = (".md", ".txt")
FIXES_MAX = 50
FIXES_MAX_BYTES = 20000
FIXES_SCHEMA = 1
FIX_DISTANCE_MAX = 2
BORROWED_MIN_WORDS = 8
# The most steps one check may take, so the user's own files cannot make it run away. A step is one
# hit looked at, one word a match grows by, one anchor read, one 16 characters of the block built, or
# one pass over a block per 16,384 characters of it (at least one) to look for a needle.
CHECK_STEPS_MAX = 1_000_000
MIN_SENTENCE_WORDS = 3
# The most percent of body words that may be other than the user's.
EDIT_SHARE_MAX = 20
FRAME_MAX_WORDS = 8
_NOT_RANKED = "is not in your latest ranked list. Run rank, then pick a role from it."
_EXCERPT_CHARS = 80
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")
# A writing sample line that starts a list item: - * or + then a space, or one or two digits then . or )
# then a space. Two digits at most, so a wrapped line that starts with a year such as "2019. " is not one.
_LIST_ITEM = re.compile(r"(?:[-*+]|\d{1,2}[.)]) ")
# A new clause: a comma, semicolon, colon or dash, or and/but/so/yet/then, right before I, we, my or our.
_CLAUSE_START = re.compile(r"(?:[,;:\u2013\u2014]\s*|(?<=\s)-\s+|(?<!\w)(?:and|but|so|yet|then)\s+)"
                           r"(?=(?:i|we|my|our)(?!\w)(?!-\w))")
_JOINERS = "'-"
_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})
_KEY_JUNK = re.compile(r"[^a-z0-9._-]+")
_WORDS = re.compile(r"\w+(?:'\w+)*")
_TOKENS = re.compile(r"\w+(?:['-]\w+)*")
# The most non-empty lines under each heading that can be left out of the count: the letter skill
# writes one greeting line and four sign-off lines, each with one spare.
_FRAME_LINE_CAPS = {"greeting": 2, "sign-off": 5}
_HEADING = re.compile(r"\s*#{1,6}(?:\s|$)")
_NEGATORS = frozenset({"not", "no", "never", "without", "cannot", "nothing", "neither", "nor", "none"})
_NUMBER_WORDS = frozenset(
    word + plural for plural in ("", "s") for word in (
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy "
        "eighty ninety hundred thousand million billion trillion").split())

DRAFT_FILE = "draft.md"
ANSWERS_FILE = "answers.md"
CHECK_FILE = "check.md"
LETTER_FILE = "letter.md"
POSTING_FILE = "posting.txt"
FIXES_FILE = "fixes.json"
_VERSION_FILE = re.compile(r"letter-v(\d+)\.md")
ROLE_FILE = "role.json"
ROLE_SCHEMA = 1


# Folder -------------------------------------------------------------------------------------

def role_key(role_id: str) -> str:
    """A folder name for a role id: a-z, 0-9, period, underscore and hyphen, plus a hash.

    The readable part is cut to ROLE_KEY_MAX characters; the first 8 hex characters of the
    sha256 of the id keep two ids that read alike (a colon and a hyphen both become a hyphen)
    in separate folders. No colon, no leading dot or hyphen, no trailing dot: valid on Windows.
    """
    readable = _KEY_JUNK.sub("-", role_id.casefold()).strip("-.")[:ROLE_KEY_MAX].strip("-.")
    digest = hashlib.sha256(role_id.encode("utf-8", errors="replace")).hexdigest()[:8]
    return f"{readable or 'role'}-{digest}"


def letter_rel(role_id: str) -> str:
    return f"{paths.LAYOUT['applications']}/{role_key(role_id)}"


def letter_dir(folder: Path, role_id: str) -> Path:
    return folder / paths.LAYOUT["applications"] / role_key(role_id)


# Reading the user's files -------------------------------------------------------------------

def _sections(text: str):
    """(kind, line) for every line of answers.md: "heading", the casefolded heading name ("greeting"
    or "sign-off") for a line under it, or "body". A section runs from its heading to the next
    heading line."""
    name = None
    for line in text.split("\n"):
        if _HEADING.match(line):
            heading = line.strip().lstrip("#").strip().casefold()
            name = heading if heading in _FRAME_LINE_CAPS else None
            yield "heading", line
        else:
            yield (name or "body"), line


def answer_sources(text: str) -> str:
    """The user's answers: answers.md without heading lines (#{1,6}) and without the lines of its
    Greeting and Sign-off sections, which are the frame of the letter and never a source."""
    return "\n".join(line for kind, line in _sections(text) if kind == "body")


def frame_lines(text: str) -> frozenset[str]:
    """The folded lines of at most FRAME_MAX_WORDS words among the first 2 non-empty lines under
    Greeting and the first 5 under Sign-off, counted per heading name across all of answers.md."""
    seen = dict.fromkeys(_FRAME_LINE_CAPS, 0)
    frame = set()
    for kind, line in _sections(text):
        folded = _fold(line)
        if kind in seen and folded:
            seen[kind] += 1
            if seen[kind] <= _FRAME_LINE_CAPS[kind] and len(_TOKENS.findall(folded)) <= FRAME_MAX_WORDS:
                frame.add(folded)
    return frozenset(frame)


# letter-start -------------------------------------------------------------------------------

def find_ranked_role(folder: Path, role_id: str) -> dict:
    """The role's facts from the newest ranked JSON, with text passed through clean_text."""
    _, ranked, role = marks.load_ranked_role(folder, role_id)
    if role is None:
        raise UserError(f"The role {output.shown(role_id)} {_NOT_RANKED}")
    return {
        "role_id": role_id,
        "title": output.clean_text(str(role.get("title", ""))),
        "company": output.clean_text(str(role.get("company", ""))),
        "url_apply": output.clean_text(str(role.get("url_apply", ""))),
        "tier": str(role.get("tier", "")),
        "score": role.get("score"),
        "scan_date": str(ranked.get("scan_date", "")),
        "criteria_version": str(ranked.get("criteria_version", "")),
    }


def _posting_text(folder: Path, role_id: str) -> str:
    try:
        facts = roles_store.load_rankable(folder).facts
    except UserError:
        return ""
    for fact in facts:
        if fact.posting.role_id == role_id:
            return output.clean_text(fact.posting.description_text).strip()[:POSTING_MAX_CHARS]
    return ""


def start_letter(folder: Path, role_id: str) -> dict:
    """Make applications/<role key>/ with role.json and posting.txt. Returns what it found."""
    role = find_ranked_role(folder, role_id)
    target = letter_dir(folder, role_id)
    target.mkdir(parents=True, exist_ok=True)
    fsio.write_json_atomic(target / ROLE_FILE, {"schema_version": ROLE_SCHEMA, **role})
    posting = _posting_text(folder, role_id)
    posting_file = target / POSTING_FILE
    # A closed posting cannot be fetched again, so an earlier saved text is never emptied.
    if posting or not posting_file.exists():
        fsio.write_text_atomic(posting_file, posting + "\n" if posting else "")
    return {
        **role,
        "folder": letter_rel(role_id),
        "has_answers": (target / ANSWERS_FILE).is_file(),
        "has_draft": (target / DRAFT_FILE).is_file(),
        "posting_found": bool(posting_file.read_bytes().strip()),
    }


# Samples and approved typo fixes ----------------------------------------------------------

def samples_dir(folder: Path) -> Path:
    return folder / paths.LAYOUT["writing_samples"]


def load_samples(folder: Path) -> list[str]:
    """The text of every .md and .txt file directly in profile/samples, sorted by name."""
    directory = samples_dir(folder)
    if not directory.is_dir():
        return []
    files = sorted((p for p in directory.iterdir()
                    if p.is_file() and p.suffix.lower() in SAMPLE_SUFFIXES),
                   key=lambda p: p.name)
    if len(files) > SAMPLES_MAX_FILES:
        raise UserError(f"There are more than {SAMPLES_MAX_FILES} writing samples in "
                        f"{paths.LAYOUT['writing_samples']}. Keep the best {SAMPLES_MAX_FILES}.")
    return [fsio.read_user_file(p, folder, SAMPLE_MAX_BYTES,
                           f"The writing sample {output.clean_text(p.name)}") for p in files]


def _distance(a: str, b: str) -> int:
    """Levenshtein distance, cut short once it is clearly above FIX_DISTANCE_MAX."""
    if abs(len(a) - len(b)) > FIX_DISTANCE_MAX:
        return FIX_DISTANCE_MAX + 1
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, start=1):
        row = [i]
        for j, char_b in enumerate(b, start=1):
            row.append(min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + (char_a != char_b)))
        previous = row
    return previous[-1]


def _bad_fixes(reason: str) -> UserError:
    return UserError(f"{FIXES_FILE} was not used: {reason}")


def _changes_a_number_or_negative(old: str, new: str) -> bool:
    """True when a fix touches a digit, a number word or a negative word, none of which a typo fix may change.

    A negative-word fix is let through only when the two words match once apostrophes are left out
    (didnt to didn't), because that cannot add or remove a negative.
    """
    folded = (_fold(old), _fold(new))
    if any(c.isnumeric() for c in old + new) or any(
            part in _NUMBER_WORDS for word in folded for part in (word, *word.split("-"))):
        return True
    if folded[0].replace("'", "") == folded[1].replace("'", ""):
        return False
    return any(word in _NEGATORS or word.endswith("n't") for word in folded)


def load_fixes(path: Path, folder: Path, sources: list[str]) -> list[tuple[str, str]]:
    """The approved typo fixes in fixes.json as (from, to) pairs; none when the file is absent.

    A fix is one word to one word, an edit distance of 1 or 2 apart, and the from word must be in
    a source. Anything else is refused, because a bigger edit is a change of the user's words. A fix
    is also refused when either word holds a digit or is a number word, or when either is a negative
    word (not, no, never, without, cannot, nothing, neither, nor, none, or ending in n't) and the two differ by more than
    apostrophes, because a fix may not change a number or turn a statement into its opposite.
    """
    if not path.is_file():
        return []
    raw = fsio.read_user_file(path, folder, FIXES_MAX_BYTES, FIXES_FILE)
    try:
        data = json.loads(raw)
    except ValueError:
        raise _bad_fixes("it is not valid JSON.") from None
    if (not isinstance(data, dict) or set(data) != {"schema_version", "fixes"}
            or isinstance(data["schema_version"], bool) or data["schema_version"] != FIXES_SCHEMA
            or not isinstance(data["fixes"], list)):
        raise _bad_fixes('it must be {"schema_version": 1, "fixes": [{"from": "...", "to": "..."}]}.')
    if len(data["fixes"]) > FIXES_MAX:
        raise _bad_fixes(f"it lists more than {FIXES_MAX} fixes.")
    haystacks = [block for block in (_source_lines(s) for s in sources) if block]
    fixes: list[tuple[str, str]] = []
    for entry in data["fixes"]:
        if (not isinstance(entry, dict) or set(entry) != {"from", "to"}
                or not all(isinstance(entry[k], str) for k in ("from", "to"))):
            raise _bad_fixes('each fix must be exactly {"from": "...", "to": "..."}.')
        old, new = (unicodedata.normalize("NFC", entry[k]) for k in ("from", "to"))
        if not old or not new or any(c.isspace() for c in old + new):
            raise _bad_fixes("each fix must change one word into one word.")
        if not _found_in(_fold(old), haystacks):
            raise _bad_fixes(f'"{output.md_escape(old[:40])}" is not a word in your answers or samples.')
        if not 1 <= _distance(old, new) <= FIX_DISTANCE_MAX:
            raise _bad_fixes(f'"{output.md_escape(old[:40])}" to "{output.md_escape(new[:40])}" '
                             "is more than a typo fix.")
        if _changes_a_number_or_negative(old, new):
            raise _bad_fixes(f'"{output.md_escape(old[:40])}" to "{output.md_escape(new[:40])}" '
                             "would change a number or a negative word, which a fix may not do. "
                             "Make that change in the draft, where the check counts it.")
        fixes.append((old, new))
    return fixes


# Provenance ---------------------------------------------------------------------------------

def _fold(text: str) -> str:
    """NFC, straight quotes, casefolded, every run of white space one space."""
    text = unicodedata.normalize("NFC", text).translate(_QUOTES)
    return " ".join(text.casefold().split())


def _is_word(char: str) -> bool:
    return bool(char) and (char == "_" or unicodedata.category(char)[0] in "LNM")


def _bounded(big: str, start: int, end: int) -> bool:
    """True when the match big[start:end] has no word character, hyphen or apostrophe joined to it."""
    before = big[start - 1] if start else ""
    after = big[end] if end < len(big) else ""
    if _is_word(before) or _is_word(after):
        return False
    if before and before in _JOINERS and _is_word(big[start - 2] if start > 1 else ""):
        return False
    if after and after in _JOINERS and _is_word(big[end + 1] if end + 1 < len(big) else ""):
        return False
    return True


class _Steps:
    """The steps one check has taken; spend refuses a check that passes CHECK_STEPS_MAX."""

    def __init__(self) -> None:
        self.used = 0

    def spend(self, count: int = 1) -> None:
        self.used += count
        if self.used > CHECK_STEPS_MAX:
            raise UserError(f"The check of {DRAFT_FILE} stopped before it finished, because the draft, "
                            f"{ANSWERS_FILE} or a writing sample repeats the same words too many times. "
                            "Cut the repeats, then check again.")


def _clean_hits(needle: str, big: str, steps: _Steps | None = None,
                lines: tuple[list[int], list[int]] | None = None):
    """Every offset where needle is inside big, word-bounded; each hit looked at spends a step.

    lines is (the start of each line of big, the offset of the first negator in each line, or
    len(big) when it has none). With it, a cut with a negator in front of it on its line is skipped,
    and so is the rest of that line, because every later hit there has the same negator in front.
    A new clause has its own line (see _word_lines), so a negator in an earlier clause is not seen.
    A line wholly behind a negator from the line above it has a first negator one before its start.
    """
    at = big.find(needle)
    while at != -1:
        if steps:
            steps.spend()
        if lines:
            starts, first_negator = lines
            line = bisect_right(starts, at) - 1
            if first_negator[line] < at:
                at = big.find(needle, starts[line + 1]) if line + 1 < len(starts) else -1
                continue
        if _bounded(big, at, at + len(needle)):
            yield at
        at = big.find(needle, at + 1)


def _found_in(sentence: str, haystacks: list[str]) -> bool:
    """Is sentence inside a haystack, word-bounded?"""
    return any(True for big in haystacks for _ in _clean_hits(sentence, big))


def _source_lines(source: str) -> str:
    """One searchable block: every non-empty source line folded, joined by a newline."""
    return "\n".join(line for line in (_fold(raw) for raw in source.split("\n")) if line)


def _word_pattern(word: str) -> re.Pattern[str]:
    """A whole word: no word character, and no hyphen or apostrophe joined to a letter, around it."""
    return re.compile(rf"(?<!\w)(?<!\w['-]){re.escape(word)}(?!\w)(?!['-]\w)")


def _apply_fixes(block: str, fixes: list[tuple[str, str]]) -> str:
    for old, new in fixes:
        block = _word_pattern(_fold(old)).sub(lambda _m, n=_fold(new): n, block)
    return block


def _word_lines(source: str, *, sample: bool, steps: _Steps) -> tuple[str, list[tuple[int, int, bool]]]:
    """One searchable block: each source sentence as one line of its words joined by one space,
    then one more line for each new clause in it, from the clause's I, we, my or our to the end.
    Also, for each block line, (sentence number in this source, token offset of the line in its sentence,
    whether the line is the main line of a physical line that continues an open sample sentence).

    A negator before a clause start cannot block a run in that clause, because its line has only
    its own clause in front of the run (changed_words carries a negator across a wrapped line). With sample true, a line that does not end in ., ! or ?
    leaves its sentence open, so the next line that holds words goes on numbering the same sentence.
    A blank line, a line with no words, a heading (a line that starts with #) and a list item (a line
    that starts with a list marker) each end the open sentence before them, and a heading is a sentence
    by itself. The block is the same either way. Each line spends one step for
    every 16 characters of block text counted so far, so a block that grows too fast is refused
    before it is built.
    """
    lines: list[str] = []
    origins: list[tuple[int, int, bool]] = []
    size = 0

    def add(line: str, origin: tuple[int, int, bool]) -> None:
        nonlocal size
        steps.spend((size + len(line)) // 16 - size // 16)
        size += len(line)
        lines.append(line)
        origins.append(origin)

    sentence = 0
    open_sentence: tuple[int, int] | None = None  # (number, tokens so far) of a sample sentence still open
    for raw in source.split("\n"):
        folded = _fold(raw)
        if not folded:
            open_sentence = None
            continue
        if sample and (not _TOKENS.search(folded) or folded[0] == "#" or _LIST_ITEM.match(folded)):
            open_sentence = None  # a list item, a heading or a line with no words ends the sentence before it
        carry, ended = open_sentence, None
        for piece in _SENTENCE_BREAK.split(folded):
            words = _TOKENS.findall(piece)
            if not words:
                continue
            continues = bool(carry)
            if carry:
                number, base = carry
            else:
                sentence += 1
                number, base = sentence, 0
            carry = None
            ended = (number, base + len(words))
            add(" ".join(words), (number, base, continues))
            for m in _CLAUSE_START.finditer(piece):
                add(" ".join(_TOKENS.findall(piece[m.end():])),
                    (number, base + len(_TOKENS.findall(piece[:m.end()])), False))
        if ended:
            open_sentence = ended if sample and folded[-1] not in ".!?" and folded[0] != "#" else None
    return "\n".join(lines), origins


def _anchors(words: list[str], haystacks: list[tuple], steps: _Steps) -> list[set[tuple[int, int, int]]]:
    """For each word, where it sits in a clean run of MIN_SENTENCE_WORDS or more found in a haystack.

    An anchor is (source index, sentence number, position of the word in that sentence). A word with
    no anchor is not the user's. A prefix of a clean match is a clean match, so each start grows its
    match one word at a time from the 3-word hit. A hit with the previous word of the draft right
    before it is skipped: the match grown from the start before it passed through there and recorded
    the same anchors.
    """
    anchors: list[set[tuple[int, int, int]]] = [set() for _ in words]
    for i in range(len(words) - MIN_SENTENCE_WORDS + 1):
        needle = " ".join(words[i:i + MIN_SENTENCE_WORDS])
        for big, origins, lines, source in haystacks:
            steps.spend(1 + len(big) // 16384)  # one pass over big finds the hits
            starts = lines[0]
            counted_line, counted_at, spaces = -1, 0, 0
            for at in _clean_hits(needle, big, steps, lines):
                if i and _follows(big, at, words[i - 1]):
                    continue
                end, k = at + len(needle), i + MIN_SENTENCE_WORDS
                while (k < len(words) and big.startswith(" " + words[k], end)
                       and _bounded(big, at, end + 1 + len(words[k]))):
                    steps.spend()
                    end += 1 + len(words[k])
                    k += 1
                line = bisect_right(starts, at) - 1
                sentence, offset, _ = origins[line]
                if line != counted_line:
                    counted_line, counted_at, spaces = line, starts[line], 0
                spaces += big.count(" ", counted_at, at)  # hits rise, so count only from the last one
                counted_at = at
                base = offset + spaces
                for t in range(i, k):
                    anchors[t].add((source, sentence, base + t - i))
    return anchors


def _follows(big: str, at: int, word: str) -> bool:
    """True when word sits just before big[at] on its line, word-bounded."""
    first = at - 1 - len(word)
    return first >= 0 and big[first:at] == word + " " and _bounded(big, first, at - 1)


def _fewest_joins(anchors: list[set[tuple[int, int, int]]], steps: _Steps) -> int:
    """The fewest joins over every reading of where each covered word came from.

    A stretch that one source sentence carries in order stays carryable when it is shortened, so taking
    the longest stretch each time gives the fewest stretches, and keeping the smallest position each
    sentence can reach keeps every later choice open. Uncovered words are skipped: they cost one each
    already and make no join.
    """
    joins = 0
    kept: dict[tuple[int, int], int] | None = None
    for options in anchors:
        if not options:
            continue
        steps.spend(len(options))
        ahead: dict[tuple[int, int], int] = {}
        if kept is not None:
            for source, sentence, position in sorted(options):
                key = (source, sentence)
                if key in kept and position > kept[key] and key not in ahead:
                    ahead[key] = position
            if not ahead:
                joins += 1
        if not ahead:
            for source, sentence, position in sorted(options):
                ahead.setdefault((source, sentence), position)
        kept = ahead
    return joins


def changed_words(draft: str, sources: list[str], fixes: list[tuple[str, str]] | None = None,
                  frame: frozenset[str] = frozenset()) -> list[tuple[int, str, int, int, int]]:
    """(line number, sentence, changed words, words, joins) for every body sentence of the draft.

    A changed word is one that is not in a run of 3 or more words in a row inside one sentence of
    a source, or in a clause of one that starts with I, we, my or our after a comma, dash or and,
    but, so, yet, then. A join is counted where two runs from different source sentences, or from one
    source sentence out of order, meet; a cut inside one sentence in the user's order is free.
    The first source is the user's answers, where each line starts a new sentence; every later source
    is a writing sample, where a sentence still open at the end of a line goes on at the next line
    that holds words, unless a blank line, a line with no words, a heading or a list item comes first.
    A negator in such a sentence blocks the runs on the wrapped lines after it too, as it would on one
    line, unless a new clause starts first; each clause has its own line, so a run in a later clause is free. That numbering is for joins only: a run never crosses a line
    of any source. A sentence of under 3 words costs nothing only as a whole sentence or whole clause
    of a source. A draft line that matches a frame line is left out. Approved fixes are applied to the
    sources as whole-word replacements; the draft itself is never changed.
    """
    steps = _Steps()
    haystacks: list[tuple] = []
    for index, source in enumerate(sources):
        block, origins = _word_lines(source, sample=index > 0, steps=steps)
        if block:
            for big in dict.fromkeys([block, _apply_fixes(block, fixes) if fixes else block]):
                starts, first_negator, at = [], [], 0
                behind = False  # the sentence so far ends behind a negator of its own clause
                for line, (_, _, continues) in zip(big.split("\n"), origins):
                    starts.append(at)
                    own = next((at + m.start() for m in _WORDS.finditer(line)
                                if m.group() in _NEGATORS or m.group().endswith("n't")), len(big))
                    # A wrapped line is read as it would be on one line: behind the negator, all of it.
                    first_negator.append(at - 1 if continues and behind else own)
                    behind = own < len(big) or (continues and behind)
                    at += len(line) + 1
                haystacks.append((big, origins, (starts, first_negator), index))
    whole = {line for big, *_ in haystacks for line in big.split("\n")}
    rows: list[tuple[int, str, int, int, int]] = []
    for number, line in enumerate(tone_gate.normalize(draft).split("\n"), start=1):
        if _fold(line) in frame:
            continue
        for part in _SENTENCE_BREAK.split(line.strip()):
            words = _TOKENS.findall(_fold(part))
            if not words:
                continue
            joins = 0
            if len(words) < MIN_SENTENCE_WORDS:
                changed = 0 if " ".join(words) in whole else len(words)
            else:
                anchors = _anchors(words, haystacks, steps)
                changed = len(words) - sum(1 for a in anchors if a)
                joins = _fewest_joins(anchors, steps)
            rows.append((number, part.strip(), changed, len(words), joins))
    return rows


# Posting text -------------------------------------------------------------------------------

def _words(text: str) -> list[str]:
    """Words for the posting check: letters, digits and inner apostrophes, casefolded."""
    return _WORDS.findall(_fold(text))


def borrowed_lines(draft: str, posting_text: str,
                   min_words: int = BORROWED_MIN_WORDS) -> list[tuple[int, str]]:
    """(line number, line) for each draft line sharing min_words or more words in a row with the
    posting. The posting is one stream of words, because its line breaks are only wrapping."""
    posting_words = _words(posting_text)
    runs = {tuple(posting_words[i:i + min_words])
            for i in range(len(posting_words) - min_words + 1)}
    if not runs:
        return []
    found: list[tuple[int, str]] = []
    for number, line in enumerate(tone_gate.normalize(draft).split("\n"), start=1):
        words = _words(line)
        if any(tuple(words[i:i + min_words]) in runs for i in range(len(words) - min_words + 1)):
            found.append((number, line.strip()))
    return found


# letter-check -------------------------------------------------------------------------------

@dataclass(frozen=True)
class LetterCheck:
    folder: str
    changed: list[tuple[int, str, int, int, int]]
    hits: list[tone_gate.Hit]
    borrowed: list[tuple[int, str]]
    posting_found: bool
    saved: bool
    wrote: list[str]
    kept_earlier: str | None = None

    @property
    def changed_words(self) -> int:
        return sum(row[2] for row in self.changed)

    @property
    def joins(self) -> int:
        return sum(row[4] for row in self.changed)

    @property
    def body_words(self) -> int:
        return sum(row[3] for row in self.changed)

    @property
    def share(self) -> int:
        """The percent of body words that are changed or joins, rounded up; 0 for an empty body."""
        return _share(self.changed_words + self.joins, self.body_words)


def _share(changed: int, total: int) -> int:
    return -(-changed * 100 // total) if total else 0


def _excerpt(text: str) -> str:
    cut = text if len(text) <= _EXCERPT_CHARS else text[:_EXCERPT_CHARS] + "..."
    return output.md_escape(cut)


def _render_report(check: LetterCheck) -> str:
    out = ["# Letter check", "", "## Lines not yet in your own words", ""]
    rows = sorted((r for r in check.changed if r[2]), key=lambda r: -r[2])  # stable: ties keep draft order
    if rows or check.joins:
        out.append(f"{check.changed_words} of {check.body_words} words in the letter body are not "
                   f"from your answers or samples, and joins add {check.joins}. That is "
                   f"{check.changed_words + check.joins} of {check.body_words} ({check.share}%), "
                   f"and the most allowed is {EDIT_SHARE_MAX}%.")
        if rows:
            out += [""] + [f'- Line {number}: "{_excerpt(sentence)}" ({changed} of {words} words)'
                           for number, sentence, changed, words, _ in rows]
    else:
        out.append("Every line is in your own words.")
    out += ["", "## Sentences joined from things you said", ""]
    joined = [r for r in check.changed if r[4]]
    if joined:
        out += ["Read these before you send the letter. A joined sentence can say something you "
                "did not say.", ""]
        out += [f'- Line {number}: "{_excerpt(sentence)}" ({joins} {"joins" if joins > 1 else "join"})'
                for number, sentence, _, _, joins in joined]
    else:
        out.append("No joins found.")
    out += ["", "## Lines that may sound machine-written", ""]
    out += tone_gate.render_hits(check.hits) if check.hits else ["No patterns found."]
    out += ["", "## Lines that match the posting", ""]
    if not check.posting_found:
        out.append("The posting text was not found, so this was not checked.")
    elif check.borrowed:
        out += [f'- Line {number}: "{_excerpt(line)}"' for number, line in check.borrowed]
    else:
        out.append(f"No line shares {BORROWED_MIN_WORDS} or more words in a row with the posting.")
    out += ["", "## Saved", ""]
    if check.saved:
        out.append(f"{LETTER_FILE} was saved.")
    else:
        out.append(f"{LETTER_FILE} was not saved, because the changed words and joins are more than "
                   f"{EDIT_SHARE_MAX}% of the body. Bring the lines above back to your own words first.")
    return "\n".join(out) + "\n"


def _normalized_letter(draft: str) -> str:
    lines = [line.rstrip() for line in tone_gate.normalize(draft).split("\n")]
    return "\n".join(lines).strip("\n") + "\n"


def _save_letter(target: Path, text: str) -> tuple[bool, str | None]:
    """Write letter.md. A different letter already there is kept as letter-v<N>.md first.

    Returns (letter.md was written, the name of the kept earlier letter or None). An identical
    letter is left alone, so a rerun with the same draft changes no byte.
    """
    letter = target / LETTER_FILE
    new = text.encode("utf-8")
    kept: str | None = None
    if letter.is_file():
        old = letter.read_bytes()
        if old == new:
            return False, None
        numbers = [int(m.group(1)) for p in target.iterdir()
                   if (m := _VERSION_FILE.fullmatch(p.name))]
        kept = f"letter-v{max(numbers, default=0) + 1}.md"
        fsio.write_bytes_atomic(target / kept, old)
    fsio.write_bytes_atomic(letter, new)
    return True, kept


def check_letter(folder: Path, role_id: str) -> LetterCheck:
    target = letter_dir(folder, role_id)
    rel = letter_rel(role_id)
    draft_path = target / DRAFT_FILE
    if not draft_path.is_file():
        raise UserError("There is no draft.md in that letter folder yet. Write draft.md first.")
    draft = fsio.read_user_file(draft_path, folder, DRAFT_MAX_BYTES, DRAFT_FILE)
    if not draft.strip():
        raise UserError("The draft is empty. Write draft.md first.")
    answers_path = target / ANSWERS_FILE
    raw = (fsio.read_user_file(answers_path, folder, ANSWERS_MAX_BYTES, ANSWERS_FILE)
           if answers_path.is_file() else "")
    posting_path = target / POSTING_FILE
    posting = (fsio.read_user_file(posting_path, folder, POSTING_READ_MAX_BYTES, POSTING_FILE)
               if posting_path.is_file() else "")
    sources = [answer_sources(raw), *load_samples(folder)]
    fixes = load_fixes(target / FIXES_FILE, folder, sources)
    changed = changed_words(draft, sources, fixes, frame_lines(raw))
    if not sum(row[3] for row in changed):
        raise UserError("The draft has no words outside the greeting and sign-off. Write the body in draft.md first.")
    hits = tone_gate.check(draft)
    borrowed = borrowed_lines(draft, posting)
    result = LetterCheck(folder=rel, changed=changed, hits=hits, borrowed=borrowed,
                         posting_found=bool(posting.strip()), saved=False, wrote=[])
    saved = (result.changed_words + result.joins) * 100 <= EDIT_SHARE_MAX * result.body_words
    result = replace(result, saved=saved)
    fsio.write_text_atomic(target / CHECK_FILE, _render_report(result))
    wrote = [f"{rel}/{CHECK_FILE}"]
    kept: str | None = None
    if saved:
        written, kept = _save_letter(target, _normalized_letter(draft))
        if kept:
            wrote.append(f"{rel}/{kept}")
        if written:
            wrote.append(f"{rel}/{LETTER_FILE}")
    return replace(result, wrote=wrote, kept_earlier=kept)
