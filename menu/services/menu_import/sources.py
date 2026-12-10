"""Every way a menu can arrive, turned into what the AI reads.

- photos: as uploaded (see service.read)
- pdf:    each page rendered to an image, then read like photos
- excel:  the sheets as plain rows of text
- text:   pasted text
- link:   the text of the business's own menu page, fetched by the server
- voice:  a recording, turned into text by a speech-to-text provider

Everything here is untrusted content: files are checked by their bytes, not
their names; text is length-limited; a page is only fetched from a public
address on the standard ports, never through a redirect to anywhere else.
"""
from __future__ import annotations

import io
import ipaddress
import re
import socket
import unicodedata
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

MAX_TEXT = 30_000            # characters of text sent to the AI
MAX_SHEETS = 10
MAX_UNZIPPED = 150 * 1024 * 1024  # an .xlsx is a zip: refuse ones that unpack to more
MAX_SHEET_ROWS = 2_000
MAX_SHEET_COLUMNS = 30
PDF_RENDER_LONGEST = 2_200   # px, like the "optimized" photo variant
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
FETCH_TIMEOUT = 10
MIN_PAGE_TEXT = 40           # less than this is a page that needs a browser (scripts) or a login


class SourceError(Exception):
    """A source that cannot be read; ``code`` is shown to the person."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ── Files ────────────────────────────────────────────────────────────────────

def looks_like(source: str, data: bytes) -> bool:
    """Whether the file's own bytes match the kind it was uploaded as."""
    head = data[:16]
    if source == "pdf":
        return data[:1024].lstrip().startswith(b"%PDF-")
    if source == "excel":
        return head.startswith(b"PK\x03\x04")
    if source == "voice":
        return (
            head.startswith(b"\x1aE\xdf\xa3")                 # WebM / Matroska
            or head.startswith(b"OggS")                       # Ogg / Opus
            or head.startswith(b"ID3")                        # MP3 with tags
            or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)  # MP3 / AAC frames
            or head[4:8] == b"ftyp"                           # MP4 / M4A
            or (head.startswith(b"RIFF") and head[8:12] == b"WAVE")
        )
    return False


def pdf_page_count(data: bytes) -> int:
    import pypdfium2 as pdfium

    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise SourceError("bad_file", "This PDF cannot be opened (damaged or password protected).") from exc
    try:
        return len(document)
    finally:
        document.close()


def render_pdf(data: bytes, *, max_pages: int) -> list[bytes]:
    """The first ``max_pages`` pages as JPEG images."""
    import pypdfium2 as pdfium

    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise SourceError("bad_file", "This PDF cannot be opened (damaged or password protected).") from exc
    images = []
    try:
        for index in range(min(len(document), max_pages)):
            page = document[index]
            width, height = page.get_size()
            scale = min(PDF_RENDER_LONGEST / max(width, height, 1), 4)
            picture = page.render(scale=scale).to_pil().convert("RGB")
            buffer = io.BytesIO()
            picture.save(buffer, format="JPEG", quality=85)
            images.append(buffer.getvalue())
            page.close()
    finally:
        document.close()
    return images


def excel_text(data: bytes) -> str:
    """The workbook's non-empty rows as "a | b | c" lines, sheet by sheet."""
    import zipfile

    from openpyxl import load_workbook

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_UNZIPPED:
                raise SourceError("bad_file", "This Excel file is too large.")
    except zipfile.BadZipFile as exc:
        raise SourceError("bad_file", "This Excel file cannot be opened.") from exc
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 — any unreadable workbook is the same answer
        raise SourceError("bad_file", "This Excel file cannot be opened.") from exc
    lines: list[str] = []
    size = 0
    try:
        for sheet in book.worksheets[:MAX_SHEETS]:
            lines.append(f"## {clean_line(sheet.title)}")
            for row in sheet.iter_rows(max_row=MAX_SHEET_ROWS, max_col=MAX_SHEET_COLUMNS, values_only=True):
                cells = [clean_line(c) for c in row]
                while cells and not cells[-1]:
                    cells.pop()
                if not any(cells):
                    continue
                line = " | ".join(cells)
                lines.append(line)
                size += len(line) + 1
                if size > MAX_TEXT:
                    break
            if size > MAX_TEXT:
                break
    finally:
        book.close()
    text = "\n".join(lines)[:MAX_TEXT]
    if not any(not line.startswith("## ") for line in lines):
        raise SourceError("nothing_found", "This Excel file has no rows.")
    return text


# ── Text ─────────────────────────────────────────────────────────────────────

def clean_line(value, limit: int = 500) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = "".join(ch for ch in text if ch in "‌‍" or unicodedata.category(ch)[0] != "C")
    return re.sub(r"\s+", " ", text).strip()[:limit]


def clean_text(value) -> str:
    """Pasted or extracted text: printable, lines kept, at most MAX_TEXT."""
    lines = [clean_line(line, MAX_TEXT) for line in str(value or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:MAX_TEXT]


# ── Web page ─────────────────────────────────────────────────────────────────

def _host_blocked(host: str, blocked: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for domain in blocked or []:
        domain = str(domain).lower().strip().lstrip(".")
        if domain and (host == domain or host.endswith("." + domain)):
            return True
    return False


def check_url(url: str, *, blocked: list[str]) -> str:
    """A link a person typed → the URL to fetch, or SourceError."""
    url = (url or "").strip()
    if len(url) > 2000:
        raise SourceError("link_invalid", "This link is too long.")
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SourceError("link_invalid", "Enter a web address starting with https://")
    if parts.username or parts.password:
        raise SourceError("link_invalid", "Links with a user name or password are not accepted.")
    if parts.port not in (None, 80, 443):
        raise SourceError("link_invalid", "Only links on the standard web ports are accepted.")
    host = parts.hostname
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise SourceError("link_invalid", "Enter the page's web address, not an IP address.")
    if "." not in host:
        raise SourceError("link_invalid", "Enter a full web address.")
    if _host_blocked(host, blocked):
        raise SourceError("link_blocked", "Pages on this site cannot be read. Use your own menu page.")
    return parts.geturl()


def _public_address(host: str, port: int) -> str:
    """One address of ``host`` that is on the public internet (all must be)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SourceError("link_failed", "This site could not be found.") from exc
    addresses = {info[4][0] for info in infos}
    if not addresses:
        raise SourceError("link_failed", "This site could not be found.")
    for address in addresses:
        if not ipaddress.ip_address(address.split("%")[0]).is_global:
            raise SourceError("link_blocked", "This address cannot be read.")
    return sorted(addresses)[0]


def fetch_page(url: str, *, blocked: list[str]) -> tuple[str, str]:
    """(final url, the page's text). Connects to the checked address itself,
    so a name that resolves differently a second time cannot redirect it."""
    import urllib3

    current = check_url(url, blocked=blocked)
    for _ in range(MAX_REDIRECTS + 1):
        parts = urlsplit(current)
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
        address = _public_address(host, port)
        timeout = urllib3.Timeout(connect=FETCH_TIMEOUT, read=FETCH_TIMEOUT)
        if parts.scheme == "https":
            pool = urllib3.HTTPSConnectionPool(address, port, server_hostname=host, assert_hostname=host,
                                               timeout=timeout, retries=False, cert_reqs="CERT_REQUIRED")
        else:
            pool = urllib3.HTTPConnectionPool(address, port, timeout=timeout, retries=False)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        try:
            response = pool.urlopen(
                "GET", path, redirect=False, preload_content=False,
                headers={"Host": host if port in (80, 443) else f"{host}:{port}",
                         "User-Agent": "SamoonMenuReader/1.0 (+menu import)",
                         "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9"},
            )
        except urllib3.exceptions.HTTPError as exc:
            raise SourceError("link_failed", "This page could not be opened.") from exc
        try:
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get("Location") or ""
                if not location:
                    raise SourceError("link_failed", "This page could not be opened.")
                current = check_url(urljoin(current, location), blocked=blocked)
                continue
            if response.status in (401, 402, 403):
                raise SourceError("link_login", "This page needs a login. Use a public page of your menu.")
            if response.status >= 400:
                raise SourceError("link_failed", f"This page could not be opened ({response.status}).")
            content_type = (response.headers.get("Content-Type") or "").lower()
            if not any(t in content_type for t in ("text/html", "application/xhtml", "text/plain")):
                raise SourceError("link_failed", "This link is not a web page.")
            body = response.read(MAX_PAGE_BYTES + 1, decode_content=True)[:MAX_PAGE_BYTES]
        finally:
            response.release_conn()
            pool.close()
        charset = re.search(r"charset=([\w-]+)", content_type)
        try:
            raw = body.decode(charset.group(1) if charset else "utf-8", errors="replace")
        except LookupError:
            raw = body.decode("utf-8", errors="replace")
        text = clean_text(html_text(raw) if "html" in content_type else raw)
        if len(text) < MIN_PAGE_TEXT:
            raise SourceError("link_empty", "No menu text was found on this page. Try pasting the text instead.")
        return current, text
    raise SourceError("link_failed", "This page redirects too many times.")


class _TextParser(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "head", "iframe", "canvas"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table",
             "ul", "ol", "dt", "dd", "header", "footer", "td", "th"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag == "img" and not self.skipping:
            alt = dict(attrs).get("alt")
            if alt:
                self.parts.append(f" {alt} ")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th", "span"):
            self.parts.append(" ")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if not self.skipping:
            self.parts.append(data)


def html_text(html: str) -> str:
    parser = _TextParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 — broken HTML still gives what was parsed
        pass
    body = "".join(parser.parts)
    title = clean_line(parser.title)
    return f"{title}\n{body}" if title else body
