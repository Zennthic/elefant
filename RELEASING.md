# Releasing Elefant

How Elefant is versioned, when a release is cut, and the steps. The workflows
that do the work are `.github/workflows/build-deploy.yml` and
`.github/workflows/release.yml`.

## Versions

Elefant uses [semantic versioning](https://semver.org): `vX.Y.Z`.

While the version is `0.x`:

- **Minor** (`v0.2.0`) for new features, and for any breaking change.
- **Patch** (`v0.1.1`) for fixes only.

Elefant moves to `1.0.0` when upgrades and the MCP tool surface are stable
enough to promise compatibility within a major version.

Every release publishes each image at `vX.Y.Z` and moves `vX.Y` to it, so
`ELEFANT_TAG=v0.1` follows the newest patch of `0.1`. `latest` is not a
release: it is the newest build of `main` that passed the search check.

## When to release

- `main` keeps deploying to Stage on every push. That does not change.
- Cut a release when there is something users should have: a feature, a fix,
  a dependency update that matters.
- Cut one promptly for a security fix, as a patch on the newest minor
  (SECURITY.md lists what is supported).
- Try a risky release as a candidate first: `vX.Y.Z-rc1`, then `-rc2`, and so
  on. A candidate is marked as a prerelease and does not move `vX.Y`, so
  nobody following `vX.Y` gets it by accident.

## Cutting a release

1. **Open a pull request named `release: vX.Y.Z`** that:
   - sets every `newTag` in `deploy/k8s/base/kustomization.yaml` to `vX.Y.Z`
     (for a candidate, to the candidate's full tag, `vX.Y.Z-rc1`);
   - adds `docs/releases/vX.Y.Z.md`, copied from `docs/releases/TEMPLATE.md`
     (a candidate uses its final version's file).
2. **Merge it and wait for Build & Deploy to go green on that commit.** The
   commit changes no service, so nothing is rebuilt; `pin-release` still
   gives it the full set of `main-<sha7>` images, pinned from the images the
   last change built. Check one: `docker buildx imagetools inspect
   ghcr.io/zennthic/elefant/editor:main-<sha7>`.
3. **Tag that commit and push the tag.** Only a maintainer does this.

   ```bash
   git fetch origin && git tag -a vX.Y.Z <sha> -m "Elefant vX.Y.Z"
   git push origin vX.Y.Z
   ```

4. **`release.yml` runs.** Before it publishes anything it checks that the
   tag matches the manifests, that the notes exist, and that every
   `main-<sha7>` source image exists. Then it retags the images (a release
   never rebuilds: it ships the bytes that were tested on Stage) and creates
   the GitHub Release, with the notes on top and GitHub's list of merged
   pull requests below.
5. **Check it:** the Release page, and that an image resolves for both
   architectures: `docker buildx imagetools inspect
   ghcr.io/zennthic/elefant/editor:vX.Y.Z`.

If a check fails, nothing was published. Fix the cause, delete the tag
(`git push origin :refs/tags/vX.Y.Z` and `git tag -d vX.Y.Z`) and push it
again. If a `main-<sha7>` image is missing, run Build & Deploy by hand on
`main` (Actions → Build & Deploy → Run workflow): it rebuilds every service,
pins `main-<sha7>` and deploys to Stage.

## Release notes

`docs/releases/vX.Y.Z.md` has three sections, and `release.yml` refuses a
release without all three. Write "None." rather than leaving one out.

- **What changed**, in a user's words.
- **Breaking changes**.
- **Upgrading**: database migrations, new required `.env` keys, and anything
  to do before or after `docker compose up`.

## Our own production

Production runs released versions, never `latest` or a `main-<sha7>` build.
To move it to a release, set `ELEFANT_TAG=vX.Y.Z` in its `.env` and follow
"Promoting a release" in the README, using `scripts/prod-preflight.sh` from
that release. Stage stays on `main`.
