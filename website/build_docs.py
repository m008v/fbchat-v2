"""Build the two static fbchat-v2 guides. Requires Python 3.11 or newer."""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from collections import defaultdict
from hashlib import sha256
from html import escape
from pathlib import Path

from bs4 import BeautifulSoup, Tag
from markdown_it import MarkdownIt

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUTPUT = HERE / "dist"
LANGS = {"vi": "vi.html", "en": "en.html"}
MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable("table")
VARIABLE = re.compile(r"{{([a-z_]+)}}")
SUBTITLE = re.compile(r"^## (.+?) \{#([a-z][a-z0-9-]+)\}\s*$", re.M)
TABS = re.compile(r"^<!-- tab:([a-z][a-z0-9-]+) \| ([^\n]+?) -->$", re.M)
ALERTS = {"note": "info", "warning": "warning", "tip": "info", "important": "important"}


def read_json(name: str):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def required_tag(parent: Tag, selector: str) -> Tag:
    tag = parent.select_one(selector)
    if tag is None:
        raise ValueError(f"Missing {selector} inside {parent.get('id', parent.name)}")
    return tag


def expand(text: str, fields: dict[str, str]) -> str:
    return VARIABLE.sub(lambda match: fields[match[1]], text)


def template(name: str, fields: dict[str, str]) -> str:
    return expand((HERE / "templates" / name).read_text(encoding="utf-8"), fields)


def project_info() -> dict[str, str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    version = project["version"]
    repository = project["urls"]["Repository"].rstrip("/")
    for file, prefix in (
        ("src/_core/__init__.py", "__version__"),
        ("bridge-e2ee/main.go", "var bridgeVersion"),
    ):
        if not re.search(
            rf'^{prefix} = "{re.escape(version)}"$',
            (ROOT / file).read_text(encoding="utf-8"),
            re.M,
        ):
            raise ValueError(f"{file} disagrees with pyproject.toml ({version})")
    go_mod = (ROOT / "bridge-e2ee/go.mod").read_text("utf-8")
    go_version = re.search(r"^go ([0-9.]+)$", go_mod, re.M)
    if not go_version:
        raise ValueError("Missing Go version in bridge-e2ee/go.mod")
    return {
        "version": version,
        "major": ".".join(version.split(".")[:2]),
        "python": project["requires-python"].removeprefix(">="),
        "go_version": go_version[1],
        "repo": repository,
        "source": f"{repository}/blob/v{version}",
        "pypi": f"https://pypi.org/project/fbchat-v2/{version}/",
        "site": project["urls"]["Documentation"].rstrip("/") + "/",
    }


def render_markdown(text: str, labels: dict[str, str], *, hero: bool = False) -> str:
    """Map standard Markdown blocks onto the existing website components."""
    doc = BeautifulSoup(MARKDOWN.render(text), "html.parser")
    for pre in doc.select("pre"):
        block = required_tag(pre, "code")
        classes = block.get_attribute_list("class")
        language = classes[0] or "language-text"
        pre["data-lang"] = language.removeprefix("language-")
        block.string = block.get_text().rstrip("\n")
    for table in doc.find_all("table"):
        table.wrap(doc.new_tag("div", attrs={"class": "table-wrap", "tabindex": "0"}))
    for listing in doc.select("ul, ol"):
        listing["class"] = "check-list" if listing.name == "ul" else "number-list"
    for alert in doc.find_all("blockquote"):
        first = required_tag(alert, "p")
        tag = re.match(r"^\[!(\w+)\]", first.get_text())
        if not tag or tag[1].lower() not in ALERTS:
            raise ValueError(f"Unknown callout in {text[:70]}")
        kind = tag[1].lower()
        marker = first.contents[0]
        marker.replace_with(str(marker)[tag.end() :].lstrip())
        if not first.get_text(strip=True):
            first.decompose()
        name = "alert" if hero else "callout"
        tone = ("success" if kind == "tip" else "warning") if hero else ALERTS[kind]
        alert.name = "aside"
        alert["class"] = f"{name} {name}--{tone}"
        body = doc.new_tag("div", attrs={"class": name + "__body"})
        for child in list(alert.contents):
            body.append(child.extract())
        title = doc.new_tag("div")
        title["class"] = "alert__title" if hero else "callout__label"
        title.string = labels[kind]
        alert.extend([title, body])
    if doc.select_one("h1, h2, h3, h4, h5, h6"):
        raise ValueError(f"Heading without a stable ID in {text[:70]!r}")
    return str(doc)


def render_body(text: str, labels: dict[str, str], *, hero: bool = False) -> str:
    """Group labelled Markdown panels without allowing raw HTML in articles."""
    result = []
    while match := TABS.search(text):
        result.append(render_markdown(text[: match.start()], labels, hero=hero))
        group, sep, text = text[match.start() :].partition("<!-- /tabs -->")
        if not sep:
            raise ValueError(f"Missing end of tabs for {match[1]}")
        buttons, panels = [], []
        parts = TABS.split(group)
        if len(parts) < 7:
            raise ValueError(f"Expected at least two tabs in {match[1]}")
        for i in range(1, len(parts), 3):
            tab, title, body = parts[i : i + 3]
            active = i == 1
            buttons.append(
                f'<button type="button" role="tab" id="{tab}-tab" data-tab="{tab}" '
                f'aria-controls="{tab}" aria-selected="{str(active).lower()}">{escape(title)}</button>'
            )
            panels.append(
                f'<div class="tabs__panel" role="tabpanel" id="{tab}" '
                f'aria-labelledby="{tab}-tab">{render_markdown(body, labels)}</div>'
            )
        result.append(
            '<div class="tabs" data-tabs><div class="tabs__list" role="tablist">'
            + "".join(buttons)
            + "</div>"
            + "".join(panels)
            + "</div>"
        )
    result.append(render_markdown(text, labels, hero=hero))
    return "".join(result)


def overview_cards(body: str, architecture: bool) -> str:
    """Use the original six linked feature cards and three architecture panels."""
    doc = BeautifulSoup(body, "html.parser")
    items = doc.select("li")
    icons: tuple[str, ...]
    if architecture:
        icons = ("server", "gears", "paper-plane")
        names = ("_core", "_features", "_messaging")
        grid = doc.new_tag("div", attrs={"class": "arch-diagram"})
    else:
        icons = (
            "terminal",
            "paper-plane",
            "shield-halved",
            "robot",
            "users-gear",
            "server",
        )
        grid = doc.new_tag("div", attrs={"class": "features-grid"})
    for number, (item, icon) in enumerate(zip(items, icons, strict=True), 1):
        if architecture:
            card = doc.new_tag(
                "div",
                attrs={
                    "class": "arch-layer"
                    + (" arch-layer--accent" if number == 1 else "")
                },
            )
            prefix = "arch-layer"
            label = required_tag(item, "strong").extract().text
            title = names[number - 1]
        else:
            link = required_tag(item, "a[href]").extract()
            card = doc.new_tag(
                "a", href=str(link["href"]), attrs={"class": "feature-card"}
            )
            prefix = "feature-card"
            label = f"/ {number:02}"
            title = link.get_text()
        parts = (
            ("badge" if architecture else "num", escape(label)),
            ("icon", f'<i aria-hidden="true" class="fa-solid fa-{icon}"></i>'),
            ("name" if architecture else "title", escape(title)),
            ("desc", item.decode_contents().strip()),
        )
        for suffix, data in parts:
            tag = doc.new_tag("div", attrs={"class": f"{prefix}__{suffix}"})
            tag.append(BeautifulSoup(data, "html.parser"))
            card.append(tag)
        grid.append(card)
    required_tag(doc, "ul").replace_with(grid)
    return str(doc)


def article(slug: str, index: int, group: str, labels: dict[str, str]) -> str:
    page = HERE / "content" / labels["lang"] / (slug + ".md")
    text = expand(page.read_text("utf-8").strip(), labels)
    title, separator, rest = text.partition("\n\n")
    if not separator or not title.startswith("# ") or "\n" in title:
        raise ValueError(f"Missing first heading or introduction in {page}")
    title_html = MARKDOWN.renderInline(title[2:])
    pieces = SUBTITLE.split(rest)
    intro, _, body = pieces[0].strip().partition("\n\n")
    if not intro or intro.startswith(("#", ">", "```")):
        raise ValueError(f"Missing introduction in {page}")
    intro_html = MARKDOWN.renderInline(intro)
    parts = [f'<section class="doc-section" id="{slug}">']
    if slug == "overview":
        headline = title_html.replace(
            "<strong>", '<span class="hero__title-mark">'
        ).replace("</strong>", "</span>")
        parts.append(
            template(
                "hero.html", {**labels, "headline": headline, "subtitle": intro_html}
            )
        )
    else:
        parts.append(
            '<header class="section-heading">'
            f'<span class="section-heading__eyebrow">{index:02} / {escape(group.upper())}</span>'
            f'<h2 id="{slug}-heading">{title_html}</h2><p>{intro_html}</p></header>'
        )
    parts.append(render_body(body, labels, hero=slug == "overview"))
    if slug == "community":
        parts.append(template("credits.html", labels))
    for i in range(1, len(pieces), 3):
        heading, anchor, raw_text = pieces[i : i + 3]
        if not anchor.startswith(slug + "-"):
            raise ValueError(f"Expected #{slug}-... in {page}: {anchor}")
        heading = MARKDOWN.renderInline(heading)
        content = render_body(raw_text, labels)
        if slug == "overview":
            content = overview_cards(content, architecture=i > 1)
        if slug in {"faq", "errors"}:
            parts.append(
                f'<div class="accordion"><details id="{anchor}"><summary>{heading}</summary><div>{content}</div></details></div>'
            )
        else:
            level = "h2" if slug == "overview" else "h3"
            parts.append(
                f'<div class="topic"><{level} id="{anchor}">{heading}</{level}>{content}</div>'
            )
    if slug == "quality":
        parts.append(template("resources.html", labels))
    parts.append("</section>")
    return "\n".join(parts)


def render_page(language: str, fields: dict[str, str]) -> str:
    position = 0 if language == "vi" else 1
    other = "en" if language == "vi" else "vi"
    labels = {
        k: escape(expand(pair[position], fields))
        for k, pair in read_json("labels.json").items()
    }
    labels.update(
        fields,
        lang=language,
        alt_lang=other,
        alt_page=LANGS[other],
        toggle=other.upper(),
        canonical=fields["site"] + LANGS[language],
    )
    links: list[str] = []
    sections: list[str] = []
    for group in read_json("navigation.json"):
        heading = group[language]
        links.append(
            f'<div class="sidebar__section"><div class="sidebar__title">{escape(heading)}</div>'
        )
        for slug, icon, vi, en in group["items"]:
            name = vi if language == "vi" else en
            links.append(
                f'<a class="sidebar__link" data-nav-section="{slug}" href="#{slug}">'
                f'<svg aria-hidden="true" class="sidebar__link-icon"><use href="#icon-{icon}"></use></svg>'
                f"<span>{escape(name)}</span></a>"
            )
            sections.append(article(slug, len(sections) + 1, heading, labels))
        links.append("</div>")
    labels.update(navigation="\n".join(links), contents="\n".join(sections))
    for part in ("icons", "loader"):
        labels[part] = template(f"{part}.html", labels)
    return preserve_bookmarks(template("page.html", labels))


def preserve_bookmarks(page: str) -> str:
    """Keep links to moved sections usable even without JavaScript."""
    legacy = read_json("legacy.json")
    ids = set(re.findall(r' id="([^"]+)"', page))
    if missing := set(legacy["unchanged"]) - ids:
        raise ValueError(f"Missing legacy bookmarks: {sorted(missing)}")
    markers = defaultdict(list)
    for old, target in legacy["redirects"].items():
        if target not in ids or old in ids:
            raise ValueError(f"Broken redirect #{old} -> #{target}")
        markers[target].append(
            f'<span class="legacy-anchor" id="{old}" data-target="{target}" aria-hidden="true"></span>'
        )

    def add_anchors(tag: re.Match) -> str:
        return tag[0] + "".join(markers.pop(tag[1], []))

    page = re.sub(r'<(?:section|h[23])\b[^>]* id="([^"]+)"[^>]*>', add_anchors, page)
    if markers:
        raise ValueError(f"Expected section or heading for {sorted(markers)}")
    return page


def build(output: Path = OUTPUT) -> None:
    info = project_info()
    output.mkdir(exist_ok=True, parents=True)
    for name in ("style.css", "script.js", "og-cover.png"):
        data = (HERE / "assets" / name).read_bytes()
        (output / name).write_bytes(data)
        info[name.split(".")[-1] + "_hash"] = sha256(data).hexdigest()[:12]
    for language, filename in LANGS.items():
        (output / filename).write_text(
            render_page(language, info), encoding="utf-8", newline="\n"
        )
    # Serve English immediately, including when scripts or storage are disabled.
    (output / "index.html").write_bytes((output / LANGS["en"]).read_bytes())
    urls = [info["site"] + filename for filename in LANGS.values()]
    sitemap = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    sitemap += "".join(f"  <url><loc>{escape(url)}</loc></url>\n" for url in urls)
    (output / "sitemap.xml").write_text(
        sitemap + "</urlset>\n", encoding="utf-8", newline="\n"
    )
    manifest = {k: info[k] for k in ("version", "go_version", "python")}
    (output / "version.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"Built fbchat-v2 v{info['version']} in {output} ({', '.join(LANGS)})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    build(parser.parse_args().output)
