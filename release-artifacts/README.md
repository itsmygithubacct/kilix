# Release artifacts

One directory per Debian version of Kilix (`debian/changelog`). Each holds
the evidence a release or release candidate is built on.

- `games-smoke.json`: the games launch smoke report written by
  `scripts/release-gate.py run`. `debian/make-source.sh` builds no package
  unless `scripts/release-gate.py verify --committed` accepts it for the
  exact source. See docs/development.md, "Release checklist".

Commit a report on its own, after the run. A change outside this directory
needs a new run.
