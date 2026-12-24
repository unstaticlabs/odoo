"""A Markdown note as a shared text, and back to the exact bytes of its file.

A room calls the same functions here as in `canvas_doc.py`. The shared text has one
character for a line break, as editors count it; the file keeps its own. A note is
only text: nothing in it is ever run, checked or rewritten.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from difflib import SequenceMatcher
from urllib.parse import quote, unquote

from pycrdt import Doc, Map, Text

from texts import edit_text, merge_texts, replace_all

_BREAK = re.compile(r"\r\n|\r|\n")
_MARK = "\ufeff"
# ![[File.png|300]] and [Text](File.png "Title").
_LINK = re.compile(
    r"(?P<wiki>\[\[)(?P<name>[^\[\]|#^\\\n]++)(?P<rest>[^\[\]\n]*\]\])"
    r"|(?P<open>\]\()(?P<address><[^<>\n]+>|(?:[^()\s<>]|\([^()\s<>]*\))+)(?P<close>(?:[ \t]+\"[^\"\n]*\")?\))",
)


def parse(raw: str) -> dict:
    # Git hands over the bytes that are not text as lone surrogates: they are refused here.
    raw.encode()
    return {"raw": raw}


read = parse


def serialize(data: dict) -> str:
    return data["raw"]


def says(data: dict) -> bool:
    return bool(data["raw"].strip())


def plain(raw: str) -> str:
    """The text of a file as editors share it."""
    return _BREAK.sub("\n", raw.removeprefix(_MARK))


def version(data: dict) -> dict:
    """What an earlier version said, for the page that shows it."""
    return {"text": plain(data["raw"])}


def words(raw: str) -> str:
    """What a search reads."""
    return plain(raw)


def links(text: str):
    """The links of a note to files here: each as written, the path in it, and how it writes another one."""
    for found in _LINK.finditer(text):
        if found["wiki"]:
            yield found[0], found["name"].strip(), lambda new, found=found: f"[[{new}{found['rest']}"
            continue
        path, mark, part = found["address"].strip("<>").partition("#")
        if ":" in path:
            continue

        def write(new, found=found, end=mark + part):
            # As Obsidian does: letters with accents stay as they are.
            said = f"<{new}{end}>" if found["address"][0] == "<" else re.sub(r"[ %()<>#?]", lambda sign: quote(sign[0]), new) + end
            return f"]({said}{found['close']}"

        yield found[0], unquote(path), write


def replace(doc: Doc, changes: dict[str, str]) -> bool:
    with doc.transaction(origin="move"):
        return replace_all(root(doc), changes)


def root(doc: Doc) -> Text:
    return doc.get("text", type=Text)


def fill(doc: Doc, data: dict) -> None:
    with doc.transaction(origin="file"):
        root(doc).insert(0, plain(data["raw"]))


def export(doc: Doc, base: dict | None = None) -> dict:
    """Return the file of a note: a line nobody changed keeps its bytes."""
    return {"raw": _as_in((base or {}).get("raw", ""), _BREAK.sub("\n", str(root(doc))))}


def _as_in(raw: str, text: str) -> str:
    """Write a text with the line breaks of a file; a new line has the ones used most."""
    old, breaks = plain(raw), _BREAK.findall(raw)
    if text == old:
        return raw
    mark = _MARK if raw.startswith(_MARK) else ""
    usual = Counter(breaks).most_common(1)[0][0] if breaks else "\n"
    if len({*breaks}) < 2:
        return mark + text.replace("\n", usual)
    lines, new_lines = old.split("\n"), text.split("\n")
    wanted = [usual] * (len(new_lines) - 1)
    # Most changes are in one place: the lines around it need no comparison.
    first = 0
    while first < min(len(lines), len(new_lines)) and lines[first] == new_lines[first]:
        first += 1
    last = 0
    while last < min(len(lines), len(new_lines)) - first and lines[-1 - last] == new_lines[-1 - last]:
        last += 1
    middle = SequenceMatcher(None, lines[first : len(lines) - last], new_lines[first : len(new_lines) - last], autojunk=False)
    same = [(0, 0, first), *((a + first, b + first, size) for a, b, size in middle.get_matching_blocks())]
    for start, new_start, size in [*same, (len(lines) - last, len(new_lines) - last, last)]:
        for line in range(size):
            if start + line < len(breaks) and new_start + line < len(wanted):
                wanted[new_start + line] = breaks[start + line]
    return mark + "".join(part for pair in zip(new_lines, [*wanted, ""]) for part in pair)


def merge_file(doc: Doc, base_state: bytes, base: dict, new: dict) -> None:
    """Merge a file edited elsewhere into the live note."""
    take(doc, base, plain(new["raw"]))


def replay_versions(state: bytes, mine: dict, old: str, new: str) -> str:
    """Return the note once it has what changed between two versions of its file.

    Raise ValueError when the new one cannot be read.
    """
    theirs = parse(new)
    try:
        before = parse(old)
    except ValueError:
        before = parse("")
    return merge_texts(plain(before["raw"]), plain(mine["raw"]), plain(theirs["raw"]))


def take(doc: Doc, base: dict, new: str) -> None:
    """Bring a text that somebody made of `base` into the note, which people go on changing."""
    text = root(doc)
    with doc.transaction(origin="file"):
        edit_text(text, merge_texts(plain(base["raw"]), str(text), new))


def merge(doc: Doc, was: str, now: str) -> None:
    """Bring what a person wrote on an older history of the note, once.

    The mark that it is there is part of the document: both reach the disk together.
    """
    # A page may hold half of an emoji, which no file can.
    was, now = [_BREAK.sub("\n", text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")) for text in (was, now)]
    merged = doc.get("merged", type=Map)
    name = hashlib.sha256(f"{len(was)}\0{was}{now}".encode()).hexdigest()[:32]
    if name in merged:
        return
    with doc.transaction(origin="merge"):
        merged[name] = True
        edit_text(root(doc), merge_texts(was, str(root(doc)), now))
