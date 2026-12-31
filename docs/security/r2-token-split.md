# R2 token split

Internal, for Bryan.  Written 2026-12-31 (ROADMAP 28.14 "Inventory", Pro+ CI R2
row; 28.39 part 3).  Replaces the token part of `wave1-bryan-steps.md` E1/E2: the
plan there (the Pro+ `R2_*` secrets become the staging token) would have stopped
engine reuse and the publish step, which read and write the production bucket.

## What was wrong

One Pro+ R2 key (`R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY`, Object Read & Write
on `sysmanage-proplus-artifacts`) went to every job of `build-modules.yml`: each
build leg on beast, macbookair and x13s, engine reuse, the staging downloads, the
cleanup and the publish step.  Staging (`ci-staging/`) and production (`modules/`)
are prefixes of that one bucket, and an R2 token can be limited to buckets but not
to prefixes.  So any build leg (or anything that runs on a build box while a leg
runs) could delete or replace every engine customers download.  Replacement still
fails the signature check, but deletion is an outage.

## The design

Three tokens, and staging moves to its own bucket, `sysmanage-proplus-staging`
(the name the Makefile's `R2_STAGE_BUCKET` already uses):

| Token (Cloudflare name) | Permission | Buckets | GitHub secrets (Pro+) | Used by |
|---|---|---|---|---|
| `proplus-ci-staging` | Object Read & Write | `sysmanage-proplus-staging` only | repository secrets `PROPLUS_R2_STAGING_ACCESS_KEY_ID`, `PROPLUS_R2_STAGING_SECRET_ACCESS_KEY`, plus `PROPLUS_R2_STAGING_BUCKET` = `sysmanage-proplus-staging` | the build legs' uploads (`build-*`), `cleanup-r2-staging` |
| `proplus-ci-read` | Object Read only | `sysmanage-proplus-artifacts` and `sysmanage-proplus-staging` | repository secrets `PROPLUS_R2_READ_ACCESS_KEY_ID`, `PROPLUS_R2_READ_SECRET_ACCESS_KEY` | engine reuse in the build legs (reads production `modules/`), the staging downloads of `test-s390x`, `publish-modules-r2` and `release` |
| `proplus-ci-publish` | Object Read & Write | `sysmanage-proplus-artifacts` only | **`release` environment** secrets `PROPLUS_R2_PUBLISH_ACCESS_KEY_ID`, `PROPLUS_R2_PUBLISH_SECRET_ACCESS_KEY` | the "Bundle + publish compiled modules to R2" step of `publish-modules-r2` only (`modules/`, `locks/`, `sbom/`, and `ci-unsigned/` when the job packages unsigned) |

`R2_ACCOUNT_ID` stays as it is, and so does `R2_BUCKET` (= the production bucket,
`sysmanage-proplus-artifacts`).

**The switch.**  The repository variable `R2_TOKENS_SPLIT` chooses.  Unset or
anything but `true`: every job uses the old single key, exactly as today, so
nothing breaks before the tokens exist.  `true`: each job uses its token above,
with no fallback.  A missing new secret is never replaced by the old key: the
workflow passes `MISSING:<secret name>` instead, and the step that would use it
(`.github/actions/r2-stage`, `.github/actions/engine-reuse`, the publish step)
fails with "The repository variable R2_TOKENS_SPLIT is true but the secret
<name> is not set".  Engine reuse, which otherwise never fails a job, fails in
that case too.

**Checked by** Pro+ `tests/test_r2_token_split.py` (every credential goes through
the switch, each job gets only its token, the publish token is named in the
publish job only, a missing secret fails naming it in the bash and PowerShell
paths) and `tests/test_workflow_pins.py` (the publish token sits behind the
`release` environment; build legs may read only the staging and read tokens).

**What it does not change.**  The publish job still runs on beast (`[self-hosted,
Linux, X64]`), so the publish token reaches beast while that approved job runs.
The staging token can still overwrite another run's staged files; the staging
manifests (28.39) make every download refuse a file no build leg vouched for.
`ci-unsigned/` stays in the production bucket, written by the publish token.

## Every R2 secret use (2026-12-31)

Grepped from `secrets.*` in each repository's `.github/` (workflows and composite
actions) and the scripts they call.

| Repository | Where | Job / step | Access | After the split |
|---|---|---|---|---|
| Pro+ | `build-modules.yml` `build-linux`, `build-macos`, `build-windows`, `build-linux-musl`, `build-linux-cross-compiled` | "Reuse published engines" (`engine-reuse`) | read `modules/` | `PROPLUS_R2_READ_*`, bucket `R2_BUCKET` |
| Pro+ | same five plus `build-freebsd`, `build-openbsd`, `build-netbsd`, `build-bsd-cross-compiled` | "Stage modules in R2" (`r2-stage` upload) | write `ci-staging/<run>/` | `PROPLUS_R2_STAGING_*` |
| Pro+ | `test-s390x` | `r2-stage` download | read staging | `PROPLUS_R2_READ_*`, bucket `PROPLUS_R2_STAGING_BUCKET` |
| Pro+ | `publish-modules-r2` (`release` environment) | "Download this run's modules from R2 staging" | read staging | `PROPLUS_R2_READ_*`, staging bucket |
| Pro+ | `publish-modules-r2` | "Bundle + publish compiled modules to R2" | write `modules/`, `locks/`, `sbom/`, `ci-unsigned/` | `PROPLUS_R2_PUBLISH_*` (`release` environment) |
| Pro+ | `release` (`release` environment) | `r2-stage` download | read staging | `PROPLUS_R2_READ_*`, staging bucket |
| Pro+ | `cleanup-r2-staging` | `r2-stage` purge | delete staging | `PROPLUS_R2_STAGING_*` |
| sysmanage, agent | `build-and-release.yml` `release` (`release` environment) | "Publish packages to Cloudflare R2" | read and write `sysmanage-repo` (pulls the deb tree, verifies it, uploads, reads back) | unchanged names; see "The package repository bucket" |
| sysmanage, agent | `build-and-release.yml` `attach-macos-late` (`release` environment) | publish / delete the late macOS package | write `sysmanage-repo` | as above |
| sysmanage, agent | `macos-late-tests.yml` `remove-r2` (`release` environment) | delete a removed macOS package | write `sysmanage-repo` | as above |
| docs | `prune-r2.yml` `prune` (`release` environment) | version retention (`scripts/prune-package-repo.sh`) | delete in `sysmanage-repo` | as above |
| sysmanage, agent | `prebuilt-fetch` action and the jobs that call it | `PREBUILT_R2_READ_*` | read `sysmanage-prebuilt` | already split (read here, write only in `prebuild`) |
| sysmanage, agent | `prebuilt-store.yml` (`prebuild` environment) | `PREBUILT_R2_WRITE_*` | write `sysmanage-prebuilt` | already split |

### The package repository bucket (sysmanage, agent, docs)

Every job that uses `R2_*` there already runs in the `release` environment and
needs write access: the release's pulls (the deb tree it merges into, the
read-back after upload) happen inside the same step that uploads, so a read-only
token there would hold back nothing the step's write token does not already
allow.  No rename and no workflow change: the gain is in where the secrets live
and in one token per repository (below, step 7).  R2 cannot limit a token to a
prefix, so each of the three tokens is still read-write on all of `sysmanage-repo`;
separate tokens mean one can be revoked or rolled without touching the others, and
Cloudflare's "last used" shows which repository used which.

## Bryan's steps

Order matters: everything up to step 4 changes nothing in CI (the variable is
still unset).

1. **Staging bucket.**  Cloudflare > R2 > Create bucket: `sysmanage-proplus-staging`,
   location automatic, no public access (Settings: r2.dev off, no custom domain, no
   CORS).  Settings > Object lifecycle rules: "delete objects after 7 days" on prefix
   `ci-staging/`, and "abort incomplete multipart uploads after 1 day" on the whole
   bucket.
2. **Three tokens.**  Cloudflare > R2 > Manage R2 API Tokens > Create API token, for
   each (TTL one year; copy the Access Key ID and Secret Access Key, shown once):
   * `proplus-ci-staging`: Object Read & Write; "Apply to specific buckets only":
     `sysmanage-proplus-staging`.
   * `proplus-ci-read`: Object Read only; specific buckets:
     `sysmanage-proplus-artifacts` and `sysmanage-proplus-staging`.
   * `proplus-ci-publish`: Object Read & Write; specific bucket:
     `sysmanage-proplus-artifacts`.
3. **GitHub secrets (Pro+ repository).**  Settings > Secrets and variables >
   Actions:
   * Repository secrets: `PROPLUS_R2_STAGING_ACCESS_KEY_ID`,
     `PROPLUS_R2_STAGING_SECRET_ACCESS_KEY` (the staging token),
     `PROPLUS_R2_STAGING_BUCKET` = `sysmanage-proplus-staging`,
     `PROPLUS_R2_READ_ACCESS_KEY_ID`, `PROPLUS_R2_READ_SECRET_ACCESS_KEY` (the read
     token).
   * Settings > Environments > `release` > Environment secrets:
     `PROPLUS_R2_PUBLISH_ACCESS_KEY_ID`, `PROPLUS_R2_PUBLISH_SECRET_ACCESS_KEY` (the
     publish token).  Not as repository secrets: there any job of any branch's
     workflow could read them.
   * Leave `R2_ACCOUNT_ID`, `R2_BUCKET` and (for now) `R2_ACCESS_KEY_ID` /
     `R2_SECRET_ACCESS_KEY` as they are.
4. **Flip the switch.**  Settings > Secrets and variables > Actions > Variables > New
   repository variable: `R2_TOKENS_SPLIT` = `true`.
5. **Prove it.**  Run `build-modules.yml` by hand on main with "build all platforms"
   ticked and "publish to R2" not ticked.
   **Check:** every build leg's "Stage modules in R2" passes, the staging bucket has
   `ci-staging/<run id>/`, `test-s390x` passes, engine reuse logs reused engines (or
   builds them, never an R2 error), and `cleanup-r2-staging` leaves the staging bucket
   empty of that run.  Then the next tag: `publish-modules-r2` publishes (or stages
   unsigned, once `MODULE_SIGNING_KEY` is gone) and `release` passes.
   A missing secret shows as a failed step naming it: add it and re-run.  To go back
   at once, set `R2_TOKENS_SPLIT` to `false`.
6. **Retire the old key.**  After a green tag run with the switch on: delete the Pro+
   repository secrets `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY`, then the old
   token in Cloudflare (R2 > Manage R2 API Tokens).  From then on `false` no longer
   works as a way back; tell a coding session to remove the old branch of the switch.
   Remove the old `ci-staging/` folder from the production bucket once, from the
   signing machine: `rclone purge r2proplus:sysmanage-proplus-artifacts/ci-staging`.
   **Check:** `make check-r2-bucket` still has no FAIL, and Cloudflare shows "last
   used" moving on the three new tokens only.
7. **Package repository bucket (sysmanage, agent, docs).**  Create three tokens,
   each Object Read & Write on `sysmanage-repo` only: `repo-publish-server`
   (sysmanage), `repo-publish-agent` (agent), `repo-prune-docs` (docs).  In each
   repository put its own token in Settings > Environments > `release` > secrets as
   `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` (with `R2_ACCOUNT_ID` and `R2_BUCKET`),
   delete the repository-level copies (this is also `wave1-bryan-steps.md` C2), and
   delete the old shared token once all three repositories have released with the
   new ones.  No workflow change is needed: the names stay.
   **Check:** the next release of each repository publishes, the next docs prune
   runs, and the shared token's "last used" stops moving.
8. **Build boxes and the signing machine** (outside CI, unchanged from
   `wave1-bryan-steps.md` E1 steps 3 and 4): build boxes get an `r2proplus-staging`
   rclone remote with the staging token and lose any read-write `r2proplus` remote;
   the signing machine gets `r2proplus` with the publish token.
