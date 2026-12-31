# Engine signing off the publishing machines

Internal, for Bryan.  2026-12-20 (ROADMAP 28.14 "Signing key not on publishing
machines").  Companion to `key-inventory.md`.  When something leaks or a machine is
compromised: `distribution-incident-runbook.md`.  What each build box and workflow
can reach, provenance and reproducible builds: `build-boxes.md`.  Every open hand
step, in order: `wave1-bryan-steps.md`.

## Why

Until today every machine that ran `make publish-modules` signed what it published,
so the two engine signing keys (Ed25519 and ML-DSA-87) were on gdr-t14, in the Pro+
GitHub secrets for the beast runner, and on any other box that ever published.  Each
copy is a place from which someone can sign an engine every Pro+ server will load.
The R2 token those boxes use can also write and delete the production bucket.

## Design

```
build boxes (beast, macbookair, x13s, CI)          signing machine (one)
  SIGN_ON_BUILD=0                                    holds both signing keys, encrypted
  make build-modules   -> unsigned bundles           holds the production R2 token
  make stage-modules   -> staging bucket  ------->   make pull-staged-modules
     (staging-only R2 token)                         make sign-modules   (lists, signs, verifies)
                                                     make publish-modules (verify gate, then prod)
```

* **Build boxes hold no signing key.**  With `SIGN_ON_BUILD=0`, `package_bundles.py
  --unsigned` writes payload-only bundles (the manifest without signatures) and
  `build-plugins` skips `sign-plugins`.
* **Staging is a different bucket with a different token** (`R2_STAGE_REMOTE`,
  default `r2proplus-staging`; `R2_STAGE_BUCKET`, default
  `sysmanage-proplus-staging`).  A stolen build-box token can fill staging with
  junk, which the signer sees in `sign-modules`' list, but cannot touch what servers
  download.
* **Publishing signs nothing and needs no key.**  `make publish-modules` runs
  `scripts/verify_signed_artifacts.py` first: every bundle and plugin under
  `storage/modules` must carry both signatures from the public keys in
  `scripts/module_signing_trust.json` (a test holds that file equal to the keys
  compiled into the server), every file hash must match, and the signed identity
  (code, version, platform, Python) must equal the path it sits at.  An unsigned or
  wrongly signed artifact stops the publish.  The CI publish job runs the same gate.
* **CI without the key** packages unsigned, stages to
  `r2proplus:$R2_BUCKET/ci-unsigned/$GITHUB_SHA` and stops before the production
  publish, so deleting the GitHub secrets does not break the workflow.
* **Encrypted keys.**  `scripts/module_signing.py` loads an encrypted PEM; the
  passphrase comes from the file named by `SYSMANAGE_MODULE_SIGNING_PASSPHRASE_FILE`,
  or a prompt on a terminal.
* **Downgrade floor.**  A release can carry `minimum_version` in an engine's
  metadata; `package_bundles.py` signs it into the manifest and servers refuse
  anything older.  Use it when an old engine has a security bug.
* **Default unchanged.**  `SIGN_ON_BUILD` defaults to 1, so nothing changes until the
  steps below are done.

## Development key for local builds (2026-12-20, ROADMAP 28.6)

A local `make build-modules` / `package-bundles` / `sign-plugins` on a dev box
signs with a separate **development** pair, never the production keys:

* `scripts/module_signing.py` `load_signing_keys` picks the pair.  Without the
  release flag it loads `~/.sysmanage/module-signing-dev-key.pem` and
  `~/.sysmanage/module-signing-dev-key-mldsa.pem` (or the files named by
  `SYSMANAGE_MODULE_SIGNING_DEV_KEY` / `SYSMANAGE_MODULE_SIGNING_DEV_KEY_MLDSA`),
  and refuses if either public half is in `scripts/module_signing_trust.json`
  (a production key copied into the dev slot) or if
  `SYSMANAGE_MODULE_SIGNING_KEY` / `_MLDSA` is set (a production key pointed at
  by mistake).
* **Release flag** `SYSMANAGE_MODULE_SIGNING_RELEASE=1`: loads the production
  keys as before (`SYSMANAGE_MODULE_SIGNING_KEY` / `_MLDSA`, else
  `~/.sysmanage/module-signing-key*.pem`) and refuses unless both are production
  anchors, so a release cannot ship dev-signed bundles.  `make sign-modules`
  sets it (target-specific export); the Pro+ release workflow
  (`build-modules.yml`, "Bundle + publish compiled modules to R2") exports it
  next to the key paths.  Nothing else sets it.
* **Production servers do not trust the dev pair.**  It is not in
  `module_signature._TRUSTED_KEYS` / `_TRUSTED_PQ_KEYS` nor in
  `module_signing_trust.json`, so the publish gate (`verify_signed_artifacts.py`)
  also refuses anything dev-signed: a dev build cannot be published by accident.
* **A dev server trusts it only by explicit config:** `license.dev_module_trust_file`
  in its sysmanage.yaml names a JSON file of public keys
  (`backend/licensing/dev_trust.py`).  The file only adds keys (no check is
  switched off), must be owned by root and not group- or world-writable (else it
  is ignored and the error logged), and every server process that uses it logs a
  warning saying development keys are trusted.

### Bryan's steps (dev key)

1. On gdr-t14, in the Pro+ checkout (writes three files, refuses to overwrite):
   ```
   cd ~/dev/sysmanage-professional-plus
   .venv/bin/python scripts/gen_module_signing_key.py --dev
   ```
   It writes `~/.sysmanage/module-signing-dev-key.pem` and
   `~/.sysmanage/module-signing-dev-key-mldsa.pem` (0600, unencrypted: it signs
   nothing a customer runs) and `~/.sysmanage/module-signing-dev-trust.json` (the
   public halves).  No backup is needed: if lost, generate a new pair and replace
   the trust file.  Copy the two dev PEMs to any other box you build on locally.
2. Trust it on the dev server only:
   ```
   sudo install -d -m 755 -o root /etc/sysmanage
   sudo install -m 644 -o root ~/.sysmanage/module-signing-dev-trust.json /etc/sysmanage/module-signing-dev-trust.json
   sudo vim /etc/sysmanage.yaml
   ```
   and under `license:` add
   `dev_module_trust_file: /etc/sysmanage/module-signing-dev-trust.json`.
   Restart the server; its log says "DEVELOPMENT module signing keys are trusted".
3. The local lab-proof loop is otherwise unchanged:
   `make build-modules SKIP_MODULES_VERSION_FIX=1`, `.venv/bin/python
   scripts/package_bundles.py`, `./scripts/install-modules-local.sh <engine>`,
   plugins via `make build-<x>-plugin` + `make sign-plugins`, restart.  These now
   carry dev signatures, which load on this server only.
4. Boxes that still sign on build **and** publish by hand (before the
   signing-machine steps below are done) must say so explicitly:
   `export SYSMANAGE_MODULE_SIGNING_RELEASE=1` in that box's build environment,
   with the production keys where they are today.  Without it their bundles are
   dev-signed and `make publish-modules` refuses them (loud, not silent).  Once
   the signing machine exists, only `make sign-modules` there uses the flag.
5. Never put `dev_module_trust_file` in a production or customer sysmanage.yaml,
   and never add the dev public keys to `_TRUSTED_KEYS` or
   `module_signing_trust.json`.

## What a server checks (for reference)

Signature (both layers when present), every file hash, identity, never older than
the newest version it has run (`<modules>/.engine-floor.json`) or the signed
`minimum_version`, never newer than the server supports.  On any failure the running
engine keeps running, the refusal goes to the log and the audit log, and the admin
banner says why.  The air-gap overlay goes through the same code
(`python -m backend.licensing.engine_install`).  An operator who really wants an
older build: `python -m backend.licensing.engine_floor allow <code> <version>`
(`plugin:<code>` for a plugin), as the server's user, from its install directory.

## Bryan's steps

Do them in this order; each step leaves publishing working.

1. **Choose the signing machine.**  One box, ideally not a daily driver and not a CI
   runner.  gdr-t14 is acceptable if nothing else is available, but then step 6
   applies to the others only.

2. **Create the staging bucket and split the R2 tokens** (Cloudflare dashboard,
   R2 > Manage API tokens):
   * bucket `sysmanage-proplus-staging`;
   * token "proplus-staging-rw": Object Read & Write on `sysmanage-proplus-staging`
     only;
   * token "proplus-publish-rw": Object Read & Write on the production Pro+ bucket
     only, for the signing machine;
   * on each build box add an rclone remote named `r2proplus-staging` with the
     staging token (`rclone config`), and remove the read-write `r2proplus` remote
     from build boxes (or point it at a read-only token if the box needs to pull).

3. **Move the keys to the signing machine, encrypted.**  On gdr-t14:
   ```
   install -d -m 700 ~/.sysmanage-signing
   openssl pkey -in ~/.sysmanage/module-signing-key.pem -aes256 -out ~/.sysmanage-signing/ed25519.pem
   openssl pkey -in ~/.sysmanage/module-signing-key-mldsa.pem -provparam ml-dsa.output_formats=seed-only -aes256 -out ~/.sysmanage-signing/mldsa.pem
   ```
   The `-provparam ... seed-only` matters: without it OpenSSL writes the ML-DSA key
   in its seed-plus-expanded form, which the signer's `cryptography` library cannot
   read (checked 2026-12-20 with a throwaway key; with the option it loads).
   Copy the two encrypted files to the signing machine over ssh (`scp`), into
   `~/.sysmanage/` there, mode 600, and keep an encrypted copy offline (the backup
   escrow).  On the signing machine either type the passphrase when prompted or keep
   it in a mode-600 file outside the repo and
   `export SYSMANAGE_MODULE_SIGNING_PASSPHRASE_FILE=<that file>`; point
   `SYSMANAGE_MODULE_SIGNING_KEY` / `SYSMANAGE_MODULE_SIGNING_KEY_MLDSA` at the
   files.  Check it: `make verify-signed-modules` (no key needed) then a
   `make sign-modules` on a tree with one unsigned build.  `make sign-modules` now
   refuses to run on a machine with a GitHub Actions runner installed or inside a CI
   job (`scripts/check_signing_host.py --role signer`, 2026-12-31), and warns about
   an unencrypted key; `make check-signing-host SIGNING_ROLE=signer STRICT_SIGNER=1`
   refuses that too.

4. **Switch the build boxes.**  In each build box's environment (or the beast runner's
   `.env`) set `SIGN_ON_BUILD=0`.  Their loop becomes `make build-modules
   stage-modules`.  The signer's loop is `make pull-staged-modules sign-modules
   publish-modules`.

5. **Delete the GitHub secrets** `MODULE_SIGNING_KEY` and `MODULE_SIGNING_KEY_MLDSA`
   from sysmanage-professional-plus (Settings > Secrets and variables > Actions).
   CI then stages unsigned output under `ci-unsigned/<sha>` instead of publishing.
   Replace the Pro+ `R2_*` secret values with the staging-only token from step 2.

6. **Remove every other copy of the keys.**  On gdr-t14 (unless it is the signer) and
   on beast, macbookair, x13s and any machine that ever ran `make publish-modules`:
   `shred -u ~/.sysmanage/module-signing-key.pem ~/.sysmanage/module-signing-key-mldsa.pem`
   (and the same under the runner user's home on beast).  `ls ~/.sysmanage` should
   then show no `module-signing-key*`, and `make check-signing-host
   SIGNING_ROLE=builder` on each build box prints `[OK] build box` (no production
   key, `SIGN_ON_BUILD=0`; a warning while the box still has the production
   `r2proplus` remote).

7. **Tighten the rest of gdr-t14** (from the inventory): `chmod 600
   ~/.config/rclone/rclone.conf`; delete the unused `[r2]` remote and revoke its
   token in Cloudflare.

8. **Release jobs** (not engines, but the same class of risk): in sysmanage and
   sysmanage-agent create a GitHub environment `release` (Settings > Environments)
   with yourself as required reviewer and "Selected branches and tags: main, v*", and
   tell the next coding session to add `environment: release` to the release jobs;
   then move `APT_SIGNING_KEY`, the R2 write keys and the store tokens into that
   environment.

9. **License server:** decided 2026-12-24 (`wave1-bryan-steps.md` G3, option c):
   `SMPP_KEY_PASSPHRASE` stays in `/etc/sysmanage-pro/environment` on the same host
   (the droplet has no TPM, so a systemd credential would be obfuscation only, and
   prompting at start would block every `make update`).  A copy of the license
   server's disk or of its backups is therefore a copy of the license key: keep them
   as sensitive as the key.

10. **Done:** `REQUIRE_PQ_SIGNATURE = True` in `backend/licensing/module_signature.py`
    (checked 2026-12-24): a stolen Ed25519 key alone is not enough.  The two private
    keys still live side by side, so this protects against a partial leak only.

## Rotation (if a signing key is ever exposed)

Full procedure, including who loaded what and what to tell customers:
`distribution-incident-runbook.md` section 2.

Generate the new pair on the signing machine, add the new public keys to
`module_signature._TRUSTED_KEYS` and `scripts/module_signing_trust.json` next to the
old ones, release the server, re-sign everything with the new keys, then remove the
old public keys in the following release.  Set `minimum_version` on each engine to
the first version signed with the new key, so nothing signed with the old one can be
served again.

## The license server's own checks (2026-12-23, ROADMAP 28.14)

A customer's server refuses anything unsigned, but the license server used to take
whatever R2 held.  With only a builder's R2 write key, an unsigned "9.9.9" was pulled,
registered and advertised as the newest version, and an hour later the module-sync
prune deleted the genuine version it now counted as superseded (proven on a lab copy
with the license server's own scripts, 2026-12-23).  Now:

* **Signature gate** (Pro+ `scripts/artifact_gate.py`, the release public keys in
  `scripts/module_signing_trust.json`).  `sync_modules.py` checks every pulled bundle
  and plugin; a refused file is deleted, logged as an ERROR, recorded in
  `storage/modules/.refused.json` and never pulled again or counted by the keep rule.
  Files a publish never writes (scripts, bare `.so`, other names) are not even
  downloaded.  `register_modules.py` and the admin API's register and scan endpoints
  register only what passes.  If the gate cannot load, nothing is pulled or
  registered.
* **Integrity check** (Pro+ `scripts/check_module_integrity.py`, hourly
  `sysmanage-pro-integrity-check.timer`, root, the read-only R2 key).  It compares R2's
  listing (size and MD5), the registered rows and files (SHA-512) and the signatures.
  It writes `/var/lib/sysmanage-pro/integrity/last-report.json`, exits 2 on any alert
  (the unit shows as failed), and mails `INTEGRITY_ALERT_EMAIL` (set in
  `/etc/sysmanage-pro/environment`) through `sendmail` when that exists.  Its first run
  records the bucket as the baseline: old history is not downloaded, and from then on
  any change to it alerts.
* **Ownership.**  `make update` now gives the installed code and venv to root, and
  only `storage/` to `www-data`.  Before, nginx's `www-data` workers could rewrite
  scripts that root runs every 10 minutes.

### When the integrity check alerts

| Code | What it means | What to do |
|---|---|---|
| `refused-by-sync`, `r2-object-unsigned` | an unsigned or wrongly signed file is in R2 | A build box or CI key published it.  Do not re-sign it.  Find the writer (Cloudflare R2 audit log, build box logs), rotate that R2 token, delete the object with the prune key. |
| `r2-unexpected-object` | a file a publish never writes is in R2 | Same as above.  If it is a known leftover, delete it, or `sudo make -C /opt/sysmanage-professional-plus check-module-integrity ACCEPT="<path>"`. |
| `r2-object-replaced`, `r2-differs-from-registered` | a published object changed | Customers' servers refuse the changed bytes (signature), but treat it as an R2 write-key compromise: restore the original from a build box's `storage/modules` and rotate the token. |
| `r2-object-not-in-index`, `r2-version-without-fingerprint` | a signed object appeared without a publish | Signed but not published normally: treat as a signing-key exposure (see Rotation).  One known harmless cause: a build box's `make publish-modules` copied an older, superseded build left in its `storage/modules` (the fingerprint is written for the current version only; backup_engine 1.0.25 and virtualization_engine 1.7.48 on 2026-12-23).  Check the ledger's `first_seen` matches that publish and `verified` is true, then `ACCEPT` the paths.  `module_fingerprint.py record` now refuses to publish such a folder. |
| `registered-file-changed`, `registered-file-unsigned`, `registered-file-missing` | the license server's own copy changed | The license server is compromised or its disk is failing.  Stop the service, compare with R2, restore with `sudo make update`. |
| `registered-object-gone-from-r2` | customers' signed links will fail | Republish that version from a build box or the signer. |
| `download-volume`, `download-addresses` | one license fetches far more than an update needs, or from many addresses | A shared or leaked license key: contact the customer, revoke and reissue. |

Thresholds: `--max-downloads` (2000 a day) and `--max-addresses` (10 a day) in the
`check-module-integrity` target.

## The bucket (2026-12-24, ROADMAP 28.14)

`make check-r2-bucket` (Pro+ `scripts/check_r2_bucket.py` + `r2_bucket_lib.py`) is a
read-only check of the bucket's own settings: one `rclone lsf` listing and GETs on the
Cloudflare API, never a write.  It reports:

* versioning: R2 has none over S3 (Cloudflare's S3 compatibility table, December
  2026), so the **bucket lock rules** are read instead: each `modules/<engine>/`
  prefix should be locked (Age, not Indefinite, or the prune can never delete), and
  a rule may not cover `modules/INDEX.json`, `locks/` or CI staging (FAIL: a publish
  or prune would break);
* lifecycle rules (FAIL if one deletes or demotes anything under `modules/`);
* public access: the r2.dev URL, custom domains, CORS rules, and unauthenticated
  GETs of `modules/INDEX.json` that must be refused;
* what `make prune-modules KEEP=5` would delete today, checked against: the newest
  build per (engine, platform, arch, **Python**) (the shared keep rule looks at
  platform/arch only), a `NEEDED=<json>` list (versions servers downloaded
  recently), and with `ALSO_KEEP_DIR` what the license server holds on disk (a
  hand-run prune from a build box does not see it); objects still under a lock
  rule are counted.

Inputs: `R2_CHECK_REMOTE` (an rclone remote with a READ-ONLY key), `R2_ACCOUNT_ID`,
and a Cloudflare API token with "Workers R2 Storage Read" in
`CLOUDFLARE_R2_READ_TOKEN_FILE` (default `~/.config/sysmanage/cloudflare-r2-read.token`,
mode 600; without it the settings lines are SKIP).  Exit 0 = no FAIL, 2 = a FAIL,
1 = could not list.  Tests: Pro+ `tests/test_check_r2_bucket.py` (stubbed rclone and
API).  The Cloudflare account checklist (members, MFA, tokens, audit log, enabling
lock rules and lifecycle, and what that changes for the prune) is
`wave1-bryan-steps.md` section D.
