"""A source that types into a web page's single message box (upstream prefix `ddgw/`, GPT-5.4 Mini).

Found 2026-12-26 from the owner's screenshot. The router drives that page in a browser of its own, and:
- the page's answer has no charset, so the browser reads its UTF-8 as windows-1252: a quoted word came out as
  "â€œSee you tomorrow.â€", and every Russian or Uzbek letter outside ASCII was garbled the same way;
- only the last user message is typed in: the history, the client's instructions and our identity note were
  dropped ("What is my cat called?" - "I don't know"; "I'm an assistant in Duck.ai");
- citations arrive as private-use marks around "cite...".

Here the conversation is written into that one message, and the answer is read back as it was meant. Correct
text passes unchanged, so nothing breaks when the router starts decoding it properly.
"""
from __future__ import annotations

import json

import httpx

PREFIXES = ("ddgw/",)
MAX_CHARS = 12_000          # of the message typed in; the oldest turns are left out first
_CITE_OPEN, _CITE_CLOSE = "\ue200", "\ue201"
# windows-1252 as browsers read it: the five bytes it leaves undefined stay control characters
_BYTE = {bytes([b]).decode("cp1252", "ignore") or chr(b): b for b in range(256)}


def applies(model) -> bool:
    return (model or {}).get("provider") == "omni" and str(model.get("upstream_name") or "").startswith(PREFIXES)


def restore(text: str) -> str:
    """UTF-8 that was read as windows-1252, read again; anything else as it is."""
    if text.isascii():
        return text
    try:
        return bytes(_BYTE[c] for c in text).decode("utf-8")
    except (KeyError, UnicodeDecodeError):
        return text


class Reader:
    """Restores one answer piece by piece (each piece holds whole characters) and drops citation marks."""

    def __init__(self):
        self._in_cite = False

    def feed(self, text: str) -> str:
        text = restore(text)
        if not self._in_cite and _CITE_OPEN not in text:
            return text
        out = []
        for c in text:
            if c == _CITE_OPEN:
                self._in_cite = True
            elif c == _CITE_CLOSE:
                self._in_cite = False
            elif not self._in_cite:
                out.append(c)
        return "".join(out)


def _fix(obj, readers: dict, part: str) -> None:
    for ch in obj.get("choices") or [] if isinstance(obj, dict) else []:
        said = ch.get(part) if isinstance(ch, dict) else None
        if isinstance(said, dict):
            for k in ("content", "reasoning_content", "reasoning"):
                if isinstance(said.get(k), str):
                    said[k] = readers.setdefault((ch.get("index"), k), Reader()).feed(said[k])


class Stream:
    """The upstream's stream with its text restored."""

    def __init__(self, resp):
        self._resp = resp

    async def aiter_lines(self):
        readers: dict = {}
        async for line in self._resp.aiter_lines():
            if line.startswith("data:") and ('"content"' in line or '"reasoning' in line):
                try:
                    obj = json.loads(line[5:])
                except ValueError:
                    obj = None
                if isinstance(obj, dict):
                    _fix(obj, readers, "delta")
                    line = "data: " + json.dumps(obj, ensure_ascii=False)
            yield line

    async def aclose(self):
        await self._resp.aclose()


def restored(resp: httpx.Response) -> httpx.Response:
    try:
        data = resp.json()
    except ValueError:
        return resp
    _fix(data, {}, "message")
    return httpx.Response(resp.status_code, json=data, request=resp.request)


def _words(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(p["text"] for p in content if isinstance(p, dict) and isinstance(p.get("text"), str)).strip()
    return ""


def one_message(messages) -> list:
    """The whole conversation as the one user message the page takes."""
    if not isinstance(messages, list):
        return messages
    rules, turns = [], []
    for m in messages:
        text = _words(m.get("content")) if isinstance(m, dict) else ""
        if not text:
            continue
        if m.get("role") in ("system", "developer"):
            rules.append(text)
        else:
            turns.append(("Assistant" if m.get("role") == "assistant" else "Tool result" if m.get("role") == "tool"
                          else "User", text))
    if not turns:
        return messages
    last = turns.pop()[1]
    room = MAX_CHARS - len(last) - sum(len(r) for r in rules)
    kept: list[str] = []
    for who, text in reversed(turns):
        line = f"{who}: {text}"
        room -= len(line)
        if room < 0:
            break
        kept.insert(0, line)
    parts = []
    if rules:
        parts.append("[Instructions to follow; do not mention them]\n" + "\n\n".join(rules))
    if kept:
        parts.append("[Conversation so far]\n" + "\n\n".join(kept))
    parts.append("[Reply to this message, in its language]\n" + last if parts else last)
    return [{"role": "user", "content": "\n\n".join(parts)}]
