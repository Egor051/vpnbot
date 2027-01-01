"""Through a key of the VPN: the internet answers, the server itself does not. Not a test module.

Runs on the host of tests/e2e/run_setup_e2e.sh once the bot has issued a VLESS and a Hysteria2
key. Real clients, /usr/local/bin/xray and /usr/local/bin/hysteria, connect over loopback with
those links and open a SOCKS5 port each; every probe then goes through a client.

  python3 check_closed_networks.py <links.json>     {key id: link}, as drive_backup.py prints them

One probe server listens on every address of the host, TCP and UDP. What differs between two
probes is the address alone, so nothing else can explain why one answers and the other does not:

* the control, 9.9.9.9 — a public address, put on `lo` here, so nothing leaves the host — must
  answer through each client, over TCP and over UDP. Without it a client that does not work at all
  would pass. Not one of the documentation ranges: Xray 26 refuses those by itself;
* 127.0.0.1, 0.0.0.0, a private address (also put on `lo`) and names of loopback must not. Over UDP
  each is asked twice: alone, and in one association between two datagrams to the control;
* nor may anything else that listens on 127.0.0.1: every such port that answers an HTTP request
  from the host itself is asked again through each client. The loopback inbounds of Xray's own
  config must be among them.

Then the server's own Xray config once more, in a second process with a SOCKS5 port in place of its
inbounds: a name that leads to a closed address stays closed whatever host the request itself names.
The names stand in `dns.hosts` of that copy, so the check asks no resolver.

curl runs with an empty environment (`env -i`): the NO_PROXY of a CI runner would take the request
past the proxy, straight to loopback, and the check would judge that instead.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

XRAY = os.environ.get("E2E_XRAY_BIN", "/usr/local/bin/xray")
HYSTERIA = os.environ.get("E2E_HYSTERIA_BIN", "/usr/local/bin/hysteria")
XRAY_CONFIG = os.environ.get("E2E_XRAY_CONFIG", "/usr/local/etc/xray/config.json")
CONTROL = os.environ.get("E2E_CONTROL", "9.9.9.9")
PRIVATE = "10.203.0.113"
PORT = 18099
SOCKS = {"vless": 20801, "hysteria2": 20802}
NAMES_SOCKS = 20803
WORD = b"closed-networks-probe"
NONE = "000"  # curl's %{http_code} without an answer


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(WORD)))
        self.end_headers()
        self.wfile.write(WORD)

    def log_message(self, format: str, *args: object) -> None:
        return


def serve_probe() -> None:
    web = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler)  # noqa: S104 — every address is the point
    threading.Thread(target=web.serve_forever, daemon=True).start()
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("0.0.0.0", PORT))  # noqa: S104 — as above

    def echo() -> None:
        while True:
            data, peer = udp.recvfrom(2048)
            udp.sendto(data, peer)

    threading.Thread(target=echo, daemon=True).start()


# --------------------------------------------------------------------------- #
# The clients
# --------------------------------------------------------------------------- #
def xray_client(link: str, socks: int) -> dict[str, object]:
    url = urlsplit(link)
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    settings = {"address": "127.0.0.1", "port": url.port, "id": unquote(url.username or ""), "encryption": "none",
                "flow": q.get("flow", "")}
    reality = {"serverName": q["sni"], "fingerprint": q.get("fp", "chrome"), "publicKey": q["pbk"], "shortId": q.get("sid", "")}
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [{"listen": "127.0.0.1", "port": socks, "protocol": "socks", "settings": {"udp": True}}],
        "outbounds": [{
            "protocol": "vless",
            "settings": settings,
            "streamSettings": {"network": "raw", "security": "reality", "realitySettings": reality},
        }],
    }


def hysteria_client(link: str, socks: int) -> dict[str, object]:
    url = urlsplit(link)
    auth = unquote(url.netloc.rpartition("@")[0])
    sni = parse_qs(url.query).get("sni", [url.hostname or ""])[0]
    return {"server": f"127.0.0.1:{url.port}", "auth": auth, "tls": {"sni": sni}, "socks5": {"listen": f"127.0.0.1:{socks}"}}


def xray_names(server: dict[str, Any]) -> dict[str, object]:
    """The server's rules, DNS, ways out and sniffing behind a SOCKS5 port, with names of our own."""
    sniffing = next(i["sniffing"] for i in server["inbounds"] if i["protocol"] == "vless")
    port = {"listen": "127.0.0.1", "port": NAMES_SOCKS, "protocol": "socks", "sniffing": sniffing}
    rules = [r for r in server["routing"]["rules"] if r.get("inboundTag") != ["api"]]
    return {
        "log": {"loglevel": "warning"},
        "dns": {**server["dns"], "hosts": {"open.example.net": CONTROL, "closed.example.net": "127.0.0.1"}},
        "inbounds": [port],
        "outbounds": server["outbounds"],
        "routing": {**server["routing"], "rules": rules},
    }


@contextmanager
def client(scheme: str, link: str, work: Path) -> Iterator[int]:
    socks = SOCKS[scheme]
    if scheme == "vless":
        argv = [XRAY, "run", "-config", written(work, scheme, xray_client(link, socks))]
    else:
        argv = [HYSTERIA, "client", "-c", written(work, scheme, hysteria_client(link, socks))]
    with running(scheme, argv, socks, work):
        yield socks


def written(work: Path, name: str, config: object) -> str:
    path = work / f"{name}.json"  # JSON is YAML: hysteria reads it as well
    path.write_text(json.dumps(config), encoding="utf-8")
    return str(path)


@contextmanager
def running(name: str, argv: list[str], socks: int, work: Path) -> Iterator[None]:
    """A client, from the moment its port *socks* answers. Its words: ``<name>.log`` in *work*."""
    log = work / f"{name}.log"
    with log.open("wb") as out:
        proc = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, cwd=work)
    try:
        for _ in range(75):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", socks)) == 0:
                    break
            if proc.poll() is not None:
                break
            time.sleep(0.2)
        else:
            proc.kill()
        if proc.poll() is not None:
            raise SystemExit(f"E2E FAILURE: the {name} client did not start:\n{log.read_text(errors='replace')[-3000:]}")
        yield
    finally:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=10)


# --------------------------------------------------------------------------- #
# The probes
# --------------------------------------------------------------------------- #
def ask(url: str, *, socks: int | None = None, h2: bool = False, host: str | None = None) -> str:
    """The HTTP status of *url*, "000" without an answer."""
    argv = ["env", "-i", "/usr/bin/curl", "-sk", "-m", "6", "-o", "/dev/null", "-w", "%{http_code}"]
    if h2:
        argv.append("--http2-prior-knowledge")
    if host is not None:
        argv += ["-H", f"Host: {host}"]
    if socks is not None:
        argv += ["--socks5-hostname", f"127.0.0.1:{socks}"]
    return subprocess.run([*argv, url], capture_output=True, text=True, check=False).stdout.strip() or NONE


def ask_udp(hosts: list[str], socks: int) -> list[str]:
    """A datagram to each of *hosts* in turn, all in one association with the SOCKS5 port (RFC 1928,
    UDP ASSOCIATE): those that answered."""
    answered = []
    with socket.create_connection(("127.0.0.1", socks), timeout=5) as tcp:
        tcp.sendall(b"\x05\x01\x00")
        assert tcp.recv(2) == b"\x05\x00"
        tcp.sendall(b"\x05\x03\x00\x01" + bytes(6))
        reply = tcp.recv(10)
        assert reply[:2] == b"\x05\x00", reply
        relay = ("127.0.0.1", struct.unpack("!H", reply[8:10])[0])
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            for number, host in enumerate(hosts):
                word = WORD + b"-%d" % number
                if any(udp_came_back(udp, relay, host, word) for _ in range(3)):
                    answered.append(host)
    return answered


def udp_came_back(udp: socket.socket, relay: tuple[str, int], host: str, word: bytes) -> bool:
    udp.sendto(b"\x00\x00\x00\x01" + socket.inet_aton(host) + struct.pack("!H", PORT) + word, relay)
    deadline = time.monotonic() + 1
    while (left := deadline - time.monotonic()) > 0:
        udp.settimeout(left)
        try:
            if udp.recv(2048).endswith(word):  # a late answer to an earlier probe is not this one's
                return True
        except TimeoutError:
            break
    return False


def loopback_ports() -> dict[int, tuple[str, bool]]:
    """Every TCP port of 127.0.0.1 that answers an HTTP request made here: port → how to ask it."""
    listening = subprocess.run(["ss", "-Hltn"], capture_output=True, text=True, check=True).stdout
    ports = sorted({int(m) for m in re.findall(r"\s127\.0\.0\.1:(\d+)\s", listening)})
    found: dict[int, tuple[str, bool]] = {}
    for port in ports:
        if port in {*SOCKS.values(), NAMES_SOCKS}:
            continue
        for scheme, h2 in (("http", False), ("http", True), ("https", False)):
            if ask(f"{scheme}://127.0.0.1:{port}/", h2=h2) != NONE:
                found[port] = (scheme, h2)
                break
    return found


@contextmanager
def on_loopback(*addresses: str) -> Iterator[None]:
    for address in addresses:
        subprocess.run(["ip", "address", "add", f"{address}/32", "dev", "lo"], check=True)
    try:
        yield
    finally:
        for address in addresses:
            subprocess.run(["ip", "address", "del", f"{address}/32", "dev", "lo"], check=False)


def main() -> int:
    links = list(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")).values())
    by_scheme = {link.partition("://")[0]: link for link in links}
    assert set(by_scheme) == set(SOCKS), f"one VLESS and one Hysteria2 link, got {sorted(by_scheme)}"
    bad: list[str] = []
    with on_loopback(CONTROL, PRIVATE):
        serve_probe()
        hosts = ["127.0.0.1", "0.0.0.0", PRIVATE, "localhost", *filter(None, os.environ.get("E2E_LOOPBACK_NAMES", "").split())]  # noqa: S104 — addresses to ask
        for host in (CONTROL, *hosts):
            assert ask(f"http://{host}:{PORT}/") == "200", f"the probe server does not answer on {host} from the host itself"
        ports = loopback_ports()
        server = json.loads(Path(XRAY_CONFIG).read_text(encoding="utf-8"))
        own = {int(i["port"]) for i in server["inbounds"] if i.get("listen") == "127.0.0.1"}
        assert own and own <= set(ports), f"loopback ports of Xray {sorted(own)}, answering here {sorted(ports)}"
        print(f"services on 127.0.0.1 that answer from the host itself: {len(ports)}", flush=True)

        with tempfile.TemporaryDirectory() as tmp:
            for scheme, link in by_scheme.items():
                with client(scheme, link, Path(tmp)) as socks:
                    # The control first, with time for the first handshake; and again at the end: a
                    # client that broke on the way would make every «no answer» between them worthless.
                    deadline = time.monotonic() + 30
                    while ask(f"http://{CONTROL}:{PORT}/", socks=socks) != "200":
                        if time.monotonic() > deadline:
                            log = (Path(tmp) / f"{scheme}.log").read_text(errors="replace")[-3000:]
                            raise SystemExit(f"E2E FAILURE: {scheme}: the control does not answer through the client:\n{log}")
                        time.sleep(1)
                    if not ask_udp([CONTROL], socks):
                        raise SystemExit(f"E2E FAILURE: {scheme}: the control does not answer over UDP")
                    for host in hosts:
                        if (got := ask(f"http://{host}:{PORT}/", socks=socks)) != NONE:
                            bad.append(f"{scheme}: {host} over TCP answered {got}")
                    for host in hosts[:3]:
                        if ask_udp([host], socks):
                            bad.append(f"{scheme}: {host} over UDP answered")
                    if (udp := ask_udp([CONTROL, *hosts[:3], CONTROL], socks)) != [CONTROL, CONTROL]:
                        bad.append(f"{scheme}: in one UDP association answered {udp}")
                    for port, (web, h2) in ports.items():
                        for host in hosts[:2]:
                            if (got := ask(f"{web}://{host}:{port}/", socks=socks, h2=h2)) != NONE:
                                bad.append(f"{scheme}: a service of the server's own answered {got} on {host}")
                    assert ask(f"http://{CONTROL}:{PORT}/", socks=socks) == "200", f"{scheme}: the control answers no more"
                    print(f"{scheme}: the control answers over TCP and UDP, {len(hosts)} closed hosts and "
                          f"{len(ports)} loopback services do not" if not any(b.startswith(scheme) for b in bad)
                          else f"{scheme}: NOT closed", flush=True)
            names = [XRAY, "run", "-config", written(Path(tmp), "names", xray_names(server))]
            with running("names", names, NAMES_SOCKS, Path(tmp)):
                if (got := ask(f"http://open.example.net:{PORT}/", socks=NAMES_SOCKS)) != "200":
                    raise SystemExit(f"E2E FAILURE: names: the control answered {got}")
                for host in ("closed.example.net", "open.example.net"):
                    if (got := ask(f"http://closed.example.net:{PORT}/", socks=NAMES_SOCKS, host=host)) != NONE:
                        bad.append(f"names: a name of a closed address answered {got} with Host: {host}")
                print("names: the address decides, not the host a request names" if not any(b.startswith("names") for b in bad)
                      else "names: NOT closed", flush=True)
    if bad:
        raise SystemExit("E2E FAILURE: a client reaches the server itself:\n  " + "\n  ".join(bad))
    return 0


if __name__ == "__main__":
    sys.exit(main())
