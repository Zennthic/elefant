"""A text the embedding server refuses as too long is cut and sent again.

LM Studio and Ollama cut a long text themselves. llama.cpp answers with an
error, and since index_file embeds every chunk before it writes any, one long
section kept its whole page out of the index.
"""
import httpx
import pytest


def _server(monkeypatch, limit, refuse):
    """An embeddings endpoint where one character is one token."""
    seen = []

    def post(url, json, headers, timeout):
        text = json["input"][0]
        seen.append(text)
        req = httpx.Request("POST", url)
        if len(text) > limit:
            status, body = refuse(len(text), limit)
            return httpx.Response(status, json=body, request=req)
        return httpx.Response(200, json={"data": [{"embedding": [0.5, 0.5]}]}, request=req)

    monkeypatch.setattr(httpx, "post", post)
    return seen


def _backend():
    import main
    fn, _ = main._build_backend(
        {"provider": "custom", "model": "m", "base_url": "http://embedder.test/v1"})
    return fn


def _llama_context(used, limit):
    return 400, {"error": {
        "code": 400, "type": "exceed_context_size_error",
        "message": f"request ({used} tokens) exceeds the available context size ({limit} tokens), try increasing it",
        "n_prompt_tokens": used, "n_ctx": limit}}


def _llama_batch(used, limit):
    return 400, {"error": {
        "code": 400, "type": "invalid_request_error",
        "message": f"input ({used} tokens) is too large to process. increase the physical batch size "
                   f"(current batch size: {limit})"}}


def _ollama(used, limit):
    return 400, {"error": {"message": "the input length exceeds the context length"}}


@pytest.mark.parametrize("refuse", [_llama_context, _llama_batch, _ollama])
def test_long_text_is_cut_until_the_server_takes_it(monkeypatch, refuse):
    seen = _server(monkeypatch, 2048, refuse)
    text = "".join(chr(97 + i % 26) for i in range(8000))
    fn = _backend()
    seen.clear()   # the probe

    assert fn(text) == [0.5, 0.5]
    assert len(seen[-1]) <= 2048 and text.startswith(seen[-1])
    assert len(seen[-1]) >= 2048 * 0.7   # not cut further than it has to be


@pytest.mark.parametrize("refuse", [_llama_context, _llama_batch])
def test_the_servers_own_numbers_need_one_retry(monkeypatch, refuse):
    seen = _server(monkeypatch, 2048, refuse)
    fn = _backend()
    seen.clear()
    fn("a" * 8000)
    assert [len(t) for t in seen] == [8000, 2007]


def test_a_text_that_fits_is_sent_once_and_whole(monkeypatch):
    seen = _server(monkeypatch, 2048, _llama_context)
    fn = _backend()
    seen.clear()
    fn("a" * 2048)
    assert [len(t) for t in seen] == [2048]


@pytest.mark.parametrize("status,message", [
    (400, "model not found"), (401, "bad key"), (500, "internal error"), (503, "loading model"),
])
def test_other_errors_are_raised_not_retried_shorter(monkeypatch, status, message):
    seen = _server(monkeypatch, 5, lambda u, l: (status, {"error": {"message": message}}))
    fn = _backend()
    seen.clear()
    with pytest.raises(httpx.HTTPStatusError):
        fn("a" * 100)
    assert len(seen) == 1


def test_gives_up_when_nothing_is_short_enough(monkeypatch):
    import main
    seen = _server(monkeypatch, 0, _ollama)
    fn = _backend()
    seen.clear()
    with pytest.raises(httpx.HTTPStatusError):
        fn("a" * 8000)
    assert len(seen) == main._EMBED_MAX_CUTS + 1
