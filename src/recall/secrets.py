"""Hiding keys and passwords before anything is saved.

This is a safety net and not a guarantee: it only knows common formats. Each pattern hides
the secret and keeps the words around it, so the notes still make sense.
"""

import re

_PATTERNS = [
    (
        "private key",
        # If the end is missing because the text was cut, hide everything after the start.
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    ),
    ("Anthropic key", r"\bsk-ant-[\w-]{16,}"),
    ("API key", r"\bsk-[\w-]{20,}"),
    ("GitHub token", r"\b(?:gh[pousr]_|github_pat_)[\w.-]{20,}"),
    ("GitLab token", r"\bglpat-[\w.-]{16,}"),
    ("AWS key", r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    ("Google key", r"\bAIza[\w-]{35}"),
    ("Google token", r"\bya29\.[\w.-]{20,}"),
    ("Slack token", r"\bx(?:ox[a-z]|app)-[\w-]{10,}"),
    ("Slack webhook", r"(?<=hooks\.slack\.com/services/)[\w/]{20,}"),
    ("Stripe key", r"\b(?:[prs]k_(?:live|test)|whsec)_\w{16,}"),
    ("npm token", r"\bnpm_\w{30,}"),
    ("PyPI token", r"\bpypi-[\w-]{30,}"),
    ("Hugging Face token", r"\bhf_\w{30,}"),
    ("web token", r"\beyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]*"),
    # postgres://user:password@host
    ("password", r"(?<=://)(?P<keep>[^\s:/@]*:)[^\s/@]+(?=@)"),
    ("credentials", r"(?P<keep>\bauthorization[\"']?\s*[:=]\s*[\"']?(?:\w+ )?)[\w.~+/=-]{8,}"),
    ("credentials", r"(?P<keep>\bbearer )[\w.~+/=-]{16,}"),
    # DB_PASSWORD=anything, as in an .env file. A value starting with $ is only a name.
    (
        "secret",
        r"(?-i:(?P<keep>\b[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ACCESS_?KEY)"
        r"[A-Z0-9_]*=[\"']?)(?!\$|\[hidden)[^\s\"']{6,})",
    ),
    # password: "abc123xyz". The value needs a digit and no bracket after it, so that code
    # such as token = get_token(user1) stays.
    (
        "secret",
        r"(?P<keep>(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)"
        r"[\"']?\s*(?:[:=]|\bis\b)\s*[\"']?)(?=[^\s\"'()\[\]{},;]*\d)[^\s\"'()\[\]{},;]{8,}+(?![(\[])",
    ),
]

_COMPILED = [
    (label, re.compile(pattern, re.IGNORECASE | re.DOTALL)) for label, pattern in _PATTERNS
]


def mask(text: str) -> str:
    """Return the text with anything that looks like a key or password replaced."""
    for label, pattern in _COMPILED:

        def hide(found: re.Match, label: str = label) -> str:
            return f"{found.groupdict().get('keep') or ''}[hidden: {label}]"

        text = pattern.sub(hide, text)
    return text
