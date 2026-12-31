# Security Policy

## Supported Versions

Security fixes go into the current release line only.  A fix ships as a new
build of that line (version numbers are `MAJOR.MINOR.PATCH.BUILD`); upgrade to
the newest build to get it.

| Version | Supported          |
| ------- | ------------------ |
| 3.16.x  | :white_check_mark: |
| < 3.16  | :x:                |

When a new minor line is released, it becomes the supported line and this
table moves with it.  The same policy covers the agent
([sysmanage-agent](https://github.com/bceverly/sysmanage-agent/security/policy)).

## Reporting a Vulnerability

Please do not report security problems in public issues, discussions or pull
requests.  Use either private channel:

1. **GitHub private vulnerability reporting** (preferred):
   <https://github.com/bceverly/sysmanage/security/advisories/new>
2. **Email**: security@sysmanage.org

<!-- PGP KEY SPOT: when the security team's public key is published, replace
     this paragraph with its fingerprint and the link
     https://sysmanage.org/security-public-key.asc
     (see docs/planning/security-pgp-key.md for every file to update). -->
A PGP key for encrypted reports has not been published yet.  Until it is,
use GitHub private vulnerability reporting for anything sensitive, or send a
short email first and we will arrange a secure channel for the details.

Please include:

- a description of the vulnerability and its potential impact
- the steps to reproduce it
- the server version and the operating system
- a suggested fix, if you have one

We acknowledge a report within 48 hours and give an initial assessment
within 7 days, then keep you updated until it is resolved.

For bugs that are not security problems, use
[GitHub Issues](https://github.com/bceverly/sysmanage/issues).

## Disclosure Process

1. You report the issue privately.
2. We confirm receipt and investigate; we may ask you for details.
3. We develop and test a fix on the supported line.
4. We release the fix with a security advisory, crediting you if you wish.
5. Details are published once the fix is available.

There is no paid bug bounty program.

## More Information

- Security documentation: <https://sysmanage.org/docs/security/>
- How reports are handled and fixes reach you:
  <https://sysmanage.org/whitepapers/secure-development-lifecycle.html>
- Scanning that runs in CI: `.github/workflows/security.yml`,
  `.github/workflows/codeql.yml` and `.github/workflows/ci.yml`; run it
  locally with `make security`.
- Every fixed security finding keeps a test that fails if it comes back
  (`tests/security_regression/`, run with `make test-security-regression`).
- Property-based tests feed malformed input to the WebSocket message path
  and the parsers of what agents report in every test run (`tests/fuzz/`;
  `make fuzz` runs many more examples).
