# rafflabs fork notes

This is `rafflabs-net/paperclip`, a fork of [paperclipai/paperclip](https://github.com/paperclipai/paperclip)
that only tracks **official stable releases**.

- `master` (default): reviewed upstream release + this `.rafflabs/` folder and our workflows.
  All upstream `.github/workflows` are removed; only files listed in `workflows.allow` may exist.
- `upstream`: the pristine upstream release commit currently being tracked.
- `sync/<tag>`: automated merge of a new release, opened as a PR into `master`.

`upstream-version` records the upstream release that `master` is based on.

Workflows:
- `rafflabs-sync.yml` — fetch latest stable release, merge into `sync/<tag>`, strip upstream
  workflows, open PR, run scans.
- `rafflabs-scan.yml` — build (no secrets), OSV, Snyk, TruffleHog, Semgrep, and an
  agent-surface diff check; publishes `gates-<tag>` and a PR comment.

Merges into `master` are decided by a separate private review.
