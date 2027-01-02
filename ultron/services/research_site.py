"""Validation helpers for standalone websites generated from research reports."""

from html.parser import HTMLParser
from html import escape
import re


MAX_WEBSITE_LENGTH = 500_000
_SOURCE_LINK = re.compile(
    r"(?m)^\s*[-*]\s+\[(S\d+)\]\((https?://[^)\s]+)\)\s*(?:[—–-]\s*(.*))?$"
)


class _WebsiteParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = set()
        self.end_tags = set()
        self.links = set()
        self.text = []
        self.has_viewport = False
        self.invalid = None
        self.sections = []
        self.ids = set()
        self._section_stack = []
        self._active_heading = None

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        attributes = dict(attrs)
        if attributes.get("id"):
            self.ids.add(attributes["id"])
        href = attributes.get("href", "")
        if href:
            self.links.add(href)
            if not href.startswith(("#", "https://", "http://", "mailto:", "tel:")):
                self.invalid = "The website contains an unsupported link."
        src = attributes.get("src", "")
        if src and not src.startswith("data:image/"):
            self.invalid = "The website must not load remote assets."
        if tag in {"iframe", "object", "embed"}:
            self.invalid = "The website contains an unsupported embedded resource."
        if tag == "form":
            self.invalid = "The standalone website must not contain forms."
        if tag == "script" and "src" in attributes:
            self.invalid = "The website must not load remote scripts."
        if tag == "link" and attributes.get("rel", "").casefold() == "stylesheet":
            self.invalid = "The website must not load remote stylesheets."
        if tag == "meta" and attributes.get("name", "").casefold() == "viewport":
            self.has_viewport = True
        if tag == "meta" and attributes.get("http-equiv", "").casefold() == "refresh":
            self.invalid = "The website must not redirect automatically."
        if tag == "section":
            section = {"id": attributes.get("id", ""), "heading": ""}
            self.sections.append(section)
            self._section_stack.append(section)
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and self._section_stack:
            self._active_heading = self._section_stack[-1]

    def handle_data(self, data):
        self.text.append(data)
        if self._active_heading is not None:
            self._active_heading["heading"] += data

    def handle_endtag(self, tag):
        self.end_tags.add(tag)
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._active_heading = None
        if tag == "section" and self._section_stack:
            self._section_stack.pop()


def _wrap_main_content(website):
    body = re.search(r"<body\b[^>]*>", website, flags=re.IGNORECASE)
    body_end = re.search(r"</body\s*>", website, flags=re.IGNORECASE)
    if not body or not body_end or body_end.start() <= body.end():
        return website

    content_start = body.end()
    body_content = website[body.end():body_end.start()]
    for closing_tag in ("header", "nav"):
        closing = list(re.finditer(rf"</{closing_tag}\s*>", body_content, flags=re.IGNORECASE))
        if closing:
            content_start = max(content_start, body.end() + closing[-1].end())
    footer = re.search(r"<footer\b", body_content, flags=re.IGNORECASE)
    content_end = body.end() + footer.start() if footer else body_end.start()
    if content_start >= content_end:
        return website
    return website[:content_start] + "<main>\n" + website[content_start:content_end] + "\n</main>" + website[content_end:]


def _ensure_section_ids(website):
    index = 0

    def add_id(match):
        nonlocal index
        attributes = match.group(1)
        if re.search(r"\bid\s*=", attributes, flags=re.IGNORECASE):
            return match.group(0)
        index += 1
        return f'<section{attributes} id="research-section-{index}">'

    return re.sub(r"<section\b([^>]*)>", add_id, website, flags=re.IGNORECASE)


def _add_section_navigation(website, sections):
    links = []
    for index, section in enumerate(sections, start=1):
        section_id = section["id"]
        label = " ".join(section["heading"].split()) or f"Section {index}"
        links.append(
            f'<a href="#{escape(section_id, quote=True)}">{escape(label)}</a>'
        )
    navigation = (
        '<nav aria-label="On this page" class="research-site-nav" '
        'style="display:flex;flex-wrap:wrap;gap:1rem;padding:1rem 0">'
        + "".join(links)
        + "</nav>"
    )
    body = re.search(r"<body\b[^>]*>", website, flags=re.IGNORECASE)
    if not body:
        return website
    header = re.search(r"</header\s*>", website[body.end():], flags=re.IGNORECASE)
    position = body.end() + header.end() if header else body.end()
    return website[:position] + navigation + website[position:]


def _ensure_source_attribution(website, report_content):
    sources = _SOURCE_LINK.findall(report_content or "")
    if not sources:
        return website
    parser = _WebsiteParser()
    parser.feed(website)
    parser.close()
    visible_text = "".join(parser.text)
    missing = [
        (source_id, url, (title or "").strip())
        for source_id, url, title in sources
        if f"[{source_id}]" not in visible_text or url not in parser.links
    ]
    if not missing:
        return website

    section_id = "research-verified-sources"
    suffix = 2
    while section_id in parser.ids:
        section_id = f"research-verified-sources-{suffix}"
        suffix += 1
    entries = "".join(
        '<li><a target="_blank" rel="noopener noreferrer" href="'
        + escape(url, quote=True)
        + '">[' + escape(source_id) + "]</a>"
        + (f" — {escape(title)}" if title else "")
        + "</li>"
        for source_id, url, title in missing
    )
    section = (
        f'<section id="{section_id}"><h2>Verified sources</h2>'
        f"<ol>{entries}</ol></section>"
    )
    body = re.search(r"</body\s*>", website, flags=re.IGNORECASE)
    if not body:
        return website
    main = list(re.finditer(r"</main\s*>", website[:body.start()], flags=re.IGNORECASE))
    footer = re.search(r"<footer\b", website, flags=re.IGNORECASE)
    position = main[-1].start() if main else (footer.start() if footer else body.start())
    website = website[:position] + section + website[position:]

    nav = re.search(r"</nav\s*>", website, flags=re.IGNORECASE)
    if nav and f'href="#{section_id}"' not in website[:nav.start()]:
        website = website[:nav.start()] + f'<a href="#{section_id}">Sources</a>' + website[nav.start():]
    return website


_DARK_BASE_CSS = """
:root{color-scheme:dark;--bg:#0f1115;--text:#e7eaf0;--muted:#a7b0c0;--line:#2a3140;--accent:#7cc7ff;}
html,body{background:var(--bg)!important;color:var(--text)!important;}
body{margin:0;font:16px/1.7 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;}
a{color:var(--accent);}
h1,h2,h3,h4{color:#f3f5f8;}
p,li,td,th{color:var(--text);}
small,.muted,figcaption{color:var(--muted);}
hr{border:0;border-top:1px solid var(--line);}
"""

_SPACING_CSS = """
body{margin:0!important;line-height:1.65!important;}
main :is(h1,h2,h3,h4,h5,h6){margin-block:1.35em .55em!important;line-height:1.3!important;}
main :is(p,ul,ol,blockquote,figure,table,pre){margin-block:0 1rem!important;}
main > section + section{margin-block-start:clamp(1rem,3vw,2rem)!important;}
main :is(section,article) > :first-child{margin-block-start:0!important;}
main :is(section,article) > :last-child{margin-block-end:0!important;}
main li + li{margin-block-start:.35em!important;}
"""


def ensure_research_site_spacing(website):
    """Apply a stable vertical rhythm to generated and previously saved sites."""
    if not isinstance(website, str) or re.search(
        r'<style\b[^>]*\bid\s*=\s*(["\'])ultron-research-spacing\1',
        website,
        flags=re.IGNORECASE,
    ):
        return website
    style_tag = '<style id="ultron-research-spacing">' + _SPACING_CSS + "</style>"
    head_close = re.search(r"</head\s*>", website, flags=re.IGNORECASE)
    if head_close:
        return website[:head_close.start()] + style_tag + website[head_close.start():]
    return style_tag + website


def _inject_dark_theme(website):
    """Ensure generated sites have a readable dark baseline (model may omit colors)."""
    if not isinstance(website, str):
        return website
    lower = website.lower()
    # If the model already set an explicit non-white page/body background, don't override it.
    m = re.search(r"\b(?:body|:root|html)\b[^{]{0,120}\{[^}]{0,600}background(?:-color)?\s*:\s*([^;}{]+)", lower)
    if m:
        value = m.group(1).strip()
        # allow override when it's clearly white/light default
        if value not in {'#fff', '#ffffff', 'white', 'rgb(255,255,255)', 'rgb(255, 255, 255)'}:
            return website
    style_tag = '<style id="ultron-dark-base">' + _DARK_BASE_CSS + '</style>'
    if 'id="ultron-dark-base"' in lower:
        return website
    head_close = re.search(r"</head\s*>", website, flags=re.IGNORECASE)
    if head_close:
        return website[:head_close.start()] + style_tag + website[head_close.start():]
    return style_tag + website


def validate_research_website(value, report_content=""):
    """Return a complete standalone HTML document or raise a clear validation error."""
    if not isinstance(value, str):
        raise ValueError("The generated website was not text.")
    website = value.strip()
    website = re.sub(r"^```(?:html)?\s*", "", website, flags=re.IGNORECASE)
    website = re.sub(r"\s*```$", "", website)
    if len(website) > MAX_WEBSITE_LENGTH:
        raise ValueError("The generated website is too large to save.")
    if not re.match(r"<!doctype\s+html\s*>", website, flags=re.IGNORECASE):
        raise ValueError("The generated website is missing its HTML document type.")
    if not re.search(r"</html\s*>\s*$", website, flags=re.IGNORECASE):
        raise ValueError("The generated website is incomplete.")
    website = _inject_dark_theme(website)

    parser = _WebsiteParser()
    parser.feed(website)
    parser.close()
    if parser.invalid:
        raise ValueError(parser.invalid)
    website = _ensure_source_attribution(website, report_content)
    parser = _WebsiteParser()
    parser.feed(website)
    parser.close()
    if "main" not in parser.tags:
        website = _wrap_main_content(website)
        parser = _WebsiteParser()
        parser.feed(website)
        parser.close()
    if "nav" not in parser.tags:
        website = _ensure_section_ids(website)
        parser = _WebsiteParser()
        parser.feed(website)
        parser.close()
        if parser.sections:
            website = _add_section_navigation(website, parser.sections)
            parser = _WebsiteParser()
            parser.feed(website)
            parser.close()
    missing_tags = {"html", "head", "title", "body", "nav", "main", "section"} - parser.tags
    if missing_tags:
        raise ValueError(
            "The generated website is missing required HTML elements: "
            + ", ".join(sorted(missing_tags))
            + "."
        )
    missing_closures = {"head", "body", "html", "nav", "main"} - parser.end_tags
    if missing_closures:
        raise ValueError(
            "The generated website has unclosed HTML elements: "
            + ", ".join(sorted(missing_closures))
            + "."
        )
    if not parser.has_viewport:
        raise ValueError("The generated website is missing responsive viewport settings.")

    return ensure_research_site_spacing(website)
