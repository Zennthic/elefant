"""The embedder reads its embedding config from the editor, so it waits for it.

An update recreates both containers, and the readiness marker from the last run
is still on the volume. The embedder used to ask the editor once, get
"connection refused", and run on the environment's default provider.
"""
import io
import json
import urllib.request

import main


def _no_sleep(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(main.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    return clock


def test_startup_uses_the_editors_config_when_the_editor_is_slow(monkeypatch, tmp_path):
    _no_sleep(monkeypatch)
    marker = tmp_path / "ready"
    marker.write_text("ready")
    monkeypatch.setenv("BACKEND_READINESS_FILE", str(marker))
    refusals = [5]

    def editor(url, timeout=None):
        url = str(getattr(url, "full_url", url))
        if refusals[0]:
            refusals[0] -= 1
            raise OSError("connection refused")
        if url.endswith("/health"):
            return io.BytesIO(b"{}")
        assert url.endswith("/api/internal/config")
        return io.BytesIO(json.dumps({"embedding_config": {
            "provider": "custom", "model": "prod-model"}}).encode())

    activated = []
    monkeypatch.setattr(urllib.request, "urlopen", editor)
    monkeypatch.setattr(main, "wait_for_qdrant", lambda: None)
    monkeypatch.setattr(main, "_activate_backend", lambda cfg: activated.append(cfg) or False)
    monkeypatch.setattr(main, "ensure_collection", lambda recreate=False: None)
    monkeypatch.setattr(main, "Observer", lambda: type("O", (), {
        "schedule": lambda *a, **k: None, "start": lambda self: None, "daemon": True})())
    monkeypatch.setattr(main.threading, "Thread", lambda **_k: type("T", (), {
        "start": lambda self: None})())

    main.startup()
    assert activated == [{"provider": "custom", "model": "prod-model"}]


def test_an_editor_that_never_answers_does_not_block_startup(monkeypatch):
    clock = _no_sleep(monkeypatch)

    def down(*_a, **_k):
        raise OSError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", down)
    assert main._wait_for_editor(timeout=10) is False
    assert clock[0] <= 12
