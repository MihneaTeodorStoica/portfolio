#!/usr/bin/env python3
"""Check a static Pages tree without building it or using credentials."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from math import isfinite
from pathlib import Path
import re
import sys
from urllib.error import URLError
from urllib.parse import unquote, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree


class Document(HTMLParser):
    def __init__(self, path):
        super().__init__(convert_charrefs=True)
        self.ids = Counter()
        self.references = []
        self.errors = []
        self.h1_count = 0
        self.has_language = False
        self.has_viewport = False
        self.has_description = False
        self.in_title = False
        self.title = []
        self.feed(path.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = {key: value or "" for key, value in attrs}
        if attrs.get("id"):
            self.ids[attrs["id"]] += 1
        if tag == "html":
            self.has_language = bool(attrs.get("lang", "").strip())
        if tag == "h1":
            self.h1_count += 1
        if tag == "title":
            self.in_title = True
        if tag == "meta" and attrs.get("content", "").strip():
            if attrs.get("name", "").lower() == "viewport":
                self.has_viewport = True
            if attrs.get("name", "").lower() == "description":
                self.has_description = True
        if tag == "img" and not attrs.get("alt", "").strip():
            self.errors.append("image is missing meaningful alt text")
        if tag == "base":
            self.errors.append("base elements override prefix-safe relative links")
        for name in ("href", "src", "poster", "data"):
            if name in attrs and (name != "data" or tag == "object"):
                self.references.append((tag, name, attrs[name], self.getpos()[0]))
        if "srcset" in attrs:
            self.errors.append("srcset is unsupported; use a single local image source")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)

    def problems(self):
        yield from self.errors
        if self.h1_count != 1:
            yield f"expected one h1; found {self.h1_count}"
        if not self.has_language:
            yield "missing html lang"
        if not self.has_viewport:
            yield "missing viewport meta"
        if not self.has_description:
            yield "missing description meta"
        if not "".join(self.title).strip():
            yield "missing page title"
        for identifier, count in self.ids.items():
            if count > 1:
                yield f"duplicate ID {identifier!r}"


def https(parts):
    return parts.scheme == "https" and parts.hostname and parts.username is None


class HTTPSRedirects(HTTPRedirectHandler):
    max_redirections = 5
    max_repeats = 1

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not https(urlsplit(newurl)):
            raise URLError(f"unsafe redirect to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_external(url):
    request = Request(url, headers={"User-Agent": "RSI-portfolio-link-check/1.0"})
    try:
        with build_opener(HTTPSRedirects()).open(request, timeout=8) as response:
            final = urlsplit(response.geturl())
            auth_segment = {"login", "signin", "sign-in", "sign_in", "sso", "oauth", "authorize"}
            if set(unquote(final.path).lower().split("/")) & auth_segment:
                return f"{url}: sign-in destination {response.geturl()}"
            if not 200 <= response.status < 300:
                return f"{url}: HTTP {response.status}"
    except (OSError, ValueError) as error:
        return f"{url}: {error}"
    return None


def svg_problem(path):
    try:
        svg = ElementTree.parse(path).getroot()
        if svg.tag != "{http://www.w3.org/2000/svg}svg":
            return "missing SVG root element"
        for dimension in ("width", "height"):
            if not re.fullmatch(r"(?:[1-9]\d*)(?:px)?", svg.get(dimension, "")):
                return f"missing or invalid SVG {dimension}"
        box = [float(part) for part in re.split(r"[,\s]+", svg.get("viewBox", "").strip())]
        if len(box) != 4 or not all(map(isfinite, box)) or min(box[2:]) <= 0:
            return "invalid SVG viewBox"
        for node in svg.iter():
            if node.tag.rsplit("}", 1)[-1] in {"script", "foreignObject"}:
                return "SVG contains active content"
            if any(key.rsplit("}", 1)[-1] == "href" and not value.startswith("#")
                   for key, value in node.attrib.items()):
                return "SVG embeds a nonlocal reference"
    except (OSError, ElementTree.ParseError, ValueError) as error:
        return f"invalid SVG: {error}"
    return None


def check(root, external):
    errors = []
    home = root / "index.html"
    project_dir = root / "projects"
    directories = {path for path in project_dir.iterdir() if path.is_dir()} if project_dir.is_dir() else set()
    projects = {directory / "index.html" for directory in directories}
    expected = projects | {home}
    actual = set(root.rglob("*.html"))
    if not projects:
        errors.append("projects/: no project page directories")
    for path in sorted(expected - actual):
        errors.append(f"{path.relative_to(root)}: expected index page missing")
    for path in sorted(actual - expected):
        errors.append(f"{path.relative_to(root)}: unexpected HTML page")

    documents = {}
    for path in sorted(expected & actual):
        if not path.resolve().is_relative_to(root):
            errors.append(f"{path.relative_to(root)}: document escapes site")
            continue
        try:
            documents[path] = Document(path)
        except (OSError, UnicodeError) as error:
            errors.append(f"{path.relative_to(root)}: {error}")

    assets = set()
    public = set()
    from_home = Counter()
    for path, document in documents.items():
        label = path.relative_to(root)
        errors.extend(f"{label}: {error}" for error in document.problems())
        for tag, attr, ref, line in document.references:
            location = f"{label}:{line}"
            try:
                ref = ref.strip()
                if not ref or ref.startswith("/"):
                    raise ValueError("empty or root-relative link")
                parts = urlsplit(ref)
                if parts.scheme or parts.netloc:
                    if not https(parts):
                        raise ValueError("external links must use HTTPS without credentials")
                    if (tag, attr) != ("a", "href"):
                        raise ValueError("remote embedded resource")
                    public.add(urlunsplit(parts._replace(fragment="")))
                    continue
                local_path = unquote(parts.path)
                if local_path.startswith("/"):
                    raise ValueError("root-relative link")
                if "\\" in local_path or "\0" in local_path:
                    raise ValueError("invalid path character")
                target = (path.parent / local_path).resolve() if local_path else path
                if not target.is_relative_to(root):
                    raise ValueError("path escapes site")
                if target.is_dir():
                    target = (target / "index.html").resolve()
                if not target.is_relative_to(root):
                    raise ValueError("directory index escapes site")
                if not target.is_file():
                    raise ValueError("missing target")
                if target.suffix == ".html":
                    if target not in documents:
                        raise ValueError("target is not a valid site document")
                    if parts.fragment and unquote(parts.fragment) not in documents[target].ids:
                        raise ValueError("unknown fragment ID")
                    if path == home and target in projects and (tag, attr) == ("a", "href"):
                        from_home[target] += 1
                else:
                    if parts.fragment:
                        raise ValueError("fragments are supported only in HTML documents")
                    assets.add(target)
            except (OSError, RuntimeError, ValueError) as error:
                errors.append(f"{location}: {ref!r}: {error}")

    for path in sorted(projects):
        if from_home[path] != 1:
            errors.append(f"{path.relative_to(root)}: must be linked exactly once from the homepage")
    for path in sorted(assets):
        if path.suffix == ".svg" and (problem := svg_problem(path)):
            errors.append(f"{path.relative_to(root)}: {problem}")
    if external and not errors:
        with ThreadPoolExecutor(max_workers=8) as executor:
            errors.extend(error for error in executor.map(check_external, sorted(public)) if error)
    return errors, len(documents), len(assets), len(public)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("--external", action="store_true", help="make unauthenticated HTTPS GETs")
    args = parser.parse_args()
    if not args.site.is_dir():
        parser.error(f"not a site directory: {args.site}")
    errors, pages, assets, public = check(args.site.resolve(), args.external)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    suffix = f", {public} anonymous external URLs" if args.external else ""
    print(f"Checked {pages} pages and {assets} local assets{suffix}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
