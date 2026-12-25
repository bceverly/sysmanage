# Incident runbook: the engine and package distribution chain

Internal, for Bryan.  2026-12-24 (ROADMAP 28.14 "Incident runbook", with 28.9).
Companions: `engine-signing.md` (design, and what each integrity-check alert
means), `key-inventory.md` (every key and where it lives), `build-boxes.md` (what
each build box and workflow can reach), `wave1-bryan-steps.md` (the open hand
steps).  The customer-facing summary is sysmanage-docs
`docs/security/vendor-incidents.html`.

Each section answers the same five questions: how you would know, what to revoke or
rotate (and where), how to tell which customer servers loaded what and when, how to
re-sign and republish, and what to tell customers.  Commands assume the license
server's install at `/opt/sysmanage-professional-plus` and the Pro+ checkout at
`~/dev/sysmanage-professional-plus` on the signing machine.

## 0. First hour, whatever happened

1. **Freeze the evidence before rotating anything.**  Rotation and rebuilds destroy
   it.  On the license server:
   ```
   sudo systemctl stop sysmanage-pro-module-prune.timer sysmanage-pro-module-sync.timer
   sudo crontab -l > ~/incident-$(date +%F)/root-crontab.txt   # note the pull-register line
   sudo crontab -e                                               # comment out pull-register.sh
   sudo -u postgres pg_dump -Fc sysmanage_pro > ~/incident-$(date +%F)/sysmanage_pro.dump
   sudo tar -C / -czf ~/incident-$(date +%F)/evidence.tgz \
       var/lib/sysmanage-pro/integrity var/log/nginx /opt/sysmanage-professional-plus/storage/modules/.refused.json \
       var/log/sysmanage-pro* 2>/dev/null
   sudo journalctl -u 'sysmanage-pro*' -u sysmanage-professional-plus --since -30d > ~/incident-$(date +%F)/journal.txt
   ```
   Stopping the prune and the sync still matters: they change what is on disk and in
   R2 while you investigate.  The download log itself survives a prune: since license
   server migration 004 each row records the engine, version, platform, architecture,
   Python slot and SHA-512 it served (section 7).  Downloads logged before that
   migration whose version had already been pruned stay blank.  Copy the evidence off
   the host (`scp`) before you change it.
2. **Keep the integrity check running** (`sysmanage-pro-integrity-check.timer`): it
   is read-only and its ledger (`/var/lib/sysmanage-pro/integrity/ledger.json`)
   records every R2 object's size and MD5 since it started.
3. **Decide whether customers' servers are at risk** (section 7).  They are only at
   risk if something both signed with the release keys AND reached them: a leaked
   R2 key or a compromised license server alone cannot make a server load anything
   (servers check both signatures, the identity and the downgrade floor before
   unpacking; `REQUIRE_PQ_SIGNATURE = True` in `backend/licensing/module_signature.py`,
   so both the Ed25519 and the ML-DSA-87 signature are required).
4. **Write a timeline** as you go: when the key or host was last known good, when it
   may have leaked, what you changed and when.

## 1. A leaked R2 key

Which key matters (inventory section 3):

| Key | Read or write | Worst case |
|---|---|---|
| License server `r2proplus` (read-only), also `PROPLUS_R2_SECRET` for signed redirects | read | Anyone can download every engine (licensed, not secret: the paywall leaks, not code execution).  Can mint presigned URLs. |
| License server `r2proplus-prune` | read-write | Delete or replace published engines. |
| Pro+ GitHub `R2_*` (every build job), gdr-t14 `r2proplus` | read-write | Same, plus staging and locks. |
| Staging token `proplus-staging-rw` (after the split) | write to the staging bucket only | Junk in staging; the signer sees it in `make sign-modules`' list and refuses anything unsigned. |
| sysmanage / agent / docs `R2_*` (bucket `sysmanage-repo`) | read-write | Replace or delete public packages.  apt/RPM/Alpine/OpenBSD/FreeBSD metadata is signed; Windows/macOS installers and BSD tarballs carry only checksums beside them in the same bucket. |

**How you would know.**  Integrity-check alerts (`r2-object-replaced`,
`r2-unexpected-object`, `r2-object-unsigned`, `refused-by-sync`,
`registered-object-gone-from-r2`); a module download failing with 404 at customers;
unexpected objects or deletions in the bucket (`make check-r2-bucket`, and
`rclone lsf -R` diffed against the ledger); Cloudflare's account audit log
(Manage Account > Audit Log) for token creation or changes; the key found in a log,
a repository, a paste or a CI output; GitHub's secret-scanning alert.

**Revoke and rotate.**
1. Cloudflare dashboard > R2 > Manage R2 API Tokens: roll or delete the token.  A
   rolled token keeps its ID with a new secret; delete it if you do not know who has
   the old one.
2. Create the replacement with the narrowest scope (`wave1-bryan-steps.md` step 2),
   and put it back everywhere the old one was:
   * license server: `sudo rclone config` (remotes `r2proplus`, `r2proplus-prune`),
     the signed-redirect key (`modules.redirect.access_key_id` in the license
     server's yaml and `PROPLUS_R2_SECRET` in `/etc/sysmanage-pro/environment`;
     `scripts/fix_r2_redirect.py` writes both), then
     `sudo systemctl restart sysmanage-professional-plus`;
   * Pro+ repository secrets `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` (GitHub >
     Settings > Secrets and variables > Actions);
   * gdr-t14 and each build box: `rclone config` (`r2proplus` / `r2proplus-staging`).
   * sysmanage, sysmanage-agent and sysmanage-docs `R2_*` secrets for the repo bucket.
3. Check the bucket: `make check-r2-bucket` (read-only; `R2_ACCOUNT_ID`, a
   read token) and `sudo make -C /opt/sysmanage-professional-plus check-module-integrity`.

**Which customers loaded what.**  A write key alone cannot make a server load a
file: an unsigned or re-signed object is refused (`refused-by-sync` on the license
server since 2026-12-23; servers refuse it anyway).  What can happen is an outage
(deleted objects) and, for the repo bucket, a replaced unsigned download (a Windows
or macOS installer, a BSD tarball).  For the repo bucket: compare every object with
the GitHub release assets and their attestations
(`gh attestation verify <file> --repo bceverly/sysmanage`), and list downloads from
Cloudflare analytics for the bucket's domain over the window.

**Re-sign and republish.**  Nothing needs re-signing (the signing key did not
leak).  Put back what was deleted or replaced: on the signing machine
`make pull-modules` of a known-good copy is not possible from a bucket you distrust,
so restore from a build box's or the signer's `storage/modules` (or the license
server's own copy, which the gate has checked) with `make publish-modules`; deleted
objects come back, replaced ones need the bad object deleted first with the prune
key (`rclone deletefile r2proplus-prune:sysmanage-proplus-artifacts/modules/<path>`),
because a publish never overwrites (`--ignore-existing`).  For the repo bucket,
re-run the release job's upload for the affected version, or the docs `prune-r2`
workflow, which regenerates and re-signs the indexes.

**Tell customers.**  Read key: nothing unless you decide the leak of engine
binaries matters to them (it does not affect their security).  Write key, Pro+
bucket: only if there was an outage ("engine downloads failed between X and Y;
no action needed").  Write key, repo bucket, with a replaced unsigned installer: the
affected file names, versions and window, the correct SHA-256 and how to check, and
"reinstall from the release page if your file differs".

## 2. A leaked engine signing key

### 2a. The development pair

**How you would know.**  It is on developer boxes only (`~/.sysmanage/module-signing-dev-key*.pem`).

**What it can do.**  Sign an engine that loads only on a server whose
sysmanage.yaml names `license.dev_module_trust_file`.  No customer server.  The
publish gate refuses its signatures.

**Rotate.**  Move the old files aside (`~/.sysmanage/module-signing-dev-key*.pem` and
`module-signing-dev-trust.json`: the script refuses to overwrite), run
`.venv/bin/python scripts/gen_module_signing_key.py --dev`, copy the new trust file to `/etc/sysmanage/module-signing-dev-trust.json`
on each dev server, restart them.  Delete the old PEMs everywhere.  Nobody to tell.

### 2b. The release pair (Ed25519 + ML-DSA-87)

**How you would know.**  An integrity alert `r2-object-not-in-index` or
`r2-version-without-fingerprint` (a signed object that no publish wrote), a signed
version you did not build, the key found anywhere outside the signing machine, a
compromise of a box that held it (today: gdr-t14 and the Pro+ GitHub secrets
`MODULE_SIGNING_KEY*` used by the beast runner; see `build-boxes.md`).

**What it can do.**  With both halves and a way to deliver (R2 write, the license
server, or a man in the middle of a server's TLS to the license server), sign an
engine every Pro+ server loads as code inside the server.  The downgrade floor does
not help against a newly signed higher version.

**Revoke and rotate.**  Public keys are compiled into the server; there is no
remote revocation.  In order:
1. Contain delivery: rotate every R2 write key (section 1), check the license server
   (section 3), and confirm the integrity check is green.
2. On the signing machine, move the old private keys aside (the script refuses to
   overwrite) and generate the new pair:
   `.venv/bin/python scripts/gen_module_signing_key.py` (Ed25519) and
   `.venv/bin/python scripts/gen_module_signing_key.py --pq` (ML-DSA-87).  They are
   written unencrypted; encrypt them at once as in `engine-signing.md` step 3
   (ML-DSA in the seed-only format).
3. sysmanage: add the new public keys to `module_signature._TRUSTED_KEYS` /
   `_TRUSTED_PQ_KEYS` and Pro+ `scripts/module_signing_trust.json` next to the old
   ones (the test keeps them equal), and **cut a server release**.
4. Re-sign and republish (below) with the new pair, each engine bumped, with
   `minimum_version` set in each engine's `metadata.json` to that new version, so a
   server that saw it never accepts an older (possibly attacker-signed) one.
5. In the next server release remove the old public keys.  Servers that upgrade
   then refuse anything signed only by the old pair.
6. Delete the old private keys everywhere (`shred -u`), and the GitHub secrets.

**Which customers loaded what.**  Section 7: the license server's download log for
versions registered in the window, each bundle's SHA-512 against the build boxes'
own copies, and on the customer's side `proplus_module_cache` and the server log.
Any registered version whose bytes no build box produced is the attacker's.

**Re-sign and republish.**  Bump every engine (`make release-<engine>` or
`bump_module_version.py`), set `minimum_version`, build unsigned on the build boxes
(`SIGN_ON_BUILD=0 make build-modules stage-modules`), then on the signer
`make pull-staged-modules sign-modules publish-modules`.  `publish-modules` refuses
anything not signed by a key in `module_signing_trust.json`, so do step 3 first.

**Tell customers.**  An advisory: what happened, the window, "upgrade the server to
<release> (it trusts only the new key) and let it fetch the new engines", how to
check (section 7, customer side), and that an air-gapped server must import the new
overlay ISO.  If any malicious engine was registered, name its engine, version and
SHA-512 and tell customers who downloaded it (by license) to treat their server as
compromised (sysmanage-docs `security/incident-response.html`, "A Compromised
Server").

## 3. A compromised license server

**How you would know.**  Integrity alerts `registered-file-changed`,
`registered-file-unsigned`, `registered-file-missing`; files or users you did not
create; unexpected `sudo make update` runs; nginx or auth logs; the admin UI's login
history; an SSH key you do not know in `~/.ssh/authorized_keys`; `refused-by-sync`
for objects that were never published; Ubuntu's `unattended-upgrades` history.

**What it holds.**  The license-signing key (encrypted) and its passphrase
(`SMPP_KEY_PASSPHRASE` in `/etc/sysmanage-pro/environment`, same host: so treat the
license key as leaked, section 5); the R2 read key and the prune read-write key; the
TLS key; the database (customers, licenses, download and validation logs); the
admin users and their password hashes (and, with the MFA work, TOTP secrets); the
credential `pull-register.sh` uses for `git pull` of the Pro+ repository; mail relay
credentials (msmtp, a Gmail app password).  It does not hold the engine signing
keys, so by itself it cannot make a customer's server load a modified engine.

**Revoke and rotate.**
1. Take it off the network (cloud firewall), after section 0's evidence copy.
2. Build a new droplet from a fresh image; do not restore the old disk.  Install with
   `scripts/setup-production.sh`, restore the database from a backup that predates
   the compromise (or the incident dump, after checking it).
3. New license-signing key (section 5), new TLS certificate (`certbot`, and revoke
   the old one: `sudo certbot revoke --cert-path /etc/letsencrypt/live/license.sysmanage.org/cert.pem`),
   new R2 tokens (section 1), new admin passwords and TOTP enrollments, a new
   read-only deploy key for the Pro+ repository (GitHub > Settings > Deploy keys:
   remove the old one; if `git pull` used a personal token, revoke it under your
   account's Developer settings), a new mail app password (Google account >
   Security > App passwords), and remove the old host's SSH key from anywhere it
   could log in.
4. DNS: point `license.sysmanage.org` at the new host only after it is clean.

**Which customers loaded what.**  Section 7.  A compromised license server can
serve old signed versions (the downgrade floor refuses them on servers that ran
newer) and can refuse service; it can read every license and customer record.

**Re-sign and republish.**  Nothing to re-sign unless section 5 applies.  After the
rebuild, `sudo make update` pulls and registers from R2 through the signature gate.

**Tell customers.**  The license key rotation (section 5) needs a server release
and new license files; customer data exposure (names, emails, license contents)
may need a breach notice under the laws that apply to them: decide with counsel.

## 4. A compromised build box or CI

See `build-boxes.md` for what each box and workflow reaches.

**How you would know.**  Unexpected staging uploads or publishes (integrity alerts,
the bucket listing, the Pro+ workflow run list), the box's own logs, an engine whose
`BUILDINFO.json` names a box or commit you did not use, a binary whose
`binary_sha256` differs from another box's build of the same commit and toolchain.

**Revoke and rotate.**
1. Remove the runner: GitHub > repository > Settings > Actions > Runners > the box >
   Remove, and stop the runner service on the box.
2. Rotate everything the box could read: the Pro+ `R2_*` secrets (every build job
   gets them), `MODULE_SIGNING_KEY*` if the box ran `publish-modules-r2` (beast
   does: section 2b), its rclone remotes, any GPG or SSH key in the runner user's
   home, the `.env` of the runner.  On gdr-t14 that is also the release signing keys
   (until they move), the GnuPG keyring with the package primary (section 6), and
   any GitHub token in the git credential store.
3. Reinstall the box from media; re-register the runner with a new token.

**Which customers loaded what.**  List the bundles the box built: every published
bundle carries `BUILDINFO.json` (since this change) naming the host; for older
bundles, the platforms only that box builds (macbookair: darwin; x13s: windows;
beast: linux, linux-musl and the BSDs) in the window.  Then section 7 for who
downloaded those versions.

**Re-sign and republish.**  Rebuild the affected platforms' engines from a clean
box at a new version, with `minimum_version` raised, and publish through the signer.
If the box held the signing keys, section 2b.

**Tell customers.**  Only if a malicious build was published: as in section 2b.

## 5. A leaked license-signing key (ES512 / P-521)

**How you would know.**  Licenses you did not issue (unknown license ids phoning
home in `license_validation_log`, or tiers that do not match a customer), the key
found elsewhere, or a license server compromise (section 3: its passphrase is on the
same host).

**What it can do.**  Forge licenses: unlock any Pro+ / Enterprise feature, and
impersonate a customer.  It cannot make a server run code (engines are signed
separately).  Licenses are verified offline with no time limit, so a forged license
on an air-gapped server cannot be revoked remotely.

**Revoke and rotate.**
1. Generate a new key on a clean host: `python scripts/generate_keypair.py`
   (encrypted AES-256-GCM).  The passphrase goes in `/etc/sysmanage-pro/environment`
   on the license server, as before (accepted on the same host:
   `wave1-bryan-steps.md` G3), so rebuild that host clean first (section 3) and
   delete its old snapshots and backups, which hold the leaked key.
2. sysmanage: add the new public key's DER SHA-256 to `backend/licensing/public_key.py`
   `_PINNED_KEYS` next to the old one, cut a server release.
3. Install the new key on the license server, re-issue every active license (new
   license files signed by the new key), send them to customers.
4. In a later server release remove the old fingerprint, so forged old-key licenses
   stop working on upgraded servers.  Revoke any forged license id you know of
   (the admin UI's Revoke, `POST /api/v1/licenses/<id>/revoke`) so online servers refuse it.

**Which customers loaded what.**  `license_validation_log` (license id, server id,
address, result) shows which servers presented which license; forged ones are the
ids not in the `license` table or with mismatched contents.

**Tell customers.**  "Upgrade to <release>, install the new license file we sent";
no security impact on their servers.

## 6. A leaked Apple or GPG key

### 6a. Apple (Developer ID Application / Installer certificates, notary API key)

Secrets `APPLE_DEVID_APP_P12`, `APPLE_DEVID_INSTALLER_P12`, `APPLE_P12_PASSWORD`,
`APPLE_NOTARY_KEY_P8` / `_KEY_ID` / `_ISSUER_ID`, `APPLE_TEAM_ID` in sysmanage and
sysmanage-agent, `release` environment (macOS jobs on GitHub-hosted runners).

**How you would know.**  A notarization in App Store Connect's history you did not
submit, a signed binary you did not build, the secret found elsewhere.

**Revoke and rotate.**  Notary key: App Store Connect > Users and Access >
Integrations > App Store Connect API > revoke the key, create a new one, update the
three secrets.  Developer ID certificates: developer.apple.com > Certificates >
revoke, create new ones (CSR from Keychain Access), export as .p12, update the
secrets.  Revoking a Developer ID certificate also makes Gatekeeper refuse new
installs of genuine releases signed with it, so cut and notarize a new release with
the new certificate the same day, and ask Apple Developer Support whether the
revocation can be dated from the compromise.

**Which customers.**  Every macOS user who installed a package signed in the window.
Apple's notarization history lists what was notarized under the team.

**Tell customers.**  The affected versions, "install <new release> from the
download page", how to check the signer:
`pkgutil --check-signature <pkg>` and `codesign -dv --verbose=4 /path/to/app`.

### 6b. The package GPG key (`896EED43...0AE3`, signing subkey `4B12D2FD5A46E21E`)

The subkey is in `APT_SIGNING_KEY` (sysmanage, agent, docs prune); the primary is in
`LAUNCHPAD_GPG_KEY` and gdr-t14's keyring today (`wave1-bryan-steps.md` moves it).

**Subkey leaked** (primary safe): on the offline primary,
```
gpg --edit-key 896EED439F5E9BB1FCA669A5E033E691377F0AE3
  key <n of 4B12D2FD5A46E21E>   revkey   (reason: key compromised)
  addkey                        (sign-only, e.g. ed25519, 2y)
  save
gpg --armor --export 896EED439F5E9BB1FCA669A5E033E691377F0AE3 > gpg-public-key.asc
gpg --armor --export-secret-subkeys <newsubkey>! > subkey.asc   # into APT_SIGNING_KEY, then shred
```
Publish the updated public key (sysmanage-docs `gpg-public-key.asc`, the repo's key
files, keyservers), update `APT_SIGNING_KEY` / `APT_SIGNING_KEY_ID` in sysmanage,
agent and docs, then re-sign every repository's metadata (the next release, or the
docs `prune-r2` workflow, which regenerates and signs apt and RPM metadata).  The
public key customers hold is the primary's, so a new subkey under it is accepted once
they refresh the key file; the revocation reaches them the same way, so tell them to
refresh it (until they do, their apt still accepts the revoked subkey's signatures).

**Primary leaked**: generate a new primary and subkey, publish a revocation for the
old primary, and every customer must install the new key (`signed-by` keyring,
`rpm --import`).  Update `LAUNCHPAD_GPG_KEY` and Launchpad's registered key.

Other package keys follow the same pattern: Alpine (`ALPINE_SIGNING_KEY`: new RSA
key, publish the new `.rsa.pub`, customers replace `/etc/apk/keys/...`), OpenBSD
signify (`OPENBSD_SIGNIFY_KEY`: new `sysmanage-pkg.pub` in `/etc/signify`), FreeBSD
(`FREEBSD_PKG_SIGNING_KEY`: new `sysmanage-freebsd.pub` in the repo conf).

**Which customers.**  Anyone who installed or upgraded from the repositories in the
window; repository metadata signed in the window can be listed from the release
runs and the prune runs.

**Tell customers.**  The new fingerprint, how to install it, and how to check what
they installed (`apt-cache policy`, `rpm -qi`, comparing against the release's
checksums and attestations).

## 7. Which customer servers loaded what, and when

### On the license server (vendor side)

Downloads by version.  Each `module_download_log` row records what it served
(license server migration 004): `module_kind` (`engine` or `plugin`), `module_code`,
`module_version`, `platform`, `architecture`, `python_version` (empty for plugins)
and `file_hash` (SHA-512).  A prune deletes `compiled_module` / `plugin_bundle` rows
but never these columns, and `make update` no longer clears the log:

```sql
-- engines and plugins
SELECT l.customer_id, c.name AS customer, d.license_id, d.ip_address, d.user_agent,
       d.downloaded_at, d.module_kind, d.module_code, d.module_version, d.platform,
       d.architecture, d.python_version, d.file_hash
FROM module_download_log d
JOIN license l ON l.id = d.license_id
JOIN customer c ON c.id = l.customer_id
WHERE d.downloaded_at BETWEEN '<start>' AND '<end>'
ORDER BY d.downloaded_at;

-- every license that downloaded one version
SELECT d.license_id, d.ip_address, d.downloaded_at, d.platform, d.architecture,
       d.python_version, d.file_hash
FROM module_download_log d
WHERE d.module_code = '<engine>' AND d.module_version = '<version>'
ORDER BY d.downloaded_at;

-- which servers exist behind each license (phone-home)
SELECT license_id, server_id, ip_address, validation_result, max(validated_at)
FROM license_validation_log GROUP BY license_id, server_id, ip_address, validation_result;
```

Run them with `sudo -u postgres psql sysmanage_pro` (or against the incident dump).

**Rows from before migration 004:** the migration filled the new columns from the
`compiled_module` / `plugin_bundle` rows that still existed.  A download of a version
that had already been pruned shows a license and a time but an empty `module_code`.
For those, use nginx's access log on the license server (`/var/log/nginx/access.log*`:
the `download-module` / `download-plugin` paths name the engine and version) and the
integrity check's `ledger.json` (every R2 object's MD5 and when it was first seen).

### On a customer's server (ask the customer)

* `SELECT module_code, version, platform, architecture, python_version, file_hash,
  downloaded_at FROM proplus_module_cache;` in the SysManage database: what it
  downloaded, with the SHA-512.
* The server log: `Module loaded: <engine> from <path>` lines, and refusals
  (signature, hash, identity, downgrade) as errors.
* `/var/lib/sysmanage/modules/.engine-floor.json`: the highest version of each engine
  and plugin the server has run.
* The audit log: `pro_engine_downgrade_refused` rows.
* Each engine's `BUILDINFO.json` inside `/var/lib/sysmanage/modules/<engine>_<py>/`
  (bundles built since this change): which box, commit and toolchain built it.

## 8. Templates for what to tell customers

Keep it factual and short: what happened, when, what it could and could not do to
their servers (engines must be signed by keys compiled into the server; a license
cannot run code), what they need to do (usually: upgrade the server, let it fetch new
engines, install a new license or repository key), how to check (section 7), and a
contact.  Publish it as a security advisory on GitHub (sysmanage repository) and on
the docs site's release notes, and email license contacts (`customer.contact_email`).
