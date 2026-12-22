"""
Every button the bot draws must reach a handler. A typo in a `pattern=` of main.py (or a new button with no pattern)
does not fail loudly: the tap falls through to the catch-all `button_handler`, which ignores what it does not know,
so the button is simply dead. This reads the sources: every `callback_data` prefix is either matched by one of the
`CallbackQueryHandler` patterns or is one `button_handler` itself routes; and no pattern is left matching nothing.
"""
import ast
import glob
import re
from pathlib import Path

SOURCES = {f: Path(f).read_text(encoding="utf-8") for f in glob.glob("*.py")}
ENGINE = SOURCES["event_engine.py"]
PATTERNS = re.findall(r'CallbackQueryHandler\([^\n]*?pattern="([^"]+)"', SOURCES["main.py"])


def emitted_prefixes():
    found = set()
    for filename, text in SOURCES.items():
        for m in re.finditer(r'callback_data\s*=\s*(f?)"([^"]*)"', text):
            prefix = m.group(2).split("{")[0] if m.group(1) else m.group(2)
            if prefix:                                           # f"{CONSTANT}..." cannot be resolved from the text
                found.add((prefix, filename))
    return found


def function_source(filename, name):
    tree = ast.parse(SOURCES[filename])
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(SOURCES[filename], node)
    raise AssertionError(f"{name} not found in {filename}")


def test_there_are_patterns_and_buttons_to_check():
    assert len(PATTERNS) >= 10 and len(emitted_prefixes()) >= 30


def test_every_button_prefix_is_routed_somewhere():
    orphans = []
    for prefix, filename in sorted(emitted_prefixes()):
        if any(re.match(p, prefix) for p in PATTERNS):
            continue
        action = prefix.rstrip("_")
        if prefix == "noop" or f'"{action}"' in ENGINE:            # button_handler (event_engine.py) dispatches by action name
            continue
        orphans.append((prefix, filename))
    assert orphans == [], f"buttons that no handler takes: {orphans}"


def test_every_pattern_matches_some_button():
    literals = set()
    for text in SOURCES.values():
        literals.update(re.findall(r'["\']([a-z][a-z_]*)', text))        # the start of any string literal, f-strings too
    dead = [p for p in PATTERNS if not any(re.match(p, lit) or re.match(p, lit + "_") for lit in literals)]
    assert dead == [], f"CallbackQueryHandler patterns that match nothing the code ever draws: {dead}"
