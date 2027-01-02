# Wave 1: Bryan's hand steps (ROADMAP 28.5 / 28.14)

Internal, for Bryan.  2026-12-24.  One ordered list of every hand step still open in ROADMAP 28.5 and 28.14, as the ROADMAP lists them.  Each step has the commands and a check.  Background: `key-inventory.md`, `engine-signing.md`, `build-boxes.md`, `distribution-incident-runbook.md`.

Ground rules for all of it: never paste a token or key into a terminal that logs to a file, a chat or an issue; create every new token with the narrowest scope and an expiry where Cloudflare or GitHub offers one; write the date in section H as you go.

Order: A (engines out), B (license server adoption), C (GitHub settings), D (the bucket and Cloudflare), E (token split and staging), F (signing machine), G (other keys), H (rotation record), I (backups, when the NAS is back), J (license server hardening of 2026-12-27: deploy, signed commits, allowlist, backups).  Each step leaves publishing working.


## A. Engines waiting for a bump and publish (28.5)

### A1. alerting\_engine and advisor\_engine (and the other engines 28.5 names)

28.5 lists version bumps + publish for alerting\_engine (OpenBAO-down rule, plugin rebuild) and advisor\_engine (unseal-escrow posture check); also automation\_engine, container\_engine, observability\_engine and the four-eyes engines.  You bumped and built alerting, advisor and the four-eyes engines on 2026-12-23; this step is to confirm they reached R2 and the license server.

Check, from the Pro+ checkout on any box with an R2 key (`R=r2proplus-ro` once D2 exists):

```
for e in alerting\_engine advisor\_engine automation\_engine container\_engine observability\_engine; do  
  v=$(python3 -c 'import json,sys;print(json.load(open(sys.argv\[1\]))\["version"\])' module-source/$e/metadata.json)  
  n=$(rclone cat $\{R:-r2proplus\}:sysmanage-proplus-artifacts/modules/INDEX.json | grep -c "^$e/$v/")  
  echo "$e $v: $n objects on R2"  
done
```

Every engine should show its current version with a non-zero count (bundles for each platform, plus `\<engine\>-plugin.iife.js` for those with a plugin).  On the license server the admin UI's module list (or `sudo -u postgres psql sysmanage\_pro -c "select code, max(version) from compiled\_module group by code"`) shows the same versions within about 10 minutes of the publish.  A zero means: `make release-\<x\>` (or the CI tag build) and publish.


## B. License server adoption (28.14 retention, the license server itself)

### B1. The prune key and the first prune dry run

`make update` installs the weekly prune units and enables the timer only when root has the `r2proplus-prune` remote.

1. Cloudflare \> R2 \> Manage R2 API Tokens \> Create: name `license-prune`, Object Read & Write, **only** bucket `sysmanage-proplus-artifacts`, client IP filter = the license server's address, no expiry or one year.

2. On license.sysmanage.org:

```
sudo rclone config          \# n) new remote: r2proplus-prune, s3, Cloudflare, the token, endpoint https://\<account\>.r2.cloudflarestorage.com  
sudo chmod 600 /root/.config/rclone/rclone.conf  
cd ~/\<your checkout\> && git pull && sudo make update
```

3. Before the first real prune, run the read-only bucket check with the server's view (it simulates the prune and flags any version servers still need):

```
sudo make -C /opt/sysmanage-professional-plus check-r2-bucket R2\_CHECK\_REMOTE=r2proplus \\  
    ALSO\_KEEP\_DIR=/opt/sysmanage-professional-plus/storage/modules  
sudo make -C /opt/sysmanage-professional-plus prune-modules-scheduled DRY\_RUN=1
```

Since 2026-12-24 the shared keep rule (`scripts/module\_retention.py`) keeps the newest build of each engine per platform, architecture AND Python slot (`abi3` is one slot), so a BSD leg that moved from 3.11 to 3.12 keeps its newest 3.11 build and `prune-drops-python-slot` should pass.  If it ever FAILs, the keep rule has regressed: do not enable the prune; tell the next coding session.

**Check:** `systemctl list-timers 'sysmanage-pro-\*'` lists `sysmanage-pro-module-prune.timer`, `-module-sync.timer` and `-integrity-check.timer`; the dry run ends with "Dry run: nothing deleted." and its "to delete" list contains no version the check flagged.

### B2. Prove the first weekly prune and a sync-timer prune

After the next Sunday 03:00 (+ up to 6 h):

```
journalctl -u sysmanage-pro-module-prune.service --since -7d | tail -40  
journalctl -u sysmanage-pro-module-sync.service --since -2d | grep -i -E 'prune|superseded' | tail  
sudo make -C /opt/sysmanage-professional-plus check-module-integrity
```

**Check:** the prune log ends "\[OK\] Prune finished, 0 failure(s)." (a failure on a locked object is expected if D3's lock rules exist, and retries next week); the integrity check exits 0 (no `registered-object-gone-from-r2`).  Paste the two summary lines into ROADMAP 28.14 "License server module retention".

### B3. TOTP MFA on the admin UI (after the wave 1 change lands)

`git pull && sudo make update` on the license server once the MFA change is merged; sign in, enroll each admin in an authenticator app, keep the recovery codes offline. **Check:** a sign-in without the code is refused.


## C. GitHub settings (28.14 inventory "release jobs' missing environment gate"; build boxes and CI)

Every release job already names `environment: release` (and Pro+ `notify-docs` since 2026-12-24); a test in each repository keeps it so.  The protection only applies to secrets stored in the environment, so:

### C1. The `release` environment in all four repositories

For sysmanage, sysmanage-agent, sysmanage-professional-plus, sysmanage-docs: Settings \> Environments \> `release` (create if missing):

- Deployment branches and tags: **Selected branches and tags**: `main` and tag `v\*`.

- Required reviewers: yourself, for sysmanage, sysmanage-agent and Pro+ (one approval per release run; GitHub lets you approve all waiting jobs at once).  Not for sysmanage-docs (`prune-r2` runs per release and weekly).

- "Prevent self-review" off (you are the only reviewer).

**Check:** a dispatch of `build-and-release.yml` from a non-main branch shows its release jobs as "waiting" or failing with "branch is not allowed to deploy".

### C2. Move the publish secrets into the environment

In each repository, Settings \> Secrets and variables \> Actions: for every secret a `release` job reads, add it under Environments \> release \> secrets with the same name and value, then delete the repository-level copy.  The lists (from the workflows): sysmanage and agent: `APT\_SIGNING\_KEY`, `APT\_SIGNING\_KEY\_ID`, `APT\_SIGNING\_PASSPHRASE`, `ALPINE\_SIGNING\_KEY`, `OPENBSD\_SIGNIFY\_KEY`, `FREEBSD\_PKG\_SIGNING\_KEY`, `R2\_\*`, `CLOUDFLARE\_API\_TOKEN`, `CLOUDFLARE\_ZONE\_ID`, `DOCS\_REPO\_TOKEN`, `APPLE\_\*`, `LAUNCHPAD\_\*`, `OBS\_\*` (keep a repository copy of OBS until C5), `COPR\_\*`, `SNAP\_STORE\_TOKEN` / `SNAPCRAFT\_STORE\_CREDENTIALS`, `HOMEBREW\_TAP\_DEPLOY\_KEY`, `WINGET\_PKGS\_TOKEN`, `AUR\_SSH\_KEY`, `DOCKERHUB\_\*`. Pro+: `MODULE\_SIGNING\_KEY\*` (until F4 deletes them), `DOCS\_REPO\_TOKEN`; the production R2 key once E2 gives the build legs their own.  Docs: `APT\_SIGNING\_\*`, `R2\_\*`.

**Check:** the next tagged release succeeds; Settings \> Secrets \> Repository secrets no longer lists any of them.

### C3. Pro+ `staging` environment for the build legs (optional, with E2)

Environment `staging`, branches `main` + tag `v\*`, no reviewers, holding the staging-only R2 token; then a coding session adds `environment: staging` to the `build-\*` and `cleanup-r2-staging` jobs.  Result: a dispatch from a feature branch gets no R2 key at all.

### C4. Branch and tag protection, CODEOWNERS

In all four: Settings \> Branches \> `main`: require a pull request or at least block force pushes and deletion; Settings \> Tags (rulesets): protect `v\*` from deletion and from creation by anyone but you.  Add `.github/CODEOWNERS` with `/.github/ @bceverly` and `/scripts/ @bceverly` and turn on "require review from Code Owners" if you use pull requests.  Pro+: Settings \> Actions \> General \> "Fork pull request workflows": leave disabled (private repo default).  Public repos: "Require approval for all outside collaborators".

**Check:** the repository's branch list shows `main` with the protected badge, and Settings \> Rules lists the `v\*` tag ruleset as Active.

### C5. Token scopes

- `AUTO\_MERGE\_TOKEN` (sysmanage, agent): make it a fine-grained token on that one repository with Contents + Pull requests write only, 1-year expiry.

- `DOCS\_REPO\_TOKEN`: fine-grained, repository sysmanage-docs only, Contents: write (what `repository\_dispatch` needs) and nothing else.

- The automation app (`SYSMANAGE\_APP\_\*`): Settings \> GitHub Apps \> the app \> Permissions: only what `pinned-python.yml` (contents, pull requests, issues write) and `rerun-runner-failures.yml` (actions write) use; installed on the three repos only.

- `CLOUDFLARE\_API\_TOKEN`: Cloudflare \> My Profile \> API Tokens: confirm it is "Zone: Cache Purge" on the one zone and nothing else.

- sysmanage `os-freshness.yml` reads `OBS\_USERNAME` / `OBS\_PASSWORD` on a schedule outside the environment (the test allows it by name): create a separate OBS account with read access only, use it there, and keep the publishing OBS account in `release`.

**Check:** each token's page shows the narrowed scope and an expiry.


## D. The bucket and the Cloudflare account (28.14 "The bucket")

### D1. Who has access, MFA, tokens, audit log

Cloudflare dashboard:

1. Manage Account \> Members: only the people who must have access; roles no broader than needed.  Remove anyone else.

2. My Profile \> Authentication: two-factor on (a security key preferred); Manage Account \> Members \> "Enforce two-factor authentication" for the account.

3. My Profile \> API Tokens and Manage Account \> Account API Tokens, and R2 \> Manage R2 API Tokens: list every token, its permissions and "last used".  Delete unused ones (the gdr-t14 `\[r2\]` remote's token is one, G1), and the Global API Key if nothing uses it (View \> Roll).  Set client IP filtering on tokens used from fixed addresses (license server).

4. Manage Account \> Audit Log: review the last 90 days for token creation or edits, R2 bucket setting changes and member changes you do not recognize.

**Check:** write the token list (names, scopes, holders) into `key-inventory.md` section 3 and the review date into section H.

### D2. A read-only checker token and the first check

1. R2 \> Manage R2 API Tokens \> Create: `proplus-readonly-check`, Object Read only, bucket `sysmanage-proplus-artifacts`.  On the box that will run the check (gdr-t14 or the license server): `rclone config` -\> remote `r2proplus-ro`.

2. My Profile \> API Tokens \> Create custom token: `r2-settings-read`, Account \> "Workers R2 Storage Read" (try "Workers R2 Storage Metadata Read" first: if the lock and lifecycle lines say SKIP with it, use Storage Read).  Save it:

```
install -d -m 700 ~/.config/sysmanage  
(umask 077; cat \> ~/.config/sysmanage/cloudflare-r2-read.token)   \# paste, Enter, Ctrl-D
```

3. Run (read-only: one listing, GETs on the bucket's settings, unauthenticated GETs that must be refused):

```
cd ~/dev/sysmanage-professional-plus  
make check-r2-bucket R2\_CHECK\_REMOTE=r2proplus-ro R2\_ACCOUNT\_ID=\<account id\>
```

**Check:** no `\[FAIL\]` lines.  Expected today: `\[WARN\] lock-none` (until D3), `\[INFO\] versioning-unsupported`.  A FAIL on `public-\*` or `anon-readable` means the bucket is public: turn off R2 \> bucket \> Settings \> Public access (r2.dev) and remove custom domains at once.

### D3. Versioning, object lock, lifecycle: what to turn on and what it changes

- **Versioning:** R2 has no S3 object versioning (Cloudflare's S3 compatibility table, December 2026).  Nothing to enable.

- **Bucket lock rules** (R2 \> bucket \> Settings \> Bucket lock rules) are R2's object lock: within the period, nobody (not the publish key, not the prune key, not you) can overwrite or delete a covered object.  Add **one rule per engine**, prefix `modules/\<engine\>/`, condition Age, e.g. 30 or 90 days.  Not a rule on `modules/` itself: every publish and prune rewrites `modules/INDEX.json`, and the lock folder (`locks/`) and CI staging (`ci-staging/`, `ci-unsigned/`) must stay deletable; the checker FAILs a rule that covers them.  Not "Indefinite": `make prune-modules` could then never delete there. What changes: a published version cannot be replaced or deleted for the period, even with a stolen write key; the prune reports objects younger than the period as failures and the next weekly run retries; a stray or bad object under an engine prefix cannot be deleted until it ages out (servers and the license server refuse unsigned ones anyway, and `ACCEPT=` silences the integrity alert meanwhile).  A new engine needs a new rule (the checker lists unlocked engines).

- **Lifecycle** (R2 \> bucket \> Settings \> Object lifecycle rules): add "delete objects after 7 days" on prefix `ci-staging/`, "delete objects after 30 days" on prefix `ci-unsigned/` (CI's unsigned output waiting for the signing machine once F4 is done; sign within the month or rebuild), and "abort incomplete multipart uploads after 1 day" on the whole bucket.  Never a delete or Infrequent Access rule on `modules/` (the checker FAILs it): it would remove engines whatever the keep rule says.

- **Public access:** r2.dev off, no custom domain, no CORS rules.

**Check:** `make check-r2-bucket ...` again: `lock-engines-covered`, no FAIL.


## E. R2 token split and the staging bucket (28.14 inventory, signing key)

**Superseded for CI (2026-12-31): follow `r2-token-split.md`.**  E2 below would have given the staging token to engine reuse and the publish step too, which read and write the production bucket.  The workflows now take three tokens behind the repository variable `R2\_TOKENS\_SPLIT`.  E1 steps 3 and 4 (the boxes' own rclone remotes) still apply.

### E1. Staging bucket and tokens

Cloudflare \> R2:

1. Create bucket `sysmanage-proplus-staging` (private, no public access).

2. Tokens: `proplus-staging-rw` (Object Read & Write, staging bucket only) and `proplus-publish-rw` (Object Read & Write, `sysmanage-proplus-artifacts` only).

3. On each build box (beast's runner user, macbookair, x13s): `rclone config` -\> remote `r2proplus-staging` with the staging token; remove the read-write `r2proplus` remote there (or point it at a read-only token if the box pulls).

4. On the signing machine (F1): remote `r2proplus` with `proplus-publish-rw`, and `r2proplus-staging` with a read token for staging.

### E2. CI

Pro+ Settings \> Secrets: replace `R2\_ACCESS\_KEY\_ID` / `R2\_SECRET\_ACCESS\_KEY` with the staging token, `R2\_BUCKET` = `sysmanage-proplus-staging` (or put them in the C3 `staging` environment).  Without `MODULE\_SIGNING\_KEY` (F4) the publish job stages unsigned output and stops.

**Check:** `rclone lsd r2proplus-staging:sysmanage-proplus-staging` works on a build box; `rclone lsd r2proplus:sysmanage-proplus-artifacts` fails there (no remote or access denied); the next CI run stages and does not publish.


## F. Signing off the publishing machines (28.14 "The signing key is not on the machines that publish")

Details and why: `engine-signing.md` "Bryan's steps".  Short form:

### F1. Choose the signing machine

One box, not a CI runner and ideally not your daily laptop.  Write its name in `key-inventory.md`.

**Check (2026-12-31):** on that box, after F2, `make check-signing-host SIGNING\_ROLE=signer STRICT\_SIGNER=1` prints `\[OK\] signing machine`.  It fails on a machine with a GitHub Actions runner installed or inside a CI job, and (strict) on an unencrypted key; `make sign-modules` runs the same check (without strict) before it signs anything.

### F2. Move the keys, encrypted

On gdr-t14:

```
install -d -m 700 ~/.sysmanage-signing  
openssl pkey -in ~/.sysmanage/module-signing-key.pem -aes256 -out ~/.sysmanage-signing/ed25519.pem  
openssl pkey -in ~/.sysmanage/module-signing-key-mldsa.pem -provparam ml-dsa.output\_formats=seed-only \\  
    -aes256 -out ~/.sysmanage-signing/mldsa.pem  
scp ~/.sysmanage-signing/\*.pem \<signer\>:.sysmanage/    \# then on the signer: chmod 600 ~/.sysmanage/\*.pem
```

Keep one encrypted copy offline (with the backup escrow).  On the signer, in its shell profile: `export SYSMANAGE\_MODULE\_SIGNING\_KEY=~/.sysmanage/ed25519.pem SYSMANAGE\_MODULE\_SIGNING\_KEY\_MLDSA=~/.sysmanage/mldsa.pem` (and `SYSMANAGE\_MODULE\_SIGNING\_PASSPHRASE\_FILE=\<mode-600 file\>` if you do not want the prompt).

**Check:** on the signer, `make verify-signed-modules` (no key), then `make pull-staged-modules sign-modules` on a tree with one unsigned build: it signs and `make verify-signed-modules` passes.

### F3. `SIGN\_ON\_BUILD=0` on the build boxes

Add `SIGN\_ON\_BUILD=0` to each build box's environment (beast: the runner's `.env`, then `sudo systemctl restart actions.runner.\*`; macbookair and x13s likewise; any box where you run `make build-modules` by hand: your shell profile).  Their loop is `make build-modules stage-modules`; the signer's is `make pull-staged-modules sign-modules publish-modules`.

**Check:** on each build box `grep -x SIGN\_ON\_BUILD=0` finds the line in the runner's `.env` (or `echo $SIGN\_ON\_BUILD` prints 0 in your shell there); the next build's log shows `package\_bundles.py` lines ending "(UNSIGNED)", and `make verify-signed-modules` on that box lists its new bundles as unsigned.  (Do not use `make -n` for this: recipe lines that call `$(MAKE)` still run under `-n`.)

### F4. Delete the `MODULE\_SIGNING\_KEY\*` secrets

Pro+ Settings \> Secrets and variables \> Actions (and the `release` environment): delete `MODULE\_SIGNING\_KEY` and `MODULE\_SIGNING\_KEY\_MLDSA`.

**Check:** the next tag run's publish job prints "No MODULE\_SIGNING\_KEY: packaging unsigned and staging for the signing machine".

### F5. Remove every other copy

On gdr-t14 (unless it is the signer), beast (your user and the runner user), macbookair, x13s and any box that ever ran `make publish-modules`:

```
shred -u ~/.sysmanage/module-signing-key.pem ~/.sysmanage/module-signing-key-mldsa.pem
```

**Check:** `ls ~/.sysmanage` shows no `module-signing-key\*` (dev keys `module-signing-dev-key\*` may stay).  On each build box (as the user that runs builds, e.g. each beast runner user), `make check-signing-host SIGNING\_ROLE=builder` prints `\[OK\] build box`: no production key at the default paths or the `SYSMANAGE\_MODULE\_SIGNING\_KEY\*` paths, and `SIGN\_ON\_BUILD=0`.  A `\[WARN\]` about the `r2proplus` remote goes away with E1-E2.  It reads file names, PEM header lines and rclone section names only.  Run on gdr-t14 on 2026-12-31 it still reports both production keys and `SIGN\_ON\_BUILD` unset (expected until F2-F5).


## G. Other keys (28.14 inventory)

### G1. gdr-t14 rclone.conf mode and the unused remote

```
chmod 600 ~/.config/rclone/rclone.conf  
rclone config            \# d) delete remote "r2"
```

Then delete the `\[r2\]` remote's token in Cloudflare (D1 step 3).

**Check:** `stat -c '%a' ~/.config/rclone/rclone.conf` prints `600`; `rclone listremotes` shows no `r2:`.

### G2. The GPG primary out of `LAUNCHPAD\_GPG\_KEY` and off gdr-t14

The package key's primary (`896EED43...0AE3`) is in the `LAUNCHPAD\_GPG\_KEY` secret (both repositories' `deploy-launchpad` job, which signs with whatever primary that secret holds, `-k"$GPG\_KEY\_ID!"`) and in gdr-t14's keyring.  Launchpad only needs a key registered on the Launchpad account, so give it its own:

1. `gpg --quick-generate-key "SysManage Launchpad uploads \<packages@sysmanage.org\>" ed25519 sign 2y`

2. `gpg --send-keys --keyserver keyserver.ubuntu.com \<new fpr\>`; Launchpad \> your profile \> OpenPGP keys: import the fingerprint and confirm the emailed token.

3. `gpg --armor --export-secret-keys \<new fpr\>` into `LAUNCHPAD\_GPG\_KEY` (both repositories, `release` environment), its passphrase into `LAUNCHPAD\_GPG\_PASSPHRASE`.  No workflow change: the job reads the key id from the imported secret.

4. Move the package primary offline: `gpg --armor --export-secret-keys 896EED439F5E9BB1FCA669A5E033E691377F0AE3 \> primary.asc` onto two encrypted offline media, then on gdr-t14 keep only the subkeys: `gpg --armor --export-secret-subkeys 896EED439F5E9BB1FCA669A5E033E691377F0AE3 \> subs.asc; gpg --delete-secret-keys 896EED439F5E9BB1FCA669A5E033E691377F0AE3; gpg --import subs.asc; shred -u subs.asc primary.asc`.

**Check:** `gpg -K 896EED439F5E9BB1FCA669A5E033E691377F0AE3` shows `sec\#` (primary absent); the next tagged release's Launchpad upload is accepted.

### G3. The license key's passphrase on the same host (decided: option c)

**Decision (Bryan, 2026-12-24): option c, accept it on the same host.**  The droplet has no TPM, so option b would be obfuscation only, and option a would stop every restart, including each `sudo make update`, until someone types the passphrase.  No code change: the service keeps reading `SMPP\_KEY\_PASSPHRASE` from `/etc/sysmanage-pro/environment`.

What it means:

- a copy of the license server's disk, a snapshot, or any backup of `/etc/sysmanage-pro/` is a copy of the license-signing key.  Treat every one of them as being as sensitive as the key: encrypted at rest, held only where you would hold the key, never in a shared or public bucket, and deleted (not just forgotten) when no longer needed;

- DigitalOcean droplet snapshots and backups of the license server count: whoever can read them in the DigitalOcean account can forge licenses;

- a compromise of the license server (root or the `www-data` service user) means the license key is leaked: `distribution-incident-runbook.md` section 3, then section 5;

- keep `/etc/sysmanage-pro/environment` and `license-signing-key.enc` at `640 root:www-data` (or tighter) and check it when you are next on the host;

- the impact stays bounded: a forged license unlocks features, it never runs code on a customer's server (engines are signed with separate keys that are not on the license server).

Revisit if the license server moves to hardware with a TPM (option b becomes real separation) or if licenses ever gain the power to run code.

The options as they were put to Bryan:

- a: enter it at start (`systemd-ask-password` in an `ExecStartPre` drop-in that exports it): real separation, but every restart (including `sudo make update`) needs you at a terminal;

- b: a systemd encrypted credential (`systemd-creds encrypt`): needs a TPM to be more than obfuscation, and a droplet has none;

- c: accept it, and keep the license server's disk and backups as sensitive as the key (licenses cannot run code on a customer's server).

### G4. The docs `prune-r2` delete rights and `DOCS\_REPO\_TOKEN`

1. Cloudflare: token `docs-repo-prune`, Object Read & Write, bucket `sysmanage-repo` only; put it in sysmanage-docs' `release` environment as `R2\_ACCESS\_KEY\_ID` / `R2\_SECRET\_ACCESS\_KEY` (replacing a shared one).

2. `DOCS\_REPO\_TOKEN`: C5 (fine-grained, sysmanage-docs only).

3. Docs `main` protection (C4), so a holder of `DOCS\_REPO\_TOKEN` cannot change what the prune runs (`repository\_dispatch` runs `main`'s workflow).

**Check:** the token list shows `docs-repo-prune` scoped to one bucket; the next release's prune run succeeds.


## H. Rotation record (28.14 inventory: "when each was last rotated is not recorded")

Fill in `key-inventory.md` section 6 (dates from Cloudflare's token pages, GitHub's secret "Updated" dates, `gpg -k` creation dates, the certificates' validity) and set a reminder for each "next due":

| Key | Last rotated | Next due |
| - | - | - |
| Engine signing pair (Ed25519 + ML-DSA-87) | Never | on exposure only (rotation = server release) |
| License signing key | Never | on exposure only |
| Package GPG signing subkey | Never | subkey expiry |
| R2 tokens (each) | Never | 1 year |
| GitHub tokens (`AUTO\_MERGE\_TOKEN`, `DOCS\_REPO\_TOKEN`, store tokens) | Never | their expiry |
| Apple Developer ID certificates, notary key | Never | certificate expiry |
| License server TLS | automatic (Let's Encrypt) |  |



## I. License server backups (28.14 "The license server itself"; when the NAS is back)

Since 2026-12-27 the license server also makes its own encrypted nightly backup (section J, steps J5-J8); restate through SysManage stays a second, whole-host layer.  Believed covered by restate; unverifiable while the NAS is down. When it is back:

1. In SysManage, open license.sysmanage.org's host \> Backups: the newest backup's time and size, and the paths it covers: `/etc/sysmanage-pro` (key, environment), `/opt/sysmanage-professional-plus/storage`, `/var/lib/sysmanage-pro`, and a database dump (a file-level copy of a running PostgreSQL is not a backup: confirm a `pg\_dump` runs before the capture, or add one as a pre-backup script).

2. Restore drill: restore the newest backup to a lab VM on beast (not prod), start PostgreSQL from the dump, `SELECT count(\*) FROM license;` matches production, and the license key decrypts with the passphrase (start the service on the VM and validate one license against it).

**Check:** the drill's counts match; note the date in ROADMAP 28.14 "The license server itself".


## J. License server hardening (28.14 "The license server itself", 2026-12-27)

The code is in Pro+ (unpushed until you push it).  Do J1 first; the rest in any order.  Nothing here needs `sudo` on any machine but the license server.

### J1. Decide about signed commits BEFORE you push this change

From the push after this one, the license server's cron (`pull-register.sh`) deploys a new commit only if its tip is signed by a key enrolled there (fail-closed).  You do not sign commits today, so pick one:

- **Recommended: sign.**  On gdr-t14 (and any machine you push Pro+ from):

- ```
git config --global gpg.format ssh  
git config --global user.signingkey ~/.ssh/id\_ed25519.pub  
git config --global commit.gpgsign true  
git config --global tag.gpgsign true
```

- then J3 on the license server.  Merges made on GitHub's web page are signed by GitHub's key, not yours: push a signed commit on top to deploy them.

- **Or keep deploying unsigned**, on purpose: in J2 add `REQUIRE\_SIGNED\_COMMITS=0` to root's crontab line (Pro+ `docs/license-server-deploy-signing.md`, "Turning it off").

**Check:** `git log -1 --show-signature` on gdr-t14 shows `Good "git" signature`.

### J2. Deploy

```
ssh license.sysmanage.org  
cd ~/dev/sysmanage-professional-plus && git pull && sudo make update
```

It also: masks rpcbind (already masked by hand on 2026-12-23: it reports "masked") and lists any listener other than ssh and nginx; installs the nginx site with an OPEN admin allowlist (nobody is locked out); installs the nightly backup timer and `/etc/sysmanage-pro/backup.conf`; gives `alembic.ini` and the other top-level files in `/opt` to root (they were www-data's: a privilege escalation, fixed); migrates the database to 005 (`module\_load\_report`). **Check:** the output ends with `Update complete!`; `\[WARN\] Backups: NOT configured` is expected until J5; `host hardening: listeners are as expected`.

### J3. Enroll your commit-signing key

```
scp ~/.ssh/id\_ed25519.pub license.sysmanage.org:signing-key.pub  
ssh license.sysmanage.org  
cd ~/dev/sysmanage-professional-plus  
sudo make enroll-commit-signer SSH\_KEY=$HOME/signing-key.pub PRINCIPAL=\<your git email\>
```

**Check:** push a signed commit; within 15 minutes the pull-register log (`/var/log/sysmanage-proplus-pull-register.log`) shows `SUCCESS: full update to \<sha\>`. Push an unsigned one (an empty commit) to see the refusal mail, then a signed one on top.

### J4. The admin allowlist (optional)

```
sudo vim /etc/sysmanage-pro/admin-allowlist     \# one address or network per line  
sudo make -C ~/dev/sysmanage-professional-plus admin-allowlist
```

**Check:** the admin UI opens from your address and answers 403 from another (a phone off Wi-Fi); `curl -s https://license.sysmanage.org/health` still answers from anywhere.  Locked out: SSH in, `sudo rm /etc/sysmanage-pro/admin-allowlist && sudo make -C ~/dev/sysmanage-professional-plus admin-allowlist`.

### J5. The backup key (on gdr-t14, kept offline)

```
gpg --quick-generate-key "SysManage license server backups \<you@example.org\>" future-default default never  
gpg --armor --export "SysManage license server backups" \> backup-recipient.asc  
gpg --armor --export-secret-keys "SysManage license server backups" \> backup-private.asc   \# offline, then shred  
scp backup-recipient.asc license.sysmanage.org:  
ssh license.sysmanage.org sudo install -m 0644 -o root -g root backup-recipient.asc /etc/sysmanage-pro/backup-recipient.asc
```

### J6. The off-host copy (Cloudflare)

1. R2 \> Create bucket `sysmanage-license-backups` (private, no public URL).

2. Its Settings: a lifecycle rule "delete objects after 90 days", and a bucket lock rule "retain 30 days" (the license server then cannot delete or replace a backup younger than 30 days, even with its token).

3. Manage R2 API tokens \> Create: Object Read & Write, that bucket only, an expiry.

4. On the license server: `sudo rclone config` (new remote `r2licbackup`, type s3, provider Cloudflare, the token, endpoint `https://\<account id\>.r2.cloudflarestorage.com`), then `sudo vim /etc/sysmanage-pro/backup.conf` and set `BACKUP\_REMOTE=r2licbackup:sysmanage-license-backups/daily`.

### J7. First backup

```
sudo systemctl start sysmanage-pro-backup.service  
sudo journalctl -u sysmanage-pro-backup -n 20  
sudo make -C ~/dev/sysmanage-professional-plus backup-status
```

**Check:** `backup written: ... encrypted to \<your fingerprint\>; off-host copy: r2licbackup:...`, and the object is listed in the bucket.

### J8. Restore test (now, then monthly)

```
rclone copy r2licbackup:sysmanage-license-backups/daily/\<newest\>.tar.gz.gpg ~/.cache/  
cd ~/dev/sysmanage-professional-plus  
make backup-restore-test FILE=$HOME/.cache/\<newest\>.tar.gz.gpg
```

(gdr-t14 needs read access to that bucket: a separate read-only token in your own rclone config.)  **Check:** `restore test passed: ... every count as backed up`. Write the date in section H.

### J9. Customer load reports

Nothing to do: servers from the next sysmanage release report what they run with each version check (`module\_load\_report` on the license server; runbook section 7).  Customers can turn it off with `license.report\_loaded\_modules: false`.

