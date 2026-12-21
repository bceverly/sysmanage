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
| **Engine/plugin signing, Ed25519** (public SHA-256 of raw key `fbc41e40...6e52`, b64 `CZrf8CRZPtwC...`) | gdr-t14 `~/.sysmanage/module-signing-key.pem`, bceverly 0600, **unencrypted**; Pro+ GitHub secret `MODULE_SIGNING_KEY` (job `publish-modules-r2`, self-hosted runner on beast, tag or dispatch from main, no environment); any other box that has ever run `make publish-modules` (they signed on publish until today) | bceverly on gdr-t14; anyone who can run a workflow on main in the Pro+ repo; anyone with a shell on beast while that job runs | While `REQUIRE_PQ_SIGNATURE` is False (the dual-accept window) the server accepts an Ed25519 signature alone, so a thief can sign an engine every Pro+ server loads, as root-equivalent code inside the server.  Highest-value key | **[done]** publish no longer signs; publish gate needs public keys only; build boxes can package unsigned (`SIGN_ON_BUILD=0`); encrypted PEM supported.  Open: move to one signing machine, encrypt, delete the GitHub secret and every other copy |
| **Engine/plugin signing, ML-DSA-87** (public SHA-256 `4aad0f07...4fb7`, b64 `D1Qv6XLbzm+M...`) | gdr-t14 `~/.sysmanage/module-signing-key-mldsa.pem`, bceverly 0600, unencrypted (seed form); Pro+ secret `MODULE_SIGNING_KEY_MLDSA`, same job | as above | Only useful together with the Ed25519 key today; on its own after `REQUIRE_PQ_SIGNATURE` turns True it is half of what is needed | as above |
| **Engine/plugin signing, DEVELOPMENT pair** (Ed25519 + ML-DSA-87, 2026-12-20; not generated yet: Bryan's step in `engine-signing.md`) | the developer's box: `~/.sysmanage/module-signing-dev-key.pem` and `module-signing-dev-key-mldsa.pem`, 0600; public halves in `~/.sysmanage/module-signing-dev-trust.json` and, on a dev server, `/etc/sysmanage/module-signing-dev-trust.json` (root, 644) | local `make build-modules` / `sign-plugins` without `SYSMANAGE_MODULE_SIGNING_RELEASE=1` | Sign an engine that loads only on servers whose sysmanage.yaml sets `license.dev_module_trust_file` to that public key file: no production or customer server.  The publish gate refuses its signatures | **[done]** never in the compiled anchors or `module_signing_trust.json`; the signer refuses a production key without the release flag and a non-production key with it |
| **License signing, ES512 / P-521** (public DER SHA-256 `c5d939ec452981afbb01c47ac4acee33c36aaa2f6bd055277e24bca1f9c93015`) | license.sysmanage.org `/etc/sysmanage-pro/license-signing-key.enc` (AES-256-GCM), passphrase `SMPP_KEY_PASSPHRASE` in `/etc/sysmanage-pro/environment` **on the same host**; `setup-production.sh` leaves both `640 root:www-data` (not verified live: needs sudo) | root and www-data on the license server, i.e. the license service itself and anything that compromises it | Forge any license: unlocks every Pro+ / Enterprise feature on any server, and identifies a customer falsely.  Does not let anyone run code (engines are signed separately) | **[done]** servers now pin this key (`backend/licensing/public_key.py` `_PINNED_KEYS`): before, the key was trusted on first use from `phone_home_url/v1/public-key`, so whoever answered that URL chose the key.  Open: passphrase off the host (systemd credential or entered at start) |
| **License server TLS** | license.sysmanage.org `/etc/letsencrypt/live/license.sysmanage.org/privkey.pem` (Let's Encrypt) | root there | Impersonate the license server: serve bundles (still need the signing keys), see license phone-home traffic | Normal Let's Encrypt rotation; nothing new |

## 2. Keys that decide what a customer's package manager installs

| Key | Where it lives | Who can use it | If stolen | Narrowing |
|---|---|---|---|---|
| **SysManage package GPG** `896EED439F5E9BB1FCA669A5E033E691377F0AE3` (signing subkey `4B12D2FD5A46E21E`): apt `InRelease`, RPM signatures, Flatpak | Subkey: GitHub secret `APT_SIGNING_KEY` in sysmanage and sysmanage-agent (release jobs).  Primary: GitHub secret `LAUNCHPAD_GPG_KEY` (agent `debsign` pins it with `!`), and gdr-t14's GnuPG keyring.  Workflow comments say the primary is offline: it is not | Anyone who can dispatch the release workflow: **the release jobs have no branch or environment gate** (workflow_dispatch from any branch reaches the secrets) | Sign packages every repo.sysmanage.org / RPM / Flatpak user installs as root.  With the primary, also new subkeys and Launchpad uploads | Open: GitHub environment `release` with required reviewer and a `main`/tag rule on both release jobs; take the primary out of `LAUNCHPAD_GPG_KEY` (sign Launchpad uploads with the subkey) and off gdr-t14 into offline storage |
| **COPR, OBS, Launchpad PPA, Snap store, AUR, winget, Homebrew tap, Docker Hub** | GitHub secrets `COPR_*`, `OBS_*`, `LAUNCHPAD_SSH_KEY` (`SHA256:MmYCg5Lvlj/2+fNPEna1+XDpryt7KF+cxBwKapNe19g`), `SNAP_STORE_TOKEN` / `SNAPCRAFT_STORE_CREDENTIALS`, `AUR_SSH_KEY` (`SHA256:Foj/tMPMoZ6RdjcZ5KYWqYsyh76VJG2DOxiUrgdRt1c`), `WINGET_PKGS_TOKEN`, `HOMEBREW_TAP_DEPLOY_KEY`, `DOCKERHUB_*` | release jobs, same missing gate | Publish to that channel under our name (COPR/OBS/Launchpad sign with their own keys, so a stolen upload credential still yields a "signed" package) | Same environment gate; scope each token to the one repository / package it publishes |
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
* Module signing public keys are compiled into the server (`backend/licensing/module_signature.py`) and now also in Pro+ `scripts/module_signing_trust.json`; a test keeps the two equal.

## 5. What a stolen key cannot do any more (2026-12-20)

* Serve an **older** validly signed engine or plugin to a server that has run a newer one (`backend/licensing/engine_floor.py`; refused, logged, audited, the running engine stays).
* Get an unsigned or wrongly signed engine **published** (`scripts/verify_signed_artifacts.py` gate on every publish path).
* Swap the **license key** a server trusts by answering the phone-home URL.
* Install an unchecked engine from **air-gap media** (`python -m backend.licensing.engine_install`).
