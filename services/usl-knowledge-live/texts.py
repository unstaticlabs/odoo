"""Two versions of one text, put together so that nothing anybody wrote is lost."""

from __future__ import annotations

import re
from difflib import Match, SequenceMatcher
from itertools import accumulate

from pycrdt import Text

_LINE, _WORD = r".*\n|.+", r"\s*\S+|\s+"
# The code of a note, as Odoo leaves it out when it looks for links.
_CODE = re.compile(r"^(?P<fence>`{3,}+(?![^`\n]*`)|~{3,}).*?(?:^(?P=fence)[`~]*[ \t]*$|\Z)|(?<!`)(?P<ticks>`+)(?!`)(?:(?!\n[ \t\r]*\n).)+?(?<!`)(?P=ticks)(?!`)", re.M | re.S)
# How long a merge may compare texts, about a second each: whole texts, then only what is near.
LIMITS = 6_000_000, 20_000
NEAR = 50


class Compared(SequenceMatcher):
    """What two texts share, within the limits that are `left` to the whole merge.

    Where every line has something new, comparing whole texts takes minutes. Looking a few words
    ahead then finds what each line has more. What is not compared at all stays from both sides.
    """

    def __init__(self, old: list[str], new: list[str], left: list[int], **how) -> None:
        super().__init__(None, old, new, **how)
        self.left = left
        self.costs = [0, *accumulate(1 + len(self.b2j.get(part, ())) for part in old)]

    def find_longest_match(self, alo, ahi, blo, bhi):
        work = self.costs[ahi] - self.costs[alo]
        if work < self.left[0]:
            self.left[0] -= work
            return super().find_longest_match(alo, ahi, blo, bhi)
        if not self.left[1] or alo == ahi or blo == bhi:
            return Match(alo, blo, 0)
        self.left[1] -= 1
        near = SequenceMatcher(None, self.a[alo : min(ahi, alo + NEAR)], self.b[blo : min(bhi, blo + NEAR)], autojunk=False)
        first, new_first, size = near.find_longest_match()
        return Match(alo + first, blo + new_first, size)


def _compare(old: str, new: str, unit: str, left: list[int]):
    """Yield what changed from one text to another, as (start, end, new text)."""
    parts, new_parts = re.findall(unit, old), re.findall(unit, new)
    places = [0, *accumulate(map(len, parts))]
    # The same word with another space around it is the same word.
    matcher = Compared([part.strip() for part in parts], [part.strip() for part in new_parts], left)
    for tag, first, last, new_first, new_last in matcher.get_opcodes():
        if tag != "equal":
            yield places[first], places[last], "".join(new_parts[new_first:new_last])
            continue
        for place, part, wanted in zip(places[first:last], parts[first:last], new_parts[new_first:new_last]):
            if part != wanted:
                before, after = len(part) - len(part.lstrip()), len(part.rstrip())
                yield place, place + before, wanted[: len(wanted) - len(wanted.lstrip())]
                yield place + max(before, after), place + len(part), wanted[len(wanted.rstrip()) :] if wanted.strip() else ""


def differences(old: str, new: str, left: list[int] | None = None) -> list[tuple[int, int, str]]:
    """What changed, by lines, then by words.

    Never letter by letter: two sentences that say different things share letters
    by chance, and putting those together would leave neither.
    """
    changes, left = [], left or [*LIMITS]
    for start, end, wanted in _compare(old, new, _LINE, left):
        for first, last, said in _compare(old[start:end], wanted, _WORD, left):
            if changes and changes[-1][1] == start + first:
                begin, _end, already = changes.pop()
                changes.append((begin, start + last, already + said))
            else:
                changes.append((start + first, start + last, said))
    return [change for change in changes if old[change[0] : change[1]] != change[2]]


def _common(one: str, other: str, left: list[int], unit: str = _WORD) -> str:
    """The words, or the lines, that both texts have, in the same order."""
    parts, others = re.findall(unit, one), re.findall(unit, other)
    blocks = Compared([part.strip() for part in parts], [part.strip() for part in others], left).get_matching_blocks()
    return "".join(part for block in blocks for part in parts[block.a : block.a + block.size])


def _joined(one: str, other: str) -> str:
    """Two texts one after the other, and never two words in one."""
    glued = one and other and not one[-1].isspace() and not other[0].isspace()
    return f"{one} {other}" if glued else one + other


def merge_texts(old: str, one: str, other: str, left: list[int] | None = None) -> str:
    """The text that two people made of an old one, with the words of both.

    Where both changed the same words, what one wrote follows what the other wrote,
    and what they both wrote is there once.
    """
    if one in (old, other):
        return other
    if other == old:
        return one
    left = left or [*LIMITS]
    changes = sorted([(*change, 0) for change in differences(old, one, left)] + [(*change, 1) for change in differences(old, other, left)])
    result, place = "", 0
    while changes:
        start = end = changes[0][0]
        wrote = {}
        while changes and changes[0][0] <= end:
            # Words that both changed: each side as a whole. Changes that only touch: what each one wrote.
            first, last = changes[0][:2]
            together = [changes.pop(0)]
            while changes and (changes[0][0] < last or changes[0][:2] == (first, last)):
                together.append(changes.pop(0))
                last = max(last, together[-1][1])
            for side in {by for *_change, by in together}:
                new = old[first:last]
                for a, b, words, by in reversed(together):
                    if by == side:
                        new = new[: a - first] + words + new[b - first :]
                wrote[side] = _joined(wrote.get(side, ""), new)
            end = last
        new = _both(*wrote.values(), old[start:end], left) if len(wrote) == 2 else [*wrote.values()][0]
        result = _joined(_joined(result, old[place:start]), new)
        place = end
    return _joined(result, old[place:])


def _both(one: str, other: str, old: str, left: list[int]) -> str:
    """Put together what two people wrote at the same place.

    Two sentences that only share a few words by chance stay whole, one after the other.
    """
    if not one.strip() or not other.strip() or one == other:
        return one if one.strip() else other
    if not (common := _common(one, other, left, _LINE)).strip():
        common = _common(one, other, left)
        shared, shorter, longer = len(common.split()), *sorted([len(one.split()), len(other.split())])
        if shared < shorter and shared <= 0.7 * longer:
            common = _common(common, old, left)
    return merge_texts(common, one, other, left) if common.strip() and common != old else _joined(one, other)


def edit_text(text: Text, new: str) -> None:
    old = str(text)
    _write(text, old, differences(old, new))


def _write(text: Text, old: str, changes: list[tuple[int, int, str]]) -> None:
    places, done, first = [], 0, 0
    # Shared text is indexed in UTF-8 bytes.
    for start, end, wanted in changes:
        first += len(old[done:start].encode())
        places.append((first, size := len(old[start:end].encode()), wanted.encode()))
        done, first = end, first + size

    def write(changes: list[tuple[int, int, bytes]], moved: int) -> None:
        """The one in the middle first: each change cuts the text in two, and copies half of it."""
        if not changes:
            return
        middle = len(changes) // 2
        first, size, wanted = changes[middle]
        if size:
            del text[first + moved : first + moved + size]
        if wanted:
            text.insert(first + moved, wanted.decode())
        write(changes[middle + 1 :], moved + len(wanted) - size)
        write(changes[:middle], moved)

    write(places, 0)


def replace_all(text: Text, changes: dict[str, str]) -> bool:
    """Replace links wherever they are, except in code, and say whether there were any.

    All at once: one may become what another one was.
    """
    said = str(text)
    code = [found.span() for found in _CODE.finditer(said)]
    wanted = "|".join(re.escape(old) for old in sorted(changes, key=len, reverse=True) if old)
    # What a link shows may be code: only where it starts tells.
    links = [link for link in re.finditer(wanted, said) if not any(start <= link.start() < end for start, end in code)] if wanted else []
    _write(text, said, [(*link.span(), changes[link[0]]) for link in links])
    return bool(links)
