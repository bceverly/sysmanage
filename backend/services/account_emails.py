# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
The account emails (password reset, new-account setup, invitation), in
the reader's language.

An operator can replace any of them in sysmanage.yaml
(``email.templates.<kind>.subject`` / ``text_body`` / ``html_body``, with a
``{<kind>_url}`` placeholder); a replaced part is sent as written, in
whatever language the operator wrote it.  Every part not replaced is the
built-in text, translated into ``language`` (None: the server's).
"""

import html
from typing import Dict, Optional, Tuple

from backend.i18n import N_, _, language_scope

# The reset email's kind: a template name, not a credential.
_RESET_KIND = "password_reset"

# kind (its key under email.templates) -> the built-in texts.  N_() so they
# are extracted; _() at send time resolves them in the reader's language.
_TEXTS: Dict[str, Dict[str, str]] = {
    _RESET_KIND: {
        "subject": N_("Password Reset Request"),
        "intro": N_(
            "We received a request to reset your password for your "
            "SysManage account."
        ),
        "prompt": N_("To reset your password, please click the following link:"),
        "link": N_("Reset Your Password"),
        "expiry": N_("This link will expire in 24 hours."),
        "ignore": N_(
            "If you did not request this password reset, please ignore this email."
        ),
    },
    "initial_setup": {
        "subject": N_("Welcome to SysManage - Set Your Password"),
        "intro": N_(
            "A SysManage account has been created for you by your system "
            "administrator."
        ),
        "prompt": N_(
            "To complete your account setup and set your initial password, "
            "please click the following link:"
        ),
        "link": N_("Set Up Your Account"),
        "expiry": N_("This link will expire in 24 hours."),
        "ignore": N_(
            "If you did not expect this email or have questions, please "
            "contact your system administrator."
        ),
        "closing": N_("Welcome to SysManage!"),
    },
    "invitation": {
        "subject": N_("You've been invited to SysManage"),
        "intro": N_("You have been invited to SysManage by an administrator."),
        "prompt": N_(
            "To accept the invitation and set your password, click the link below:"
        ),
        "link": N_("Accept Invitation"),
        "expiry": N_("This invitation will expire in 7 days."),
        "ignore": N_("If you did not expect this email, you can ignore it."),
    },
}

# The placeholder each kind's operator templates use for the link.
_PLACEHOLDERS = {
    _RESET_KIND: "reset_url",
    "initial_setup": "setup_url",
    "invitation": "accept_url",
}

KINDS = tuple(_TEXTS)


def _translated(kind: str) -> Dict[str, str]:
    """``kind``'s built-in texts in the current language."""
    return {
        # i18n: dynamic -- every value is N_()-marked in _TEXTS above
        part: _(text)
        for part, text in _TEXTS[kind].items()
    }


def _text_body(texts: Dict[str, str], url: str) -> str:
    prompt = texts["prompt"]
    signature = _("SysManage System")
    parts = [
        _("Hello,"),
        texts["intro"],
        f"{prompt}\n{url}",
        texts["expiry"],
        texts["ignore"],
    ]
    if "closing" in texts:
        parts.append(texts["closing"])
    parts.append(f"--\n{signature}")
    return "\n\n".join(parts)


def _html_body(texts: Dict[str, str], url: str) -> str:
    def para(text: str) -> str:
        return f"<p>{html.escape(text)}</p>"

    label = html.escape(texts["link"])
    signature = html.escape(_("SysManage System"))
    href = html.escape(url, quote=True)
    parts = [
        para(_("Hello,")),
        para(texts["intro"]),
        para(texts["prompt"]),
        f'<p><a href="{href}">{label}</a></p>',
        para(texts["expiry"]),
        para(texts["ignore"]),
    ]
    if "closing" in texts:
        closing = html.escape(texts["closing"])
        parts.append(f"<p><strong>{closing}</strong></p>")
    parts.append(f"<hr>\n<p><em>{signature}</em></p>")
    return "<html>\n<body>\n" + "\n".join(parts) + "\n</body>\n</html>"


def compose(
    kind: str,
    url: str,
    language: Optional[str],
    templates: Optional[Dict] = None,
) -> Tuple[str, str, str]:
    """``(subject, text body, html body)`` of one account email.

    ``templates`` is the ``email.templates`` section of the configuration:
    each part the operator set there for ``kind`` is used as written (its
    link placeholder filled in); the rest is built in, in ``language``.
    """
    custom = (templates or {}).get(kind) or {}
    values = {_PLACEHOLDERS[kind]: url}
    with language_scope(language):
        texts = _translated(kind)
        subject = custom.get("subject") or texts["subject"]
        text = custom.get("text_body")
        text = text.format(**values) if text else _text_body(texts, url)
        markup = custom.get("html_body")
        markup = markup.format(**values) if markup else _html_body(texts, url)
    return subject, text, markup
