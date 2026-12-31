# Passkeys on real devices -- lab checklist

Internal, for Bryan.  Written 2026-12-31.  Closes the last part of ROADMAP
28.33 "Tests and proof" (deferred by Bryan on 2026-12-23 to a later
stabilization phase; it does not block Phase 28's exit).

**Status: NOT RUN.**  Fill in section 7 as you go.

## 1. What is already proven, and what this adds

Proven automatically (no hardware):

* Backend: `tests/test_passkey_service.py`, `tests/test_passkey_policy.py`,
  `tests/test_passkey_backup_codes.py`, `tests/test_passkey_migration.py`,
  `backend/tests/test_passkey_http.py`, `backend/tests/test_passkey_http_limits.py`.
  A software authenticator (`tests/passkey_soft_authenticator.py`) signs real
  WebAuthn answers that py_webauthn checks: registration, second factor,
  passwordless, removal, the admin policy, wrong origin, missing user
  verification, replayed challenges, cloned keys (counter gone backwards),
  attempt limits and lockout.
* Browser: `frontend/e2e/passkeys.spec.ts` with Chromium's CDP virtual
  authenticator (platform authenticator, and a USB key without discoverable
  credentials), run by `make test-e2e`; also over HTTPS with a real host name
  and fully air-gapped (`~/.cache/pk-airgap/run.sh`).
* 2026-12-24: Firefox 162 and Chromium 161 on Linux through a software CTAP2
  key presenting as USB HID.

What only real devices prove: the operating system's own passkey dialogs and
their user verification (biometrics, device PIN, security-key PIN), the
attestation formats real authenticators send (`packed`, `tpm`, `apple`,
`android-key`, `fido-u2f`, or `none`), synced passkeys (iCloud Keychain,
Google Password Manager) with their counter of 0, cross-device sign-in by QR
code over Bluetooth (hybrid transport), and NFC.

## 2. Setup (once)

1. A test server reachable by **host name over HTTPS with a certificate the
   device trusts**.  Passkeys refuse an IP address and plain HTTP (localhost
   excepted).  The dev server behind its nginx with the lab name works;
   `webui.public_url` in `/etc/sysmanage.yaml` must be exactly the address the
   browsers open (it sets the relying party ID and the expected origin).
   Check: `curl -s https://<host>/api/auth/passkeys/environment` shows
   `"available": true`, `"rp_id": "<host>"`.
2. The phone and the Mac must trust the certificate.  If it is signed by the
   lab CA, install the CA on each device first (iOS/macOS: profile + "Full
   Trust" in Certificate Trust Settings; Android: Settings > Security >
   Encryption & credentials > Install a certificate > CA certificate;
   Windows: Trusted Root Certification Authorities).  A browser warning page
   is not good enough: WebAuthn refuses a page with a certificate error.
3. Two test users, not your own account: `pk-lab-admin@<domain>` (admin) and
   `pk-lab-user@<domain>` (no admin role), each with a password and no
   authenticator app.
4. Keep a terminal on the server with the log open:
   `sudo journalctl -u sysmanage -f | grep -i passkey`.
5. Write the server version and each device's OS and browser version into
   section 7 before you start.

## 3. The core run (repeat for each device in section 4)

Sign in as `pk-lab-user` and do these in order.  "Check" lines are what must
be true; anything else is a failure to record.

1. **Register.**  Profile > Security Information > "Passkeys and security
   keys" > "Add a passkey".  Name it after the device (for example "Windows
   Hello T480"), enter the password, "Create passkey", and answer the
   operating system's prompt (biometric or PIN).
   Check: the row appears with today's "Created" and "Not used yet".  On the
   first passkey of the account the "Save your backup codes" panel shows 10
   codes: copy them into section 7's notes (a test account, so it is fine),
   tick the box, "Done".  "Backup codes left: 10".
2. **Attestation recorded.**  As admin, Settings > Authentication > "Sign-in
   factors by user": the user shows 1 passkey.  On the server:
   `sudo -u postgres psql <database> -c "select name, attestation_format, aaguid, transports, discoverable, backup_eligible, backed_up, sign_count from user_passkey order by created_at desc limit 3;"`
   (the database named in `/etc/sysmanage.yaml`).
   Check: a format is recorded (or `none`), transports look right for the
   device, `discoverable` is true for platform passkeys, `backed_up` is true
   for synced passkeys (iCloud, Google) and false for a hardware key.
3. **Second factor.**  Sign out.  Sign in with the email and password.
   Check: the second step offers "Use your passkey" first, with the backup
   code and emailed code still offered.  Click it, answer the prompt.
   Check: signed in; the row's "Last used" is now set; `sign_count` moved (or
   stayed 0 for synced passkeys: section 5).
4. **Passwordless.**  Turn on "Sign in with a passkey only (passwordless)".
   Sign out.  On the sign-in page, click into the email field.
   Check: the browser offers the passkey in the field's autofill list
   (conditional UI); picking it signs in with no password.  Sign out again
   and use the "Sign in with a passkey" button instead.  Check: signs in.
5. **Cancel.**  Start "Sign in with a passkey" and cancel the OS prompt.
   Check: the page says the prompt was cancelled or timed out, nothing is
   counted as a failed sign-in for a cancel (Profile still shows no lock).
6. **Removal.**  Profile > the passkey > "Remove", wrong password first.
   Check: refused.  Then the right password.  Check: "Passkey removed.",
   other sessions signed out, the next sign-in is password only (or the
   other factors).  Register it again for the policy run.

## 4. The devices

### 4.1 Windows Hello (Windows 11, Edge and Chrome)

* Run section 3 in Edge, then steps 3 and 4 in Chrome (the same passkey).
* Prompt is the Windows Security dialog: face, fingerprint or the Windows
  Hello PIN.  Check that a PIN-only machine (no biometrics) also works: the
  PIN counts as user verification.
* Expected attestation: `none` (we ask for none) or `tpm`; transports
  `internal` or `hybrid`.
* Extra: on Windows 11 23H2+, Chrome may offer "Use a phone or tablet":
  skip that here, it is 4.3's job.

### 4.2 macOS Touch ID (Safari and Chrome)

* Run section 3 in Safari.  The passkey goes to iCloud Keychain when
  Keychain sync is on: that is a **synced passkey** (section 5).
* Then in Chrome on the same Mac: Chrome offers either its own profile store
  or iCloud Keychain (macOS 14+).  Register one in Chrome's store and run
  steps 3 and 4.
* Expected attestation: `none` or `apple`; Safari's iCloud passkeys report
  counter 0 every time.
* Extra: sign in from the iPhone with the iCloud-synced passkey (same Apple
  account) without registering again.  Check: works; "Last used" updates.

### 4.3 Android phone (Chrome), and cross-device by QR code

* On the phone: run section 3 in Chrome.  Prompt: fingerprint, face or the
  screen lock.  The passkey lands in Google Password Manager (synced).
* **Cross-device (hybrid):** on the T480 or the Mac, start "Sign in with a
  passkey", choose "Use a phone or tablet", scan the QR code with the phone.
  Bluetooth must be on on both.  Check: signs in on the laptop with the
  passkey that lives on the phone.  Also register a new passkey on the laptop
  that is stored on the phone this way.
* Expected attestation: `none` (Google Password Manager); counter 0.

### 4.4 Hardware security key (FIDO2, USB and NFC)

* A YubiKey 5 (or any FIDO2 key) **with a FIDO2 PIN set** (we require user
  verification: a key without a PIN must be asked to set one by the
  browser).  Use Chrome on the T480 and Firefox on Linux.
* Run section 3.  Expected attestation: `packed` (or `fido-u2f` for very old
  keys; those cannot do user verification and must be refused at
  registration: check the error is plain).  Transports `usb` (and `nfc`).
  The counter moves by one on every use.
* NFC: on the Android phone, tap the key for steps 3 and 4.
* **Non-discoverable credential:** some keys store no resident credential
  when the browser lets them choose.  Check in the `discoverable` column: if
  false, the key must still work in step 3, and the passwordless button must
  not sign in with it (the page explains no passkey was found).
* **Clone detection by hand is not possible** with a real key (the private
  key cannot be copied).  It is proven by the automated tests; nothing to do
  here.

## 5. Synced passkeys (counter always 0)

iCloud Keychain and Google Password Manager passkeys report a signature
counter of 0 on every use.  The server must accept that (a counter of 0 is
"no counter", never a clone).  Check after three sign-ins with each synced
passkey: never refused as cloned, `sign_count` stays 0, no "copy of this
key was detected" email.

## 6. The admin policy on a real device (once, any device)

As `pk-lab-admin` with a passkey registered:

1. Settings > Authentication > "Require phishing-resistant MFA (passkeys)" =
   "For everyone", grace period 0 days, save.
2. As `pk-lab-user` (passkey registered): sign out and in.  Check: the second
   step offers the passkey and a backup code only ("Sign in with your
   passkey. Your administrator requires it."), no emailed code.
3. Sign in once with a backup code.  Check: it works, "Backup codes left"
   drops by one, the user and the admins get the "backup code used" email,
   and the audit log has the entry.
4. Try to remove the last passkey.  Check: refused while the policy needs it.
5. Set the policy back to "Not required".

## 7. Results

Fill in one row per device and step.  "Pass", "Fail (what happened)" or
"n/a".

| | Windows Hello | Touch ID (Safari) | Touch ID (Chrome) | Android | Android QR | Security key USB | Security key NFC |
| :-- | :-- | :-- | :-- | :-- | :-- | :-- | :-- |
| OS / browser versions | | | | | | | |
| 1 Register | | | | | | | |
| 2 Attestation format / transports | | | | | | | |
| 3 Second factor | | | | | | | |
| 4 Passwordless (autofill) | | | | | | | |
| 4 Passwordless (button) | | | | | | | |
| 5 Cancel | | | | | | | |
| 6 Removal | | | | | | | |
| Counter behavior | | | | | | | |

Section 5 (synced, counter 0): ______.  Section 6 (policy): ______.

Server version: ______.  Date: ______.  Notes and bugs found: ______.

## 8. When it passes

Send the filled table to the coordinator; the ROADMAP 28.33 "Tests and
proof" item can then be ticked and the capabilities row in sysmanage-docs
`data/capabilities.yaml` (`id: passkeys`) can move from `status: preview`
to shipped (then `make matrix`).
