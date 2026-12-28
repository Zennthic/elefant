"""Memories follow the embedding model even when the vector size stays the same.

`reembed_memories` used to pick collections by vector size alone. Moving from
one 768-dimension model to another therefore reported "nothing to do" and left
every memory on the old model's vectors, which Qdrant compares with the new
model's queries without any error. These tests run it against an in-memory
Qdrant.
"""
import uuid

import pytest
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

COLL = "acme_memories"
OLD, NEW = [1.0, 0.0], [0.0, 1.0]


@pytest.fixture
def env(monkeypatch, tmp_path):
    import main

    client = QdrantClient(":memory:")
    monkeypatch.setattr(main, "qdrant", lambda: client)
    monkeypatch.setattr(main, "EMBEDDING_STATE_FILE", tmp_path / "embedding_state.json")
    monkeypatch.setattr(main, "_embed_cfg", {"provider": "custom", "model": "model-b"})
    monkeypatch.setattr(main, "_vector_size", 2)
    monkeypatch.setattr(main, "_EMBED_BACKOFF_BASE", 0.0)
    monkeypatch.setattr(main, "_reembed_state", {
        "state": "idle", "total": 0, "processed": 0, "errors": [], "collections": []})
    monkeypatch.setattr(main, "_embed_fn", lambda text: list(NEW))
    client.create_collection(COLL, vectors_config=VectorParams(size=2, distance=Distance.COSINE))
    return main


def _fill(main, n=3):
    ids = [str(uuid.uuid4()) for _ in range(n)]
    main.qdrant().upsert(COLL, points=[
        PointStruct(id=main.memory_point_id(i), vector=OLD,
                    payload={"id": i, "content": f"memory {k}", "tags": ["keep"]})
        for k, i in enumerate(ids)])
    return ids


def _points(main):
    pts, _ = main.qdrant().scroll(COLL, limit=1000, with_payload=True, with_vectors=True)
    return {p.payload["id"]: p for p in pts}


def _model(main):
    return main._load_embedding_state()["collections"].get(COLL, {}).get("model")


def test_same_size_other_model_is_re_embedded(env):
    ids = _fill(env, 150)   # more than one scroll page
    env._write_embedding_state(COLL, "custom", "model-a", 2)

    env.reembed_memories()

    pts = _points(env)
    assert set(pts) == set(ids)
    assert all(p.vector == NEW and p.payload["tags"] == ["keep"] for p in pts.values())
    assert env._reembed_state["state"] == "done"
    assert (env._reembed_state["processed"], env._reembed_state["total"]) == (150, 150)
    assert _model(env) == "model-b"


def test_same_model_is_left_alone(env, monkeypatch):
    _fill(env)
    env._write_embedding_state(COLL, "custom", "model-b", 2)
    monkeypatch.setattr(env, "_embed_fn", lambda t: pytest.fail("must not embed"))

    env.reembed_memories()

    assert env._reembed_state["state"] == "done"
    assert all(p.vector == OLD for p in _points(env).values())


@pytest.mark.parametrize("seed", [None, "unknown"])
def test_vectors_of_unknown_origin_are_re_embedded(env, seed):
    """`dim-check` reports these as not matching, so the button must act on them."""
    _fill(env)
    if seed:
        env._write_embedding_state(COLL, seed, seed, 2)
    env.reembed_memories()
    assert all(p.vector == NEW for p in _points(env).values())
    assert _model(env) == "model-b"


def test_backend_down_loses_nothing_and_a_rerun_finishes(env, monkeypatch):
    ids = _fill(env, 20)
    env._write_embedding_state(COLL, "custom", "model-a", 2)
    calls = {"n": 0}

    def dies_after_three(_text):
        calls["n"] += 1
        if calls["n"] > 3:
            raise ValueError("backend down")
        return list(NEW)

    monkeypatch.setattr(env, "_embed_fn", dies_after_three)
    env.reembed_memories()

    pts = _points(env)
    assert set(pts) == set(ids)
    assert sum(p.vector == NEW for p in pts.values()) == 3
    assert calls["n"] == 3 + env._REEMBED_MAX_CONSECUTIVE_FAILURES   # gave up early
    assert env._reembed_state["state"] == "error"
    assert _model(env) == "model-a"   # still marked stale, so the button stays

    monkeypatch.setattr(env, "_embed_fn", lambda t: list(NEW))
    env.reembed_memories()
    assert all(p.vector == NEW for p in _points(env).values())
    assert env._reembed_state["state"] == "done"
    assert _model(env) == "model-b"


def test_an_edit_or_delete_made_meanwhile_wins(env, monkeypatch):
    edited, deleted, plain = _fill(env, 3)
    env._write_embedding_state(COLL, "custom", "model-a", 2)
    edited_vec = [0.6, 0.8]

    def embed(text):
        if text == "memory 0":
            env.qdrant().upsert(COLL, points=[PointStruct(
                id=env.memory_point_id(edited), vector=edited_vec,
                payload={"id": edited, "content": "new words"})])
        if text == "memory 1":
            env.qdrant().delete(COLL, points_selector=[env.memory_point_id(deleted)])
        return list(NEW)

    monkeypatch.setattr(env, "_embed_fn", embed)
    env.reembed_memories()

    pts = _points(env)
    assert set(pts) == {edited, plain}
    assert pts[edited].payload["content"] == "new words"
    assert pts[edited].vector == pytest.approx(edited_vec)
    assert pts[plain].vector == NEW
    assert env._reembed_state["state"] == "done"


def test_model_changed_during_the_run_is_not_recorded_as_done(env, monkeypatch):
    _fill(env)
    env._write_embedding_state(COLL, "custom", "model-a", 2)

    def embed(_text):
        env._embed_cfg = {"provider": "custom", "model": "model-c"}
        return list(NEW)

    monkeypatch.setattr(env, "_embed_fn", embed)
    env.reembed_memories()
    assert env._reembed_state["state"] == "error"
    assert _model(env) == "model-a"


def test_other_vector_size_still_recreates_the_collection(env, monkeypatch):
    ids = _fill(env)
    env._write_embedding_state(COLL, "custom", "model-a", 2)
    monkeypatch.setattr(env, "_vector_size", 3)
    monkeypatch.setattr(env, "_embed_fn", lambda t: [0.0, 0.0, 1.0])

    env.reembed_memories()

    assert env.qdrant().get_collection(COLL).config.params.vectors.size == 3
    assert set(_points(env)) == set(ids)
    assert _model(env) == "model-b"
