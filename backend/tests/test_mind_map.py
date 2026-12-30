"""Batch 4, runner-up 3: mind-map generation.

``POST /api/generate/mind-map`` follows the other generators: the
LLM returns a strict JSON tree which is validated defensively
(depth and per-node child caps truncate, malformed nodes drop —
never a 500), and with no LLM or unparseable output the labelled
``extractive_scaffold`` tree is built from the chunks' section
headings / opening sentences instead. The result is cached in the
generation cache like its siblings, ownership (Gap 5) 404s another
user's workspace, and a stored map shows up in the study-pack
export as a nested bullet tree.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_USER_ID

from app.main import app
from app.repositories import get_repository, reset_repository
from app.routers.generate import (MIND_MAP_MAX_CHILDREN,
                                  MIND_MAP_MAX_DEPTH,
                                  _clean_mind_map_node)
from app.services import auth, llm

client = TestClient(app)

USER_A = "11111111-1111-1111-1111-111111111111"
USER_B = "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def fresh_repo():
    reset_repository()
    yield
    app.dependency_overrides.pop(auth.current_user_id, None)
    reset_repository()


def _workspace_with_doc(sections=("Stack basics",)):
    """One document whose chunks carry the given section headings."""
    repo = get_repository()
    ws = repo.create_workspace("Mind Map Test", "isolated", owner_id=TEST_USER_ID)
    chunks = []
    for i, section in enumerate(sections):
        chunks.append({
            "page": 1, "index": i, "section": section, "embedding": None,
            "text": (f"{section} explained in full. A stack is a LIFO "
                     "structure where push adds an item to the top and "
                     "pop removes the top item again."),
        })
    doc = repo.create_document(ws["id"], "stacks.pdf", 1, chunks)
    return repo, ws, doc


def _mock_llm(monkeypatch, reply):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(llm, "generate_text", lambda prompt, **kwargs: reply)


GOOD_TREE = ('{"title": "Stacks", "children": ['
             '{"title": "LIFO order", "children": ['
             '{"title": "Push adds to the top"}, '
             '{"title": "Pop removes the top"}]}, '
             '{"title": "Stack basics"}]}')


# -- LLM path ------------------------------------------------------------------

def test_llm_mind_map_round_trip(monkeypatch):
    _mock_llm(monkeypatch, GOOD_TREE)
    _repo, ws, _doc = _workspace_with_doc()
    r = client.post("/api/generate/mind-map", json={"workspace_id": ws["id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "llm"
    assert body["cached"] is False
    assert body["sources"] == [1]
    tree = body["mind_map"]
    assert tree["title"] == "Stacks"
    assert [c["title"] for c in tree["children"]] == ["LIFO order",
                                                      "Stack basics"]
    assert tree["children"][0]["children"][1]["title"] == "Pop removes the top"


def _deep_wide_tree():
    chain = {"title": "leaf"}
    for level in range(6):  # 6 levels of chain: past the depth cap
        chain = {"title": f"level {level}", "children": [chain]}
    # Root is too wide (10 children) and its first child is too deep.
    return {"title": "root",
            "children": [chain] + [{"title": f"child {i}"}
                                   for i in range(9)]}


def test_caps_truncate_an_over_deep_over_wide_response():
    cleaned = _clean_mind_map_node(_deep_wide_tree())
    assert len(cleaned["children"]) == MIND_MAP_MAX_CHILDREN

    def depth(node):
        kids = node.get("children") or []
        return 0 if not kids else 1 + max(depth(k) for k in kids)

    assert depth(cleaned) == MIND_MAP_MAX_DEPTH


def test_malformed_nodes_are_dropped_not_fatal():
    messy = {"title": "Root", "children": [
        {"title": "Good"},
        {"no_title": True},
        "just a string",
        {"title": "   "},
        {"title": "Also good", "children": "not a list"},
        {"title": 42},
    ]}
    cleaned = _clean_mind_map_node(messy)
    assert [c["title"] for c in cleaned["children"]] == ["Good", "Also good"]
    assert "children" not in cleaned["children"][1]
    assert _clean_mind_map_node({"children": []}) is None
    assert _clean_mind_map_node([{"title": "x"}]) is None
    assert _clean_mind_map_node(None) is None


def test_invalid_json_falls_back_to_labelled_scaffold(monkeypatch):
    _mock_llm(monkeypatch, "Sorry, I cannot do that.")
    _repo, ws, _doc = _workspace_with_doc()
    r = client.post("/api/generate/mind-map", json={"workspace_id": ws["id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "extractive_scaffold"
    assert body["mind_map"]["title"] == "Mind Map Test"


# -- scaffold path ---------------------------------------------------------------

def test_no_llm_scaffold_uses_sections_and_workspace_title(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    _repo, ws, _doc = _workspace_with_doc(
        sections=("Stack basics", "Stack operations"))
    r = client.post("/api/generate/mind-map", json={"workspace_id": ws["id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "extractive_scaffold"
    tree = body["mind_map"]
    assert tree["title"] == "Mind Map Test"
    assert [c["title"] for c in tree["children"]] == [
        "Stack basics", "Stack operations"]
    # Each section carries leaf phrases copied from its own chunks.
    assert tree["children"][0]["children"]


def test_scaffold_for_one_document_uses_its_filename(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    _repo, ws, doc = _workspace_with_doc()
    r = client.post("/api/generate/mind-map",
                    json={"workspace_id": ws["id"], "document_id": doc["id"]})
    assert r.status_code == 200
    assert r.json()["mind_map"]["title"] == "stacks.pdf"


def test_mind_map_empty_workspace_is_an_honest_400():
    repo = get_repository()
    ws = repo.create_workspace("Empty", "nothing uploaded", owner_id=TEST_USER_ID)
    r = client.post("/api/generate/mind-map", json={"workspace_id": ws["id"]})
    assert r.status_code == 400
    assert "No material uploaded" in r.json()["detail"]


# -- cache + ownership -----------------------------------------------------------

def test_mind_map_is_cached_like_its_siblings(monkeypatch):
    calls = {"n": 0}

    def counting_generate(prompt, **kwargs):
        calls["n"] += 1
        return GOOD_TREE

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(llm, "generate_text", counting_generate)
    _repo, ws, _doc = _workspace_with_doc()

    first = client.post("/api/generate/mind-map",
                        json={"workspace_id": ws["id"]}).json()
    second = client.post("/api/generate/mind-map",
                         json={"workspace_id": ws["id"]}).json()
    assert first["cached"] is False
    assert second["cached"] is True
    assert second["mind_map"] == first["mind_map"]
    assert calls["n"] == 1

    third = client.post("/api/generate/mind-map",
                        json={"workspace_id": ws["id"], "force": True}).json()
    assert third["cached"] is False
    assert calls["n"] == 2


def test_mind_map_respects_workspace_ownership():
    repo = get_repository()
    ws = repo.create_workspace("Someone Elses", "owned",
                               owner_id=USER_B)
    repo.create_document(ws["id"], "theirs.pdf", 1, [
        {"page": 1, "index": 0, "text": "Their private material.",
         "embedding": None}])

    app.dependency_overrides[auth.current_user_id] = lambda: USER_A
    r = client.post("/api/generate/mind-map", json={"workspace_id": ws["id"]})
    assert r.status_code == 404

    app.dependency_overrides[auth.current_user_id] = lambda: USER_B
    r = client.post("/api/generate/mind-map", json={"workspace_id": ws["id"]})
    assert r.status_code == 200


# -- study-pack export -----------------------------------------------------------

def test_study_pack_includes_a_stored_mind_map():
    repo = get_repository()
    ws = repo.create_workspace("Export Test", "isolated", owner_id=TEST_USER_ID)
    repo.create_document(ws["id"], "stacks.pdf", 1, [
        {"page": 1, "index": 0, "text": "A stack is LIFO.",
         "embedding": None}])
    repo.save_generated(ws["id"], None, "mind_map", 5, {
        "mind_map": {"title": "Stacks", "children": [
            {"title": "LIFO order", "children": [
                {"title": "Push adds to the top"}]},
            {"title": "Stack basics"}]},
        "mode": "llm", "sources": [1]}, owner_id=TEST_USER_ID)

    r = client.get(f"/api/export/study-pack?workspace_id={ws['id']}")
    assert r.status_code == 200
    body = r.text
    assert "## Mind map" in body
    assert "- Stacks" in body
    assert "  - LIFO order" in body
    assert "    - Push adds to the top" in body
    assert "  - Stack basics" in body


def test_study_pack_omits_mind_map_when_none_stored():
    repo = get_repository()
    ws = repo.create_workspace("No Map", "isolated", owner_id=TEST_USER_ID)
    repo.create_document(ws["id"], "stacks.pdf", 1, [
        {"page": 1, "index": 0, "text": "A stack is LIFO.",
         "embedding": None}])
    r = client.get(f"/api/export/study-pack?workspace_id={ws['id']}")
    assert r.status_code == 200
    assert "## Mind map" not in r.text
