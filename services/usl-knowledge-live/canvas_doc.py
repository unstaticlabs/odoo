"""JSON Canvas file <-> collaborative document.

The file stays an ordinary Obsidian canvas. Keys this service does not know are
carried through untouched, and a node keeps the key order it had on disk so an
edit changes one line of the Git diff.
"""

from __future__ import annotations

import json
import math
import re
import secrets
from difflib import SequenceMatcher
from itertools import accumulate

from pycrdt import Doc, Map, Text

RECORD_KEY = "x-odoo"
ZONE_KEY = "x-odoo-zone"
# A deleted card or arrow keeps its data in the document and carries this mark,
# the same for all that was deleted at once. So nothing written on a card is lost
# when somebody deletes it at that moment: it merges, and the card can come back.
GONE = "x-usl-gone"
ENDS = ("fromNode", "toNode")
CONTENT = ("text", "label", "url", "file", *ENDS)
_NODE_ORDER = ["id", "type", "text", "file", "subpath", "url", "x", "y", "width", "height", "color", "label"]
_EDGE_ORDER = ["id", "fromNode", "fromSide", "fromEnd", "toNode", "toSide", "toEnd", "color", "label"]


def plain(value):
    """Return JSON data; shared documents hand integers back as floats."""
    if isinstance(value, float):
        # JSON has no word for what is not a number.
        return int(value) if value.is_integer() else value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def _integer(digits: str) -> int:
    number = int(digits)
    if abs(number) >= 1 << 63:
        raise ValueError(f"A number is too large: {digits[:30]}")
    return number


def parse(raw: str) -> dict:
    data = json.loads(raw, parse_int=_integer) if raw.strip() else {}
    # A letter cut in two, which no document can hold.
    json.dumps(data, ensure_ascii=False).encode()
    if not isinstance(data, dict):
        raise ValueError("A canvas file must contain a JSON object")
    for kind in ("nodes", "edges"):
        data[kind] = data.get(kind) or []
        if not isinstance(data[kind], list):
            raise ValueError(f"The {kind} of a canvas are a list")
    seen = set()
    for item in [*data["nodes"], *data["edges"]]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise ValueError("Every canvas node and edge needs a text id")
        if item["id"] in seen:
            raise ValueError(f"Duplicate canvas id: {item['id']}")
        seen.add(item["id"])
    return data


def read(raw: str) -> dict:
    """Return the data of a file; raise ValueError when no canvas could show it."""
    try:
        # What is not UTF-8 is not a canvas either.
        raw.encode()
        data = parse(raw)
        doc = Doc()
        fill(doc, data)
        _check(doc, data)
    except ValueError:
        raise
    except Exception as error:
        raise ValueError(f"Unexpected value: {error}") from error
    return data


def _check(doc: Doc, data: dict) -> None:
    export(doc)
    for node in data["nodes"]:
        for key in ("x", "y", "width", "height"):
            round(node.get(key, 0))


def serialize(data: dict) -> str:
    """Write the layout Obsidian writes: one line per node and per edge."""

    def dump(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    parts = []
    for key, value in data.items():
        if key in ("nodes", "edges"):
            lines = ",\n".join(f"\t\t{dump(item)}" for item in value)
            parts.append(f'\t"{key}":[\n{lines}\n\t]' if value else f'\t"{key}":[]')
        else:
            parts.append(f"\t{dump(key)}:{dump(value)}")
    return "{\n" + ",\n".join(parts) + "\n}"


def _node_values(node: dict) -> dict:
    values = {key: value for key, value in node.items() if key not in ("id", "x", "y", "width", "height", "text")}
    values["pos"] = [node.get("x", 0), node.get("y", 0)]
    values["size"] = [node.get("width", 250), node.get("height", 60)]
    return values


def _add(container: Map, item: dict, order: float, *, node: bool) -> None:
    if node:
        values = _node_values(item)
        if "text" in item:
            values["text"] = Text(item["text"])
    else:
        values = {key: value for key, value in item.items() if key != "id"}
    values["ord"] = order
    container[item["id"]] = Map(values)


def roots(doc: Doc) -> tuple[Map, Map, Map]:
    return doc.get("nodes", type=Map), doc.get("edges", type=Map), doc.get("meta", type=Map)


def fill(doc: Doc, data: dict) -> None:
    nodes, edges, meta = roots(doc)
    with doc.transaction(origin="file"):
        for index, node in enumerate(data["nodes"]):
            _add(nodes, node, index, node=True)
        for index, edge in enumerate(data["edges"]):
            _add(edges, edge, index, node=False)
        for key, value in data.items():
            if key not in ("nodes", "edges"):
                meta[key] = value


def _ordered(values: dict, known: dict | None, default: list[str]) -> dict:
    """Order keys as on disk; an unchanged value keeps its nested order too."""
    keys = [key for key in (known or default) if key in values]
    keys += [key for key in values if key not in keys]
    known = known or {}
    return {key: known[key] if key in known and known[key] == values[key] else values[key] for key in keys}


def _whole(value, other: int) -> int:
    """A place or a size; one that is not a number does not stop the file from being written."""
    return round(value) if isinstance(value, (int, float)) else other


def export(doc: Doc, base: dict | None = None) -> dict:
    """Return the JSON Canvas data of the document."""
    nodes, edges, meta = roots(doc)
    known = {item["id"]: item for item in [*(base or {}).get("nodes", []), *(base or {}).get("edges", [])]}

    def rows(container):
        items = [(identifier, plain(values)) for identifier, values in container.to_py().items() if GONE not in values]
        return sorted(items, key=lambda item: (item[1].get("ord", 0), item[0]))

    result_nodes = []
    for identifier, values in rows(nodes):
        x, y = values.pop("pos", [0, 0])
        width, height = values.pop("size", [250, 60])
        values.pop("ord", None)
        values.update(id=identifier, x=_whole(x, 0), y=_whole(y, 0), width=_whole(width, 250), height=_whole(height, 60))
        result_nodes.append(_ordered(values, known.get(identifier), _NODE_ORDER))
    alive = {node["id"] for node in result_nodes}
    result_edges = []
    for identifier, values in rows(edges):
        values.pop("ord", None)
        # A concurrent deletion can leave an edge without one of its ends.
        if values.get("fromNode") in alive and values.get("toNode") in alive:
            result_edges.append(_ordered({"id": identifier, **values}, known.get(identifier), _EDGE_ORDER))
    extra = plain(meta.to_py() or {})
    result = {"nodes": result_nodes, "edges": result_edges, **extra}
    if base:
        result = _ordered(result, base, ["nodes", "edges"])
    return result


_LINE, _WORD = r".*\n|.+", r"\s*\S+|\s+"


def _compare(old: str, new: str, unit: str):
    """Yield what changed from one text to another, as (start, end, new text)."""
    parts, new_parts = re.findall(unit, old), re.findall(unit, new)
    places = [0, *accumulate(map(len, parts))]
    # The same word with another space around it is the same word.
    matcher = SequenceMatcher(None, [part.strip() for part in parts], [part.strip() for part in new_parts])
    for tag, first, last, new_first, new_last in matcher.get_opcodes():
        if tag != "equal":
            yield places[first], places[last], "".join(new_parts[new_first:new_last])
            continue
        for place, part, wanted in zip(places[first:last], parts[first:last], new_parts[new_first:new_last]):
            if part != wanted:
                before, after = len(part) - len(part.lstrip()), len(part.rstrip())
                yield place, place + before, wanted[: len(wanted) - len(wanted.lstrip())]
                yield place + max(before, after), place + len(part), wanted[len(wanted.rstrip()) :] if wanted.strip() else ""


def _differences(old: str, new: str) -> list[tuple[int, int, str]]:
    """What changed, by lines, then by words.

    Never letter by letter: two sentences that say different things share letters
    by chance, and putting those together would leave neither.
    """
    changes = []
    for start, end, wanted in _compare(old, new, _LINE):
        for first, last, said in _compare(old[start:end], wanted, _WORD):
            if changes and changes[-1][1] == start + first:
                begin, _end, already = changes.pop()
                changes.append((begin, start + last, already + said))
            else:
                changes.append((start + first, start + last, said))
    return [change for change in changes if old[change[0] : change[1]] != change[2]]


def _common(one: str, other: str, unit: str = _WORD) -> str:
    """The words, or the lines, that both texts have, in the same order."""
    parts, others = re.findall(unit, one), re.findall(unit, other)
    blocks = SequenceMatcher(None, [part.strip() for part in parts], [part.strip() for part in others]).get_matching_blocks()
    return "".join(part for block in blocks for part in parts[block.a : block.a + block.size])


def _joined(one: str, other: str) -> str:
    """Two texts one after the other, and never two words in one."""
    glued = one and other and not one[-1].isspace() and not other[0].isspace()
    return f"{one} {other}" if glued else one + other


def merge_texts(old: str, one: str, other: str) -> str:
    """The text that two people made of an old one, with the words of both.

    Where both changed the same words, what one wrote follows what the other wrote,
    and what they both wrote is there once.
    """
    changes = sorted([(*change, 0) for change in _differences(old, one)] + [(*change, 1) for change in _differences(old, other)])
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
        new = _both(*wrote.values(), old[start:end]) if len(wrote) == 2 else [*wrote.values()][0]
        result = _joined(_joined(result, old[place:start]), new)
        place = end
    return _joined(result, old[place:])


def _both(one: str, other: str, old: str) -> str:
    """Put together what two people wrote at the same place.

    Two sentences that only share a few words by chance stay whole, one after the other.
    """
    if not one.strip() or not other.strip() or one == other:
        return one if one.strip() else other
    if not (common := _common(one, other, _LINE)).strip():
        common = _common(one, other)
        shared, shorter, longer = len(common.split()), *sorted([len(one.split()), len(other.split())])
        if shared < shorter and shared <= 0.7 * longer:
            common = _common(common, old)
    return merge_texts(common, one, other) if common.strip() and common != old else _joined(one, other)


def _edit_text(text: Text, new: str) -> None:
    old = str(text)
    # Shared text is indexed in UTF-8 bytes; apply changes from the end.
    for start, end, wanted in reversed(_differences(old, new)):
        first = len(old[:start].encode())
        last = len(old[:end].encode())
        if last > first:
            del text[first:last]
        if wanted:
            text.insert(first, wanted)


def _apply_items(container: Map, old_items: list[dict], new_items: list[dict], *, node: bool) -> None:
    old = {item["id"]: item for item in old_items}
    new = {item["id"]: item for item in new_items}
    token = secrets.token_hex(4)
    for identifier in old.keys() - new.keys():
        if identifier in container:
            container[identifier][GONE] = token
    # Stacking order only changes when the file reorders nodes it already had.
    moved = [i for i in old if i in new] != [i for i in new if i in old]
    for index, (identifier, item) in enumerate(new.items()):
        if identifier not in container:
            _add(container, item, index, node=node)
            continue
        target, before = container[identifier], old.get(identifier, {"id": identifier})
        if GONE in target and identifier not in old:
            del target[GONE]
        values = _node_values(item) if node else {k: v for k, v in item.items() if k != "id"}
        previous = _node_values(before) if node else {k: v for k, v in before.items() if k != "id"}
        for key, value in values.items():
            if previous.get(key) != value:
                target[key] = value
        for key in previous.keys() - values.keys():
            if key in target:
                del target[key]
        if node and item.get("text") != before.get("text"):
            if "text" not in item:
                del target["text"]
            elif isinstance(target.get("text"), Text) and identifier in old:
                _edit_text(target["text"], item["text"])
            else:
                target["text"] = Text(item["text"])
        if moved:
            target["ord"] = index


def content(item: dict) -> list:
    """What a person wrote or put on a card, and which cards an arrow ties; a place or a color is not."""
    return [item.get(key) or None for key in CONTENT]


def unseen(doc: Doc, deleted: dict[str, list[dict]], known=frozenset()) -> list[str]:
    """Which deleted cards and arrows to bring back.

    Those that say something else than the versions read before deleting them, and
    the cards that hold an arrow outside `known`.
    """
    nodes, edges, _meta = roots(doc)
    arrows = edges.to_py().items()
    held = {arrow.get(end) for i, arrow in arrows if GONE not in arrow and i not in known for end in ENDS}

    def was_read(identifier, seen):
        item = plain((nodes if identifier in nodes else edges)[identifier].to_py())
        # An older Obsidian plugin does not tell which cards the arrow tied.
        ends = {end: item.get(end) for end in ENDS}
        return any(content(ends | version) == content(item) for version in seen)

    return [i for i, seen in deleted.items() if i in held or ((i in nodes or i in edges) and not was_read(i, seen))]


def revive(doc: Doc, wanted: list[str]) -> None:
    """Bring cards back with the arrows that went with them, and arrows with their cards."""
    nodes, edges, _meta = roots(doc)
    with doc.transaction(origin="revive"):
        cards = list(wanted)
        for arrow in (edges[i] for i in wanted if i in edges):
            if GONE in arrow:
                del arrow[GONE]
            cards += [arrow.get("fromNode"), arrow.get("toNode")]
        for card in (nodes[i] for i in cards if i in nodes):
            if token := card.get(GONE):
                del card[GONE]
                for arrow in (edges[i] for i in edges.keys()):
                    if arrow.get(GONE) == token:
                        del arrow[GONE]


def merge_file(doc: Doc, base_state: bytes, base: dict, new: dict) -> None:
    """Merge a file edited elsewhere into the live document.

    The edit is replayed on a copy of the document as it was when the file was
    last written, so the usual collaborative merge resolves both sides and
    neither side's text is lost. A card deleted on one side and changed on the
    other stays, with the change.
    """
    take(doc, base, replay(base_state, base, new))


def replay(base_state: bytes, base: dict, new: dict) -> bytes:
    """Return the edit that leads from `base` to `new`, on a copy of the document."""
    fork = Doc()
    fork.apply_update(base_state)
    before = fork.get_state()
    nodes, edges, meta = roots(fork)
    with fork.transaction(origin="file"):
        _apply_items(nodes, base["nodes"], new["nodes"], node=True)
        _apply_items(edges, base["edges"], new["edges"], node=False)
        for key in (base.keys() | new.keys()) - {"nodes", "edges"}:
            if key not in new:
                if key in meta:
                    del meta[key]
            elif base.get(key) != new[key]:
                meta[key] = new[key]
    # Fails here, on the copy, when the file holds a value no canvas can show.
    _check(fork, new)
    return fork.get_update(before)


def take(doc: Doc, base: dict, edit: bytes) -> None:
    with doc.transaction(origin="file"):
        doc.apply_update(edit)
    # Whatever side changed it, what says something new is not deleted.
    alive = {item["id"] for kind in ("nodes", "edges") for item in export(doc)[kind]}
    deleted = {item["id"]: [item] for item in [*base["nodes"], *base["edges"]] if item["id"] not in alive}
    revive(doc, unseen(doc, deleted, known={edge["id"] for edge in base["edges"]}))


def replay_versions(state: bytes, mine: dict, old: str, new: str) -> bytes:
    """Return the edit that brings what changed between two versions of a file.

    Raise ValueError when the new one cannot be read. Uses no live document: it
    can run in a thread of its own.
    """
    if not new.strip():
        raise ValueError("The file is empty")
    theirs = read(new)
    try:
        before = read(old)
    except ValueError:
        # Nobody could work on that one: all of the new version is new.
        before = parse("")
    return replay(state, mine, merge_versions(before, mine, theirs))


def merge_versions(old: dict, mine: dict, theirs: dict) -> dict:
    """Merge two versions of a file that both come from `old`, as two people would."""
    # What both sides already agree on is not a change to merge twice.
    other = {item["id"]: item for item in [*theirs["nodes"], *theirs["edges"]]}
    known = {item["id"]: item for item in [*old["nodes"], *old["edges"]]}
    agreed, texts = {}, {}
    for item in [*mine["nodes"], *mine["edges"]]:
        if item["id"] in other:
            their = other[item["id"]]
            if "text" in item and "text" in their:
                texts[item["id"]] = {"text": merge_texts(known.get(item["id"], {}).get("text") or "", item["text"], their["text"])}
            agreed[item["id"]] = {key: value for key, value in item.items() if their.get(key) == value} | texts.get(item["id"], {})

    def side(data):
        return {**data, "nodes": [{**item, **texts.get(item["id"], {})} for item in data["nodes"]]}

    start = dict(old)
    for kind in ("nodes", "edges"):
        start[kind] = [{**item, **agreed.get(item["id"], {})} for item in old[kind]]
        start[kind] += [agreed[item["id"]] for item in mine[kind] if item["id"] in agreed and item["id"] not in known]
    doc = Doc()
    fill(doc, start)
    state = doc.get_update()
    merge_file(doc, state, start, side(mine))
    merge_file(doc, state, start, side(theirs))
    return export(doc, mine)


# --- Zones -----------------------------------------------------------------


def _center(node: dict) -> tuple[float, float]:
    return node["x"] + node["width"] / 2, node["y"] + node["height"] / 2


def _inside(point: tuple[float, float], zone: dict) -> bool:
    return zone["x"] <= point[0] <= zone["x"] + zone["width"] and zone["y"] <= point[1] <= zone["y"] + zone["height"]


def zones(data: dict, model: str, field: str | None = None) -> list[dict]:
    """Zones of one field, or of all, smallest first: the smallest one a card sits in wins."""
    found = [
        node
        for node in data["nodes"]
        if node.get("type") == "group"
        and isinstance(node.get(ZONE_KEY), dict)
        and node[ZONE_KEY].get("model") == model
        and field in (None, node[ZONE_KEY].get("field"))
    ]
    return sorted(found, key=lambda node: node["width"] * node["height"])


def home(targets: list[dict], others: list[dict], card: dict) -> dict | None:
    """The zone a card goes to, or the part of it that is also in the zones it stays in.

    A stage zone may cross a milestone zone: a card that changes stage keeps its
    milestone. The editor does the same (`homeOf` in model.js).
    """
    for zone in targets:
        left, top = (max(one[side] for one in [zone, *others]) for side in ("x", "y"))
        right, bottom = (min(one[side] + one[size] for one in [zone, *others]) for side, size in (("x", "width"), ("y", "height")))
        if right - left >= card["width"] and bottom - top >= card["height"]:
            return {"x": left, "y": top, "width": right - left, "height": bottom - top}
    return targets[0] if targets else None


def free_slot(data: dict, zone: dict, card: dict, *, gap: int = 20, header: int = 20) -> list[int]:
    """Return the first place in the zone where the card covers nothing."""
    others = [node for node in data["nodes"] if node["id"] != card["id"] and node.get("type") != "group"]
    width, height = card["width"], card["height"]
    y = zone["y"] + header
    while y + height <= zone["y"] + zone["height"]:
        x = zone["x"] + gap
        while x + width <= zone["x"] + zone["width"]:
            blocker = next(
                (o for o in others if x < o["x"] + o["width"] and o["x"] < x + width and y < o["y"] + o["height"] and o["y"] < y + height),
                None,
            )
            if blocker is None:
                return [round(x), round(y)]
            x = blocker["x"] + blocker["width"] + gap
        y += 20
    # Full zone: stack at the bottom, still inside, so the stage stays right.
    return [round(zone["x"] + gap), round(max(zone["y"] + zone["height"] - height - gap, zone["y"]))]


def record_nodes(data: dict, model: str, record_id: int) -> list[dict]:
    return [
        node
        for node in data["nodes"]
        if isinstance(node.get(RECORD_KEY), dict)
        and node[RECORD_KEY].get("model") == model
        and node[RECORD_KEY].get("id") == record_id
    ]


def record_zones(doc: Doc, model: str, record_id: int, field: str) -> dict[str, str | None]:
    """The zone of that field each card of a record is in."""
    data = export(doc)
    areas = zones(data, model, field)
    return {
        card["id"]: next((zone["id"] for zone in areas if _inside(_center(card), zone)), None)
        for card in record_nodes(data, model, record_id)
    }


def follow_record(doc: Doc, model: str, record_id: int, field: str, value, *, skip=frozenset()) -> list[str]:
    """Move a record's cards to the zone of its new value.

    A card placed outside every zone of that field never moves. Returns the ids
    of the cards that moved.
    """
    data = export(doc)
    candidates = zones(data, model, field)
    moved = []
    for card in record_nodes(data, model, record_id):
        if card["id"] in skip:
            continue
        current = next((zone for zone in candidates if _inside(_center(card), zone)), None)
        if current is None or current[ZONE_KEY].get("value") == value:
            continue
        kept = {}
        for zone in zones(data, model):
            if zone[ZONE_KEY].get("field") != field and _inside(_center(card), zone):
                kept.setdefault(zone[ZONE_KEY].get("field"), zone)
        target = home([zone for zone in candidates if zone[ZONE_KEY].get("value") == value], list(kept.values()), card)
        if target is None:
            continue
        with doc.transaction(origin="odoo"):
            roots(doc)[0][card["id"]]["pos"] = free_slot(data, target, card)
        moved.append(card["id"])
        data = export(doc)
    return moved
