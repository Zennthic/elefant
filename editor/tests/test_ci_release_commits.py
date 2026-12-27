"""A release commit gets a full set of `main-<sha7>` images, and a release
never publishes half of one.

The release process (RELEASING.md) commits a `newTag` bump and the release
notes, then tags that commit. That commit changes no service directory, so
build-deploy.yml's `changes` job outputs `[]` and `build` is skipped. Before
this, `pin-release` was skipped with it, `main-<sha7>` never existed, and
release.yml failed at its retag step, with the first services already
published at the version.

What is asserted here:

  * `changes` really does output `[]` for a release-shaped push (the premise);
  * `pin-release`'s condition lets it run then, and still refuses when tests
    failed, a build failed, or the repo is a fork. The condition is EVALUATED,
    not grepped: a condition that reads right and evaluates wrong is the trap
    test_ci_release_pinning.py's docstring describes;
  * with nothing built it pins every service from its newest build and does
    not look for digests;
  * release.yml checks every source image, and the notes, before it writes
    any tag, and the notes reach the GitHub Release.
"""
import os
import re
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parent.parent.parent
BUILD_DEPLOY = REPO / ".github" / "workflows" / "build-deploy.yml"
RELEASE = REPO / ".github" / "workflows" / "release.yml"
NOTES_CHECK = REPO / ".github" / "scripts" / "check-release-notes.sh"
NOTES_DIR = REPO / "docs" / "releases"

SERVICES = ("editor", "embedder", "mcp", "memory-api", "memory-ui", "nginx",
            "diagram-renderer", "diagram-validator")


@pytest.fixture(scope="module")
def build_deploy():
    return yaml.safe_load(BUILD_DEPLOY.read_text())


@pytest.fixture(scope="module")
def release():
    return yaml.safe_load(RELEASE.read_text())


# ── the premise: a release commit builds nothing ───────────────────────────

def _detect_script(build_deploy):
    steps = build_deploy["jobs"]["changes"]["steps"]
    return next(s["run"] for s in steps if s.get("id") == "detect")


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})


def _rev(cwd):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.mark.skipif(not __import__("shutil").which("git"), reason="needs git")
def test_a_release_commit_changes_no_service(build_deploy, tmp_path):
    """Run the real detector over a push that only bumps the manifests and
    adds notes, which is what a release commit is."""
    (tmp_path / "editor").mkdir()
    (tmp_path / "editor" / "main.py").write_text("x = 1\n")
    (tmp_path / "deploy" / "k8s" / "base").mkdir(parents=True)
    kust = tmp_path / "deploy" / "k8s" / "base" / "kustomization.yaml"
    kust.write_text("newTag: v0.1.0\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "before")
    before = _rev(tmp_path)
    kust.write_text("newTag: v0.2.0\n")
    (tmp_path / "docs" / "releases").mkdir(parents=True)
    (tmp_path / "docs" / "releases" / "v0.2.0.md").write_text("notes\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "release: v0.2.0")
    after = _rev(tmp_path)

    script = (_detect_script(build_deploy)
              .replace("${{ github.event_name }}", "push")
              .replace("${{ github.event.before }}", before)
              .replace("${{ github.event.after }}", after))
    out = tmp_path / "out"
    subprocess.run(["bash", "-c", script], cwd=tmp_path, check=True,
                   env={**os.environ, "GITHUB_OUTPUT": str(out)})
    assert out.read_text().strip() == "services=[]"


# ── pin-release runs for it ────────────────────────────────────────────────

def _evaluate(condition, *, services, results, repo="zennthic/elefant"):
    """Evaluate a GitHub Actions `if:` written in the subset this workflow
    uses: &&, ||, ==, !=, parentheses, needs.<job>.result, needs['<job>'].result,
    needs.changes.outputs.services, github.repository and !cancelled()."""
    expr = " ".join(condition.split())  # one line: eval reads a newline as a statement end
    expr = expr.replace("!cancelled()", "True")
    expr = expr.replace("github.repository", repr(repo))
    expr = expr.replace("needs.changes.outputs.services", repr(services))
    expr = re.sub(r"needs(?:\.([A-Za-z_]+)|\['([^']+)'\])\.result",
                  lambda m: repr(results[m.group(1) or m.group(2)]), expr)
    expr = expr.replace("&&", " and ").replace("||", " or ")
    assert "needs" not in expr and "github" not in expr and "${{" not in expr, (
        f"the evaluator does not understand part of this condition: {expr}")
    return eval(expr, {"__builtins__": {}}, {})  # noqa: S307 — our own workflow text


def _results(**overrides):
    ok = {"changes": "success", "test": "success", "test-ui": "success",
          "build": "success", "build-amd64": "success"}
    ok.update(overrides)
    return ok


def _pin_if(build_deploy):
    return build_deploy["jobs"]["pin-release"]["if"]


def test_pin_release_needs_the_tests(build_deploy):
    needs = build_deploy["jobs"]["pin-release"]["needs"]
    for job in ("changes", "test", "test-ui", "build", "build-amd64"):
        assert job in needs, f"pin-release cannot check {job}'s result without needing it"


@pytest.mark.parametrize("case,services,results,expected", [
    ("a release commit: nothing changed, nothing built", "[]",
     _results(build="skipped", **{"build-amd64": "skipped"}), True),
    ("a service changed and built", '["editor"]', _results(), True),
    ("built while the repo was private (no amd64 job)", '["editor"]',
     _results(**{"build-amd64": "skipped"}), True),
    ("nothing changed but a test failed", "[]",
     _results(test="failure", build="skipped", **{"build-amd64": "skipped"}), False),
    ("nothing changed but the UI tests failed", "[]",
     _results(**{"test-ui": "failure", "build": "skipped", "build-amd64": "skipped"}), False),
    ("a service changed and its build failed", '["editor"]', _results(build="failure"), False),
    ("a service changed but build was skipped", '["editor"]',
     _results(build="skipped", **{"build-amd64": "skipped"}), False),
    ("the amd64 build failed", '["editor"]', _results(**{"build-amd64": "failure"}), False),
    ("change detection failed", "", _results(changes="failure", build="skipped",
                                             **{"build-amd64": "skipped"}), False),
])
def test_pin_release_condition(build_deploy, case, services, results, expected):
    assert _evaluate(_pin_if(build_deploy), services=services, results=results) is expected, case


def test_pin_release_stays_inert_in_a_fork(build_deploy):
    assert _evaluate(_pin_if(build_deploy), services="[]", repo="someone/elefant",
                     results=_results(build="skipped", **{"build-amd64": "skipped"})) is False


def test_with_nothing_built_it_pins_from_candidate_and_looks_for_no_digests(build_deploy):
    steps = build_deploy["jobs"]["pin-release"]["steps"]
    download = next(s for s in steps if "download-artifact" in s.get("uses", ""))
    assert "services != '[]'" in download.get("if", ""), (
        "with nothing built there are no digest artifacts to download")
    run = "\n".join(s.get("run", "") for s in steps)
    # Each unbuilt service is pinned from its newest build (`candidate`, with
    # `latest` for a registry that has none yet); with nothing built, that is
    # every service and the slim embedder.
    assert 'pin "$IMG" "$TAG" candidate latest' in run
    assert 'pin "$EMB" "${TAG}-slim" candidate-slim slim' in run


def test_a_release_commit_still_does_not_deploy(build_deploy):
    """Nothing changed, so there is nothing new to put on the Stage."""
    cond = build_deploy["jobs"]["deploy"]["if"]
    assert "needs.changes.outputs.services != '[]'" in cond


# ── release.yml publishes all of it or none of it ──────────────────────────

def _release_steps(release):
    return release["jobs"]["release"]["steps"]


def _index(steps, predicate):
    return next(i for i, s in enumerate(steps) if predicate(s))


def test_every_source_image_is_checked_before_any_tag_is_written(release):
    steps = _release_steps(release)
    check = _index(steps, lambda s: s.get("name") == "Every source image exists")
    first_write = _index(steps, lambda s: "imagetools create" in s.get("run", ""))
    assert check < first_write, "the source check must run before the first retag"
    run = steps[check]["run"]
    assert "imagetools create" not in run, "the check must only read"
    for svc in SERVICES:
        assert svc in run, f"the source check skips {svc}"
    assert "-slim" in run, "the embedder's slim image is a source too"
    assert "exit 1" in run


def test_the_notes_are_checked_before_anything_is_published(release):
    steps = _release_steps(release)
    notes = _index(steps, lambda s: "check-release-notes.sh" in s.get("run", ""))
    first_write = _index(steps, lambda s: "imagetools create" in s.get("run", ""))
    assert notes < first_write


def test_the_notes_reach_the_github_release(release):
    steps = _release_steps(release)
    create = next(s for s in steps if s.get("name") == "Create the GitHub Release")
    assert 'os.environ["RELEASE_NOTES"]' in create["run"]
    assert '"generate_release_notes": True' in create["run"], (
        "GitHub's list of merged pull requests still follows the notes")


# ── the notes check itself ─────────────────────────────────────────────────

NOTES_OK = "# v\n\n## What changed\n\n- x\n\n## Breaking changes\n\nNone.\n\n## Upgrading\n\nNone.\n"


def _check_notes(tag, notes_dir):
    return subprocess.run(["bash", str(NOTES_CHECK), tag, str(notes_dir)],
                          capture_output=True, text=True)


def test_notes_with_all_three_sections_pass(tmp_path):
    (tmp_path / "v1.2.3.md").write_text(NOTES_OK)
    r = _check_notes("v1.2.3", tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"{tmp_path}/v1.2.3.md"


def test_a_candidate_reads_its_final_versions_notes(tmp_path):
    (tmp_path / "v1.3.0.md").write_text(NOTES_OK)
    r = _check_notes("v1.3.0-rc2", tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().endswith("v1.3.0.md")


def test_missing_notes_fail(tmp_path):
    r = _check_notes("v1.2.3", tmp_path)
    assert r.returncode != 0 and "no release notes" in r.stderr


@pytest.mark.parametrize("heading", ["## What changed", "## Breaking changes", "## Upgrading"])
def test_notes_missing_a_section_fail(tmp_path, heading):
    (tmp_path / "v1.2.3.md").write_text(NOTES_OK.replace(heading, "## Something else"))
    r = _check_notes("v1.2.3", tmp_path)
    assert r.returncode != 0 and heading in r.stderr


def test_every_published_notes_file_passes():
    files = sorted(p for p in NOTES_DIR.glob("v*.md"))
    assert files, "docs/releases has no notes at all"
    for f in files:
        r = _check_notes(f.stem, NOTES_DIR)
        assert r.returncode == 0, f"{f.name}: {r.stderr}"


def test_the_template_has_the_sections_the_check_wants():
    text = (NOTES_DIR / "TEMPLATE.md").read_text()
    for heading in ("## What changed", "## Breaking changes", "## Upgrading"):
        assert f"\n{heading}\n" in text
