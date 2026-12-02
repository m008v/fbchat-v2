"""Validate bilingual markup without third-party dependencies."""

from __future__ import annotations

import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parent
HTML_PATH = ROOT / "index.html"

VOID_ELEMENTS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
BLOCK_ELEMENTS = {
    "article",
    "button",
    "div",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "header",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "ul",
}
EFFECT_ELEMENTS = {"a", "button", "code", "em", "i", "pre", "strong", "svg"}
VIETNAMESE_CHARACTERS = re.compile(
    "[ăâđêôơưĂÂĐÊÔƠƯ"
    "àáảãạèéẻẽẹìíỉĩịòóỏõọùúủũụỳýỷỹỵ"
    "ÀÁẢÃẠÈÉẺẼẸÌÍỈĨỊÒÓỎÕỌÙÚỦŨỤỲÝỶỸỴ]"
)
MOJIBAKE_PATTERNS = (
    "\u00c3",
    "\u00c2",
    "\u00e1\u00ba",
    "\u00e1\u00bb",
    "\u00c4",
    "\u00c6",
    "\ufffd",
)


@dataclass
class Node:
    tag: str
    attrs: dict[str, str | None] = field(default_factory=dict)
    line: int = 0
    parent: Node | None = None
    text: str = ""
    children: list[Node] = field(default_factory=list)

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    @property
    def language(self) -> str | None:
        if "vi" in self.classes:
            return "vi"
        if "en" in self.classes:
            return "en"
        return None


class TreeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.stack = [self.root]
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, dict(attrs), self.getpos()[0], self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID_ELEMENTS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, dict(attrs), self.getpos()[0], self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                self.stack = self.stack[:index]
                return
        self.errors.append(f"line {self.getpos()[0]}: unmatched </{tag}>")

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(
                Node("#text", line=self.getpos()[0], parent=self.stack[-1], text=data)
            )


def walk(node: Node):
    yield node
    for child in node.children:
        if child.tag != "#text":
            yield from walk(child)


def descendants(node: Node):
    for child in node.children:
        yield child
        if child.tag != "#text":
            yield from descendants(child)


def ancestor(node: Node, predicate) -> Node | None:
    current = node.parent
    while current:
        if predicate(current):
            return current
        current = current.parent
    return None


def structure(node: Node) -> tuple[str, ...]:
    return tuple(
        child.tag
        for child in node.children
        if child.tag != "#text" and child.language is None
    )


def visible_text(node: Node, language: str) -> str:
    parts: list[str] = []

    def collect(current: Node, hidden: bool = False) -> None:
        current_hidden = hidden or (
            current.language is not None and current.language != language
        )
        if current.tag == "#text":
            if not current_hidden:
                parts.append(current.text)
            return
        for child in current.children:
            collect(child, current_hidden)

    collect(node)
    return " ".join("".join(parts).split())


def is_visible(node: Node, language: str) -> bool:
    current: Node | None = node
    while current:
        if current.language is not None and current.language != language:
            return False
        current = current.parent
    return True


def main() -> int:
    failures: list[str] = []
    try:
        html = HTML_PATH.read_text(encoding="utf-8", errors="strict")
    except UnicodeError as error:
        print(f"UTF-8 error: {error}", file=sys.stderr)
        return 1

    if re.search(r"(?m)^\s*\\1\\n", html):
        failures.append(r"literal replacement artifact found: \1\n")

    for pattern in MOJIBAKE_PATTERNS:
        if pattern in html:
            failures.append(f"possible mojibake pattern found: {pattern}")

    parser = TreeParser()
    parser.feed(html)
    failures.extend(parser.errors)
    if len(parser.stack) != 1:
        failures.append(
            "unclosed tags: "
            + " > ".join(f"{node.tag}@{node.line}" for node in parser.stack[1:])
        )

    nodes = list(walk(parser.root))
    html_nodes = [node for node in nodes if node.tag == "html"]
    body_nodes = [node for node in nodes if node.tag == "body"]
    if len(html_nodes) != 1 or len(body_nodes) != 1:
        failures.append("document must contain exactly one <html> and one <body>")

    language_nodes = [node for node in nodes if node.language]
    vi_nodes = [node for node in language_nodes if node.language == "vi"]
    en_nodes = [node for node in language_nodes if node.language == "en"]
    if len(vi_nodes) != len(en_nodes):
        failures.append(
            f"locale node count differs: vi={len(vi_nodes)}, en={len(en_nodes)}"
        )

    paired_node_ids: set[int] = set()
    pair_count = 0
    for parent in nodes:
        children = [child for child in parent.children if child.tag != "#text"]
        index = 0
        while index + 1 < len(children):
            left, right = children[index], children[index + 1]
            if left.language and right.language and left.language != right.language:
                pair_count += 1
                paired_node_ids.update((id(left), id(right)))
                if left.tag != right.tag or structure(left) != structure(right):
                    failures.append(
                        f"line {left.line}: locale markup differs "
                        f"({left.tag}{structure(left)} vs {right.tag}{structure(right)})"
                    )
                index += 2
            else:
                index += 1

    for node in language_nodes:
        if id(node) not in paired_node_ids:
            failures.append(f"line {node.line}: unpaired .{node.language} node")
        nested = ancestor(node, lambda item: item.language is not None)
        if nested:
            failures.append(
                f"line {node.line}: .{node.language} nested inside .{nested.language}"
            )
        block_child = next(
            (child for child in descendants(node) if child.tag in BLOCK_ELEMENTS),
            None,
        )
        if block_child:
            failures.append(
                f"line {node.line}: locale wrapper contains block element <{block_child.tag}>"
            )
        if not visible_text(node, node.language or "vi"):
            failures.append(f"line {node.line}: empty .{node.language} translation")

    effect_counts = {
        language: Counter(
            node.tag
            for node in nodes
            if node.tag in EFFECT_ELEMENTS and is_visible(node, language)
        )
        for language in ("vi", "en")
    }
    if effect_counts["vi"] != effect_counts["en"]:
        failures.append(
            "locale element counts differ: "
            f"vi={dict(effect_counts['vi'])}, en={dict(effect_counts['en'])}"
        )

    for node in nodes:
        if node.tag != "#text" or not VIETNAMESE_CHARACTERS.search(node.text):
            continue
        if ancestor(node, lambda item: item.language == "vi"):
            continue
        if ancestor(node, lambda item: "contributor-name" in item.classes):
            continue
        if ancestor(node, lambda item: item.tag in {"head", "script", "style"}):
            continue
        failures.append(f"line {node.line}: Vietnamese text is visible in English mode")

    for node in nodes:
        for attribute in ("aria-label", "placeholder", "content"):
            value = node.attrs.get(attribute) or ""
            if not VIETNAMESE_CHARACTERS.search(value):
                continue
            if node.attrs.get(f"data-{attribute}-vi") and node.attrs.get(
                f"data-{attribute}-en"
            ):
                continue
            if node.attrs.get("id") in {"langToggle", "themeToggle"}:
                continue
            failures.append(
                f"line {node.line}: {attribute} has Vietnamese text without an English value"
            )

    if failures:
        print("i18n validation failed:", file=sys.stderr)
        for failure in failures:
            print(f"- {failure}", file=sys.stderr)
        return 1

    print(
        f"i18n validation passed: {pair_count} VI/EN pairs, "
        f"matching markup and effects ({dict(effect_counts['en'])}), "
        "no English-mode Vietnamese leakage"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
