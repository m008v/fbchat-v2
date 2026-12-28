"""Check the rendered website without a browser, network or Facebook session."""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import tomllib
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from build_docs import HERE, LANGS, OUTPUT, ROOT, project_info, read_json, required_tag

VIETNAMESE = re.compile("[ĐđĂăƠơƯưẠ-ỹ]")
INSTALL = re.compile(r"fbchat-v2(?:\[([a-z,-]+)\])?(?:==([0-9.a-z+-]+))?")
BROKEN_TEXT = re.compile(
    r"\ufffd|\x00|\u00c3[\x80-\xbf]|\u00e1[\u00ba\u00bb]|\u00e2\u20ac|"
    r"\u00c4\u2018|\u00c6\u00b0|\{\{[a-z_]+\}\}"
)
POWERSHELL_PARSE = """
$tokens = $errors = $null
$source = [Console]::In.ReadToEnd()
$null = [System.Management.Automation.Language.Parser]::ParseInput(
    $source, [ref]$tokens, [ref]$errors
)
if ($errors.Count) {
    [Console]::Error.WriteLine(($errors.Message -join [Environment]::NewLine))
    exit 1
}
"""


def check_example(language: str, code: str, name: str) -> None:
    if language == "python":
        # Short examples may belong inside an async function or a notebook.
        ast.parse(code, filename=name, feature_version=(3, 10))
        compile(code, name, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    elif language == "json":
        json.loads(code)
    elif language in {"bash", "powershell"}:
        shell = shutil.which("bash" if language == "bash" else "pwsh")
        if not shell:
            print(f"Skipping {name} syntax check ({language} unavailable)")
            return
        args = (
            ["--noprofile", "--norc", "-n"]
            if language == "bash"
            else ["-NoProfile", "-NonInteractive", "-Command", POWERSHELL_PARSE]
        )
        result = subprocess.run(
            [shell, *args], input=code, text=True, capture_output=True, timeout=15
        )
        if result.returncode:
            raise ValueError(f"{name}: {result.stderr.strip()}")


def check_install_commands(code: str, version: str, extras: set[str]) -> None:
    for line in code.splitlines():
        if "pip install" in line and "fbchat-v2" in line:
            match = INSTALL.search(line)
            if not match or match[2] != version:
                raise ValueError(f"Expected fbchat-v2=={version} in {line}")
            if match[1] and (unknown := set(match[1].split(",")) - extras):
                raise ValueError(f"Unknown optional dependencies: {sorted(unknown)}")
        for pin in re.findall(
            r'--(?:branch|release-tag|expected-version)\s+["\x27]?v?([0-9.]+)', line
        ):
            if pin != version:
                raise ValueError(f"Expected version {version} in {line}")


def check_links(doc: BeautifulSoup, output: Path, info: dict[str, str]) -> None:
    counts = Counter(node["id"] for node in doc.select("[id]"))
    for anchor, count in counts.items():
        if count != 1 or not anchor:
            raise ValueError(f"Invalid or duplicate ID {anchor!r}")
    for elem in doc.select(
        "[href], [src], [aria-controls], [aria-labelledby], [data-target]"
    ):
        for attr in ("aria-controls", "aria-labelledby", "data-target"):
            for ref in str(elem.get(attr, "")).split():
                if ref not in counts:
                    raise ValueError(f"Missing {attr} target #{ref}")
        url = elem.get("href", elem.get("src"))
        if url is None:
            continue
        if not isinstance(url, str) or not url:
            raise ValueError(f"Missing URL on {elem.name}")
        link = urlsplit(url)
        if url.startswith("#"):
            if unquote(link.fragment) not in counts:
                raise ValueError(f"Broken link {url}")
        elif url.startswith(
            ("https://pypi.org/project/fbchat-v2/", info["repo"] + "/releases/tag/")
        ):
            # Historical release notes deliberately retain their original targets.
            current = (info["pypi"], info["repo"] + "/releases/tag/v" + info["version"])
            if url not in current and not elem.find_parent(id="changelog"):
                raise ValueError(f"Stale release link {url}")
        elif url.startswith(info["repo"] + "/blob/"):
            if url == info["repo"] + "/blob/pypi/PACKAGING.md":
                continue  # The packaging branch has its own directory layout.
            if not url.startswith(info["source"] + "/"):
                raise ValueError(f"Unexpected source version {url}")
            path = Path(unquote(url.split("#")[0].removeprefix(info["source"] + "/")))
            if path.is_absolute() or ".." in path.parts or not (ROOT / path).is_file():
                raise ValueError(f"Missing or unversioned source link {url}")
        elif not link.scheme:
            if (
                not link.path
                or Path(link.path).name != link.path
                or not (output / link.path).is_file()
            ):
                raise ValueError(f"Missing local file {url}")
        elif link.scheme != "https" and not (
            elem.name == "link" and url.startswith("data:image/")
        ):
            raise ValueError(f"Unexpected link scheme {url}")


def check_page(
    doc: BeautifulSoup, lang: str, output: Path, info: dict[str, str]
) -> None:
    check_links(doc, output, info)
    version = info["version"]
    site = info["site"]
    canonical = site + LANGS[lang]
    if required_tag(doc, "html")["lang"] != lang or len(doc.select("h1")) != 1:
        raise ValueError(f"Wrong locale or heading count in {lang}")
    if (
        required_tag(doc, 'link[rel="canonical"]')["href"] != canonical
        or required_tag(doc, 'meta[property="og:url"]')["content"] != canonical
    ):
        raise ValueError(f"Wrong canonical URL in {lang}")
    alternates = {a["hreflang"]: a["href"] for a in doc.select("link[hreflang]")}
    if alternates != {
        "vi": site + LANGS["vi"],
        "en": site + LANGS["en"],
        "x-default": site,
    }:
        raise ValueError(f"Wrong language links in {lang}")
    other = "en" if lang == "vi" else "vi"
    if required_tag(doc, "#langToggle")["href"] != LANGS[other]:
        raise ValueError(f"Language switch does not point to {other}")
    for selector in (
        "title",
        ".version-patch",
        ".hero__meta",
        ".footer",
        "#changelog h3",
    ):
        if not re.search(
            rf"\bv?{re.escape(version)}\b", required_tag(doc, selector).get_text(), re.I
        ):
            raise ValueError(f"Update {lang} {selector} for {version}")
    if required_tag(doc, ".version-patch").get_text() != "v" + version:
        raise ValueError(f"Wrong version badge in {lang}")
    for selector in (".package-loader__command strong", ".package-loader__log code"):
        if required_tag(doc, selector).get_text() != "fbchat-v2==" + version:
            raise ValueError(f"Stale install command in {lang} loader")
    nav = [row[0] for group in read_json("navigation.json") for row in group["items"]]
    files = {p.stem for p in (HERE / "content" / lang).glob("*.md")}
    sections = doc.select("section.doc-section")
    if (
        files != set(nav)
        or [s["id"] for s in sections] != nav
        or [a["href"][1:] for a in doc.select("[data-nav-section]")] != nav
    ):
        raise ValueError(f"Navigation and articles disagree in {lang}")
    for section in sections:
        intro = section.select_one(".hero__subtitle, .section-heading p")
        if (
            not intro
            or not intro.text.strip()
            or bool(VIETNAMESE.search(intro.text)) != (lang == "vi")
        ):
            raise ValueError(
                f"Missing or untranslated {lang} introduction: {section['id']}"
            )
    for group in doc.select("[data-tabs]"):
        tabs = group.select('[role="tab"]')
        panels = group.select('[role="tabpanel"]')
        if len(tabs) < 2 or len(group.select('[aria-selected="true"]')) != 1:
            raise ValueError(
                "Each tab group requires two or more tabs and one selection"
            )
        for tab, panel in zip(tabs, panels, strict=True):
            if not (
                tab["aria-controls"] == tab["data-tab"] == panel["id"]
                and panel["aria-labelledby"] == tab["id"]
                and panel.get_text(strip=True)
            ):
                raise ValueError(f"Invalid tab and panel pair: {tab['id']}")


def check_parity(vi: BeautifulSoup, en: BeautifulSoup) -> None:
    for left, right in zip(
        vi.select(".doc-section"), en.select(".doc-section"), strict=True
    ):
        name = left["id"]
        for selector, attr in (("[id]", "id"), ("a[href]", "href")):
            if [e[attr] for e in left.select(selector)] != [
                e[attr] for e in right.select(selector)
            ]:
                raise ValueError(f"Translation mismatch in {name}: {attr}")
        parts = "h1,h2,h3,summary,aside,table,tr,th,td,li,pre"
        if [e.name for e in left.select(parts)] != [
            e.name for e in right.select(parts)
        ]:
            raise ValueError(f"Translation structure mismatch in {name}")
        for a, b in zip(left.select("pre"), right.select("pre"), strict=True):
            if (a["data-lang"], a.text) != (b["data-lang"], b.text):
                raise ValueError(f"Translated code differs in {name}")


def check(output: Path) -> None:
    info = project_info()
    manifest = json.loads((output / "version.json").read_text("utf-8"))
    if manifest != {k: info[k] for k in ("version", "go_version", "python")}:
        raise ValueError("Stale version.json")
    sitemap = ElementTree.parse(output / "sitemap.xml")
    if [el.text for el in sitemap.findall(".//{*}loc")] != [
        info["site"] + LANGS["vi"],
        info["site"] + LANGS["en"],
    ]:
        raise ValueError("Invalid sitemap")
    if (output / "index.html").read_bytes() != (output / LANGS["en"]).read_bytes():
        raise ValueError("The landing page must serve the English guide by default")
    pages = {}
    for lang, path in LANGS.items():
        html = (output / path).read_text("utf-8")
        if (
            BROKEN_TEXT.search(html)
            or "&lt;!-- tab:" in html
            or "&lt;!-- /tabs" in html
        ):
            raise ValueError(f"Unresolved markup or broken encoding in {path}")
        pages[lang] = BeautifulSoup(html, "html.parser")
        check_page(pages[lang], lang, output, info)
    check_parity(pages["vi"], pages["en"])
    vi = pages["vi"]
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    extras = set(project["optional-dependencies"])
    for index, example in enumerate(vi.select("pre"), 1):
        section = example.find_parent("section")
        if not section:
            raise ValueError(f"Orphan example {index}")
        name = f"{section['id']} example {index}"
        check_install_commands(example.text, info["version"], extras)
        check_example(str(example["data-lang"]), example.get_text(), name)
    print(
        f"Verified VI/EN v{info['version']} · {len(vi.select('.doc-section'))} sections · {len(vi.select('pre'))} matching code samples · {len(vi.select('a[href]'))} links per language"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    check(parser.parse_args().output)
