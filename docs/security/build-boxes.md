# Build boxes and CI: what a compromise can reach

Internal, for Bryan.  2026-12-24 (ROADMAP 28.14 "Build boxes and CI").
Companions: `key-inventory.md` (the keys), `engine-signing.md` (signing off the
publishing machines), `distribution-incident-runbook.md` (what to do), and
`wave1-bryan-steps.md` (the hand steps below, in order).

Facts here come from the workflow files and scripts as of this date.  Settings that
live only in GitHub or Cloudflare (environment rules, repository settings, token
scopes) cannot be read from the repositories and are listed as checks for Bryan.

## 1. Where things are built

| Repository | Visibility | Runners | Publishes |
|---|---|---|---|
| sysmanage | public | GitHub-hosted only (`ubuntu-*`, `macos-latest`, `windows-*`, `ubuntu-24.04-arm`) | GitHub release, `sysmanage-repo` R2 bucket (apt/rpm/BSD/Alpine/air-gap), Launchpad, OBS, COPR, Snap, AUR, winget, Homebrew tap, Docker Hub + GHCR |
| sysmanage-agent | public | GitHub-hosted only | the same channels for the agent |
| sysmanage-professional-plus | private | **self-hosted**: beast (Linux x86_64, the BSD VMs, cross builds, CI, release, publish), macbookair (macOS arm64), x13s (Windows arm64/x86_64) | the Pro+ R2 bucket `sysmanage-proplus-artifacts` (`modules/`), a GitHub release |
| sysmanage-docs | public | GitHub-hosted only | GitHub Pages; prunes and re-signs the `sysmanage-repo` bucket (`prune-r2.yml`) |

Outside CI: gdr-t14 builds and, today, signs and publishes engines by hand
(`make build-modules publish-modules`), and holds the release signing keys, the
package GPG primary and a read-write Pro+ R2 key (inventory).  The license server
deploys whatever is on Pro+ `main` as root within 15 minutes (root cron
`pull-register.sh` -> `git pull` -> `make update`); there is no signed-commit check
(Bryan, 2026-12-23: commits are not signed).

## 2. What each attacker reaches

### A malicious pull request (from a fork)

* **sysmanage, sysmanage-agent, sysmanage-docs:** workflows triggered by
  `pull_request` run on GitHub-hosted runners with a read-only `GITHUB_TOKEN` and **no
  secrets** (GitHub never passes repository or environment secrets to fork pull
  requests).  No workflow uses `pull_request_target`, and the two `workflow_run`
  workflows (`rerun-runner-failures.yml`: re-runs a failed run with the automation
  app; docs `deploy.yml`) never check out or run the triggering run's code.  No
  self-hosted runner serves these repositories, so a fork's code never runs on
  beast.  Reach: CI minutes, and whatever a reviewer merges.
* **sysmanage-professional-plus:** private, no `pull_request` trigger at all; only
  version tags and `workflow_dispatch` start a build.  A fork cannot start anything.
* **Merged code is the real path.**  A merged change to a workflow, a build script, a
  Makefile, `setup.py`, a test or a pinned dependency runs with that workflow's secrets
  on the next push or tag.  Review workflow and build-script changes as code that
  holds the signing keys.  `.github/CODEOWNERS` + "require review from code owners"
  on `main` is the GitHub control (Bryan, below).

### Someone who can push a branch or dispatch a workflow (a collaborator, or a stolen GitHub session or token)

* **Repository secrets are readable from any branch's workflow file.**  An
  environment's protection (required reviewers, allowed branches) applies only to
  secrets stored IN that environment.  Every release job in sysmanage and agent, and
  Pro+ `publish-modules-r2`, `release` and `notify-docs`, names `environment: release`
  (a regression test in each repository's `tests/test_workflow_pins.py` now keeps it
  that way), but while the secrets are still repository secrets, a workflow file
  pushed on another branch can read them without `environment:`.  Until the secrets
  move into the environment (Bryan, below), push access = every publish key.
* **Pro+ build legs get the read-write R2 key on any dispatch.**  `build-*` and
  `cleanup-r2-staging` read `R2_*` without an environment, and `workflow_dispatch` can
  run from any branch.  A dispatched branch can write and delete production
  `modules/` today (it cannot get a signed engine onto a server: no signing key, and
  the license server's signature gate and the servers refuse unsigned files; it can
  delete, i.e. an outage).  Fixed by the R2 token split (build legs get the staging-only
  token) and, optionally, a `staging` environment limited to `main` and `v*`.
* **The license server deploys `main`.**  Push access to Pro+ `main` = root on the
  license server within 15 minutes (cron), including its license-signing key
  passphrase and the prune key.

### A compromised build box

| Box | Holds or sees | Reach |
|---|---|---|
| **beast** (Pro+ Linux runner) | every Pro+ job's `R2_*` (read-write, production bucket) while it runs; `MODULE_SIGNING_KEY` / `_MLDSA` during `publish-modules-r2` (runs here, `release` environment); the GitHub release token during `release`; the runner's `.env`; the libvirt lab VMs | **Everything needed to publish a malicious signed engine** (signing keys + R2 write) until the keys leave CI (`wave1-bryan-steps.md`, signing steps).  After the split: staging writes only. |
| **macbookair** (Pro+ macOS runner; also a prod-enrolled host) | `R2_*` during macOS build legs | Write/delete production engines (outage); no signing.  After the split: staging only. |
| **x13s** (Pro+ Windows runner; prod-enrolled) | `R2_*` during Windows legs | Same as macbookair. |
| **gdr-t14** (developer laptop, hand publish) | both release signing keys (unencrypted), `r2proplus` read-write in a mode-664 rclone.conf, the package GPG primary in its keyring, GitHub credentials, the dev server | Everything: sign and publish engines, sign packages and new subkeys, push to every repository (and so reach the license server and every release job). |
| **GitHub-hosted runners** (sysmanage, agent, docs release jobs) | the job's secrets while it runs (Apple certificates and notary key, `APT_SIGNING_KEY`, `ALPINE_SIGNING_KEY`, `OPENBSD_SIGNIFY_KEY`, `FREEBSD_PKG_SIGNING_KEY`, `LAUNCHPAD_GPG_KEY` (primary), R2 for `sysmanage-repo`, store tokens) | Ephemeral; a compromise is a compromise of GitHub or of an action we run.  Actions are pinned to full commit SHAs (checked by zizmor in `make lint-workflows` and the supply-chain gates), container images by digest (`tests/test_workflow_pins.py`), and `step-security/harden-runner` audits outbound calls. |

### What reaches the license server

Pushes to Pro+ `main` (deploy as root, above), the R2 bucket (pulled through the
signature gate: unsigned or wrongly signed files are refused, logged, never
registered), and its own SSH/admin logins (keys only; admin UI password + TOTP MFA
being added in wave 1).

## 3. Checked in the workflows (2026-12-24)

* **Publish jobs restricted:** every job that reads a signing, publish, store or docs
  dispatch secret names `environment: release` (sysmanage, agent, Pro+, docs).
  FIXED today: Pro+ `notify-docs` read `DOCS_REPO_TOKEN` (which can dispatch the docs
  R2 prune) with no environment; it now names `release` like the sysmanage and agent
  jobs.  NEW regression test `test_publish_secrets_sit_behind_the_release_environment`
  in all four repositories' `tests/test_workflow_pins.py` (allow lists: CI-only tokens;
  Pro+ build legs' staging `R2_*`; sysmanage `os-freshness`' read-only OBS query).
  Pro+ `publish-modules-r2` and `release` also run only on a `v*` tag or a dispatch
  from `main` with "publish" ticked, and need CI to have succeeded.
* **Pinned actions:** every `uses:` is a 40-character SHA with the version in a
  comment (zizmor's unpinned-uses audit in `make lint-workflows`, clean in all four);
  container images carry a digest; release jobs name a runner image, never `-latest`.
* **Secrets unavailable to forks:** no `pull_request_target`; `pull_request`
  workflows run hosted with no secrets; no self-hosted runner in the public
  repositories; Pro+ has no pull request trigger.
* **Least privilege tokens:** top-level `permissions: contents: read` (or `{}`)
  everywhere; jobs ask for more themselves; `persist-credentials: false` on checkouts.

Not checkable from the files (Bryan, `wave1-bryan-steps.md` section C):
environment rules (required reviewers, "Selected branches and tags: main, v*"),
whether the secrets live in the environment, branch protection on `main` and tag
protection on `v*`, the fork-PR approval setting, and token scopes (`AUTO_MERGE_TOKEN`,
`DOCS_REPO_TOKEN`, the automation app's installation, `CLOUDFLARE_API_TOKEN`).

## 4. Build provenance per artifact

NEW 2026-12-24 (Pro+): every build path writes `BUILDINFO.json` beside the engine
binary (`scripts/build_provenance.py`, called by `scripts/ci-runners/build_engines.sh`
(Linux in Docker, macOS, the BSD VMs, musl), `cross_engines.py` (the cross-compiled
legs), `build_modules_windows.py` and the local `make build-modules`):

```
{"schema": 1, "engine": "vuln_engine", "version": "1.0.70", "target": "linux/x86_64/abi3",
 "built_at": "...Z", "host": "beast", "os": "Linux", "libc": "glibc 2.36", "machine": "x86_64",
 "python": "CPython 3.10.19", "cython": "3.1.x", "setuptools": "...", "compiler": "gcc ...",
 "commit": "<sha>", "ci": {"github_run_id": "...", "runner_name": "...", ...},
 "source_sha256": "<engine source files>", "binary_sha256": "<the stripped .so>"}
```

`package_bundles.py` packs it into the bundle (signed and unsigned paths), so the
signer's manifest covers it and every server that installs the engine has it in
`/var/lib/sysmanage/modules/<engine>_<py>/BUILDINFO.json`; the loose copy is consumed,
and every upload of `storage/modules` excludes a stray one (the license server's gate
and the integrity check would flag an unexpected object).  Proven: a bundle carrying
it verifies with the publish gate and with the server's own `verify_module_dir`
(extra member listed in the manifest).  Host: `SYSMANAGE_BUILD_HOST`, else the CI
runner's name, else the hostname; commit: `GITHUB_SHA`, else read from `.git` (no git
command).  Kernel builds are deliberately not recorded (bundles reach every licensed
server).  Tests: Pro+ `tests/test_build_provenance.py`.

Limits: it is the build box's own statement.  A compromised box can lie in it; its
value is in the other direction (which bundles to rebuild when a box is suspected),
and as the input a second box compares against.  Bundles built before this change
have none; new ones get it at their next rebuild (no version bump is needed for it,
but only rebuilt engines carry it).  In the Docker and VM legs the runner name is not
passed in, so `host` falls back to the container or VM hostname; pass
`-e RUNNER_NAME` (or set `SYSMANAGE_BUILD_HOST`) in those legs to sharpen it.

## 5. Reproducible builds: where they are and are not feasible

What a second box would compare: `binary_sha256` (the stripped `.so`/`.pyd`), never
the bundle bytes (tar and gzip headers carry times, and the ML-DSA signature is
randomized, so two signings of the same payload differ).

| Platform | Feasible? | Why, and what it would take |
|---|---|---|
| linux x86_64 / aarch64 (glibc, abi3) | **Yes, closest.** | Builds in `python:3.10-bookworm@sha256:...` (pinned digest) with hash-pinned build requirements (`requirements-build.txt`, `--require-hashes`), so compiler, Cython and headers are fixed.  Remaining variance: absolute build paths in debug info (stripped, but `-ffile-prefix-map=$PWD=.` makes it certain), the GNU build-id (derived from content: stable once the rest is), `SOURCE_DATE_EPOCH` for any embedded time.  A second box (gdr-t14 with the same image) can confirm. |
| linux-musl, cross-compiled Linux and BSD legs | Yes, with work. | The Ubuntu 26.04 image is pinned by digest and the cross toolchain by `SYSMANAGE_CROSS_REF`, but the sysroots are fetched at build time; pin and hash them, then the same as above. |
| FreeBSD / OpenBSD / NetBSD in VMs | Partly. | The VM images and the packages installed inside them (`pkg`, `pkg_add`) float with the release's repositories; reproducible only if the package set is pinned or the builds move fully to the cross toolchain (already the direction, memory "cross-compile everywhere"). |
| macOS (macbookair) | Hard. | Xcode/clang version comes from the machine; the Mach-O `LC_UUID` and any code signature vary.  Feasible only by pinning the Xcode version on two machines and comparing the unsigned binary; not planned. |
| Windows (x13s) | Hard. | MSVC embeds timestamps and GUIDs unless built with `/Brepro` and a pinned toolset; the build uses the installed Visual Studio.  Not planned. |

Recommendation: start with linux x86_64 abi3 (most servers): a weekly job on a
second box rebuilds the last published version from its `commit` in the pinned image
and compares `binary_sha256` with the published bundle's `BUILDINFO.json`.

**The comparison is built (2026-12-31):** Pro+ `scripts/compare_build_provenance.py`
(`make compare-builds PUBLISHED=<bundle or tree> REBUILT=<bundle or tree>`).  It
pairs bundles by engine, version and target, computes each bundle's real binary
SHA-256 from the tar (so a box that lies in its own `BUILDINFO.json` is caught:
CLAIM-MISMATCH), and reports REPRODUCED, DIFFERENT (same source and toolchain,
other bytes: FAIL), SOURCE-DIFFERS (a version number reused: FAIL), TOOLCHAIN
(Python, Cython, setuptools, compiler, libc or machine differ: SKIP, with which) or
NO-PROVENANCE.  Tests: Pro+ `tests/test_compare_build_provenance.py` (10, including
the real bundles in the checkout: 17 of them carry provenance and each one's binary
matches its claim).  Still open: the second box and the weekly rebuild job itself
(needs a machine that is not beast; gdr-t14 with the pinned image would do), and
`-ffile-prefix-map` / `SOURCE_DATE_EPOCH` in the Linux build so the first real
comparison can pass.  Note the bundles in a checkout come from different hosts
and Pythons (the checkout's vuln_engine 2.0.73 linux/x86_64/abi3 was built on gdr-t14 with CPython
3.14.4), so a rebuild must use the toolchain the bundle names.

## 6. Bryan's steps from this analysis

All are in `wave1-bryan-steps.md` section C with exact clicks and checks: create or
verify the `release` environment in all four repositories (required reviewer,
"main, v*"), move the publish secrets into it, add a `staging` environment (no
reviewer, "main, v*") holding the build legs' staging token in Pro+, branch
protection and CODEOWNERS for `.github/`, scope `AUTO_MERGE_TOKEN` /
`DOCS_REPO_TOKEN` / the automation app, a read-only OBS account for `os-freshness`,
and the Pro+ fork-PR setting.
