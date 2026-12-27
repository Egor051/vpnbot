"""A fake apt world for scripts/vpn-pkg-update: stubs driven by files in $SD (docs/packages.md).

Every stub logs its argv to $CALLS. What it answers comes from a file next to the stub dir:

  apt-update / apt-update-rc     `apt-get update`'s output and exit code
  apt-sim / apt-sim-rc           the simulated upgrade (`apt-get -s …`)
  apt-run / apt-run-rc           the real install / upgrade (streamed); apt-run-touch: paths under
                                 the fake root it creates (a .dpkg-dist, /var/run/reboot-required …)
  fix-sim                        `apt-get -s -f install`: while it is there, every other simulation says
                                 «Unmet dependencies» (exit 100) and the real `-f install` (fix-argv,
                                 fix-rc) takes it away
  apt-ties                       «a b»: a needs the new b — what the pinned simulation keeps back and
                                 what `install --only-upgrade a` brings along (apt-sim.py)
  held                           `apt-mark showhold`
  uu-config                      `apt-config shell UU …` (e.g. UU='1')
  dpkg-audit                     `dpkg --audit`
  uname / dkms / no-dkms         the running kernel, `dkms status`, dkms missing (127)
  needrestart                    `needrestart -b -r l`
  failed / system-state          `systemctl --failed`, `systemctl is-system-running`
  pkg-unit                       `systemctl is-active vpn-pkg-update.service`
  restart-fail                   units whose `systemctl restart` fails (one per line)
  systemd-run-rc                 systemd-run's exit code
  journal                        `journalctl -u vpn-pkg-update.service`
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

UPDATE_OK = """Hit:1 http://archive.ubuntu.com/ubuntu jammy InRelease
Get:2 http://security.ubuntu.com/ubuntu jammy-security InRelease [129 kB]
Reading package lists...
"""

# The main server's real case: packagecloud's speedtest-cli source answers 403.
UPDATE_BROKEN = """Hit:1 http://archive.ubuntu.com/ubuntu jammy InRelease
Get:2 http://security.ubuntu.com/ubuntu jammy-security InRelease [129 kB]
Err:3 https://packagecloud.io/ookla/speedtest-cli/ubuntu jammy InRelease
  403  Forbidden [IP: 198.51.100.7 443]
Reading package lists...
E: Failed to fetch https://packagecloud.io/ookla/speedtest-cli/ubuntu/dists/jammy/InRelease  403  Forbidden [IP: 198.51.100.7 443]
E: The repository 'https://packagecloud.io/ookla/speedtest-cli/ubuntu jammy InRelease' is no longer signed.
"""

UPDATE_GPG = """Hit:1 http://archive.ubuntu.com/ubuntu jammy InRelease
Get:4 https://download.example.org/apt stable InRelease [3,456 B]
W: GPG error: https://download.example.org/apt stable InRelease: The following signatures couldn't be verified because the public key is not available: NO_PUBKEY 0123456789ABCDEF
E: The repository 'https://download.example.org/apt stable InRelease' is not signed.
"""

UPDATE_NOTHING = """Err:1 http://archive.ubuntu.com/ubuntu jammy InRelease
  Temporary failure resolving 'archive.ubuntu.com'
W: Failed to fetch http://archive.ubuntu.com/ubuntu/dists/jammy/InRelease  Temporary failure resolving 'archive.ubuntu.com'
W: Some index files failed to download. They have been ignored, or old ones used instead.
"""

SIMULATION = """NOTE: This is only a simulation!
      apt-get needs root privileges for real execution.
Reading package lists...
Building dependency tree...
Calculating upgrade...
The following packages have been kept back:
  linux-generic-hwe-22.04
The following NEW packages will be installed:
  linux-image-5.15.0-131-generic
The following packages will be upgraded:
  curl libc-bin libc6 linux-image-generic openssl
Inst libc6 [2.35-0ubuntu3.6] (2.35-0ubuntu3.7 Ubuntu:22.04/jammy-updates, Ubuntu:22.04/jammy-security [amd64]) []
Inst libc-bin [2.35-0ubuntu3.6] (2.35-0ubuntu3.7 Ubuntu:22.04/jammy-updates, Ubuntu:22.04/jammy-security [amd64])
Inst openssl [3.0.2-0ubuntu1.15] (3.0.2-0ubuntu1.18 Ubuntu:22.04/jammy-security [amd64])
Inst curl [7.81.0-1ubuntu1.16] (7.81.0-1ubuntu1.18 Ubuntu:22.04/jammy-updates [amd64])
Inst linux-image-5.15.0-131-generic (5.15.0-131.141 Ubuntu:22.04/jammy-updates, Ubuntu:22.04/jammy-security [amd64])
Inst linux-image-generic [5.15.0.130.128] (5.15.0.131.129 Ubuntu:22.04/jammy-updates, Ubuntu:22.04/jammy-security [amd64])
Conf libc6 (2.35-0ubuntu3.7 Ubuntu:22.04/jammy-updates, Ubuntu:22.04/jammy-security [amd64])
Conf openssl (3.0.2-0ubuntu1.18 Ubuntu:22.04/jammy-security [amd64])
"""

SIMULATION_OTHER_ONLY = """Reading package lists...
Inst curl [7.81.0-1ubuntu1.16] (7.81.0-1ubuntu1.18 Ubuntu:22.04/jammy-updates [amd64])
"""

SIMULATION_NONE = """Reading package lists...
Building dependency tree...
Calculating upgrade...
0 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.
"""

RUN_OUTPUT = """Reading package lists...
Unpacking libc6:amd64 (2.35-0ubuntu3.7) over (2.35-0ubuntu3.6) ...
Setting up libc6:amd64 (2.35-0ubuntu3.7) ...
Setting up libc-bin (2.35-0ubuntu3.7) ...
Setting up openssl (3.0.2-0ubuntu1.18) ...

Configuration file '/etc/ssl/openssl.cnf'
 ==> Modified (by you or by a script) since installation.
 ==> Package distributor has shipped an updated version.
 ==> Keeping old config file as default.
Setting up linux-image-5.15.0-131-generic (5.15.0-131.141) ...
Setting up linux-image-generic (5.15.0.131.129) ...
"""

NEEDRESTART = """NEEDRESTART-VER: 3.5
NEEDRESTART-KCUR: 5.15.0-130-generic
NEEDRESTART-KEXP: 5.15.0-131-generic
NEEDRESTART-KSTA: 3
NEEDRESTART-SVC: xray.service
NEEDRESTART-SVC: vpn-bot.service
NEEDRESTART-SVC: dbus.service
NEEDRESTART-SVC: systemd-logind.service
"""

# What apt 2.8 of Ubuntu 24.04 says of dependencies that do not fit (tried).
FIX_INSTALL = """Reading package lists...
Correcting dependencies... Done
The following NEW packages will be installed:
  libcurl4
0 upgraded, 1 newly installed, 0 to remove and 0 not upgraded.
Inst libcurl4 (7.81.0-1ubuntu1.18 Ubuntu:22.04/jammy-updates [amd64])
Conf libcurl4 (7.81.0-1ubuntu1.18 Ubuntu:22.04/jammy-updates [amd64])
"""
FIX_REMOVE = """Reading package lists...
Correcting dependencies... Done
The following packages will be REMOVED:
  needs-third thirdparty
0 upgraded, 0 newly installed, 2 to remove and 0 not upgraded.
Remv needs-third [2.0-1] [thirdparty:amd64 ]
Remv thirdparty [1.0]
"""
FIX_NO_WAY = """Correcting dependencies... failed.
The following packages have unmet dependencies:
 thirdparty : Depends: nobody-has-this (>= 9) but it is not installable
E: Error, pkgProblemResolver::Resolve generated breaks, this may be caused by held packages.
E: Unable to correct dependencies
"""

UU_LOG = """2026-12-17 06:12:01,100 INFO Starting unattended upgrades script
2026-12-17 06:12:05,200 INFO No packages found that can be upgraded unattended and no pending auto-removals
2026-12-18 06:31:12,532 INFO Starting unattended upgrades script
2026-12-18 06:31:20,532 INFO Packages that will be upgraded: libssl3 openssl
2026-12-18 06:32:02,001 INFO All upgrades installed
"""

DKMS_OLD_ONLY = "amneziawg/1.0.20241112, 5.15.0-130-generic, x86_64: installed\n"
DKMS_BOTH = DKMS_OLD_ONLY + "amneziawg/1.0.20241112, 5.15.0-131-generic, x86_64: installed\n"

# apt's solver, as far as the engine asks it: the packages pinned in the preferences file, and
# whatever needs one of them, are kept back; `install --only-upgrade` brings what is needed.
APT_SIM = r'''
import os, re, sys
sd, args = os.environ["SD"], sys.argv[1:]
read = lambda n: open(os.path.join(sd, n), encoding="utf-8").read() if os.path.exists(os.path.join(sd, n)) else ""
insts = {l.split()[1]: l for l in read("apt-sim").splitlines() if l.startswith("Inst ")}
ties = [l.split() for l in read("apt-ties").splitlines() if l.strip()]
pins = next((a.split("=", 1)[1] for a in args if a.startswith("Dir::Etc::Preferences=")), "")
if "install" in args:
    want = {a for a in args[args.index("install") + 1:] if not a.startswith("-")}
    while new := {b for a, b in ties if a in want} - want:
        want |= new
    print("\n".join(l for n, l in insts.items() if n in want))
else:
    out = {n for r in re.findall(r"^Package: (.*)$", open(pins, encoding="utf-8").read(), re.M) for n in r.split()}
    while new := {a for a, b in ties if b in out} - out:
        out |= new
    needed = {b for a, b in ties}
    # a new package (no «[old]») comes only when something that is installed needs it
    keep = [n for n, l in insts.items() if n not in out and ("[" in l.split("(")[0] or n not in needed
            or any(b == n and a not in out for a, b in ties))]
    print("\n".join(insts[n] for n in keep))
'''

STUBS: dict[str, str] = {
    "apt-get": r'''
case " $* " in
  *" update "*) cat "$SD/apt-update" 2>/dev/null; exit "$(cat "$SD/apt-update-rc" 2>/dev/null || echo 0)" ;;
  *" -s -o "*" -f install "*) cat "$SD/fix-sim" 2>/dev/null; grep -q "^E: " "$SD/fix-sim" 2>/dev/null && exit 100; exit 0 ;;
  *" -f install "*)
    printf '%s\n' "$*" >> "$SD/fix-argv"
    if grep -q "^Remv " "$SD/fix-sim" && [[ " $* " == *" --no-remove "* ]]; then echo "E: Packages need to be removed but remove is disabled."; exit 100; fi
    [[ -f "$SD/fix-rc" ]] && exit "$(cat "$SD/fix-rc")"
    rm -f "$SD/fix-sim"; exit 0 ;;
esac
if [[ -f "$SD/fix-sim" && " $* " == *" -s "* ]]; then
  echo "You might want to run 'apt --fix-broken install' to correct these."
  echo "E: Unmet dependencies. Try 'apt --fix-broken install' with no packages (or specify a solution)."; exit 100
fi
case " $* " in
  *" -s "*Dir::Etc::Preferences=*|*" -s "*" install "*) exec "${PY:-python3}" -I "$SD/apt-sim.py" "$@" ;;
  *" -s "*) cat "$SD/apt-sim" 2>/dev/null; exit "$(cat "$SD/apt-sim-rc" 2>/dev/null || echo 0)" ;;
esac
printf '%s\n' "$*" > "$SD/apt-run-argv"
printf '%s|%s|%s\n' "${DEBIAN_FRONTEND:-}" "${NEEDRESTART_SUSPEND:-}" "${UCF_FORCE_CONFFOLD:-}" > "$SD/apt-run-env"
cat "$SD/apt-run" 2>/dev/null
if [[ -f "$SD/apt-run-touch" ]]; then
  while IFS= read -r p; do [[ -n "$p" ]] && mkdir -p "$(dirname "$ROOTFS$p")" && printf '%s\n' "${p##*/}" > "$ROOTFS$p"; done < "$SD/apt-run-touch"
fi
exit "$(cat "$SD/apt-run-rc" 2>/dev/null || echo 0)"
''',
    "apt-mark": 'cat "$SD/held" 2>/dev/null || true\n',
    "apt-config": 'cat "$SD/uu-config" 2>/dev/null || echo "UU=\'0\'"\n',
    "dpkg": 'if [[ "$1" == -S ]]; then cat "$SD/dpkg-search" 2>/dev/null; exit 0; fi\ncat "$SD/dpkg-audit" 2>/dev/null || true\n',
    "uname": 'cat "$SD/uname" 2>/dev/null || echo 5.15.0-130-generic\n',
    "dkms": '[[ -f "$SD/no-dkms" ]] && exit 127\ncat "$SD/dkms" 2>/dev/null || true\n',
    "needrestart": 'cat "$SD/needrestart" 2>/dev/null || true\n',
    "systemctl": r'''
case "$*" in
  "--failed"*) cat "$SD/failed" 2>/dev/null || true ;;
  "is-system-running") cat "$SD/system-state" 2>/dev/null || echo running ;;
  "is-active vpn-pkg-update.service") cat "$SD/pkg-unit" 2>/dev/null || echo inactive ;;
  "restart "*) grep -qx "$2" "$SD/restart-fail" 2>/dev/null && exit 1; exit 0 ;;
  *) : ;;
esac
''',
    "journalctl": 'cat "$SD/journal" 2>/dev/null || true\n',
    "systemd-run": 'exit "$(cat "$SD/systemd-run-rc" 2>/dev/null || echo 0)"\n',
}


def install(stub: Callable[[str, str], None]) -> None:
    for name, body in STUBS.items():
        stub(name, body)


def world(sd: Path, root: Path, *, update: str = UPDATE_OK, sim: str = SIMULATION, run: str = RUN_OUTPUT,
          kernels: tuple[str, ...] = ("5.15.0-130-generic",)) -> None:
    """The default answers: a healthy Ubuntu host with security updates and a new kernel."""
    (sd / "apt-update").write_text(update, encoding="utf-8")
    (sd / "apt-sim").write_text(sim, encoding="utf-8")
    (sd / "apt-run").write_text(run, encoding="utf-8")
    (sd / "apt-sim.py").write_text(APT_SIM, encoding="utf-8")
    boot = root / "boot"
    boot.mkdir(parents=True, exist_ok=True)
    for k in kernels:
        (boot / f"vmlinuz-{k}").write_text("", encoding="utf-8")
    for d in ("etc/ssl", "var/lib/dpkg", "var/run", "proc"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "var/lib/dpkg/lock-frontend").write_text("", encoding="utf-8")
    (root / "var/lib/dpkg/lock").write_text("", encoding="utf-8")


@contextmanager
def dpkg_locked(root: Path) -> Iterator[None]:
    """dpkg's lock held by THIS process (a POSIX record lock, as dpkg takes it)."""
    path = root / "var/lib/dpkg/lock-frontend"
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        fcntl.lockf(fd, fcntl.LOCK_UN)
        os.close(fd)
