"""One place that keeps secrets out of what TowaFlow records or shows: the Audit Log, notifications, API errors,
Agent start errors and the log of the Daemon.

A value is masked in three ways:

* by the name it is stored under (``authorization``, ``cookie``, ``token``, ``password``, ``secret``, ``api_key``,
  ``credential``, ``private_key``, in any case and separator: ``X-Api-Key``, ``launch_token``);
* by its shape inside any text: an ``Authorization``/``Bearer``/``Basic`` credential, the user and password of
  ``scheme://user:password@host``, a secret in a URL query, and ``--password=...``-style command options;
* in a list of command arguments, the value that follows a secret option (``--token``, ``abc``).

It cannot know a secret that has none of those forms (a password inside free text); the subprocess output of an Agent
is not covered by it (see docs/design/security.md).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit

from .command_contract import CommandContractError, quote_argument, split_options

MASK = "***"

# Words that make a name sensitive. A name is split into words (``launchToken`` -> launch, token), so ``token_count``
# is a token field too: masking too much is the safe side.
SENSITIVE_WORDS = frozenset(
    {
        "authorization",
        "cookie",
        "token",
        "ticket",
        "password",
        "passwd",
        "secret",
        "credential",
        "credentials",
        "apikey",
    }
)
_SENSITIVE_PAIRS = (("api", "key"), ("private", "key"), ("access", "key"), ("auth", "header"))
# A name that holds a hash or a count is not the secret itself, but nothing here depends on that distinction.

_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def is_sensitive_name(name: object) -> bool:
    words = [w.lower() for w in _WORD.findall(str(name))]
    if any(w in SENSITIVE_WORDS for w in words):
        return True
    return any(pair == tuple(words[i : i + 2]) for pair in _SENSITIVE_PAIRS for i in range(len(words) - 1))


_WORDS = r"authorization|cookie|token|ticket|password|passwd|secret|credential|api[_-]?key|private[_-]?key"
_NAME = rf"(?:[A-Za-z0-9_-]*(?:{_WORDS})[A-Za-z0-9_-]*)"
_FLAG = re.compile(rf"^--?{_NAME}$", re.IGNORECASE)
_FLAG_VALUE = re.compile(rf"^(--?{_NAME})=(.*)$", re.IGNORECASE | re.DOTALL)
_VALUE = r"(?:(?:Bearer|Basic|Token)\s+)?(?!\*\*\*)(?:\"[^\"]*\"|'[^']*'|[^\s,;&\"']+)"
_ASSIGNMENT = re.compile(rf"\b({_NAME})((?:[\"']?\s*=\s*)|(?:[\"']\s*:\s*)|(?:\s*:\s+)){_VALUE}", re.IGNORECASE)
_SCHEME_CREDENTIAL = re.compile(r"\b(Bearer|Basic|Token)\s+(?!\*\*\*)[A-Za-z0-9._~+/=:-]{6,}", re.IGNORECASE)
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+")


def _mask_url(match: re.Match) -> str:
    text = match.group(0)
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"{MASK}@{netloc.rsplit('@', 1)[1]}"
    query = parts.query
    if query:
        query = "&".join(
            f"{name}={MASK}" if is_sensitive_name(name) else f"{name}={quote(value, safe='/:@,')}"
            for name, value in parse_qsl(query, keep_blank_values=True)
        )
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def _masked_like(assignment: str) -> str:
    """``***``, in quotes when the secret was quoted, so a JSON-like text stays readable."""
    return f'"{MASK}"' if assignment.rstrip().endswith(('"', "'")) else MASK


def redact_text(text: str) -> str:
    """Mask the secrets that can be recognised in free text (an error message, a log line, a command line)."""
    if not text:
        return text
    text = _URL.sub(_mask_url, text)
    text = _ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}{_masked_like(m.group(0))}", text)
    return _SCHEME_CREDENTIAL.sub(lambda m: f"{m.group(1)} {MASK}", text)


def redact_argv(arguments: Iterable[object]) -> list:
    """A list of command arguments: ``--token=abc`` and ``--token abc`` both lose the value; other text is scanned."""
    result: list = []
    hide_next = False
    for item in arguments:
        if not isinstance(item, str):
            result.append(redact_value(item))
            hide_next = False
            continue
        if hide_next:
            result.append(MASK)
            hide_next = False
            continue
        joined = _FLAG_VALUE.match(item)
        if joined:
            result.append(f"{joined.group(1)}={MASK}")
        elif _FLAG.match(item):
            result.append(item)
            hide_next = True
        else:
            result.append(redact_text(item))
    return result


#: Names of the fields that hold the command-line options of an Agent or a Workflow, as the text a person typed.
OPTION_KEYS = frozenset({"options"})


def redact_options(text: str) -> str:
    """Options typed as text: the value after a sensitive flag (`--api-key k`, `--token=k`) is masked. Text without a
    secret is returned as it is; otherwise the arguments are written again, one space apart."""
    try:
        arguments = split_options(text)
    except CommandContractError:
        return redact_text(text)  # not valid options: the text is still scanned for secrets by its shape
    masked = redact_argv(arguments)
    if masked == list(arguments):
        return text
    return " ".join(quote_argument(argument) for argument in masked)


def redact_value(value: object, *, sensitive_keys: Iterable[str] = ()):
    """Mask a value of any nesting: dictionaries (by key), lists and tuples (argument lists, element by element) and
    text (by its shape). Other values are returned as they are."""
    keys = tuple(sensitive_keys)
    if isinstance(value, Mapping):
        return redact_mapping(value, sensitive_keys=keys)
    if isinstance(value, (list, tuple)):
        items = (
            redact_argv(value)
            if all(isinstance(i, str) for i in value)
            else [redact_value(i, sensitive_keys=keys) for i in value]
        )
        return items if isinstance(value, list) else tuple(items)
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_mapping(values: Mapping, *, sensitive_keys: Iterable[str] = ()) -> dict:
    """A copy of ``values`` with every sensitive entry masked at any depth. ``sensitive_keys`` adds names to the ones
    recognised by their words (see ``is_sensitive_name``); a key is matched case-insensitively and ignoring ``-_``."""
    extra = {str(k).lower().replace("-", "").replace("_", "") for k in sensitive_keys}
    result = {}
    for key, value in values.items():
        flat = str(key).lower().replace("-", "").replace("_", "")
        if value is not None and (is_sensitive_name(key) or flat in extra):
            result[key] = MASK
        elif key in OPTION_KEYS and isinstance(value, str):
            result[key] = redact_options(value)
        else:
            result[key] = redact_value(value, sensitive_keys=sensitive_keys)
    return result
