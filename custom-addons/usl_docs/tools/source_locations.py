"""Find source lines in the files shipped with an exact qualified build."""

import ast
import hashlib
import json
import re
from pathlib import Path

ADDONS = Path(__file__).resolve().parents[2]
TOUR_REGISTRATION = re.compile(r'^\s*(?:registry\.category\("web_tour\.tours"\)|tours)\.add\(\s*"([^"]+)"')
STEP_ID = re.compile(r'(?:\{\s*)?id:\s*"([A-Za-z0-9_-]+)"')


def valid_line(line):
    return type(line) is int and line > 0


def valid_step_lines(steps):
    return isinstance(steps, dict) and all(
        isinstance(step, str) and re.fullmatch(r"[A-Za-z0-9_-]+", step) and valid_line(line)
        for step, line in steps.items()
    )


def valid_path(path, kind):
    pattern = {
        "test": r"tests/[A-Za-z0-9_-]+\.py",
        "tour": r"static/tests/tours/[A-Za-z0-9_-]+\.js",
    }[kind]
    return isinstance(path, str) and re.fullmatch(r"custom-addons/[A-Za-z0-9_]+/" + pattern, path) is not None


def locate_tour(source, tour):
    lines = []
    inside_comment = False
    for line in source.splitlines():
        stripped = line.lstrip()
        if inside_comment or stripped.startswith("/*"):
            inside_comment = "*/" not in stripped
            lines.append("")
        else:
            lines.append("" if stripped.startswith("//") else line)
    matches = [
        number for number, line in enumerate(lines, start=1)
        if (match := TOUR_REGISTRATION.search(line)) and match[1] == tour
    ]
    if len(matches) != 1:
        return None, {}
    start = matches[0]
    return start, _inline_step_lines(lines, start)


def _inline_step_lines(lines, start):
    """Read a literal steps array in the repository's multiline tour format."""
    opening = lines[start - 1]
    if not opening.rstrip().endswith("{"):
        return {}
    indent = len(opening) - len(opening.lstrip())
    steps = {}
    duplicates = set()
    in_steps = closed_steps = direct_object = False
    for number, line in enumerate(lines[start:], start=start + 1):
        code = line.strip()
        if not code:
            continue
        depth = len(line) - len(line.lstrip())
        if depth <= indent:
            if depth == indent and code == "});" and closed_steps:
                return {step: line for step, line in steps.items() if step not in duplicates}
            break
        if depth == indent + 4 and code.startswith("steps:"):
            if in_steps or closed_steps or code != "steps: () => [":
                return {}
            in_steps = True
            continue
        if not in_steps:
            continue
        if depth <= indent + 4:
            if depth != indent + 4 or code not in {"]", "],"}:
                return {}
            in_steps, closed_steps = False, True
            continue
        if depth == indent + 8:
            direct_object = code == "{"
        inline = depth == indent + 8 and code.startswith("{") and code.endswith(("}", "},"))
        field = direct_object and depth == indent + 12 and code.startswith("id:")
        match = STEP_ID.match(code) if inline or field else None
        if match:
            step = match[1]
            if step in steps:
                duplicates.add(step)
            steps[step] = number
    return {}


def _source(path, kind):
    if not valid_path(path, kind):
        return ""
    file = ADDONS / path.removeprefix("custom-addons/")
    try:
        # The repository path must name this exact shipped file.
        if file.resolve(strict=True) == file:
            return file.read_text(encoding="utf-8")
    except (OSError, RuntimeError, ValueError):
        pass
    return ""


def test_line(path, test):
    if not isinstance(test, str):
        return None
    parts = test.split(".")
    if len(parts) != 7 or parts[:2] != ["odoo", "addons"] or parts[3] != "tests":
        return None
    if path != f"custom-addons/{parts[2]}/tests/{parts[4]}.py":
        return None
    source = _source(path, "test")
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == parts[5]]
    if len(classes) != 1:
        return None
    methods = [
        node for node in classes[0].body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == parts[6]
    ]
    return methods[0].lineno if len(methods) == 1 else None


def tour_lines(path, tour):
    return locate_tour(_source(path, "tour"), tour) if isinstance(tour, str) and tour else (None, {})


def sealed(evidence):
    body = {key: value for key, value in evidence.items() if key != "sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return evidence.get("sha256") == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
