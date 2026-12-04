"""Batch 4 Gap 1: YouTube + web-link ingestion.

Everything network-shaped is mocked: the resolver, the HTTP getter
and the transcript fetcher are injected, so the suite never touches
the live network or YouTube.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import link_ingest
from app.services.link_ingest import LinkIngestError

client = TestClient(app)

PUBLIC = "93.184.216.34"
_RESOLUTIONS = {
    "localhost": ["127.0.0.1"],
    "example.com": [PUBLIC],
    "www.youtube.com": [PUBLIC],
    "youtube.com": [PUBLIC],
    "youtu.be": [PUBLIC],
    "internal.example.com": ["10.0.0.5"],
}


def fake_resolver(host, port):
    if host in _RESOLUTIONS:
        return _RESOLUTIONS[host]
    try:
        import ipaddress
        ipaddress.ip_address(host)
        return [host]  # literal IP resolves to itself
    except ValueError:
        return [PUBLIC]


class FakeResponse:
    def __init__(self, status=200, headers=None, content=b""):
        self.status_code = status
        self.headers = headers or {}
        self.content = content


HTML_PAGE = b"""<html><head><title>B-Tree Indexing Notes</title>
<style>body{color:red}</style><script>var tracker = 1;</script></head>
<body><nav>Home Courses Login</nav>
<header>Site banner</header>
<main><h1>B-Tree Indexing</h1>
<p>A B-tree index keeps keys sorted so a database can find a row with
logarithmic search. Each node holds many keys, which keeps the tree
shallow and reduces disk reads.</p>
<p>Balancing is automatic: when a node overflows it splits, and the
tree grows at the root, so every leaf stays at the same depth.</p>
</main><footer>Copyright nobody</footer></body></html>"""


def make_getter(routes):
    def getter(url):
        for prefix, response in routes:
            if url.startswith(prefix):
                return response
        return FakeResponse(404, {"content-type": "text/html"}, b"nope")
    return getter


WEB_ROUTES = [("https://example.com/notes", FakeResponse(
    200, {"content-type": "text/html; charset=utf-8"}, HTML_PAGE))]


def web_getter(url):
    return make_getter(WEB_ROUTES)(url)


# -- SSRF / validation -----------------------------------------------------

@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "ftp://example.com/x",
    "http://127.0.0.1/admin",
    "http://localhost:8000/health",
    "http://[::1]/",
    "http://169.254.169.254/latest/meta-data/",
    "http://internal.example.com/secret",
    "https://user:pass@example.com/notes",
    "https:///no-host",
    "",
])
def test_validate_rejects_unsafe_urls(url):
    with pytest.raises(LinkIngestError):
        link_ingest.validate_public_url(url, resolver=fake_resolver)


def test_validate_accepts_public_url():
    parsed = link_ingest.validate_public_url(
        "https://example.com/notes", resolver=fake_resolver)
    assert parsed.hostname == "example.com"


def test_redirect_to_private_address_is_rejected():
    def getter(url):
        return FakeResponse(302, {"location": "http://169.254.169.254/meta"})
    with pytest.raises(LinkIngestError):
        link_ingest.fetch_public("https://example.com/redir",
                                 http_get=getter, resolver=fake_resolver)


def test_redirect_loop_is_bounded():
    def getter(url):
        return FakeResponse(302, {"location": "https://example.com/loop"})
    with pytest.raises(LinkIngestError, match="redirected too many"):
        link_ingest.fetch_public("https://example.com/loop",
                                 http_get=getter, resolver=fake_resolver)


def test_non_200_and_wrong_content_type_are_errors():
    def getter(url):
        return FakeResponse(500, {"content-type": "text/html"}, b"boom")
    with pytest.raises(LinkIngestError, match="HTTP 500"):
        link_ingest.ingest_url("https://example.com/notes",
                               http_get=getter, resolver=fake_resolver)

    def pdf_getter(url):
        return FakeResponse(200, {"content-type": "application/pdf"},
                            b"%PDF-1.4 fake")
    with pytest.raises(LinkIngestError, match="Only web pages"):
        link_ingest.ingest_url("https://example.com/file.pdf",
                               http_get=pdf_getter, resolver=fake_resolver)


def test_oversized_page_is_rejected(monkeypatch):
    monkeypatch.setenv("LINK_MAX_BYTES", "64")
    with pytest.raises(LinkIngestError, match="too large"):
        link_ingest.ingest_url("https://example.com/notes",
                               http_get=web_getter, resolver=fake_resolver)


# -- web extraction ----------------------------------------------------------

def test_web_page_extracts_readable_text_and_title():
    result = link_ingest.ingest_url("https://example.com/notes",
                                    http_get=web_getter,
                                    resolver=fake_resolver)
    assert result["extractor"] == "web_link"
    assert result["title"] == "B-Tree Indexing Notes"
    text = " ".join(p["text"] for p in result["pages"])
    assert "logarithmic search" in text
    assert "tracker" not in text          # <script> stripped
    assert "Home Courses Login" not in text  # <nav> stripped
    assert "Copyright nobody" not in text    # <footer> stripped


def test_bare_input_void_element_does_not_swallow_page_text():
    # Regression (Gap 1.1): <input> is a void element with no end tag.
    # Pages like docs.python.org open their mobile nav with a bare
    # <input type="checkbox">; counting it in the skip depth made
    # extraction return zero text for the whole page.
    html = (b"<html><head><title>Introduction Notes</title></head>"
            b"<body><input type=\"checkbox\" id=\"mobile-nav\">"
            b"<main><p>Readable paragraph text that must survive a "
            b"bare input element placed before it in the body.</p>"
            b"</main></body></html>")
    title, text = link_ingest.extract_readable(html, "text/html")
    assert title == "Introduction Notes"
    assert "Readable paragraph text" in text


def test_title_ignores_inline_svg_title_elements():
    # Regression (Gap 1.1): inline SVGs carry their own <title>
    # (e.g. MDN's logos); only the document's first/head title counts.
    html = (b"<html><head><title>Advanced JavaScript Objects</title>"
            b"</head><body>"
            b"<svg><title>Logo</title></svg>"
            b"<svg><title>MDN</title></svg>"
            b"<p>Objects in JavaScript are collections of key-value "
            b"pairs used throughout the language.</p>"
            b"</body></html>")
    title, text = link_ingest.extract_readable(html, "text/html")
    assert title == "Advanced JavaScript Objects"
    assert "key-value" in text


def test_page_with_no_readable_text_is_an_honest_error():
    def getter(url):
        return FakeResponse(200, {"content-type": "text/html"},
                            b"<html><body><p>hi</p></body></html>")
    with pytest.raises(LinkIngestError, match="readable text"):
        link_ingest.ingest_url("https://example.com/notes",
                               http_get=getter, resolver=fake_resolver)


# -- YouTube -------------------------------------------------------------------

SNIPPETS = [
    {"text": "A hash index uses a hash function to map keys to buckets.",
     "start": 0.0},
    {"text": "Collisions happen when two keys hash to the same bucket.",
     "start": 30.0},
    {"text": "Chaining stores colliding keys in a linked list per bucket.",
     "start": 75.0},
]


def fake_transcripts(video_id):
    assert video_id == "dQw4w9WgXcQ"
    return SNIPPETS


def test_youtube_transcript_becomes_segmented_pages():
    result = link_ingest.ingest_url(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        http_get=lambda url: FakeResponse(404, {}, b""),
        resolver=fake_resolver, transcript_fetcher=fake_transcripts)
    assert result["extractor"] == "youtube_transcript"
    assert len(result["pages"]) == 2  # split at the ~60s boundary
    text = " ".join(p["text"] for p in result["pages"])
    assert "hash function" in text and "Chaining" in text


def test_youtube_title_from_oembed_when_available():
    def getter(url):
        if "oembed" in url:
            return FakeResponse(200, {"content-type": "application/json"},
                                b'{"title": "Hashing Explained"}')
        return FakeResponse(404, {}, b"")
    result = link_ingest.ingest_url(
        "https://youtu.be/dQw4w9WgXcQ", http_get=getter,
        resolver=fake_resolver, transcript_fetcher=fake_transcripts)
    assert result["title"] == "Hashing Explained"


def test_youtube_without_transcript_is_an_honest_error():
    def no_transcript(video_id):
        raise LinkIngestError("This video has no transcript or captions "
                              "available, so there is nothing to ingest")
    with pytest.raises(LinkIngestError, match="no transcript"):
        link_ingest.ingest_url(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            http_get=lambda url: FakeResponse(404, {}, b""),
            resolver=fake_resolver, transcript_fetcher=no_transcript)


def test_youtube_transcript_failure_is_a_short_clean_error(monkeypatch):
    # Regression (Gap 1.1): when youtube-transcript-api raises (e.g.
    # an IP block), its raw exception is a long multi-line dump with
    # URLs/instructions — the user must get a short, clean message.
    import youtube_transcript_api

    raw = ("RAW_LIBRARY_DUMP: transcript request blocked\n"
           "See https://example.invalid/some/very/long/instructions\n"
           + "extra library detail line\n" * 20)

    class BlockedApi:
        def fetch(self, video_id):
            raise RuntimeError(raw)

    monkeypatch.setattr(youtube_transcript_api,
                        "YouTubeTranscriptApi", BlockedApi)
    with pytest.raises(LinkIngestError) as excinfo:
        link_ingest._default_transcript_snippets("dQw4w9WgXcQ")
    message = str(excinfo.value)
    assert "RAW_LIBRARY_DUMP" not in message
    assert "example.invalid" not in message
    assert "\n" not in message
    assert len(message) < 250
    assert "transcript" in message.lower()


def test_youtube_video_id_parsing():
    assert link_ingest.youtube_video_id(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=4") == "dQw4w9WgXcQ"
    assert link_ingest.youtube_video_id(
        "https://youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert link_ingest.youtube_video_id("https://example.com/notes") is None


# -- API end-to-end --------------------------------------------------------------

def _workspace():
    r = client.post("/api/workspaces",
                    json={"name": "Link Test Subject", "description": ""})
    assert r.status_code == 201
    return r.json()["id"]


def _patch_network(monkeypatch, getter=web_getter, transcripts=None):
    monkeypatch.setattr(link_ingest, "_default_http_get", getter)
    monkeypatch.setattr(link_ingest, "_default_resolver", fake_resolver)
    if transcripts is not None:
        monkeypatch.setattr(link_ingest, "_default_transcript_snippets",
                            transcripts)


def test_api_add_web_link_then_cited_answer(monkeypatch):
    _patch_network(monkeypatch)
    ws = _workspace()
    r = client.post("/api/documents/from-link",
                    json={"workspace_id": ws,
                          "url": "https://example.com/notes"})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["extractor"] == "web_link"
    assert doc["chunk_count"] > 0
    assert doc["filename"].startswith("B-Tree Indexing Notes (https://")

    r = client.post("/api/chat/ask",
                    json={"question": "Why does a B-tree index keep "
                                      "search logarithmic?",
                          "workspace_id": ws})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] in ("extractive_scaffold", "llm")
    assert body["citations"], "expected a citation to the link source"
    assert body["citations"][0]["document"] == doc["filename"]


def test_api_add_youtube_link_then_cited_answer(monkeypatch):
    _patch_network(monkeypatch,
                   getter=lambda url: FakeResponse(404, {}, b""),
                   transcripts=fake_transcripts)
    ws = _workspace()
    r = client.post("/api/documents/from-link",
                    json={"workspace_id": ws,
                          "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["extractor"] == "youtube_transcript"
    assert doc["chunk_count"] > 0

    r = client.post("/api/chat/ask",
                    json={"question": "What does a hash index use to map "
                                      "keys to buckets?",
                          "workspace_id": ws})
    assert r.status_code == 200
    assert r.json()["citations"][0]["document"] == doc["filename"]


def test_api_rejects_private_url_and_unknown_workspace(monkeypatch):
    _patch_network(monkeypatch)
    ws = _workspace()
    r = client.post("/api/documents/from-link",
                    json={"workspace_id": ws,
                          "url": "http://127.0.0.1/admin"})
    assert r.status_code == 400
    r = client.post("/api/documents/from-link",
                    json={"workspace_id": "ws_missing",
                          "url": "https://example.com/notes"})
    assert r.status_code == 404


def test_api_youtube_without_transcript_returns_400(monkeypatch):
    def no_transcript(video_id):
        raise LinkIngestError("This video has no transcript or captions "
                              "available, so there is nothing to ingest")
    _patch_network(monkeypatch,
                   getter=lambda url: FakeResponse(404, {}, b""),
                   transcripts=no_transcript)
    ws = _workspace()
    r = client.post("/api/documents/from-link",
                    json={"workspace_id": ws,
                          "url": "https://youtu.be/dQw4w9WgXcQ"})
    assert r.status_code == 400
    assert "no transcript" in r.json()["detail"]
