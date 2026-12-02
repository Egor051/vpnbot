
import re

# A secret-named field followed by its value: ``password=x``, ``token: x``, and the
# quoted forms a JSON document or a Python dict repr prints (``"privateKey": "x"``,
# ``{'secret': 'x'}``). The name may carry a prefix (``access_token``, ``api_key``,
# ``mtproto_secret``) and is matched whole, so ``secret_fingerprint`` stays.
_SECRET_ASSIGNMENT_RE = re.compile(
    r"\b([A-Za-z0-9_]*?(?:token|password|passwd|secret|private[_\s-]?key|preshared[_\s-]?key|api[_-]?key))"
    r"(\s*[\"']?\s*[:=]\s*[\"']?)[^,\s;\"'&}\]]+",
    re.IGNORECASE,
)
_SECRET_QUERY_RE = re.compile(r"(?i)(secret=)[^&\s]+")
_HEX_SECRET_RE = re.compile(r"\b(?:dd)?[0-9a-fA-F]{32,}\b")
# Not \b on either side: the token sits right after "bot" in every Bot API URL
# (…/bot<id>:<secret>/getMe — no word boundary between "t" and the id), and its
# last character may be "-", after which \b would need a word character.
_TG_BOT_TOKEN_RE = re.compile(r"(?<!\d)\d{8,12}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])")
_BEARER_TOKEN_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_.~+/=-]{16,}\b")
# The whole userinfo of a URL — ``user:password@`` and also a bare credential such as
# vless://<uuid>@ or hysteria2://<secret>@.
_URL_CREDENTIALS_RE = re.compile(r"(?i)([a-z][a-z0-9+\-.]*://)([^@/\s?#]+@)")
_WG_PRIVATE_KEY_RE = re.compile(r"\b[A-Za-z0-9+/]{43}={1,2}(?=[^A-Za-z0-9+/=]|$)")
# 32 bytes in padded URL-safe base64 — a Fernet key (OFFSITE_BACKUP_ENCRYPTION_KEY,
# the TOTP key file). The UNPADDED 43-character form is deliberately not matched on
# its own: an X25519 PUBLIC key (REALITY pbk) has exactly that shape and must stay
# readable (the rotation plan shows it). The private key is caught by its name above
# ("privateKey": …, Private key: …), a token by the path or the name it comes with.
_URLSAFE_KEY_RE = re.compile(r"(?<![A-Za-z0-9_+=-])[A-Za-z0-9_-]{43}=(?![A-Za-z0-9_+/=-])")
# The subscription token in its URL: /sub/<secrets.token_urlsafe(32)>.
_SUB_PATH_RE = re.compile(r"(/sub/)[A-Za-z0-9_-]{16,}")


# Secrets that match no pattern (e.g. the DNS API token of the fallback mode: 40
# URL-safe characters, indistinguishable from an ordinary identifier) but whose
# exact value this process knows. Registered by their owner when it reads or saves
# them; every redaction below masks them by value. Short values are refused: a
# value that common could mask ordinary text.
_REGISTERED_SECRETS: set[str] = set()
_MIN_REGISTERED_LENGTH = 12


def register_secret(value: str) -> None:
    """Mask *value* wherever a redaction runs (logs, audit details), by value."""
    if len(value) >= _MIN_REGISTERED_LENGTH:
        _REGISTERED_SECRETS.add(value)


def forget_secret(value: str) -> None:
    _REGISTERED_SECRETS.discard(value)


def _apply_patterns(text: str) -> str:
    # A snapshot: a log record may be formatted on another thread (aiosqlite's).
    for secret in tuple(_REGISTERED_SECRETS):
        if secret in text:
            text = text.replace(secret, "***")
    text = _SECRET_QUERY_RE.sub(r"\1***", text)
    text = _SECRET_ASSIGNMENT_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    text = _HEX_SECRET_RE.sub("***", text)
    text = _TG_BOT_TOKEN_RE.sub("***", text)
    text = _BEARER_TOKEN_RE.sub("Bearer ***", text)
    text = _URL_CREDENTIALS_RE.sub(r"\1***@", text)
    text = _WG_PRIVATE_KEY_RE.sub("***", text)
    text = _URLSAFE_KEY_RE.sub("***", text)
    text = _SUB_PATH_RE.sub(r"\1***", text)
    return text


def redact(value: str, limit: int = 180) -> str:
    """Redact secret-like patterns from diagnostic text and truncate to limit."""
    text = _apply_patterns(value.replace("\r", " ").replace("\n", " ").strip())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def redact_value(value: str) -> str:
    """Redact secret-like patterns without truncation, for individual field values."""
    return _apply_patterns(value.replace("\r", " ").replace("\n", " ").strip())


def redact_text(text: str) -> str:
    """Redact secret-like patterns while preserving newlines.

    Used by the logging formatter so secrets are masked without collapsing
    multi-line records (e.g. tracebacks) onto a single line.
    """
    return _apply_patterns(text)
