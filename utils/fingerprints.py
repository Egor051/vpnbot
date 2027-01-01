"""The TLS fingerprints of the VLESS keys: what a client may be told, ``fp`` of a link and its place in
the other formats (services/client_nodes.py).

REALITY of Xray refuses, since v26.9.9, a ClientHello without an X25519MLKEM768 key share before the
optional X25519 one, whatever the app. The name is resolved by the CLIENT's core, so it is the
hello of the name there that counts. :data:`FINGERPRINTS` are the names whose hello has that share;
every other one that was ever offered is in :data:`GONE`:

* ``ios``, ``edge``, ``qq`` — hellos of browsers from before that key share;
* ``android``, ``360`` — hellos of TLS 1.2, which no version of REALITY took;
* ``random``, ``randomized``, ``randomizednoalpn`` — thrown anew at every start of the app: the same
  key connects today and does not tomorrow (``random`` is safe in the newest clients only);
* ``randomizedalpn`` — no core has such a name.

A name that is gone is still in what was issued and set up before: in keys, in key types of the
admin's own, in ``.env``. Nothing of that is rewritten: it reads as «not chosen», and
:func:`link_fingerprint` puts the next one into what the client gets.

Kept free of dependencies, so that config, the services and the bot read the same list.
"""

from __future__ import annotations

FINGERPRINTS: tuple[str, ...] = ("firefox", "chrome", "safari")
GONE: tuple[str, ...] = (
    "ios", "android", "edge", "360", "qq", "random", "randomized", "randomizedalpn", "randomizednoalpn",
)
# The factory ``XRAY_FINGERPRINT``: the one that also connects from older versions of the apps.
DEFAULT = "chrome"


def usable(name: object) -> str | None:
    """*name* when a link may ask for it; None: nothing chosen, or a name that is gone."""
    return name if isinstance(name, str) and name in FINGERPRINTS else None


def link_fingerprint(*chosen: object) -> str:
    """The first of *chosen* a link may ask for: a server refuses the others."""
    return next(filter(None, map(usable, chosen)), DEFAULT)
