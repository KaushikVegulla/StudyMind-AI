"""Ingest a web page or a YouTube video as a citable document.

Gap 1 (Batch 4): a student pastes a URL into a workspace and gets a
normal document back — the same ``pages`` shape the PDF parser
produces (``[{"page": n, "text": ...}, ...]``), so the existing
chunk / embed / store pipeline and its citations work unchanged.
For web pages ``page`` is a sequential text segment; for YouTube it
is a transcript segment (about a minute of captions each), which is
the page-equivalent a citation can name. The document filename
carries ``"<title> (<source URL>)"`` so citations name the source.

Safety (mirrors the defensive style used elsewhere in this project
and in MailShield's URL analysis):

- http/https only; URLs with embedded credentials are rejected.
- Every host — the original and every redirect target — is resolved
  and rejected when *any* resolved address is not globally routable
  (private, loopback, link-local, reserved, multicast). This blocks
  the classic SSRF targets, including cloud metadata endpoints.
  Known limit: the check resolves, then the HTTP client resolves
  again, so a hostile DNS server could in theory rebind between the
  two lookups (TOCTOU); pinning the connection to the checked address
  is a larger change than this gap takes on.
- Redirects are followed manually, at most ``MAX_REDIRECTS``, and
  each hop is re-validated. Timeout and a response-size cap bound
  every fetch; only HTML / plain-text responses are accepted.

YouTube transcripts come from ``youtube-transcript-api`` (verified
on PyPI 2026-12-04: version 1.2.6, maintained, depends only on
requests + defusedxml). A video with no captions raises an honest
error — content is never invented to fill the gap.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlparse

MAX_REDIRECTS = 5
TIMEOUT_SECONDS = 10.0
MIN_TEXT_CHARS = 20
_TRANSCRIPT_PAGE_SECONDS = 60.0
_TRANSCRIPT_PAGE_CHARS = 1200

_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com",
                  "music.youtube.com", "youtu.be", "www.youtu.be"}
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


class LinkIngestError(ValueError):
    """A URL cannot be ingested; the message is safe to show the user."""


def _max_bytes() -> int:
    try:
        return int(os.getenv("LINK_MAX_BYTES") or 2_000_000)
    except ValueError:
        return 2_000_000


# -- SSRF guard -----------------------------------------------------------

def _default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    return sorted({info[4][0] for info in infos})


def validate_public_url(url: str, resolver=None) -> object:
    """Parse *url* and prove every resolved address is public.

    Returns the parsed URL. Raises LinkIngestError otherwise."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise LinkIngestError("Only http:// and https:// links are supported")
    if not parsed.hostname:
        raise LinkIngestError("This link has no host name")
    if parsed.username or parsed.password:
        raise LinkIngestError("Links with embedded credentials are not allowed")
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    resolve = resolver if resolver is not None else _default_resolver
    try:
        addresses = resolve(host, port)
    except OSError as exc:
        raise LinkIngestError(f"Could not resolve the host {host}") from exc
    if not addresses:
        raise LinkIngestError(f"Could not resolve the host {host}")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if not ip.is_global:
            raise LinkIngestError(
                "This link points to a private or local address, "
                "which cannot be fetched")
    return parsed


# -- fetching ---------------------------------------------------------------

def _default_http_get(url: str):
    """One GET with no redirect following; body read is size-capped."""
    import httpx

    cap = _max_bytes()
    with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
        with client.stream("GET", url, headers={
                "User-Agent": "StudyMind/0.2 link-ingest"}) as response:
            body = b""
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > cap:
                    break
            return _Response(response.status_code,
                             dict(response.headers), body)


class _Response:
    def __init__(self, status_code: int, headers: dict, content: bytes):
        self.status_code = status_code
        self.headers = {str(k).lower(): v for k, v in headers.items()}
        self.content = content


def fetch_public(url: str, http_get=None, resolver=None) -> tuple[str, str, bytes]:
    """Fetch *url* following bounded, re-validated redirects.

    Returns (final_url, content_type, body)."""
    getter = http_get if http_get is not None else _default_http_get
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        validate_public_url(current, resolver=resolver)
        try:
            response = getter(current)
        except LinkIngestError:
            raise
        except Exception as exc:
            raise LinkIngestError(f"Could not fetch this link: {exc}") from exc
        status = response.status_code
        headers = {str(k).lower(): v for k, v in response.headers.items()}
        if status in (301, 302, 303, 307, 308):
            location = headers.get("location")
            if not location:
                raise LinkIngestError("The link redirected without a destination")
            current = urljoin(current, location)
            continue
        if status != 200:
            raise LinkIngestError(f"The link returned HTTP {status}")
        body = response.content or b""
        if len(body) > _max_bytes():
            raise LinkIngestError("The page is too large to ingest")
        return current, headers.get("content-type", ""), body
    raise LinkIngestError("The link redirected too many times")


# -- readable-text extraction (stdlib only) ---------------------------------

_SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "nav",
              "header", "footer", "aside", "form", "button", "select",
              "textarea", "iframe", "input"}
# HTML void elements have no end tag, so they must never change the
# skip depth: a bare <input> (e.g. a checkbox mobile-nav toggle at the
# top of a page body) would otherwise leave the parser skipping
# everything that follows it. Of the skip tags only <input> is void,
# but the guard covers the general void-element case.
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img",
              "input", "link", "meta", "param", "source", "track",
              "wbr"}
_BLOCK_TAGS = {"p", "div", "section", "article", "main", "li", "ul",
               "ol", "tr", "blockquote", "pre", "table",
               "h1", "h2", "h3", "h4", "h5", "h6", "br"}


class _ReadableTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.parts: list[str] = []
        self._skip_depth = 0
        self._in_title = False
        self._title_done = False

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            if tag not in _VOID_TAGS:
                self._skip_depth += 1
        elif tag == "title":
            # Only the document's first (head) title counts. Later
            # <title> elements — notably inside inline SVGs — must
            # not pollute it, and a title inside skipped content
            # (e.g. an <svg>) is not the page title at all.
            if not self._skip_depth and not self._title_done:
                self._in_title = True
        elif tag in _BLOCK_TAGS and not self._skip_depth:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and tag not in _VOID_TAGS and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "title" and self._in_title:
            self._in_title = False
            self._title_done = True
        elif tag in _BLOCK_TAGS and not self._skip_depth:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip_depth:
            self.parts.append(data)


def extract_readable(body: bytes, content_type: str) -> tuple[str, str]:
    """Return (title, readable text) from an HTML or plain-text body."""
    text_body = body.decode("utf-8", errors="replace")
    if "html" not in content_type and "<html" not in text_body[:512].lower():
        lines = [ln.strip() for ln in text_body.splitlines() if ln.strip()]
        return (lines[0][:120] if lines else ""), "\n".join(lines)
    parser = _ReadableTextParser()
    parser.feed(text_body)
    lines = [ln.strip() for ln in "".join(parser.parts).splitlines()]
    paragraphs = [ln for ln in lines if ln]
    return parser.title.strip(), "\n".join(paragraphs)


def _pages_from_text(text: str) -> list[dict]:
    """Split readable text into sequential segments the chunker can
    treat like pages (citations name the segment number)."""
    paragraphs = [p for p in text.split("\n") if p.strip()]
    pages: list[dict] = []
    current = ""
    for paragraph in paragraphs:
        candidate = f"{current}\n{paragraph}".strip() if current else paragraph
        if len(candidate) <= 3000 or not current:
            current = candidate
        else:
            pages.append({"page": len(pages) + 1, "text": current})
            current = paragraph
    if current:
        pages.append({"page": len(pages) + 1, "text": current})
    return pages


# -- YouTube ------------------------------------------------------------------

def youtube_video_id(url: str) -> str | None:
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if host not in _YOUTUBE_HOSTS:
        return None
    if host.endswith("youtu.be"):
        candidate = parsed.path.lstrip("/").split("/")[0]
    elif parsed.path == "/watch":
        from urllib.parse import parse_qs
        candidate = (parse_qs(parsed.query).get("v") or [""])[0]
    else:
        parts = [p for p in parsed.path.split("/") if p]
        candidate = parts[1] if len(parts) > 1 and parts[0] in (
            "shorts", "embed", "live") else ""
    return candidate if _VIDEO_ID.match(candidate) else None


def _default_transcript_snippets(video_id: str) -> list[dict]:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        from youtube_transcript_api._errors import (
            NoTranscriptFound, TranscriptsDisabled, VideoUnavailable)
    except ImportError as exc:  # pragma: no cover
        raise LinkIngestError(
            "YouTube transcript support is not installed on the server") from exc
    try:
        fetched = YouTubeTranscriptApi().fetch(video_id)
    except (NoTranscriptFound, TranscriptsDisabled) as exc:
        raise LinkIngestError(
            "This video has no transcript or captions available, "
            "so there is nothing to ingest") from exc
    except VideoUnavailable as exc:
        raise LinkIngestError("This video is unavailable") from exc
    except Exception as exc:
        # Never leak the library's raw exception text to the user: it
        # is a long multi-line dump with URLs and instructions (the
        # usual cause is YouTube blocking transcript requests from a
        # cloud IP). Map it to a short, honest message instead.
        raise LinkIngestError(
            "Could not retrieve this video's transcript. YouTube may "
            "be blocking transcript requests from the server's cloud "
            "IP — please try again later or use a different video."
        ) from exc
    return [{"text": s.text, "start": float(s.start)}
            for s in fetched if (s.text or "").strip()]


def _transcript_pages(snippets: list[dict]) -> list[dict]:
    """Group caption snippets into ~1-minute segments (the citation's
    page-equivalent), each headed with its start timestamp."""
    pages: list[dict] = []
    current: list[str] = []
    segment_start: float | None = None
    for snippet in snippets:
        start = float(snippet.get("start") or 0)
        if segment_start is None:
            segment_start = start
        text_so_far = " ".join(current)
        if current and (start - segment_start >= _TRANSCRIPT_PAGE_SECONDS
                        or len(text_so_far) >= _TRANSCRIPT_PAGE_CHARS):
            pages.append({"page": len(pages) + 1,
                          "text": f"[{int(segment_start // 60)}:"
                                  f"{int(segment_start % 60):02d}] {text_so_far}"})
            current, segment_start = [], start
        current.append(" ".join(str(snippet.get("text") or "").split()))
    if current:
        start = segment_start or 0
        pages.append({"page": len(pages) + 1,
                      "text": f"[{int(start // 60)}:{int(start % 60):02d}] "
                              + " ".join(current)})
    return pages


def _youtube_title(url: str, http_get=None, resolver=None) -> str | None:
    """Best-effort video title via YouTube's oEmbed endpoint, through
    the same SSRF-guarded fetch. Any failure just means no title."""
    try:
        endpoint = ("https://www.youtube.com/oembed?format=json&url="
                    + quote(url, safe=""))
        _, _, body = fetch_public(endpoint, http_get=http_get,
                                  resolver=resolver)
        title = json.loads(body.decode("utf-8", errors="replace")).get("title")
        return str(title).strip() or None
    except Exception:
        return None


# -- entry point ---------------------------------------------------------------

def ingest_url(url: str, http_get=None, resolver=None,
               transcript_fetcher=None) -> dict:
    """Return {"title", "source_url", "pages", "extractor"} for *url*.

    Raises LinkIngestError with a user-safe message on any failure."""
    url = (url or "").strip()
    if not url:
        raise LinkIngestError("Paste a link first")
    video_id = youtube_video_id(url)
    if video_id:
        validate_public_url(url, resolver=resolver)
        fetcher = (transcript_fetcher if transcript_fetcher is not None
                   else _default_transcript_snippets)
        snippets = fetcher(video_id)
        if not snippets:
            raise LinkIngestError(
                "This video has no transcript or captions available, "
                "so there is nothing to ingest")
        pages = _transcript_pages(snippets)
        title = _youtube_title(url, http_get=http_get, resolver=resolver) \
            or f"YouTube video {video_id}"
        return {"title": title, "source_url": url, "pages": pages,
                "extractor": "youtube_transcript"}
    final_url, content_type, body = fetch_public(
        url, http_get=http_get, resolver=resolver)
    media_type = content_type.split(";")[0].strip().lower()
    if media_type not in ("text/html", "application/xhtml+xml",
                          "text/plain", ""):
        raise LinkIngestError(
            f"Only web pages and YouTube links can be ingested "
            f"(this link returned {media_type or 'unknown content'})")
    title, text = extract_readable(body, media_type)
    if len(text.strip()) < MIN_TEXT_CHARS:
        raise LinkIngestError(
            "Could not extract readable text from this page")
    if youtube_video_id(final_url):
        raise LinkIngestError(
            "This link redirects to YouTube; paste the video link directly")
    return {"title": title or final_url, "source_url": final_url,
            "pages": _pages_from_text(text), "extractor": "web_link"}
