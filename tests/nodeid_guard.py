"""Collection guard: a test's node id must not carry a payload.

A ``parametrize`` argument without explicit ``ids=`` is rendered into the node id with
``repr()``. pytest then keeps that string in several places per item (the node id, the
name, the callspec id, the keywords), so one 20 MiB ``bytes`` argument became an
83,886,172-character node id and +260 MB of RSS before the first test ran. On the 1 GiB
host that runs this suite as the deploy.sh Phase 1 gate the run was OOM-killed — with no
traceback, long before any assertion could say why.

This is the alarm for that class. ``tests/conftest.py`` re-exports the hook, and
tests/test_nodeid_guard.py runs it through pytester. The fix for a failure is never to
raise the limit: give the cases ids (``pytest.param(..., id="name")``), or parametrize by a
short case name and build the payload inside the test.
"""

from __future__ import annotations

import pytest

# The longest node id of a healthy suite is 4,882 characters (the 1,200-byte QUIC datagrams
# of tests/test_host_like_ports.py, un-id'd); a payload that matters is orders of magnitude past
# this limit.
MAX_NODEID_LEN = 8192
PREVIEW_LEN = 200  # how much of an offending node id the message shows — never all of it
SHOWN = 5  # how many offenders the message names


def _preview(nodeid: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in nodeid[:PREVIEW_LEN])


# tryfirst: -k / -m deselect items in this same hook, and the guard must see every collected
# item before they do, whatever order the plugins happen to be registered in. The memory is
# spent by collecting an item, not by selecting it, so a deselected offender is still one.
@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    offenders = [item.nodeid for item in items if len(item.nodeid) > MAX_NODEID_LEN]
    if not offenders:
        return
    lines = [
        f"{len(offenders)} collected test(s) have a node id longer than {MAX_NODEID_LEN} characters "
        f"(the longest: {max(map(len, offenders))}). A parametrize argument without explicit ids is "
        "rendered into the node id with repr(), so a large payload becomes an equally large node id "
        "(the deploy.sh Phase 1 host, 1 GiB, is OOM-killed by it).",
        "Give the cases ids (pytest.param(..., id='name')), or parametrize by a short case name and "
        "build the payload inside the test. First characters of the node id(s):",
    ]
    lines += [f"  [{len(n)} chars] {_preview(n)}..." for n in offenders[:SHOWN]]
    if len(offenders) > SHOWN:
        lines.append(f"  ... and {len(offenders) - SHOWN} more")
    raise pytest.UsageError("\n".join(lines))
