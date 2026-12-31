"""With every TLS fingerprint the bot offers, its key connects. Not a test module.

Runs on the host of tests/e2e/run_setup_e2e.sh once the bot has issued a VLESS key. The server and the
client are one binary, /usr/local/bin/xray: the release scripts/vpn-bot-protocol-install puts on a host.
So a release whose REALITY refuses a name of utils/fingerprints.py (v26.9.9 refused three) fails here,
before the keys of the people do.

  python3 check_fingerprints.py <links.json>     {key id: link}, as drive_backup.py prints them

A page of the probe server is asked for through the key, once per name: `fp` is all that changes in the
link. The last name asked for is one REALITY never took, `android`, whose hello is of TLS 1.2: it must
not connect, or a check that sees no refusal at all would pass.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from check_closed_networks import CONTROL, PORT, ask, client, serve_probe

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from utils.fingerprints import FINGERPRINTS  # noqa: E402

NEVER = "android"


def connects(link: str, name: str, work: Path, *, tries: int) -> bool:
    asked, changed = re.subn(r"(?<=[?&]fp=)[^&#]*", name, link)
    assert changed == 1, "one fp in the link"
    with client("vless", asked, work) as socks:
        for _ in range(tries):
            if ask(f"http://{CONTROL}:{PORT}/", socks=socks) == "200":
                return True
            time.sleep(1)
    return False


def main() -> int:
    links = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")).values()
    link = next(one for one in links if one.startswith("vless://"))
    subprocess.run(["ip", "address", "add", f"{CONTROL}/32", "dev", "lo"], check=True)
    try:
        serve_probe()
        with tempfile.TemporaryDirectory() as tmp:
            refused = [name for name in FINGERPRINTS if not connects(link, name, Path(tmp), tries=15)]
            seen = not connects(link, NEVER, Path(tmp), tries=2)
    finally:
        subprocess.run(["ip", "address", "del", f"{CONTROL}/32", "dev", "lo"], check=False)
    if refused:
        raise SystemExit(f"E2E FAILURE: the bot offers fingerprints this Xray refuses: {', '.join(refused)} (utils/fingerprints.py)")
    if not seen:
        raise SystemExit(f"E2E FAILURE: a key with «{NEVER}» connects: nothing is proven about the others")
    print(f"fingerprints: a key connects with {', '.join(FINGERPRINTS)} and not with {NEVER}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
