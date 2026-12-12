"""Remove credential-shaped values before writing prompts, branch names or logs."""

import re

_CREDENTIAL = re.compile(
    r"""(?ix)
    (?:\b[\w-]*(?:token|api[_-]?key|secret|password|passwd|authorization)\b
        ["']?\s*[:=]\s*(?:(?:bearer|basic)\s+)?(?:"[^"]*"|'[^']*'|[^\s,;]+))
    | \b(?:bearer|basic)\s+[\w.+/=-]{8,}
    | \b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AIza|AKIA|ASIA)[\w-]{8,}
    | \beyJ[\w-]+\.[\w-]+\.[\w-]+
    | (?<=://)[^\s/@]+:[^\s/@]+@
    """
)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)", re.DOTALL
)


def redact(text: str) -> str:
    return _CREDENTIAL.sub("[REDACTED]", _PRIVATE_KEY.sub("[REDACTED]", text))
