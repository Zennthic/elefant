"""The "Memory vectors are stale" banner is the only way to the re-embed
button, so it must also show for a new model with the SAME vector size. It
used to look at the size alone, and the button stayed hidden in just the case
where search goes wrong without an error."""
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "static" / "admin.html").read_text()


def _check_fn() -> str:
    start = HTML.index("async function checkDimMismatch()")
    return HTML[start:HTML.index("async function triggerReembed()", start)]


def test_banner_shows_for_a_model_mismatch_too():
    fn = _check_fn()
    assert "!c.model_ok" in fn
    assert "if (badDim || badModel)" in fn


def test_same_size_text_does_not_say_search_is_off():
    start = HTML.index('id="emb-model-mismatch-text"')
    text = HTML[start:HTML.index("</p>", start)]
    assert "disabled" not in text
    assert 'id="emb-model-stored"' in text and 'id="emb-model-current"' in text


def test_button_works_again_when_the_banner_comes_back():
    """A run that failed half-way brings the banner back for another try."""
    assert "btn.disabled = false" in _check_fn()
