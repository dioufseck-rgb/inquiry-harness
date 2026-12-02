"""
Static checks on a proposed edit, run before any evaluation is paid for.

The loop may change one thing: the instruction text of one move, above its
output contract. A candidate is refused when it

    - does not apply cleanly (an `old` passage missing or ambiguous),
    - changes the skill's first line or anything from `## Output` onward
      (the contract in moves.py is the source of truth, not the skill text),
    - grows the file or touches more lines than the limits allow,
    - adds text that names the tuning material: a banned term, a number or an
      acronym taken from the gold labels. A skill must hold on an unrelated
      source in another field, so an edit that restates the answers is a leak,
      not an improvement.

Softer overlaps with the tuning material (topic words new to the skill
library) are reported as warnings for the human reviewer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import difflib
import re
from typing import Iterable

CONTRACT_HEADING = "\n## Output"


class GuardError(ValueError):
    pass


@dataclass
class GuardReport:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    growth: float = 1.0


def apply_edits(text: str, edits: Iterable[tuple[str, str]]) -> str:
    """Exact replacement, each `old` occurring exactly once in the text as it stands when the edit is applied."""
    for i, (old, new) in enumerate(edits, 1):
        if not old.strip():
            raise GuardError(f"edit {i}: empty `old` passage")
        n = text.count(old)
        if n != 1:
            raise GuardError(f"edit {i}: `old` passage occurs {n} times in the skill text; it must occur exactly once")
        text = text.replace(old, new)
    return text


def contract(text: str) -> str:
    i = text.find(CONTRACT_HEADING)
    return text[i:] if i != -1 else ""


def changed_lines(before: str, after: str) -> tuple[list[str], list[str]]:
    added, removed = [], []
    for line in difflib.ndiff(before.splitlines(), after.splitlines()):
        if line.startswith("+ "):
            added.append(line[2:])
        elif line.startswith("- "):
            removed.append(line[2:])
    return added, removed


def _words(text: str, min_len: int = 6) -> set[str]:
    return {w.lower() for w in re.findall(rf"[A-Za-z][A-Za-z\-]{{{min_len - 1},}}", text)}


def leak_vocabulary(material: Iterable[str], library: Iterable[str], banned_terms: Iterable[str] = ()) -> dict[str, set[str]]:
    """
    Terms a candidate may not add, derived from the tuning material (gold
    texts, claims, the question, source titles) and not already part of the
    skill library.

        hard   banned terms from the task spec (whole words, or stems written
               with a trailing `*`); numbers of two or more digits or with a
               decimal point; acronyms of three or more capitals
        soft   other words of six letters or more that the library never uses
    """
    material, library = list(material), "\n".join(library)
    blob = "\n".join(material)
    library_numbers = set(re.findall(r"\d+(?:\.\d+)?", library))
    numbers = {n for n in re.findall(r"\d+(?:\.\d+)?", blob) if ("." in n or len(n) >= 2) and n not in library_numbers}
    acronyms = {a for a in re.findall(r"\b[A-Z][A-Z0-9]{2,}\b", blob) if not re.search(rf"\b{re.escape(a)}\b", library)}
    terms = {t.strip().lower() for t in banned_terms if t.strip()}
    soft = _words(blob) - _words(library) - terms
    return {"terms": terms, "numbers": numbers, "acronyms": acronyms, "soft": soft}


def term_pattern(term: str) -> re.Pattern:
    """A banned term matches as a whole word or phrase, plural allowed; a trailing `*` makes it a stem."""
    term = term.strip().lower()
    if term.endswith("*"):
        return re.compile(r"\b" + re.escape(term[:-1]) + r"\w*")
    return re.compile(r"\b" + re.escape(term) + r"(?:e?s)?\b")


def leaks(added: list[str], vocabulary: dict[str, set[str]]) -> tuple[list[str], list[str]]:
    text = "\n".join(added)
    low = text.lower()
    hard = sorted(t for t in vocabulary["terms"] if term_pattern(t).search(low))
    hard += sorted(n for n in vocabulary["numbers"] if re.search(rf"(?<![\d.]){re.escape(n)}(?![\d]|\.\d)", text))
    hard += sorted(a for a in vocabulary["acronyms"] if re.search(rf"\b{re.escape(a)}\b", text))
    soft = sorted(_words(text) & vocabulary["soft"])
    return hard, soft


def check_candidate(original: str, parent: str, candidate: str, *, vocabulary: dict[str, set[str]],
                    max_growth: float = 1.3, max_changed_lines: int = 30) -> GuardReport:
    """`original` is the skill before the loop began; `parent` is the text the edit was applied to."""
    errors: list[str] = []
    added, removed = changed_lines(parent, candidate)
    growth = len(candidate) / max(1, len(original))
    if candidate == parent:
        errors.append("the edit changes nothing")
    if candidate.splitlines()[:1] != original.splitlines()[:1]:
        errors.append("the first line (skill name) was changed")
    if contract(candidate) != contract(original):
        errors.append("the output contract (from `## Output` on) was changed")
    if growth > max_growth + 1e-9:
        errors.append(f"skill text is {growth:.2f}x its original length; the limit is {max_growth:.2f}x")
    if len(added) + len(removed) > max_changed_lines:
        errors.append(f"{len(added) + len(removed)} lines changed; the limit is {max_changed_lines}")
    hard, soft = leaks(added, vocabulary)
    if hard:
        errors.append("added text names the tuning material: " + ", ".join(hard))
    warnings = ["added text uses words from the tuning material that the skill library does not: " + ", ".join(soft)] if soft else []
    return GuardReport(ok=not errors, errors=errors, warnings=warnings, added=added, removed=removed, growth=growth)


def unified(before: str, after: str, name: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        fromfile=f"a/{name}", tofile=f"b/{name}"))
