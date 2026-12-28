# Elefant vX.Y.Z

<!-- Copy to docs/releases/vX.Y.Z.md in the release commit. release.yml puts
     this at the top of the GitHub Release and refuses to publish without it.
     Keep all three sections; write "None." where there is nothing to say. -->

## What changed

- The changes a user would notice, in their words: new features, fixes,
  security fixes (link the advisory once it is public).

## Breaking changes

None.

## Upgrading

From the previous release: set `ELEFANT_TAG=vX.Y.Z` in `.env` and follow
"Promoting a release" in the README. On Kubernetes, change `?ref=` to `vX.Y.Z`.

- Database migrations: None.
- New required `.env` keys: None.
- Anything to do before or after `docker compose up`: None.
