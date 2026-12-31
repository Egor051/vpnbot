"""The subscription in the apps that read a config of their own: the real Mihomo and sing-box. Not a test module.

Runs on the host of tests/e2e/run_setup_e2e.sh once the bot has switched the subscription on and issued one.
docs/subscription.md, «The formats».

  python3 check_apps.py <url>     the subscription as the bot gives it, https://<name>:<port>/sub/<token>

* The endpoint is asked over TLS, its certificate checked, as each app asks it: by its ``User-Agent``.
* `mihomo -t` and `sing-box check` have nothing against what it says, nor against the documents of
  tests/fixtures/subscription_formats: every kind of key, types of the admin's own, no servers and why.
* Through every key, and through what the app chooses by itself, a request reaches the internet: the
  control address of check_closed_networks.py, which stands on `lo` here.

Both apps run what they were served. Only their way in is another one: a tunnel would take the traffic of
the whole host, so there is a SOCKS5 port in its place, and one more for each key.
"""

from __future__ import annotations

import json
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from check_closed_networks import CONTROL, PORT, ask, on_loopback, running, serve_probe, written
from setup_e2e_fixtures import APPS_DIR, ROOT

MIHOMO, SINGBOX = str(APPS_DIR / "mihomo"), str(APPS_DIR / "sing-box")
FIXTURES = ROOT / "tests" / "fixtures" / "subscription_formats"
MIHOMO_PORT, SINGBOX_PORT = 20810, 20830


def served(url: str, user_agent: str, kind: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})  # noqa: S310 — the endpoint's own https
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    with opener.open(request, timeout=20) as answer:
        assert answer.status == 200 and answer.headers.get_content_type() == kind, (user_agent, answer.status, answer.headers["Content-Type"])
        return str(answer.read().decode())


def judged(argv: list[str], what: str) -> None:
    done = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)
    if done.returncode != 0:
        raise SystemExit(f"E2E FAILURE: {Path(argv[0]).name} refuses {what}:\n{(done.stdout + done.stderr)[-3000:]}")
    print(f"{Path(argv[0]).name} takes {what}", flush=True)


def keys_of(mihomo: str) -> list[str]:
    return [json.loads(name) for name in re.findall(r"^  - name: (.+)$", mihomo.partition("\nproxy-groups:\n")[0], re.M)]


def through(name: str, argv: list[str], first: int, keys: list[str], work: Path) -> None:
    """The port *first*: by the rules of the document. The next ones: a key each."""
    with running(name, argv, first, work):
        for port, key in enumerate(["what it chooses by itself", *keys], start=first):
            deadline = time.monotonic() + 30
            while (got := ask(f"http://{CONTROL}:{PORT}/", socks=port)) != "200":
                if time.monotonic() > deadline:
                    raise SystemExit(f"E2E FAILURE: {name}: no internet through {key}: {got}\n"
                                     f"{(work / f'{name}.log').read_text(errors='replace')[-3000:]}")
                time.sleep(1)
            print(f"{name}: the internet answers through {key}", flush=True)


def main() -> int:
    url = sys.argv[1]
    clash, box = served(url, "clash-verge/v2.4.2", "application/yaml"), served(url, "SFA/1.14.12", "application/json")
    apple, stash = served(url, "SFI/1.14.12", "application/json"), served(url, "Stash/3.4.0", "application/yaml")
    profile = json.loads(box)
    outbounds = {str(out["tag"]): str(out["type"]) for out in profile["outbounds"]}
    clash_keys, box_keys = keys_of(clash), [tag for tag, kind in outbounds.items() if kind in ("vless", "hysteria2")]
    assert len(clash_keys) == 5 and len(box_keys) == 2 and set(box_keys) <= set(clash_keys), (clash_keys, box_keys)

    with tempfile.TemporaryDirectory() as tmp, on_loopback(CONTROL):
        work = Path(tmp)
        documents = {"mihomo.yaml": clash, "stash.yaml": stash, "singbox.json": box, "singbox-apple.json": apple}
        for name, text in documents.items():
            (work / name).write_text(text, encoding="utf-8")
        for path in [work / name for name in documents] + sorted(FIXTURES.glob("*.yaml")) + sorted(FIXTURES.glob("*.json")):
            what = f"{'a document of the tests' if path.parent == FIXTURES else 'the served'} {path.name}"
            judged([MIHOMO, "-t", "-d", tmp, "-f", str(path)] if path.suffix == ".yaml" else [SINGBOX, "check", "-c", str(path)], what)

        serve_probe()
        ports = [{"name": f"key-{port}", "type": "socks", "listen": "127.0.0.1", "port": port, "proxy": key}
                 for port, key in enumerate(clash_keys, start=MIHOMO_PORT + 1)]
        # What an app brings itself: the ports, and a DNS. Without one it does not look into /etc/hosts.
        own = {"socks-port": MIHOMO_PORT, "listeners": ports, "hosts": {str(urlsplit(url).hostname): "127.0.0.1"}}
        path = work / "mihomo-ports.yaml"
        # Not escaped: YAML does not put an emoji together out of two halves, as JSON does.
        path.write_text(clash + "".join(f"{key}: {json.dumps(value, ensure_ascii=False)}\n" for key, value in own.items()), encoding="utf-8")
        through("mihomo", [MIHOMO, "-d", tmp, "-f", str(path)], MIHOMO_PORT, clash_keys, work)

        tags = dict(enumerate([None, *box_keys], start=SINGBOX_PORT))
        profile["inbounds"] = [{"type": "socks", "tag": f"port-{port}", "listen": "127.0.0.1", "listen_port": port} for port in tags]
        profile["route"]["rules"] = [{"inbound": f"port-{port}", "outbound": tag} for port, tag in tags.items() if tag] + profile["route"]["rules"]
        through("sing-box", [SINGBOX, "run", "-c", written(work, "singbox-ports", profile), "-D", tmp], SINGBOX_PORT, box_keys, work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
