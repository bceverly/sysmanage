# Signing and publishing key inventory

Internal, for Bryan.  Written 2026-12-20 (ROADMAP 28.14 "Inventory").  Fingerprints,
paths, owners and permissions only: no private key material was read to write it.
Where a fact could not be checked (a GitHub secret's value, anything that needs
`sudo` on license.sysmanage.org) the row says so.

Narrowing marked **[done]** is in the repositories as of this date; everything else
is on Bryan's list in `engine-signing.md` ("Bryan's steps").

**Completed 2026-12-31:** every secret name referenced by the four repositories'
workflows is now listed here (checked by grepping `secrets.*` in each `.github/`;
values never read), plus the license server's own secrets (sections 1, 1b, 2, 3, 4
and the new 4b), and section 7 says how each one is rotated and what has to change
after.  Rows marked "not verified live" need `sudo` on the license server.

## 1. Keys that decide what a customer's server runs

| Key | Where it lives | Who can use it | If stolen | Narrowing |
|---|---|---|---|---|
| **Engine/plugin signing, Ed25519** (public SHA-256 of raw key `fbc41e40...6e52`, b64 `CZrf8CRZPtwC...`) | gdr-t14 `~/.sysmanage/module-signing-key.pem`, bceverly 0600, **unencrypted**; Pro+ GitHub secret `MODULE_SIGNING_KEY` (job `publish-modules-r2`, self-hosted runner on beast, tag or dispatch from main, no environment); any other box that has ever run `make publish-modules` (they signed on publish until today) | bceverly on gdr-t14; anyone who can run a workflow on main in the Pro+ repo; anyone with a shell on beast while that job runs | With the ML-DSA-87 key (both are in the same places), sign an engine every Pro+ server loads, as root-equivalent code inside the server.  Highest-value key.  (2026-12-24: `REQUIRE_PQ_SIGNATURE = True` in `module_signature.py`, so a server needs both signatures; the two keys still sit side by side, so one theft yields both) | **[done]** publish no longer signs; publish gate needs public keys only; build boxes can package unsigned (`SIGN_ON_BUILD=0`); encrypted PEM supported.  Open: move to one signing machine, encrypt, delete the GitHub secret and every other copy |
| **Engine/plugin signing, ML-DSA-87** (public SHA-256 `4aad0f07...4fb7`, b64 `D1Qv6XLbzm+M...`) | gdr-t14 `~/.sysmanage/module-signing-key-mldsa.pem`, bceverly 0600, unencrypted (seed form); Pro+ secret `MODULE_SIGNING_KEY_MLDSA`, same job | as above | Half of what a server needs (`REQUIRE_PQ_SIGNATURE = True`): useless without the Ed25519 key, but stored beside it | as above |
| **Engine/plugin signing, DEVELOPMENT pair** (Ed25519 + ML-DSA-87, 2026-12-20; not generated yet: Bryan's step in `engine-signing.md`) | the developer's box: `~/.sysmanage/module-signing-dev-key.pem` and `module-signing-dev-key-mldsa.pem`, 0600; public halves in `~/.sysmanage/module-signing-dev-trust.json` and, on a dev server, `/etc/sysmanage/module-signing-dev-trust.json` (root, 644) | local `make build-modules` / `sign-plugins` without `SYSMANAGE_MODULE_SIGNING_RELEASE=1` | Sign an engine that loads only on servers whose sysmanage.yaml sets `license.dev_module_trust_file` to that public key file: no production or customer server.  The publish gate refuses its signatures | **[done]** never in the compiled anchors or `module_signing_trust.json`; the signer refuses a production key without the release flag and a non-production key with it |
| **License signing, ES512 / P-521** (public DER SHA-256 `c5d939ec452981afbb01c47ac4acee33c36aaa2f6bd055277e24bca1f9c93015`) | license.sysmanage.org `/etc/sysmanage-pro/license-signing-key.enc` (AES-256-GCM), passphrase `SMPP_KEY_PASSPHRASE` in `/etc/sysmanage-pro/environment` **on the same host**; `setup-production.sh` leaves both `640 root:www-data` (not verified live: needs sudo) | root and www-data on the license server, i.e. the license service itself and anything that compromises it | Forge any license: unlocks every Pro+ / Enterprise feature on any server, and identifies a customer falsely.  Does not let anyone run code (engines are signed separately) | **[done]** servers now pin this key (`backend/licensing/public_key.py` `_PINNED_KEYS`): before, the key was trusted on first use from `phone_home_url/v1/public-key`, so whoever answered that URL chose the key.  **Decided 2026-12-24 (option c, `wave1-bryan-steps.md` G3):** the passphrase stays on the same host (the droplet has no TPM; prompting would block every `make update`), so the license server's disk, snapshots and backups are as sensitive as the key itself |
| **License signing, ML-DSA-87** (the post-quantum signature every license key also carries; key id in the license header `pq.kid`) | license.sysmanage.org `/etc/sysmanage-pro/license-signing-key-mldsa.enc` (yaml `signing.pq_key_file`), encrypted with the same `SMPP_KEY_PASSPHRASE` (`scripts/generate_pq_keypair.py`) (not verified live: needs sudo) | as above | Half of a forged license: servers require both signatures (`backend/licensing/license_pq.py` `REQUIRE_PQ_SIGNATURE = True`, when the ES512 key is pinned); with the ES512 key, a full forgery.  Same host, same passphrase, so in practice it leaks with the ES512 key | Same decision G3 as the ES512 key |
| **License server TLS** | license.sysmanage.org `/etc/letsencrypt/live/license.sysmanage.org/privkey.pem` (Let's Encrypt) | root there | Impersonate the license server: serve bundles (still need the signing keys), see license phone-home traffic | Normal Let's Encrypt rotation; nothing new |

## 1b. Release checksum signing keys

| Key | Where it lives | Who can use it | If stolen | Narrowing |
|---|---|---|---|---|
| **Release ML-DSA-87** (`SHA512SUMS.txt.pq.sig`; public half at `https://sysmanage.org/keys/sysmanage-release-mldsa87.pem`) | GitHub secret `RELEASE_PQ_SIGNING_KEY` in sysmanage, sysmanage-agent and Pro+ (the `release` environment's jobs; `scripts/release-pq-sign.sh`) | release jobs | Sign a checksum list for a tampered release download that a careful customer checks against our key.  Engines and packages have their own signatures, so it fools only someone verifying a download by hand | Made 2026-12-26.  Same key in three repositories: one theft covers all three |
| **Pro+ release Ed25519** (`SHA512SUMS.txt.ed25519.sig`; public half pinned in Pro+ `scripts/release-classical-public-key.pem`, published at `https://sysmanage.org/keys/sysmanage-proplus-release-ed25519.pem`) | Pro+ GitHub secret `RELEASE_CLASSICAL_SIGNING_KEY` (`release` environment; `scripts/release-classical-sign.sh`) | the Pro+ `release` job | As above, for the Pro+ GitHub release only (private repository) | Made 2026-12-26, pinned 2026-12-29: only the pinned key may sign |

## 2. Keys that decide what a customer's package manager installs

| Key | Where it lives | Who can use it | If stolen | Narrowing |
|---|---|---|---|---|
| **SysManage package GPG** `896EED439F5E9BB1FCA669A5E033E691377F0AE3` (signing subkey `4B12D2FD5A46E21E`): apt `InRelease`, RPM signatures, Flatpak | Subkey: GitHub secret `APT_SIGNING_KEY` in sysmanage and sysmanage-agent (release jobs).  Primary: GitHub secret `LAUNCHPAD_GPG_KEY` (agent `debsign` pins it with `!`), and gdr-t14's GnuPG keyring.  Workflow comments say the primary is offline: it is not | Since 2026-12-22 every job of both release workflows that reads a publish or signing secret is under the `release` environment (required reviewers once Bryan creates it, see the row below); until the secrets move into that environment, a workflow file on another branch can still read them as repository secrets | Sign packages every repo.sysmanage.org / RPM / Flatpak user installs as root.  With the primary, also new subkeys and Launchpad uploads | Signs `repodata/repomd.xml.asc` too since 2026-12-22 (`scripts/sign-rpm-repodata.sh`, agent release and the docs prune job), so dnf runs with `repo_gpgcheck=1`.  Open: create the `release` environment and move these secrets into it; take the primary out of `LAUNCHPAD_GPG_KEY` (sign Launchpad uploads with the subkey) and off gdr-t14 into offline storage |
| **Alpine package key, RSA 4096** (`sysmanage-release`; public half at `repo.sysmanage.org/{agent,server}/alpine/sysmanage-release.rsa.pub`) | GitHub secret `ALPINE_SIGNING_KEY` (PEM) in sysmanage and sysmanage-agent, read only by the `release` job (`scripts/sign-release-packages.sh` re-signs every .apk there; the build legs sign with a throwaway key, `installer/alpine/abuild-key.sh`) | the `release` environment's jobs | Sign an .apk every host that trusts `/etc/apk/keys/sysmanage-release.rsa.pub` installs as root | Created by Bryan: `openssl genrsa -out sysmanage-release.rsa 4096`, the PEM pasted into the secret in both repositories, the file then kept offline |
| **OpenBSD package key, signify Ed25519** (`sysmanage-pkg`; public half at `repo.sysmanage.org/{agent,server}/openbsd/sysmanage-pkg.pub`) | GitHub secret `OPENBSD_SIGNIFY_KEY` (signify secret key made with `-n`) in sysmanage and sysmanage-agent, `release` job only | the `release` environment's jobs | Sign a package `pkg_add` installs without `-D unsigned` on every host that has `/etc/signify/sysmanage-pkg.pub` | `signify -G -n -c "SysManage packages" -p sysmanage-pkg.pub -s sysmanage-pkg.sec` (name must end `-pkg`: pkg_add trusts only `*-pkg.pub`) |
| **FreeBSD repository key, RSA 4096** (public half at `repo.sysmanage.org/{agent,server}/freebsd/sysmanage-freebsd.pub`) | GitHub secret `FREEBSD_PKG_SIGNING_KEY` (PEM) in sysmanage and sysmanage-agent, `release` job only | the `release` environment's jobs | Sign a `freebsd/repo/${ABI}` catalog (`signature_type: "pubkey"`) that pkg trusts, i.e. choose what `pkg install sysmanage-agent` installs | `openssl genrsa -out sysmanage-freebsd.pem 4096` |
| **NetBSD package key, RSA 4096** (certificate at `repo.sysmanage.org/{agent,server}/netbsd/sysmanage-pkg.crt`, made from the key with fixed fields, so the same bytes every release) | GitHub secret `NETBSD_PKG_SIGNING_KEY` (PEM) in sysmanage and sysmanage-agent, `release` job only | the `release` environment's jobs | Sign sysmanage's NetBSD packages in pkg_install's X.509 format (the agent, the server, and since 2026-12-31 the companions `sysmanage-nginx`, `sysmanage-sudo` and `sysmanage-postgresqlNN-server`, all with this one certificate; the air-gap media's `bsd-deps.sh` requires it on them where the host trusts it; lab-proven with NetBSD 10.2's own `pkg_add` 2026-12-31), which a host's `pkg_add -C` config (`VERIFIED_INSTALLATION=always`, `CERTIFICATE_ANCHOR_PKGS=/etc/sysmanage-pkg.crt`) requires and a root agent's self-upgrade then requires too | `openssl genrsa -out sysmanage-netbsd.pem 4096`.  Create it only once agents that read signed NetBSD packages are out (older agents' self-upgrade cannot); optional in the release until then, required with `NETBSD_SIGN_REQUIRED=1`.  A rotation changes the certificate: hosts must trust the new one |
| **Passphrases** `APT_SIGNING_PASSPHRASE` (with `APT_SIGNING_KEY_ID`) and `LAUNCHPAD_GPG_PASSPHRASE` | GitHub secrets next to the keys they unlock (sysmanage, agent; docs has the APT trio for the prune job) | the same jobs | Nothing alone; with the key, nothing extra: a passphrase stored in the same secret store as its key adds no protection there.  It matters only for an exported copy of the key kept elsewhere | Keep; rotate with the key |
| **Windows code signing (SignPath)** `SIGNPATH_API_TOKEN` (+ variables `SIGNPATH_ORGANIZATION_ID`, `_PROJECT_SLUG`, `_SIGNING_POLICY_SLUG`) | sysmanage-agent GitHub secret, the Windows release leg | that job | Submit any file for signing under the project's policy: an Authenticode-signed agent installer.  SignPath's own approval rules are the remaining gate | Check the policy requires the release workflow's origin and (if offered) manual approval; token scoped to the one project |
| **COPR, OBS, Launchpad PPA, Snap store, AUR, winget, Homebrew tap, Docker Hub** | GitHub secrets `COPR_*`, `OBS_*`, `LAUNCHPAD_SSH_KEY` (`SHA256:MmYCg5Lvlj/2+fNPEna1+XDpryt7KF+cxBwKapNe19g`), `SNAP_STORE_TOKEN` / `SNAPCRAFT_STORE_CREDENTIALS`, `AUR_SSH_KEY` (`SHA256:Foj/tMPMoZ6RdjcZ5KYWqYsyh76VJG2DOxiUrgdRt1c`), `WINGET_PKGS_TOKEN`, `HOMEBREW_TAP_DEPLOY_KEY`, `DOCKERHUB_*` | release jobs, under the `release` environment since 2026-12-22 | Publish to that channel under our name (COPR/OBS/Launchpad sign with their own keys, so a stolen upload credential still yields a "signed" package) | Same environment gate; scope each token to the one repository / package it publishes |
| **Container signing** | keyless cosign (GitHub OIDC) + `attest-build-provenance` | the workflow identity | Nothing to steal; trust is the workflow path | Verify with `--certificate-identity` pinned to the release workflow on a tag |

## 3. Storage tokens (R2)

| Token | Where | Scope | If stolen | Narrowing |
|---|---|---|---|---|
| **Pro+ CI R2** `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` (+ `R2_ACCOUNT_ID`, `R2_BUCKET`) | Pro+ GitHub secrets, given to **every build job** on beast, macbookair and x13s | read-write on the one bucket that is both staging (`r2-stage`, which also purges) and production | Delete or replace every engine customers download.  Replacement still fails the signature check, but deletion is an outage, and a stale signed set can be re-served (now stopped by the downgrade floor) | **[done in the workflows 2026-12-31, off until Bryan flips it]** split behind the repository variable `R2_TOKENS_SPLIT=true` (`r2-token-split.md`): build legs get `PROPLUS_R2_STAGING_*` (read-write, bucket `sysmanage-proplus-staging` only) and `PROPLUS_R2_READ_*` (read-only, both buckets) for engine reuse and staging downloads; only the publish step gets `PROPLUS_R2_PUBLISH_*` (read-write on the production bucket, `release` environment secrets).  A missing new secret fails naming it, never falls back.  Open: create the bucket, tokens and secrets, flip the variable, then delete the old key (`r2-token-split.md` steps 1-6); build boxes' own rclone remotes (step 8) |
| **gdr-t14 rclone** `~/.config/rclone/rclone.conf`: remotes `r2`, `r2proplus`, `icloud` | gdr-t14, **mode 664, group libvirt** (parent `~/.config` is 700, which is what keeps it private today) | `r2proplus` read-write on the Pro+ bucket; `r2` is used by no repository | as above, from this laptop | Open: `chmod 600`; delete the unused `[r2]` remote and its token in Cloudflare |
| **License server rclone** (root): `r2proplus` (read-only), `r2proplus-prune` (read-write) | license.sysmanage.org | read for serving / redirects; read-write for pruning | Read-only: download every engine (they are licensed, not secret, but this is the paywall).  Prune: delete them | The `modules.redirect` presigned URLs reuse the read-only key (`PROPLUS_R2_SECRET`), 300 s expiry: fine.  Open: run pruning from the signing machine instead, and drop the read-write remote from the internet-facing host |
| **Server/agent repo R2** (`R2_*` secret names reused in sysmanage, sysmanage-agent, sysmanage-docs) | GitHub secrets (values cannot be compared from here) | write to `sysmanage-repo` (apt/rpm/BSD/air-gap downloads) | Replace or delete public downloads.  apt/RPM are GPG-signed; BSD packages and Windows/macOS installers are not (checksums sit beside them in the same bucket) | Every use is a `release`-environment job that needs write (2026-12-31 check, `r2-token-split.md`), so no rename.  Open: one token per repository (`repo-publish-server`, `repo-publish-agent`, `repo-prune-docs`) as `release` environment secrets, delete the repository copies (`r2-token-split.md` step 7); docs `prune-r2.yml` can be dispatched with `DOCS_REPO_TOKEN` |
| **Prebuilt store, read** `PREBUILT_R2_READ_ACCESS_KEY_ID` / `_SECRET_ACCESS_KEY` (+ `PREBUILT_R2_ACCOUNT_ID`) | sysmanage and sysmanage-agent GitHub secrets, given to the build jobs that fetch prebuilt wheels and runtimes (`.github/actions/prebuilt-fetch`) | read on bucket `sysmanage-prebuilt` | Download prebuilt build inputs (nothing secret) | Every fetched object is checked against its build-provenance attestation of `prebuilt-store.yml` on main, so a replaced object is refused, not used |
| **Prebuilt store, write** `PREBUILT_R2_WRITE_ACCESS_KEY_ID` / `_SECRET_ACCESS_KEY` | the `prebuild` environment only (main only), in sysmanage and sysmanage-agent; read by `prebuilt-store.yml` | write on `sysmanage-prebuilt` | Add objects.  They are named by their own SHA-256 and a release uses one only after a lock-file pull request merged and its attestation verified, so an added object is inert | Scope: write without delete if Cloudflare allows; bucket lock on the store prefix |
| **Cloudflare API** `CLOUDFLARE_API_TOKEN` / `ZONE_ID` | GitHub secret | cache purge (verify its scope is purge-only in the dashboard) | Change DNS / serve anything, if broader than purge | Check scope |

## 4. Other keys seen

* **GitHub App** `SYSMANAGE_APP_CLIENT_ID` + `SYSMANAGE_APP_PRIVATE_KEY` (GitHub secrets in
  all four repositories): mints short-lived installation tokens for the lock-file and
  translation pull requests; scope per its installation (check: contents and pull
  requests on these four repositories only).  Rotate: the App's settings > Private keys
  > generate, update both secrets, delete the old key.
* **`AUTO_MERGE_TOKEN`** (sysmanage, agent; personal or fine-grained token): enables
  auto-merge on bot pull requests.  Anyone with it can approve and merge in its scope:
  fine-grained, these repositories, pull requests only, with an expiry.
* **`DOCS_REPO_TOKEN`** (sysmanage, agent, Pro+): dispatches docs workflows, including
  `prune-r2.yml`, which holds delete rights on the repo bucket (G4).
* **CI service tokens** `CODECOV_TOKEN`, `SAFETY_API_KEY`, `SEMGREP_APP_TOKEN`,
  `SNYK_TOKEN`, `SONAR_TOKEN`: upload or read scan results only.  Stolen, they leak scan
  findings (which can point at weaknesses) and can pollute dashboards; they cannot ship
  code.  Rotate in each service's settings, then the secret.
* **`GITHUB_TOKEN`**: per job, expires with it; scoped by each workflow's
  `permissions:` (top level read-only everywhere).
* gdr-t14 GnuPG secret keys besides the SysManage one: Milsurp `52457655...`, personal `C317E2A7...`, backup escrow `324B6051...` (its uid is still `you@example.com`: worth fixing so it is recognizable).
* **License server backup key** (OpenPGP, made by Bryan, `wave1-bryan-steps.md` J5): the
  public half in `/etc/sysmanage-pro/backup-recipient.asc` on the license server, the
  private half offline only.  Whoever holds the private half and any backup archive holds
  the license-signing key and its passphrase (both are in every backup, decision G3):
  treat it like that key (`distribution-incident-runbook.md` section 10).
* **Commit-signing keys enrolled for the license server's cron deploy** (2026-12-27):
  public halves in `/etc/sysmanage-pro/allowed_signers` / `allowed_gpg_fingerprints`
  (root, 644); the private half on each machine Bryan pushes from.  A stolen one lets a
  pushed commit be deployed as root on the license server (runbook section 9).
* Module signing public keys are compiled into the server (`backend/licensing/module_signature.py`) and now also in Pro+ `scripts/module_signing_trust.json`; a test keeps the two equal.

## 4b. The license server's own secrets (license.sysmanage.org)

All root-owned on the one host; anyone with root there has all of them (runbook
section 3 rotates them together).  Paths from the code and `setup-production.sh`;
modes "not verified live" need `sudo`.

| Secret | Where | Used by | If stolen | Rotate |
|---|---|---|---|---|
| `SMPP_KEY_PASSPHRASE` | `/etc/sysmanage-pro/environment` (setup leaves 600 root; `setup-production.sh`) | the license service, to unlock both license-signing keys | With the encrypted key files: forge licenses (section 1) | With the license keys (runbook section 5) |
| `jwt.secret` | `/etc/sysmanage-pro/sysmanage-professional-plus.yaml` | admin UI session tokens; also the MFA encryption key when `security.mfa_encryption_key` is unset | Mint admin access tokens (`mfa=true` is just a claim in a signed token): full admin UI and API, i.e. issue and revoke licenses | `sudo make rotate-admin` (new secret, admins replaced, every enrollment cleared) |
| `security.mfa_encryption_key` (optional; else derived from `jwt.secret` with HKDF) | the same yaml | Fernet encryption of admin TOTP secrets in the database | With a database dump: produce the admins' sign-in codes (the password is still needed) | Change it, then `sudo make reset-admin-mfa USER=<each>`; admins enroll again |
| Database password | the yaml's database URL (PostgreSQL on 127.0.0.1:5432 only) | the license service, alembic | Read and change licenses, customers, download logs, admin hashes; local only | `ALTER ROLE ... PASSWORD`, update the yaml, restart |
| Admin passwords (bcrypt), TOTP secrets (Fernet), recovery codes (bcrypt) | `admin_user`, `admin_user_mfa`, `admin_mfa_recovery_code` tables | sign-in | Hashes need cracking plus the second factor | Admin Users page (password), Account security (new recovery codes), a superadmin's "Reset second factor" or `sudo make reset-admin-mfa` |
| R2 read key (`r2proplus` remote) and the signed-redirect key (`modules.redirect.access_key_id` in the yaml, `PROPLUS_R2_SECRET` in `environment`) | root's `rclone.conf`; the yaml and `environment` | sync, integrity check, presigned download URLs | Section 3, read token | Section 7 |
| R2 prune key (`r2proplus-prune` remote) | root's `rclone.conf` (present: the prune timer is installed only when it is, and it is installed, seen 2026-12-31) | the weekly prune | Delete published engines | Section 7 |
| Backup bucket token (`BACKUP_REMOTE` rclone remote) | `/etc/sysmanage-pro/backup.conf` names the remote; the key in root's `rclone.conf` | `sysmanage-pro-backup.timer` | Add archives (encrypted to an offline key); locked archives cannot be replaced or deleted | Cloudflare > R2 > Manage API tokens, then `sudo rclone config` |
| Mail relay app password (Gmail, license-server-only) | `/etc/msmtprc`, 600 root:root (seen 2026-12-31) | alert mail (`INTEGRITY_ALERT_EMAIL`, deploy refusals, backup failures) | Send mail as that Gmail account; read nothing (an app password for SMTP still opens IMAP on Gmail: treat as mailbox access) | Google account > Security > App passwords: revoke, create, edit `/etc/msmtprc` |
| Repository fetch credential for `pull-register.sh` | root's git configuration on the host (deploy key or token; not verified live) | the 15-minute deploy cron | Read the Pro+ source (private); cannot push if it is a read-only deploy key | GitHub > Pro+ > Settings > Deploy keys: add the new one, remove the old one |
| Commit-signing PUBLIC keys and the admin allowlist | `/etc/sysmanage-pro/allowed_signers`, `allowed_gpg_fingerprints`, `admin-allowlist` (644 root) | the deploy check, nginx | Not secret, but WRITE access to them lets a commit or an address in | Runbook section 9 |
| TLS key | `/etc/letsencrypt/live/license.sysmanage.org/privkey.pem` | nginx | Section 1 | `certbot renew --force-renewal` (and `certbot revoke` for a leak) |
| SSH host keys | `/etc/ssh/ssh_host_*_key` | sshd | Impersonate the host to an admin who ignores a host-key change | Rebuild (runbook section 3) |

## 5. What a stolen key cannot do any more (2026-12-20)

* Serve an **older** validly signed engine or plugin to a server that has run a newer one (`backend/licensing/engine_floor.py`; refused, logged, audited, the running engine stays).
* Get an unsigned or wrongly signed engine **published** (`scripts/verify_signed_artifacts.py` gate on every publish path).
* Swap the **license key** a server trusts by answering the phone-home URL.
* Install an unchecked engine from **air-gap media** (`python -m backend.licensing.engine_install`).

## 6. Rotation record (2026-12-24)

Not recorded anywhere before this date.  Bryan fills it in from Cloudflare's token
pages, GitHub's secret "Updated" dates, `gpg -k` and the certificates
(`wave1-bryan-steps.md` section H).

| Key | Last rotated | Next due |
|---|---|---|
| Engine signing pair (Ed25519 + ML-DSA-87) | unknown | on exposure only (rotation = server release) |
| License signing key (ES512) | unknown | on exposure only (rotation = server release + new licenses) |
| Package GPG signing subkey `4B12D2FD5A46E21E` | unknown | subkey expiry |
| Pro+ R2 tokens (CI, gdr-t14, license server read, prune) | unknown | 1 year |
| Repo-bucket R2 tokens (sysmanage, agent, docs) | unknown | 1 year |
| GitHub tokens (`AUTO_MERGE_TOKEN`, `DOCS_REPO_TOKEN`, store tokens) | unknown | their expiry |
| Apple Developer ID certificates, notary API key | unknown | certificate expiry |
| License signing ML-DSA-87 | unknown | with the ES512 key |
| Release checksum keys (`RELEASE_PQ_SIGNING_KEY`, `RELEASE_CLASSICAL_SIGNING_KEY`) | made 2026-12-26 | on exposure only |
| License server `jwt.secret` / MFA key / DB password | unknown | on exposure, or with `make rotate-admin` |
| Mail relay app password (license server) | made 2026-12-23 | on exposure |
| Backup key pair (OpenPGP) | made when J5 was done | on exposure or loss |
| SignPath token, prebuilt-store keys, CI service tokens | unknown | 1 year or their expiry |
| License server TLS | automatic (Let's Encrypt) | automatic |

What to do when one leaks: `distribution-incident-runbook.md`.

## 7. How each key is rotated, and what has to change after (2026-12-31)

"Consumers" is everything that must be updated in the same change, or the next
publish, release or sign-in breaks.  Leaks: `distribution-incident-runbook.md`
(the section in the last column); a planned rotation follows the same steps without
the evidence freeze.

| Key | Make the new one | Consumers to update | Customer impact | Runbook |
|---|---|---|---|---|
| Engine signing pair | on the signing machine: `scripts/gen_module_signing_key.py` (and `--pq`), then encrypt (`engine-signing.md` step 3) | add the public halves to sysmanage `module_signature._TRUSTED_KEYS` / `_TRUSTED_PQ_KEYS` AND Pro+ `scripts/module_signing_trust.json` (a test keeps them equal); server release; re-sign every engine with `minimum_version` raised; a later release drops the old keys | upgrade the server; air-gapped servers import a new overlay | 2b / 2c |
| Development signing pair | `gen_module_signing_key.py --dev` | `/etc/sysmanage/module-signing-dev-trust.json` on each dev server | none | 2a |
| License signing ES512 + ML-DSA-87 | `scripts/generate_keypair.py`, `scripts/generate_pq_keypair.py` on a clean host | sysmanage `public_key._PINNED_KEYS` (server release), the license server's key files, reissue every active license | new license file per customer | 5 |
| `SMPP_KEY_PASSPHRASE` | re-encrypt both key files with a new passphrase | `/etc/sysmanage-pro/environment`, restart the license service | none | 5 |
| Release checksum keys | `openssl genpkey -algorithm ML-DSA-87` / `ed25519` | the GitHub secrets (all three repositories for ML-DSA), the published `.pem` files on sysmanage.org, Pro+ `scripts/release-classical-public-key.pem` | none (only hand verification uses them) | - |
| Package GPG subkey | on the offline primary: `revkey` + `addkey` | `APT_SIGNING_KEY` / `_KEY_ID` / `_PASSPHRASE` in sysmanage, agent, docs; republish the public key | customers refresh the key file | 6b |
| Alpine / OpenBSD signify / FreeBSD repo keys | `openssl genrsa` / `signify -G` | the secret in sysmanage and agent, the public key files on repo.sysmanage.org | customers install the new public key | 6b |
| Apple Developer ID / notary key | developer.apple.com, App Store Connect | the seven `APPLE_*` secrets in sysmanage and agent | a new notarized release the same day | 6a |
| SignPath token | SignPath > user > API tokens | `SIGNPATH_API_TOKEN` (agent) | none | - |
| Store and channel credentials (COPR, OBS, Launchpad SSH, Snap, AUR, winget, Homebrew, Docker Hub) | each service's settings | the matching secrets (sysmanage and agent; check both) | none | - |
| Pro+ R2 tokens (CI, gdr-t14, license read, prune, staging) | Cloudflare > R2 > Manage R2 API Tokens: roll or create | GitHub `R2_*` (Pro+; after the split `PROPLUS_R2_STAGING_*`, `PROPLUS_R2_READ_*` and, in the `release` environment, `PROPLUS_R2_PUBLISH_*`), each box's `rclone config`, the license server's remotes AND `modules.redirect.access_key_id` + `PROPLUS_R2_SECRET` (`scripts/fix_r2_redirect.py`), restart | none if done in one sitting; downloads fail between the roll and the license server update | 1 |
| Repo-bucket and prebuilt R2 tokens | the same page | `R2_*` in sysmanage, agent, docs; `PREBUILT_R2_*` in sysmanage, agent (`prebuild` environment for write) | none | 1 |
| `CLOUDFLARE_API_TOKEN` | Cloudflare > My Profile > API Tokens | the secret in sysmanage and agent | none | - |
| GitHub App key, `AUTO_MERGE_TOKEN`, `DOCS_REPO_TOKEN`, CI service tokens | the App's settings / Developer settings / each service | the secrets in each repository that names them (section 4) | none | 4 |
| License server `jwt.secret` | `sudo make rotate-admin` | none beyond the host; every admin signs in and enrolls again | none | 3 |
| License server DB password, MFA key, mail app password, backup token, deploy key | section 4b | the host's files | none | 3 |
| Backup key pair | Pro+ `docs/license-server-backups.md` "Set up" 1-2 | `/etc/sysmanage-pro/backup-recipient.asc`; run `make backup-restore-test` on the next archive | none | 10 |
| License server TLS | `certbot renew --force-renewal` | none | none | 3 |

