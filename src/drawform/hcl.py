"""A small, deterministic HCL writer.

It renders Terraform blocks in the layout `terraform fmt` produces: two-space
indents and `=` signs aligned across runs of single-line attributes. Every
string that comes from a diagram passes through `quote`, which escapes quotes,
backslashes, control characters and the `${` and `%{` template sequences, so
diagram text cannot inject HCL. The one exception is a `tf.` shape data value
starting with `expr:`, which is written raw only when the caller turns on
`allow_expressions`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Union

INDENT = "  "
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_SHORT_LIST = 70


class Expr:
    """A raw HCL expression written verbatim, such as `aws_vpc.main.id`."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text

    def __repr__(self) -> str:
        return f"Expr({self.text!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Expr) and other.text == self.text

    def __hash__(self) -> int:
        return hash(("Expr", self.text))


def ref(*parts: str) -> Expr:
    """Build a reference expression from dotted parts."""
    return Expr(".".join(parts))


def call(fn: str, *args: Any) -> Expr:
    """Build a single-line function call expression."""
    return Expr(f"{fn}({', '.join(_inline(a) for a in args)})")


def template(*parts: Union[str, Expr]) -> Expr:
    """Build a string template. Plain strings are escaped, Exprs are interpolated."""
    out = []
    for part in parts:
        if isinstance(part, Expr):
            out.append("${" + part.text + "}")
        else:
            out.append(_escape(part))
    return Expr('"' + "".join(out) + '"')


@dataclass
class Attr:
    name: str
    value: Any


@dataclass
class Comment:
    text: str


@dataclass
class Block:
    type: str
    labels: list[str] = field(default_factory=list)
    body: list[Union[Attr, "Block", Comment]] = field(default_factory=list)

    def set(self, name: str, value: Any) -> "Block":
        """Set an attribute, replacing any earlier value in place.

        `None` values are skipped so callers can pass optionals.
        """
        if value is None:
            return self
        for item in self.body:
            if isinstance(item, Attr) and item.name == name:
                item.value = value
                return self
        self.body.append(Attr(name, value))
        return self

    def get(self, name: str) -> Any:
        for item in self.body:
            if isinstance(item, Attr) and item.name == name:
                return item.value
        return None

    def block(self, type_: str, *labels: str) -> "Block":
        child = Block(type_, list(labels))
        self.body.append(child)
        return child

    def add(self, child: "Block") -> "Block":
        self.body.append(child)
        return self

    def comment(self, text: str) -> "Block":
        self.body.append(Comment(text))
        return self


# ---------------------------------------------------------------------------
# Escaping


def _escape(text: str) -> str:
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch in "$%" and nxt == "{":
            out.append(ch + ch + "{")
            i += 1
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            pass  # No cloud accepts control characters in a name or description.
        elif 0xD800 <= ord(ch) <= 0xDFFF:
            out.append("\ufffd")  # Half of a broken emoji. It cannot be written as UTF-8.
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def quote(text: str) -> str:
    """Quote a literal string for HCL."""
    return '"' + _escape(text) + '"'


def _key(name: str) -> str:
    return name if _IDENT_RE.fullmatch(name) else quote(name)


# ---------------------------------------------------------------------------
# Rendering
#
# A rendered line is a tuple (indent_level, lead, rest). `lead` is the text
# before " = " when the line is a complete single-line assignment, otherwise
# None and the whole text lives in `rest`. Alignment then follows the rule in
# hclwrite: consecutive complete assignments form a chain whose `=` signs line
# up, and any other line (blank, block header, brace, multi-line opener)
# breaks the chain.

_Line = tuple[int, Union[str, None], str]


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, bool, int, float, Expr))


def _inline(value: Any) -> str:
    if isinstance(value, Expr):
        return value.text
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return quote(value)
    if value is None:
        return "null"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_inline(v) for v in value) + "]"
    if isinstance(value, dict):
        if not value:
            return "{}"
        raise ValueError("non-empty maps cannot be rendered inline")
    raise TypeError(f"cannot render {type(value).__name__} as HCL")


def _fits_inline(value: Any) -> bool:
    if _is_scalar(value):
        return True
    if isinstance(value, dict):
        return not value
    if isinstance(value, (list, tuple)):
        if not all(_is_scalar(v) for v in value):
            return False
        return len(_inline(value)) <= _SHORT_LIST
    return False


def _value_lines(value: Any, level: int) -> tuple[str, list[_Line], str]:
    """Render a multi-line value.

    Returns (opener, inner_lines, closer). The opener goes on the attribute's
    own line, and the closer on its own line at `level`.
    """
    if isinstance(value, dict):
        inner: list[_Line] = []
        for k, v in value.items():
            inner.extend(_attr_lines(_key(str(k)), v, level + 1))
        return "{", inner, "}"
    if isinstance(value, (list, tuple)):
        inner = []
        for item in value:
            if _fits_inline(item):
                inner.append((level + 1, None, _inline(item) + ","))
            else:
                opener, sub, closer = _value_lines(item, level + 1)
                inner.append((level + 1, None, opener))
                inner.extend(sub)
                inner.append((level + 1, None, closer + ","))
        return "[", inner, "]"
    if isinstance(value, _Wrapped):
        opener, inner, closer = _value_lines(value.value, level)
        return value.prefix + opener, inner, closer + value.suffix
    raise TypeError(f"cannot render {type(value).__name__} as HCL")


class _Wrapped:
    """A multi-line value wrapped in a call, such as `jsonencode({ ... })`."""

    def __init__(self, prefix: str, value: Any, suffix: str) -> None:
        self.prefix, self.value, self.suffix = prefix, value, suffix


def wrap(fn: str, value: Any) -> Any:
    """Wrap a value in a single-argument function call, keeping it multi-line."""
    if _fits_inline(value):
        return Expr(f"{fn}({_inline(value)})")
    return _Wrapped(fn + "(", value, ")")


def jsonencode(value: Any) -> Any:
    return wrap("jsonencode", value)


def _attr_lines(key: str, value: Any, level: int) -> list[_Line]:
    if isinstance(value, Expr) and "\n" in value.text:
        # Written by hand over several lines, already indented relative to its own first line.
        first, *rest = value.text.split("\n")
        steps = [(len(line) - len(line.lstrip())) // len(INDENT) for line in rest]
        return [(level, None, f"{key} = {first}"), *((level + step, None, line.strip()) for step, line in zip(steps, rest))]
    if not isinstance(value, _Wrapped) and _fits_inline(value):
        return [(level, key, _inline(value))]
    opener, inner, closer = _value_lines(value, level)
    return [(level, None, f"{key} = {opener}"), *inner, (level, None, closer)]


def _block_lines(block: Block, level: int) -> list[_Line]:
    header = " ".join([block.type, *(quote(label) for label in block.labels)])
    if not block.body:
        return [(level, None, header + " {}")]
    lines: list[_Line] = [(level, None, header + " {")]
    prev: Union[str, None] = None
    for item in block.body:
        kind = "block" if isinstance(item, Block) else "attr" if isinstance(item, Attr) else "comment"
        if prev is not None and ((kind == "block" and prev != "comment") or prev == "block"):
            lines.append((0, None, ""))
        elif prev == "attr" and kind == "comment":
            lines.append((0, None, ""))
        if isinstance(item, Attr):
            lines.extend(_attr_lines(item.name, item.value, level + 1))
        elif isinstance(item, Block):
            lines.extend(_block_lines(item, level + 1))
        else:
            for text in item.text.splitlines() or [""]:
                lines.append((level + 1, None, ("# " + text).rstrip()))
        prev = kind
    lines.append((level, None, "}"))
    return lines


def _align(lines: list[_Line]) -> list[str]:
    out: list[str] = []
    chain: list[_Line] = []

    def flush() -> None:
        if not chain:
            return
        width = max(len(INDENT * lvl + lead) for lvl, lead, _ in chain)  # type: ignore[operator]
        for lvl, lead, rest in chain:
            left = INDENT * lvl + lead  # type: ignore[operator]
            out.append(left + " " * (width - len(left)) + " = " + rest)
        chain.clear()

    for line in lines:
        lvl, lead, rest = line
        if lead is not None:
            chain.append(line)
            continue
        flush()
        out.append((INDENT * lvl + rest) if rest else "")
    flush()
    return out


def render(items: Iterable[Union[Block, Comment]]) -> str:
    """Render top-level blocks and comments into a Terraform file."""
    lines: list[_Line] = []
    first = True
    prev_comment = False
    for item in items:
        if not first and not prev_comment:
            lines.append((0, None, ""))
        first = False
        if isinstance(item, Comment):
            for text in item.text.splitlines() or [""]:
                lines.append((0, None, ("# " + text).rstrip()))
            prev_comment = True
        else:
            lines.extend(_block_lines(item, 0))
            prev_comment = False
    return "\n".join(_align(lines)).rstrip() + "\n"
