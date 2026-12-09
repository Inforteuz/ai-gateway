"""Every error the portal can show reads in English and Russian too (2026-12-09).

The site turns a server error into the visitor's language in `frontend/src/api.js` (`localize`):
first by the Uzbek message itself (a key of `uz.js` / `uz-extra.js`), then by `api.err.<code>`.
A message with neither stayed Uzbek on the English and Russian pages; 116 did.

A message with numbers or names in it (an f-string) can never match a dictionary key, so its code
needs `api.err.<code>`. The completeness test in `frontend/tests/i18n.test.mjs` checks that every
key is in all three languages.
"""
from __future__ import annotations

import ast
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = ROOT / "backend" / "app"
I18N = ROOT / "frontend" / "src" / "i18n"


def _dict(lang: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in (f"{lang}.js", f"{lang}-extra.js"):
        text = (I18N / name).read_text(encoding="utf-8")
        for m in re.finditer(r'^\s*"((?:[^"\\]|\\.)*)"\s*:\s*"((?:[^"\\]|\\.)*)"', text, re.M):
            out[json.loads(f'"{m.group(1)}"')] = json.loads(f'"{m.group(2)}"')
    return out


SAMPLE = "7"   # what a value of an f-string message is rendered as when it is checked against its shape


def _shape_matches(shape: str, message: str) -> bool:
    """frontend/src/i18n/serverText.js fillTemplate: placeholders stand for any text."""
    parts = re.split(r"(\{\w+\})", " ".join(shape.split()))
    pattern = "".join("(.+?)" if re.fullmatch(r"\{\w+\}", p) else re.escape(p) for p in parts)
    return re.fullmatch(pattern, " ".join(message.split())) is not None and pattern != re.escape(shape)


def _render(node: ast.AST) -> str | None:
    """An f-string message with each value as SAMPLE (also inside f"...".replace(...))."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        node = node.func.value
    if not isinstance(node, ast.JoinedStr):
        return None
    return "".join(p.value if isinstance(p, ast.Constant) else SAMPLE for p in node.values)


def _errors():
    """(file:line, code, message, f-string) for every ApiError with a literal code. `message` is the
    text, or for an f-string the text with SAMPLE for each value (None when it cannot be rendered)."""
    for path in sorted(APP.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        consts = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign)
                  and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
                  for t in n.targets if isinstance(t, ast.Name)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "ApiError"):
                continue
            args = node.args
            if len(args) < 3 or not isinstance(args[1], ast.Constant) or not isinstance(args[1].value, str):
                continue     # passes on an error made elsewhere (its own call is checked there)
            msg = args[2]
            if isinstance(msg, ast.Name) and msg.id in consts:
                text, built = consts[msg.id], False
            elif isinstance(msg, ast.Constant) and isinstance(msg.value, str):
                text, built = msg.value, False
            elif isinstance(msg, (ast.JoinedStr, ast.Call)):
                text, built = _render(msg), True   # built at run time: f-string, or f"...".replace(...)
            else:
                continue
            yield f"{path.name}:{node.lineno}", args[1].value, None if text is None else " ".join(text.split()), built


def test_every_portal_error_has_a_translation():
    uz, en = _dict("uz"), _dict("en")
    missing = []
    for where, code, text, built in _errors():
        if not built and text in uz:
            continue
        shape = uz.get(f"api.tpl.{code}")
        if built and text is not None and shape and _shape_matches(shape, text):
            continue
        if f"api.err.{code}" in en:
            continue
        missing.append(f"{where} {code}: {text}")
    assert not missing, "no en/ru translation:\n" + "\n".join(missing)


def test_the_scan_sees_the_errors():
    """A broken scan would pass the test above with nothing to check."""
    found = list(_errors())
    assert len(found) > 200
    assert any(code == "password_mismatch" for _, code, _, _ in found)
    assert any(built and text and SAMPLE in text for _, _, text, built in found)


def test_shapes_match_only_their_own_messages():
    assert _shape_matches("Faol kalitlar soni {max} tadan oshmasligi kerak.", "Faol kalitlar soni 7 tadan oshmasligi kerak.")
    assert not _shape_matches("Faol kalitlar soni {max} tadan oshmasligi kerak.", "Kalit topilmadi.")
    assert not _shape_matches("Qiymatsiz matn.", "Qiymatsiz matn.")
