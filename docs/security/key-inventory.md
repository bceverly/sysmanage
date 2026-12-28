# Signing and publishing key inventory

Internal, for Bryan.  Written 2026-12-20 (ROADMAP 28.14 "Inventory").  Fingerprints,
paths, owners and permissions only: no private key material was read to write it.
Where a fact could not be checked (a GitHub secret's value, anything that needs
`sudo` on license.sysmanage.org) the row says so.

Narrowing marked **[done]** is in the repositories as of this date; everything else
is on Bryan's list in `engine-signing.md` ("Bryan's steps").

## 1. Keys that decide what a customer's server runs

| Key | Where it lives | Who can use it | If stolen | Narrowing |
|---|---|---|---|---|
| **Engine/plugin signing, Ed25519** (public SHA-256 of raw key `fbc41e40...6e52`, b64 `CZrf8CRZPtwC...`) | gdr-t14 `~/.sysmanage/module-signing-key.pem`, bceverly 0600, **unencrypted**; Pro+ GitHub secret `MODULE_SIGNING_KEY` (job `publish-modules-r2`, self-hosted runner on beast, tag or dispatch from main, no environment); any other box that has ever run `make publish-modules` (they signed on publish until today) | bceverly on gdr-t14; anyone who can run a workflow on main in the Pro+ repo; anyone with a shell on beast while that job runs | With the ML-DSA-87 key (both are in the same places), sign an engine every Pro+ server loads, as root-equivalent code inside the server.  Highest-value key.  (2026-12-24: `REQUIRE_PQ_SIGNATURE = True` in `module_signature.py`, so a server needs both signatures; the two keys still sit side by side, so one theft yields both) | **[done]** publish no longer signs; publish gate needs public keys only; build boxes can package unsigned (`SIGN_ON_BUILD=0`); encrypted PEM supported.  Open: move to one signing machine, encrypt, delete the GitHub secret and every other copy |
| **Engine/plugin signing, ML-DSA-87** (public SHA-256 `4aad0f07...4fb7`, b64 `D1Qv6XLbzm+M...`) | gdr-t14 `~/.sysmanage/module-signing-key-mldsa.pem`, bceverly 0600, unencrypted (seed form); Pro+ secret `MODULE_SIGNING_KEY_MLDSA`, same job | as above | Half of what a server needs (`REQUIRE_PQ_SIGNATURE = True`): useless without the Ed25519 key, but stored beside it | as above |
| **Engine/plugin signing, DEVELOPMENT pair** (Ed25519 + ML-DSA-87, 2026-12-20; not generated yet: Bryan's step in `engine-signing.md`) | the developer's box: `~/.sysmanage/module-signing-dev-key.pem` and `module-signing-dev-key-mldsa.pem`, 0600; public halves in `~/.sysmanage/module-signing-dev-trust.json` and, on a dev server, `/etc/sysmanage/module-signing-dev-trust.json` (root, 644) | local `make build-modules` / `sign-plugins` without `SYSMANAGE_MODULE_SIGNING_RELEASE=1` | Sign an engine that loads only on servers whose sysmanage.yaml sets `license.dev_module_trust_file` to that public key file: no production or customer server.  The publish gate refuses its signatures | **[done]** never in the compiled anchors or `module_signing_trust.json`; the signer refuses a production key without the release flag and a non-production key with it |
| **License signing, ES512 / P-521** (public DER SHA-256 `c5d939ec452981afbb01c47ac4acee33c36aaa2f6bd055277e24bca1f9c93015`) | license.sysmanage.org `/etc/sysmanage-pro/license-signing-key.enc` (AES-256-GCM), passphrase `SMPP_KEY_PASSPHRASE` in `/etc/sysmanage-pro/environment` **on the same host**; `setup-production.sh` leaves both `640 root:www-data` (not verified live: needs sudo) | root and www-data on the license server, i.e. the license service itself and anything that compromises it | Forge any license: unlocks every Pro+ / Enterprise feature on any server, and identifies a customer falsely.  Does not let anyone run code (engines are signed separately) | **[done]** servers now pin this key (`backend/licensing/public_key.py` `_PINNED_KEYS`): before, the key was trusted on first use from `phone_home_url/v1/public-key`, so whoever answered that URL chose the key.  **Decided 2026-12-24 (option c, `wave1-bryan-steps.md` G3):** the passphrase stays on the same host (the droplet has no TPM; prompting would block every `make update`), so the license server's disk, snapshots and backups are as sensitive as the key itself |
| **License server TLS** | license.sysmanage.org `/etc/letsencrypt/live/license.sysmanage.org/privkey.pem` (Let's Encrypt) | root there | Impersonate the license server: serve bundles (still need the signing keys), see license phone-home traffic | Normal Let's Encrypt rotation; nothing new |

## 2. Keys that decide what a customer's package manager installs

| Key | Where it lives | Who can use it | If stolen | Narrowing |
|---|---|---|---|---|
| **SysManage package GPG** `896EED439F5E9BB1FCA669A5E033E691377F0AE3` (signing subkey `4B12D2FD5A46E21E`): apt `InRelease`, RPM signatures, Flatpak | Subkey: GitHub secret `APT_SIGNING_KEY` in sysmanage and sysmanage-agent (release jobs).  Primary: GitHub secret `LAUNCHPAD_GPG_KEY` (agent `debsign` pins it with `!`), and gdr-t14's GnuPG keyring.  Workflow comments say the primary is offline: it is not | Since 2026-12-22 every job of both release workflows that reads a publish or signing secret is under the `release` environment (required reviewers once Bryan creates it, see the row below); until the secrets move into that environment, a workflow file on another branch can still read them as repository secrets | Sign packages every repo.sysmanage.org / RPM / Flatpak user installs as root.  With the primary, also new subkeys and Launchpad uploads | Signs `repodata/repomd.xml.asc` too since 2026-12-22 (`scripts/sign-rpm-repodata.sh`, agent release and the docs prune job), so dnf runs with `repo_gpgcheck=1`.  Open: create the `release` environment and move these secrets into it; take the primary out of `LAUNCHPAD_GPG_KEY` (sign Launchpad uploads with the subkey) and off gdr-t14 into offline storage |
| **Alpine package key, RSA 4096** (`sysmanage-release`; public half at `repo.sysmanage.org/{agent,server}/alpine/sysmanage-release.rsa.pub`) | GitHub secret `ALPINE_SIGNING_KEY` (PEM) in sysmanage and sysmanage-agent, read only by the `release` job (`scripts/sign-release-packages.sh` re-signs every .apk there; the build legs sign with a throwaway key, `installer/alpine/abuild-key.sh`) | the `release` environment's jobs | Sign an .apk every host that trusts `/etc/apk/keys/sysmanage-release.rsa.pub` installs as root | Created by Bryan: `openssl genrsa -out sysmanage-release.rsa 4096`, the PEM pasted into the secret in both repositories, the file then kept offline |
| **OpenBSD package key, signify Ed25519** (`sysmanage-pkg`; public half at `repo.sysmanage.org/{agent,server}/openbsd/sysmanage-pkg.pub`) | GitHub secret `OPENBSD_SIGNIFY_KEY` (signify secret key made with `-n`) in sysmanage and sysmanage-agent, `release` job only | the `release` environment's jobs | Sign a package `pkg_add` installs without `-D unsigned` on every host that has `/etc/signify/sysmanage-pkg.pub` | `signify -G -n -c "SysManage packages" -p sysmanage-pkg.pub -s sysmanage-pkg.sec` (name must end `-pkg`: pkg_add trusts only `*-pkg.pub`) |
| **FreeBSD repository key, RSA 4096** (public half at `repo.sysmanage.org/{agent,server}/freebsd/sysmanage-freebsd.pub`) | GitHub secret `FREEBSD_PKG_SIGNING_KEY` (PEM) in sysmanage and sysmanage-agent, `release` job only | the `release` environment's jobs | Sign a `freebsd/repo/${ABI}` catalog (`signature_type: "pubkey"`) that pkg trusts, i.e. choose what `pkg install sysmanage-agent` installs | `openssl genrsa -out sysmanage-freebsd.pem 4096`.  NetBSD packages stay unsigned: pkg_add checks GnuPG signatures only with `VERIFIED_INSTALLATION=always` for every package on the host (NetBSD's own binary packages are unsigned), and pkgin has no per-repository setting |
| **COPR, OBS, Launchpad PPA, Snap store, AUR, winget, Homebrew tap, Docker Hub** | GitHub secrets `COPR_*`, `OBS_*`, `LAUNCHPAD_SSH_KEY` (`SHA256:MmYCg5Lvlj/2+fNPEna1+XDpryt7KF+cxBwKapNe19g`), `SNAP_STORE_TOKEN` / `SNAPCRAFT_STORE_CREDENTIALS`, `AUR_SSH_KEY` (`SHA256:Foj/tMPMoZ6RdjcZ5KYWqYsyh76VJG2DOxiUrgdRt1c`), `WINGET_PKGS_TOKEN`, `HOMEBREW_TAP_DEPLOY_KEY`, `DOCKERHUB_*` | release jobs, under the `release` environment since 2026-12-22 | Publish to that channel under our name (COPR/OBS/Launchpad sign with their own keys, so a stolen upload credential still yields a "signed" package) | Same environment gate; scope each token to the one repository / package it publishes |
| **Container signing** | keyless cosign (GitHub OIDC) + `attest-build-provenance` | the workflow identity | Nothing to steal; trust is the workflow path | Verify with `--certificate-identity` pinned to the release workflow on a tag |

## 3. Storage tokens (R2)

| Token | Where | Scope | If stolen | Narrowing |
|---|---|---|---|---|
| **Pro+ CI R2** `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` (+ `R2_ACCOUNT_ID`, `R2_BUCKET`) | Pro+ GitHub secrets, given to **every build job** on beast, macbookair and x13s | read-write on the one bucket that is both staging (`r2-stage`, which also purges) and production | Delete or replace every engine customers download.  Replacement still fails the signature check, but deletion is an outage, and a stale signed set can be re-served (now stopped by the downgrade floor) | Open: split.  Build boxes get a token for `sysmanage-proplus-staging` only (`make stage-modules`, `R2_STAGE`); only the signing machine holds the production publish token |
| **gdr-t14 rclone** `~/.config/rclone/rclone.conf`: remotes `r2`, `r2proplus`, `icloud` | gdr-t14, **mode 664, group libvirt** (parent `~/.config` is 700, which is what keeps it private today) | `r2proplus` read-write on the Pro+ bucket; `r2` is used by no repository | as above, from this laptop | Open: `chmod 600`; delete the unused `[r2]` remote and its token in Cloudflare |
| **License server rclone** (root): `r2proplus` (read-only), `r2proplus-prune` (read-write) | license.sysmanage.org | read for serving / redirects; read-write for pruning | Read-only: download every engine (they are licensed, not secret, but this is the paywall).  Prune: delete them | The `modules.redirect` presigned URLs reuse the read-only key (`PROPLUS_R2_SECRET`), 300 s expiry: fine.  Open: run pruning from the signing machine instead, and drop the read-write remote from the internet-facing host |
| **Server/agent repo R2** (`R2_*` secret names reused in sysmanage, sysmanage-agent, sysmanage-docs) | GitHub secrets (values cannot be compared from here) | write to `sysmanage-repo` (apt/rpm/BSD/air-gap downloads) | Replace or delete public downloads.  apt/RPM are GPG-signed; BSD packages and Windows/macOS installers are not (checksums sit beside them in the same bucket) | Open: one token per repository; docs `prune-r2.yml` has delete rights and can be dispatched with `DOCS_REPO_TOKEN`: give it its own prune-only token |
| **Cloudflare API** `CLOUDFLARE_API_TOKEN` / `ZONE_ID` | GitHub secret | cache purge (verify its scope is purge-only in the dashboard) | Change DNS / serve anything, if broader than purge | Check scope |

## 4. Other keys seen

* **GitHub App** `SYSMANAGE_APP_PRIVATE_KEY` (GitHub secret): automation; scope per its installation.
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
| License server TLS | automatic (Let's Encrypt) | automatic |

What to do when one leaks: `distribution-incident-runbook.md`.
