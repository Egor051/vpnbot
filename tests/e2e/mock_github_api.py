"""GitHub's API as deploy/ci-verdict.py asks it, for tests/e2e/run_rollback_drill_e2e.sh. Not a test module.

  python3 mock_github_api.py pki DIR              a test CA in the system's store and the pair of
                                                  api.github.com it signed (as root, on the CI VM)
  python3 mock_github_api.py serve DIR IP         https://api.github.com on IP:443, until killed
  python3 mock_github_api.py say DIR SHA STATUS [CONCLUSION]
                                                  what it answers about SHA from now on

A server has no knob for the address of GitHub's API, and this adds none: the CI VM's /etc/hosts
sends the name here, and its own store trusts the certificate. Every request is a line of DIR/asked.
"""

from __future__ import annotations

import json
import ssl
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

NAME = "api.github.com"
REPO = "Egor051/vpnbot"
RUN = 4242
RUNS = f"/repos/{REPO}/actions/workflows/ci.yml/runs"
CA = Path("/usr/local/share/ca-certificates/vpnbot-drill-ca.crt")


def run(*argv: str) -> None:
    subprocess.run(argv, check=True, capture_output=True)


def pki(work: Path) -> None:
    ca_key, ca_crt, key, csr, crt = (work / name for name in ("ca.key", "ca.crt", "leaf.key", "leaf.csr", "leaf.crt"))
    curve = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes")
    run("openssl", "req", "-x509", *curve, "-keyout", str(ca_key), "-out", str(ca_crt), "-days", "2", "-subj", "/CN=vpnbot drill CA",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    run("openssl", "req", *curve, "-keyout", str(key), "-out", str(csr), "-subj", f"/CN={NAME}")
    ext = work / "ext.cnf"
    ext.write_text(f"subjectAltName=DNS:{NAME}\nextendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE\n"
                   "authorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n", encoding="utf-8")
    run("openssl", "x509", "-req", "-in", str(csr), "-CA", str(ca_crt), "-CAkey", str(ca_key), "-CAcreateserial",
        "-out", str(crt), "-days", "2", "-extfile", str(ext))


def say(work: Path, sha: str, status: str, conclusion: str | None) -> None:
    answer = {"total_count": 1, "workflow_runs": [{
        "id": RUN, "run_number": 7, "head_sha": sha, "head_branch": "main", "event": "push", "status": status,
        "conclusion": conclusion, "head_repository": {"full_name": REPO},
    }]}
    (work / "runs.json").write_text(json.dumps(answer), encoding="utf-8")


def serve(work: Path, address: str) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            with (work / "asked").open("a", encoding="utf-8") as log:
                log.write(self.path + "\n")
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            known = json.loads((work / "runs.json").read_text(encoding="utf-8"))
            asked = {"event": ["push"], "branch": ["main"], "head_sha": [known["workflow_runs"][0]["head_sha"]], "per_page": ["5"]}
            found = url.path == RUNS and self.headers["Host"] == NAME
            body = json.dumps(known if query == asked else {"total_count": 0, "workflow_runs": []}).encode() if found else b"{}"
            self.send_response(200 if found else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:
            return

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(work / "leaf.crt", work / "leaf.key")
    server = ThreadingHTTPServer((address, 443), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["pki", where]:
            pki(Path(where))
            CA.write_bytes((Path(where) / "ca.crt").read_bytes())
            run("update-ca-certificates")
        case ["serve", where, ip]:
            serve(Path(where), ip)
        case ["say", where, commit, state]:
            say(Path(where), commit, state, None)
        case ["say", where, commit, state, ended]:
            say(Path(where), commit, state, ended)
        case _:
            raise SystemExit(__doc__)
