"""The search routes run against the real qdrant-client, not a mock.

Every other suite here replaces the client with a MagicMock, which accepts any
method name. So when qdrant-client 1.20.0 dropped `QdrantClient.search()`, all
of them stayed green while wiki search answered 500 and memory search returned
nothing. These tests use the installed client in its in-process `:memory:`
mode: same class, same method names, same argument checks, no server.
"""
import ast
import inspect
import io
import json
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams

import main

AGENT = {"X-Auth-Org-Slug": "acme", "X-Auth-User-Id": "u1", "X-Auth-Org-Id": "o1"}

# Three directions, so that ranking is decided by the text and not by a tie.
_AXES = ("backup", "solar", "kitchen")


def _embed(text):
    low = text.lower()
    return [1.0 if word in low else 0.05 for word in _AXES] + [0.1]


def _editor(url, timeout=None):
    """The editor's answers to the two scope lookups a search makes."""
    url = str(getattr(url, "full_url", url))
    if "/api/internal/wiki-spaces" in url:
        body = {"spaces": ["AI"]}
    elif "/api/internal/memory-scope" in url:
        body = {"share_mode": "individual", "scope_user_ids": ["u1"]}
    else:
        raise OSError(f"no such service in this test: {url}")
    return io.BytesIO(json.dumps(body).encode())


@pytest.fixture
def client(monkeypatch, tmp_path):
    q = QdrantClient(":memory:")
    docs = tmp_path / "docs"
    monkeypatch.setattr(main, "qdrant", lambda: q)
    monkeypatch.setattr(main, "DOCS_DIR", docs)
    monkeypatch.setattr(main, "EMBEDDING_STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(main, "_MULTI_TENANT_DOCS", True)
    monkeypatch.setattr(main, "_vector_size", 4)
    monkeypatch.setattr(main, "get_embedding", _embed)
    monkeypatch.setattr(main, "_fetch_hot_tier_hits", lambda *_a, **_k: [])
    monkeypatch.setattr(urllib.request, "urlopen", _editor)

    names = {c.name for c in q.get_collections().collections}
    for coll in (main._wiki_coll("acme"), main._mem_coll("acme")):
        if coll not in names:
            q.create_collection(coll, vectors_config=VectorParams(size=4, distance=Distance.COSINE))

    for rel, text in {
        "acme/index.md": "# Welcome\n\nStart here.\n",
        "acme/AI/backups.md": "# Backups\n\nHow the backup job runs.\n",
        "acme/AI/solar.md": "# Solar\n\nThe solar array.\n",
        "acme/Finance/backup-costs.md": "# Costs\n\nWhat backup storage costs.\n",
    }.items():
        page = docs / rel
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(text, encoding="utf-8")
        assert main.index_file(page, "acme") > 0

    c = TestClient(main.app)
    for content in ("The kitchen light is a dimmer", "The backup window is 02:00"):
        r = c.post("/api/memories", json={"content": content, "tenant_slug": "acme"}, headers=AGENT)
        assert r.status_code == 201, r.text
    return c


def _results(client, route, q):
    r = client.get(route, params={"q": q, "tenant_slug": "acme"}, headers=AGENT)
    assert r.status_code == 200, r.text
    return r.json()["results"]


def test_wiki_search_finds_the_page_for_an_agent(client):
    paths = [h["path"] for h in _results(client, "/api/search", "backup")]
    assert paths[0] == "acme/AI/backups.md"
    assert "acme/Finance/backup-costs.md" not in paths, "a space the caller cannot read"


def test_memory_search_finds_the_memory(client):
    hits = _results(client, "/api/memories/search", "kitchen")
    assert hits and hits[0]["content"] == "The kitchen light is a dimmer"


def test_unified_search_finds_both(client):
    hits = _results(client, "/api/search/unified", "backup")
    assert any(h["source"] == "wiki" and h["path"] == "acme/AI/backups.md" for h in hits)
    assert any(h["source"] == "memory" and "02:00" in h["excerpt"] for h in hits)


def test_every_client_method_the_embedder_calls_exists():
    """A method the installed client no longer has fails here by name, on
    whichever path calls it, not only on the search routes above."""
    tree = ast.parse(Path(inspect.getfile(main)).read_text(encoding="utf-8"))
    called = {
        node.func.attr for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Call)
        and getattr(node.func.value.func, "id", "") == "qdrant"
    }
    assert "query_points" in called, "the scan no longer finds the calls"
    missing = sorted(m for m in called if not hasattr(QdrantClient, m))
    assert not missing, f"qdrant-client has no {missing}"
