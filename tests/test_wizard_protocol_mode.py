"""The wizard's «protocol» mode (scripts/wizard/vpn-bot-wizard-protocol) end to end on a fake host.

The launcher runs the mode helper through the contract (plan → apply → verify →
rollback); the mode helper calls the REAL scripts/vpn-bot-protocol-install (a wrapper in
the stub directory), which drives the stubs of tests/install_fakes.py on the same root.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from install_fakes import DOMAIN, HELPER, ROOT, InstallHost

pytestmark = [pytest.mark.timeout(240)]

LAUNCHER = ROOT / "scripts" / "wizard" / "vpn-bot-wizard"
WIZARD_STATE = ("/var/lib/vpn-bot-wizard", "/var/log/vpn-bot-wizard")


class WizardHost(InstallHost):
    def wizard(self, run_id: int, phase: str, **params: str) -> subprocess.CompletedProcess[str]:
        args = [sys.executable, "-I", str(LAUNCHER), "run", "--mode", "protocol", "--run", str(run_id), "--phase", phase]
        for key, value in {"proto": "xray", **params}.items():
            args += ["--param", f"{key}={value}"]
        env = self.base_env(VPN_BOT_WIZARD_SELFTEST="1", VPN_BOT_WIZARD_ROOT=str(self.root),
                            VPN_BOT_WIZARD_SELFTEST_BIN=str(self.bin))
        return subprocess.run(args, capture_output=True, text=True, env=env, timeout=220, check=False)

    def events(self, run_id: int) -> list[dict[str, Any]]:
        path = self.file(f"/var/lib/vpn-bot-wizard/{run_id}.status")
        return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()] if path.exists() else []

    def outcome(self, run_id: int) -> str:
        done = [e for e in self.events(run_id) if e["event"] == "finished"]
        assert done, self.events(run_id)
        return str(done[-1]["outcome"])


@pytest.fixture
def host(tmp_path: Path) -> WizardHost:
    return WizardHost(tmp_path)


def _install_helper() -> ModuleType:
    """scripts/vpn-bot-protocol-install as a module: its PROTO_STEPS is the order apply runs in."""
    loader = importlib.machinery.SourceFileLoader("vpn_bot_protocol_install_steps", str(HELPER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def test_plan_then_execute_installs_verifies_and_restarts_the_bot(host: WizardHost) -> None:
    assert host.wizard(1, "plan").returncode == 0
    assert host.outcome(1) == "planned"
    plan = next(e for e in host.events(1) if e["event"] == "plan")
    assert not plan.get("noop")
    assert "+ package nginx" in plan["text"] and f"XRAY_SNI: (unset) → {DOMAIN}" in plan["text"]
    assert "privateKey" not in plan["text"]
    assert not host.file("/usr/local/bin/xray").exists(), "the plan changes nothing"
    steps = [e for e in host.events(1) if e["event"] == "steps"]
    assert steps and set(steps[-1]["steps"].values()) == {"wait"}

    # An earlier removal broke off: after an install there is nothing of it to bring back.
    pending = host.file("/var/backups/vpn-bot/uninstall/xray.pending")
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text("{}", encoding="utf-8")
    proc = host.wizard(1, "execute")
    assert proc.returncode == 0, proc.stderr
    assert host.outcome(1) == "succeeded" and not pending.exists()
    events = host.events(1)
    last_steps = [e for e in events if e["event"] == "steps"][-1]["steps"]
    assert last_steps["xray_config"] == "ok" and last_steps["marker"] == "skip"
    items = [e for e in events if e["event"] == "item"]
    assert items and all(i["level"] == "green" for i in items)
    assert any(c.startswith("systemctl try-restart --no-block vpn-bot.service") for c in host.calls())
    journal = json.loads(host.file("/var/lib/vpn-bot-protocol-install/xray.journal.json").read_text())
    assert journal["state"] == "committed"


def test_a_failed_verify_is_rolled_back_by_the_runner(host: WizardHost) -> None:
    before = host.snapshot(skip=WIZARD_STATE)
    assert host.wizard(2, "plan").returncode == 0
    host.fail("openssl")
    host.wizard(2, "execute")
    assert host.outcome(2) == "rolled_back"
    after = host.snapshot(skip=(*WIZARD_STATE, "/etc/vpn-bot/tls"))
    assert after["files"] == {k: v for k, v in before["files"].items() if not k.startswith("/etc/vpn-bot/tls")}
    assert after["packages"] == before["packages"] and after["units"] == before["units"]
    assert not any("try-restart" in c for c in host.calls()), "no restart of the bot for a rolled-back install"


def test_a_plan_without_a_certificate_fails_with_the_reason(host: WizardHost) -> None:
    host.cert(adopted=False)
    host.wizard(3, "plan")
    assert host.outcome(3) == "failed"
    plan = next(e for e in host.events(3) if e["event"] == "plan")
    assert "no certificate" in plan["text"]


def test_an_installed_protocol_is_a_noop_plan(host: WizardHost) -> None:
    assert host.install()[0] == 0
    assert host.wizard(4, "plan").returncode == 0
    plan = next(e for e in host.events(4) if e["event"] == "plan")
    assert plan["noop"] is True


def test_the_host_changing_between_plan_and_apply_installs_nothing(host: WizardHost) -> None:
    assert host.wizard(5, "plan").returncode == 0
    host.file("/usr/local/bin/xray").write_text("someone else's xray")
    host.wizard(5, "execute")
    assert host.outcome(5) in ("failed", "rolled_back")
    result = [e for e in host.events(5) if e["event"] == "result"]
    assert any("changed since the plan" in r["text"] for r in result)
    assert not host.file("/usr/local/etc/xray/config.json").exists()


@pytest.mark.parametrize("proto", ["hysteria2", "socks5"])
def test_hysteria2_and_socks5_runs_through_the_wizard(host: WizardHost, proto: str) -> None:
    assert host.wizard(6, "plan", proto=proto).returncode == 0
    assert host.outcome(6) == "planned"
    proc = host.wizard(6, "execute", proto=proto)
    assert proc.returncode == 0, proc.stderr
    assert host.outcome(6) == "succeeded"
    steps = [e for e in host.events(6) if e["event"] == "steps"][-1]["steps"]
    from install_fakes import HELPER  # noqa: F401 — the steps come from the helper's PROTO_STEPS
    assert set(steps.values()) <= {"ok", "skip"} and "fail" not in steps.values()
    assert any(c.startswith("systemctl try-restart --no-block vpn-bot.service") for c in host.calls())


@pytest.mark.parametrize("proto", ["xray", "hysteria2", "socks5"])
def test_the_bot_lists_the_steps_in_the_helpers_order(host: WizardHost, proto: str) -> None:
    """The status file's JSON has its keys sorted (Status.emit): every `steps` event carries
    `order` — vpn-bot-protocol-install's PROTO_STEPS, the order apply runs them in — and the
    bot's progress message lists the steps in it, not A→Z."""
    from bot.wizard_views import helper_steps_view
    from services.wizard import parse_status

    sequence = list(_install_helper().PROTO_STEPS[proto])
    assert sequence != sorted(sequence), "a sequence already in A→Z order would prove nothing"
    assert host.wizard(7, "plan", proto=proto).returncode == 0
    proc = host.wizard(7, "execute", proto=proto)
    assert proc.returncode == 0, proc.stderr
    assert host.outcome(7) == "succeeded"
    steps = [e for e in host.events(7) if e["event"] == "steps"]
    assert len(steps) > 2 and all(e.get("order") == sequence for e in steps)
    assert list(steps[-1]["steps"]) == sorted(sequence), "the file's own key order is A→Z"
    status = host.file("/var/lib/vpn-bot-wizard/7.status").read_text(encoding="utf-8")
    assert [step.key for step in helper_steps_view(parse_status(status))] == sequence


_STREAM_DRIVER = """\
import importlib.machinery, importlib.util, json, sys, time
from types import SimpleNamespace
loader = importlib.machinery.SourceFileLoader("vpn_bot_wizard_protocol", sys.argv[1])
spec = importlib.util.spec_from_loader(loader.name, loader)
mod = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = mod
loader.exec_module(mod)
ctx = SimpleNamespace(log=SimpleNamespace(write=lambda text: None))
seen = []
started = time.monotonic()
rc, objects, text = mod.stream(ctx, ["vpn-bot-protocol-install", sys.argv[2]], int(sys.argv[3]), on_line=seen.append)
print(json.dumps({"rc": rc, "objects": objects, "text": text, "seen": len(seen),
                  "elapsed": time.monotonic() - started}))
"""


def _stream(tmp_path: Path, body: str, verb: str, timeout: int) -> dict[str, Any]:
    import os

    stubs = tmp_path / "bin"
    stubs.mkdir(exist_ok=True)
    stub = stubs / "vpn-bot-protocol-install"
    stub.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    stub.chmod(0o755)
    driver = tmp_path / "driver.py"
    driver.write_text(_STREAM_DRIVER, encoding="utf-8")
    env = {**os.environ, "VPN_BOT_WIZARD_SELFTEST": "1", "VPN_BOT_WIZARD_ROOT": str(tmp_path / "root"),
           "VPN_BOT_WIZARD_SELFTEST_BIN": str(stubs), "PATH": f"{stubs}:{os.environ['PATH']}"}
    proc = subprocess.run([sys.executable, "-I", str(driver), str(ROOT / "scripts" / "wizard" / "vpn-bot-wizard-protocol"),
                           verb, str(timeout)], capture_output=True, text=True, env=env, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    got: dict[str, Any] = json.loads(proc.stdout.strip().splitlines()[-1])
    return got


def test_a_silent_helper_is_killed_at_its_deadline(tmp_path: Path) -> None:
    """The deadline holds when the helper writes nothing: it was checked only as a line came,
    so a silent hang ran past APPLY_TIMEOUT into the launcher's kill — and the rollback then
    ran beside an install still holding its lock (Z05-007)."""
    import os
    import time

    pidfile = tmp_path / "child.pid"
    got = _stream(tmp_path, f"sleep 30 &\necho $! > {pidfile}\nwait\n", "apply", 2)
    assert got["rc"] == 124 and "timed out after 2s" in got["text"]
    assert got["elapsed"] < 10, got
    child = int(pidfile.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and os.path.exists(f"/proc/{child}"):
        time.sleep(0.05)
    assert not os.path.exists(f"/proc/{child}"), "the helper's group survived the timeout"


def test_the_stream_takes_json_lines_text_and_a_last_line_without_newline(tmp_path: Path) -> None:
    body = ("echo '{\"event\": \"step\", \"key\": \"env\", \"state\": \"ok\"}'\n"
            "echo 'plain text'\n"
            "printf '{\"ok\": true}'\n")
    got = _stream(tmp_path, body, "verify", 20)
    assert got["rc"] == 0 and got["seen"] == 2
    assert got["objects"] == [{"event": "step", "key": "env", "state": "ok"}, {"ok": True}]
    assert got["text"] == "plain text"
