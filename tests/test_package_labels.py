"""The labels of OS packages in the bot (services/package_labels.py, services/packages.py,
bot/packages_plan_views.py, bot/packages_question.py, docs/packages.md).

* The admin's label over a kept check == what the engine itself says with that label.
* The labels: stored, audited, sent to every host with each request, bounded.
* A relay's plan before anything is installed; main last, said while relays wait for 🔴 ones.
* One relay after another: a relay abroad nobody goes through first, the one that carries the
  others last; the queue stops when the traffic no longer passes — across a restart too.
* The question for a neural network carries nothing about the owner.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_admin_wizard_handlers import UID, Callback, FakeTotp, Users, fsm
from test_packages_service import ADMIN, CHECK, STARTED, World, managed, run_status, summary
from test_pkg_update_engine import eng

from bot import packages_plan_views as ppv
from bot import packages_views as pv
from bot.fsm.states import PackagesStates, TotpStates
from bot.handlers import admin_packages, common
from bot.packages_question import MESSAGE_CHARS, message_part, question
from i18n import t, use_locale
from services.errors import InvalidOperation, ServiceError
from services.package_labels import MAX_OWN, Package, consequence, in_scope, labels_word, packages_of, with_own
from services.packages import (
    SCOPES,
    TRACK_KIND,
    TRAFFIC_TRIES,
    RelayRunReport,
    check_packages,
    covers,
    main_packages,
    relay_packages,
    relay_summary,
)
from services.relays import AGENT_PACKAGES_RISK, RelayAgentError
from services.tracked_ops import TrackedOp

pytestmark = pytest.mark.timeout(60)


def row(name: str, old: str = "1.0-1", new: str = "1.0-2", *, used: tuple[str, ...] = (), own: str | None = None, **more: Any) -> dict[str, Any]:
    package = {"name": name, "from": old, "to": new, "security": False, "kernel": False, "archive": "x", **more}
    eng.label(package, used, own)
    return package


ROWS = [row("libc6", security=True), row("nginx", security=True), row("openssl", "3.0.2-1", "3.0.2-2"),
        row("libfoo1", "1.2-1", "2.0-1"), row("curl"), row("vim")]


def labelled(rows: list[dict[str, Any]] | None = None, **over: Any) -> dict[str, Any]:
    """A check of the engine with labels."""
    rows = ROWS if rows is None else rows
    return {**CHECK, "packages": rows, "total": len(rows), "counts": eng.counts(rows), "risks": eng.risk_counts(rows),
            "selected": eng.scope_counts(rows, []), "os": "Ubuntu 22.04.5 LTS",
            "services": [{"unit": "nginx", "package": "nginx-core", "version": "1.18.0-6"},
                         {"unit": "xray", "package": "", "version": "26.3.27"},
                         {"unit": "", "package": "python3.10-minimal", "version": "3.10.12"}], **over}


# ── the label over a check ───────────────────────────────────────────────────
@pytest.mark.parametrize("own", [None, "green", "yellow", "red"])
@pytest.mark.parametrize("before", [None, "green", "red"])
def test_the_admins_label_is_laid_as_the_engine_lays_it(own: str | None, before: str | None) -> None:
    cases = [("libc6", "2.35-1", "2.35-2", ()), ("curl", "7.1-1", "7.1-2", ()), ("curl", "7.1-1", "8.0-1", ()),
             ("libzstd1", "1.4-1", "1.4-2", ("xray", "nginx")), ("libnew3", "", "3.0-1", ()), ("nginx", "1.1-1", "1:1.1-1", ("nginx",))]
    for name, old, new, used in cases:
        kept = row(name, old, new, used=used, own=before)
        fresh = row(name, old, new, used=used, own=own)
        shown = with_own(kept, own)
        assert (shown.risk, list(shown.why), shown.rule) == (fresh["risk"], fresh["why"], fresh.get("rule", fresh["risk"])), name


def test_a_scope_asks_for_what_the_engine_selects() -> None:
    packages = packages_of(ROWS, {})
    for scope in SCOPES:
        assert {p.name for p in packages if in_scope(p, scope, ["vim"])} == set(eng.selected(ROWS, scope, ["vim"])), scope


def test_every_reason_is_said_in_both_languages() -> None:
    codes = (*(code for code, _, _ in eng.RISK_RULES), "own", "epoch", "major", "used", "new", "plain")
    package = Package("x", "1", "2", risk="red", why=codes, used=("xray",))
    with use_locale("en"):
        english = consequence(package)
    with use_locale("ru"):
        russian = consequence(package)
    assert english.count("; ") >= len(codes) - 1 and "xray" in english and "xray" in russian
    assert english != russian and not any(word in russian for word in ("the ", "reboot"))


def test_the_counts_follow_the_labels_at_once() -> None:
    plain = check_packages(labelled(), host="main", relay_id=None)
    assert plain is not None and plain.labelled and plain.risks == {"red": 1, "yellow": 3, "green": 2}
    assert plain.selected == {"all": 6, "nored": 5, "green": 2, "security": 2, "security-nored": 1, "security-green": 0}
    assert plain.security_risks == {"red": 1, "yellow": 1, "green": 0}
    assert [p.name for p in plain.packages][:1] == ["libc6"]
    own = check_packages(labelled(), host="main", relay_id=None, own={"curl": "red", "libfoo1": "green"})
    assert own is not None and own.risks == {"red": 2, "yellow": 3, "green": 1}, "a new major version is never green"
    kept = relay_packages(managed(3, "he3", relay_summary(labelled())))
    assert kept is not None and kept.labelled and kept.risks == plain.risks
    old = relay_packages(managed(3, "he3", summary()))
    assert old is not None and not old.labelled


# ── the admin's labels ───────────────────────────────────────────────────────
async def test_a_label_is_stored_audited_and_goes_to_every_host(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "he3", relay_summary(labelled())), managed(5, "ru5", summary())])
    world.write_check(**labelled())
    world.relays.checks = {3: labelled(checked_at=1766000000)}
    assert await world.svc.set_label(ADMIN, " CURL ", "red") == {"curl": "red"}
    await world.settle()
    assert [c for c in world.relays.calls if c.startswith("check")] == ["check 3 False", "check 5 False"], "no apt there"
    assert world.relays.risks == ["curl:r"] * 2 and 3 in world.relays.recorded
    (entry,) = [r["details"] for r in world.audit.rows if r["action"] == "packages_label_changed"]
    assert entry == {"package": "curl", "before": "rules", "after": "red"}
    main = await world.svc.main()
    assert main is not None and main.risks["red"] == 2
    await world.svc.start_main(ADMIN, "nored")
    await world.svc.check_main(ADMIN)
    assert [s[2]["risk"] for s in world.wizard.starts] == ["curl:r", "curl:r"]
    assert await world.svc.set_label(ADMIN, "curl", None) == {} and labels_word({}) == "-"
    await world.svc.set_label(ADMIN, "curl", None)
    assert len([r for r in world.audit.rows if r["action"] == "packages_label_changed"]) == 2, "nothing changed: nothing written"


async def test_a_label_is_refused(tmp_path: Path) -> None:
    world = World(tmp_path)
    for actor, name, risk, key in ((2, "curl", "red", "access_denied"), (ADMIN, "../x", "red", "packages_label_bad_name"),
                                   (ADMIN, "curl;id", "red", "packages_label_bad_name"), (ADMIN, "curl", "blue", "packages_label_bad")):
        with pytest.raises(ServiceError) as caught:
            await world.svc.set_label(actor, name, risk)
        assert caught.value.key == key
    for i in range(MAX_OWN):
        await world.svc.set_label(ADMIN, f"pkg{i}", "red")
    with pytest.raises(InvalidOperation):
        await world.svc.set_label(ADMIN, "one-more", "red")
    assert len(await world.svc.labels()) == MAX_OWN
    assert eng.parse_own(labels_word(await world.svc.labels())), "the engine takes it whole"


async def test_damaged_labels_are_left_out(tmp_path: Path) -> None:
    world = World(tmp_path)
    for raw in ("", "[]", "{", json.dumps({"curl": "blue", "a b": "red", "vim": "green"})):
        world.meta.values["packages_risk"] = raw
        assert await world.svc.labels() == ({"vim": "green"} if "vim" in raw else {})


# ── the plans ────────────────────────────────────────────────────────────────
PLAN = {"v": 1, "scope": "green", "ok": True, "error": "", "packages": ROWS[4:5], "count": 1, "risks": {"green": 1, "yellow": 0, "red": 0},
        "pulled": ["libextra1"], "left": ["vim"], "because": ["libc6"], "rest": 5, "preflight": [], "checked_at": 1766000000}


async def test_a_relays_plan_says_what_comes_and_what_stays(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "he3", relay_summary(labelled()))])
    world.relays.plans[3] = dict(PLAN)
    plan = await world.svc.plan_relay(ADMIN, 3, "green")
    text = ppv.plan_text(plan, "now")
    assert "he3" in text and "🟢 <b>curl</b> 1.0-1 → 1.0-2" in text
    for part in (t("packages_plan_pulled", names="libextra1"), t("packages_plan_left", names="vim", because="libc6"),
                 t("packages_plan_rest", n=5)):
        assert part in text
    assert ppv.plan_keyboard(plan).inline_keyboard[0][0].callback_data == "pkg:ok:3:green"
    assert not [c for c in world.relays.calls if c.startswith("upgrade")]


async def test_a_plan_that_cannot_start_has_no_button(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "he3", summary())])
    locked = {"key": "dpkg_lock", "level": "red", "text": "the dpkg lock is held"}
    for data in ({**PLAN, "preflight": [locked]}, {**PLAN, "ok": False, "error": "apt-get -s upgrade failed", "count": 0, "packages": []},
                 {**PLAN, "count": 0, "packages": []}):
        world.relays.plans[3] = data
        plan = await world.svc.plan_relay(ADMIN, 3, "green")
        rows = [b.callback_data for r in ppv.plan_keyboard(plan).inline_keyboard for b in r]
        assert rows == ["pkg:h:3", "pkg:menu"], data
        assert ppv.plan_text(plan, "now")


async def test_an_agent_before_the_labels_has_a_plan_only_of_the_old_sets(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "he3", summary())])
    world.relays.plans[3] = RelayAgentError("old", key="relay_agent_outdated", params={"name": "he3"})
    world.relays.checks[3] = CHECK
    plan = await world.svc.plan_relay(ADMIN, 3, "security")
    assert not plan.labelled and plan.count == 2 and [p.name for p in plan.packages] == ["openssl", "linux-image-generic"]
    assert t("packages_plan_unlabelled") in ppv.plan_text(plan, "now")
    with pytest.raises(RelayAgentError):
        await world.svc.plan_relay(ADMIN, 3, "nored")


def test_the_pages_hold_every_package_and_fit_a_message() -> None:
    rows = [row(f"lib{i:03d}-with-a-long-name-{i}", used=("xray", "vpn-bot", "nginx")) for i in range(60)]
    host = check_packages(labelled(rows), host="main", relay_id=None)
    assert host is not None
    pages = ppv.pages(host.packages)
    assert sum(len(p) for p in pages) == 60 and len(pages) > 3
    seen = ""
    for number in range(len(pages)):
        text = pv.host_text(host, "main", page=number)
        assert len(text) < 4096
        seen += text
    assert all(r["name"] in seen for r in rows)
    first = pv.host_keyboard(host, "main", 0).inline_keyboard[0]
    assert [b.callback_data for b in first] == [f"pkg:h:main:{len(pages) - 1}", "pkg:h:main:0", "pkg:h:main:1"]
    assert "lib" in pv.host_text(host, "main", page=99), "a page that is gone: the last one"


# ── the order and the traffic ────────────────────────────────────────────────
def world_of(tmp_path: Path) -> World:
    """he2 carries the others, he3 is abroad, ru1 in Russia."""
    he2, he3, ru1 = (managed(i, name, relay_summary(labelled())) for i, name in ((2, "he2"), (3, "he3"), (4, "ru1")))
    world = World(tmp_path, [replace(ru1, location="internal"), he2, he3])
    world.relays.carrying = {2}
    world.relays.statuses = {i: [run_status("ok", installed=["openssl"])] for i in (2, 3, 4)}
    world.write_check(**labelled())
    return world


def upgraded(world: World) -> list[str]:
    return [c.split()[1] for c in world.relays.calls if c.startswith("upgrade")]


async def test_a_relay_abroad_goes_first_and_main_last(tmp_path: Path) -> None:
    world = world_of(tmp_path)
    order = await world.svc.plan_relays(ADMIN)
    assert [(r.name, carrying) for r, _, carrying in order] == [("he3", False), ("ru1", False), ("he2", True)]
    text = ppv.relays_plan_text(order, "all")
    assert text.index("he3") < text.index("ru1") < text.index("he2") < text.index("<b>main</b>")
    await world.svc.start_relays(ADMIN, [2, 3, 4], "all", chat_id=1, message_id=2)
    await world.settle()
    assert upgraded(world) == ["3", "4", "2"]
    done = [r for r in world.reports if r.kind == "done"]
    assert [r.main_next for r in done] == [False, False, True], "main is offered after the last one"
    markup = pv.report_keyboard(done[-1])
    assert markup is not None and markup.inline_keyboard[0][0].callback_data == "pkg:go:main:all"


@pytest.mark.parametrize(("traffic", "went"), [
    pytest.param([True, False], ["3"], id="broke"),
    pytest.param([True, False, False, True], ["3", "4", "2"], id="only_restarting"),
    pytest.param([False], ["3", "4", "2"], id="did_not_pass_before"),
    pytest.param([None], ["3", "4", "2"], id="cannot_tell"),
])
async def test_the_queue_stops_when_the_traffic_no_longer_passes(tmp_path: Path, traffic: list[bool | None], went: list[str]) -> None:
    world = world_of(tmp_path)
    world.relays.traffic[3] = traffic
    await world.svc.start_relays(ADMIN, [2, 3, 4], "all", chat_id=1, message_id=2)
    await world.settle()
    assert upgraded(world) == went and await world.tracked.all() == []
    stopped = [r for r in world.reports if r.kind == "traffic"]
    assert [(r.relay_id, r.remaining) for r in stopped] == ([(3, 2)] if went == ["3"] else [])
    if stopped:
        assert "he3" in pv.report_text(stopped[0]) and [r["action"] for r in world.audit.rows].count("relay_packages_stopped") == 1


async def test_a_restart_before_the_traffic_was_checked_checks_it(tmp_path: Path) -> None:
    world = world_of(tmp_path)
    world.relays.traffic[3] = [False]
    queue = [{"id": 4, "scope": "all", "actor": ADMIN, "chat_id": 1, "message_id": 2, "repair": False}]
    await world.tracked.put(TrackedOp(kind=TRACK_KIND, target="3", started_at=STARTED, initiator=ADMIN, chat_id=1, message_id=2, data={
        "scope": "all", "name": "he3", "actor": ADMIN, "queue": queue, "reported": True, "passed": True}))
    assert await world.tracked.resume_on_startup() == 1
    await world.settle()
    assert upgraded(world) == [] and [r.kind for r in world.reports] == ["traffic"] and TRAFFIC_TRIES > 1


async def test_the_last_relay_has_nobody_to_stop(tmp_path: Path) -> None:
    world = world_of(tmp_path)
    world.relays.traffic[3] = [True, False]
    await world.svc.start_relays(ADMIN, [3], "all")
    await world.settle()
    assert [r.kind for r in world.reports if r.kind != "progress"] == ["done"], "the relay's own alerts tell of it"


def test_a_wider_set_covers_the_narrower() -> None:
    assert {(a, b) for a in SCOPES for b in SCOPES if covers(a, b)} == {
        *(("all", s) for s in SCOPES), ("nored", "nored"), ("nored", "green"), ("green", "green"), ("security", "security")}


# ── the handlers ─────────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def _private(monkeypatch: pytest.MonkeyPatch) -> None:
    async def ok(*_: Any) -> bool:
        return True

    async def edit(message: Any, text: str, reply_markup: Any = None, **_: Any) -> bool:
        message.edits.append(text)
        message.markup = reply_markup
        return True

    async def answer(callback: Any, text: str | None = None, show_alert: bool | None = None, **_: Any) -> None:
        callback.alerts.append((text, show_alert))

    monkeypatch.setattr(admin_packages, "ensure_private_callback", ok)
    monkeypatch.setattr(admin_packages, "ensure_private_message", ok)
    monkeypatch.setattr(admin_packages, "safe_edit_message_text", edit)
    monkeypatch.setattr(admin_packages, "safe_callback_answer", answer)
    monkeypatch.setattr(common, "safe_edit_message_text", edit)


def env(world: World, *, totp: bool = False, superadmin: bool = True) -> Any:
    world.svc.users = Users(superadmin)  # type: ignore[assignment]
    return SimpleNamespace(packages=world.svc, wizard=world.wizard, totp=FakeTotp(totp), users=Users(superadmin))


def buttons(callback: Any) -> list[str]:
    return [b.callback_data for r in callback.message.markup.inline_keyboard for b in r]


async def test_main_with_red_packages_says_relays_first(tmp_path: Path) -> None:
    world = world_of(tmp_path)
    services = env(world, totp=True)
    state = fsm()
    cb = Callback("pkg:go:main:all")
    await admin_packages.packages_go_main(cb, state, services)
    assert "he3" in cb.message.edits[-1] and buttons(cb)[:2] == ["pkg:all:all", "pkg:now:main:all"]
    assert await state.get_state() is None, "no code is asked for a word about the order"
    await admin_packages.packages_go_main(Callback("pkg:now:main:all"), state, services)
    assert await state.get_state() == TotpStates.gate_code.state
    for scope in ("nored", "green"):
        assert await world.svc.relays_before_main(scope) == [], "no 🔴 package in the set"
    world.relays.relays = [managed(3, "he3", relay_summary(labelled(ROWS[4:])))]
    assert await world.svc.relays_before_main("all") == [], "the relays have theirs"


async def test_a_plan_comes_before_the_code_and_the_old_button_opens_it(tmp_path: Path) -> None:
    world = world_of(tmp_path)
    world.relays.plans[3] = dict(PLAN)
    services = env(world, totp=True)
    for data in ("pkg:go:3:green", "pkg:go:3:all"):
        cb = Callback(data)
        await admin_packages.packages_plan(cb, services)
        assert "curl" in cb.message.edits[-1]
    cb = Callback("pkg:all:all")  # a button of a message sent before the plans
    await admin_packages.packages_plan_relays(cb, services)
    assert buttons(cb) == ["pkg:allok:all", "pkg:menu"] and upgraded(world) == []
    cb = Callback("pkg:rel")
    await admin_packages.packages_relays(cb, services)
    assert buttons(cb) == [*(f"pkg:all:{s}" for s in ("all", "nored", "green", "security")), "pkg:menu"]
    world.relays.plans[3] = ServiceError("ssh", key="relay_ssh_timeout")
    cb = Callback("pkg:go:3:green")
    await admin_packages.packages_plan(cb, services)
    assert cb.message.edits[-1].startswith("❌"), "never «считаю…» for ever"


class Message:
    def __init__(self, text: str = "") -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=UID)
        self.answers: list[str] = []
        self.documents: list[bytes] = []

    async def answer(self, text: str, **_: Any) -> None:
        self.answers.append(text)

    async def answer_document(self, document: Any, **_: Any) -> None:
        self.documents.append(document.data)


async def test_a_label_is_set_behind_the_code(tmp_path: Path) -> None:
    world = world_of(tmp_path)
    services = env(world)
    state = fsm()
    await admin_packages.packages_label_new(Callback("pkg:lab:new"), state, services)
    assert await state.get_state() == PackagesStates.label_name.state
    bad = Message("Curl и ещё")
    await admin_packages.packages_label_name(bad, state, services)  # type: ignore[arg-type]
    assert await state.get_state() == PackagesStates.label_name.state and "❌" not in bad.answers[0]
    typed = Message("curl")
    await admin_packages.packages_label_name(typed, state, services)  # type: ignore[arg-type]
    assert await state.get_state() is None and t("packages_label_rule", icon="🟢") in typed.answers[0]
    cb = Callback("pkg:ls:r:curl")
    await admin_packages.packages_label_set(cb, state, services)
    assert await world.svc.labels() == {"curl": "red"} and "🔴 curl" in cb.message.edits[-1]
    cb = Callback("pkg:l:curl")
    await admin_packages.packages_label(cb, services)
    assert buttons(cb) == ["pkg:ls:r:curl", "pkg:ls:y:curl", "pkg:ls:g:curl", "pkg:ls:0:curl", "pkg:lab"]
    await admin_packages.packages_label_set(Callback("pkg:ls:0:curl"), state, services)
    assert await world.svc.labels() == {}
    gated = env(world, totp=True)
    await admin_packages.packages_label_set(Callback("pkg:ls:g:curl"), state, gated)
    assert await world.svc.labels() == {} and (await state.get_data())["totp_action"] == "packages_settings"
    outsider = env(world, superadmin=False)
    await admin_packages.packages_label_set(Callback("pkg:ls:g:curl"), fsm(), outsider)
    assert await world.svc.labels() == {}
    await world.settle()


def test_the_longest_name_fits_a_button() -> None:
    assert len(f"pkg:ls:r:{'a' * 55}".encode()) == 64


# ── the question for a neural network ────────────────────────────────────────
SECRETS = ("203.0.113.77", "vpn.example.net", "s3cr3t-T0ken-value", "ivan", "he3")


def leaky() -> dict[str, Any]:
    """A check with everything that must not leave: where the engine puts it, and where only a
    damaged file could."""
    rows = [*ROWS, row("libz9", used=("ivan.example.net", "nginx")), {**row("bad"), "name": "x 203.0.113.77"},
            {**row("curl2"), "to": "1.0 vpn.example.net"}]
    data = labelled(rows, sources_broken=[{"source": "https://ivan:s3cr3t-T0ken-value@vpn.example.net/apt", "reason": "401"}],
                    error="https://vpn.example.net 203.0.113.77", held=["libheld1", "vpn.example.net/x"])
    data["services"] = [*data["services"], {"unit": "ivan.example.net", "package": "", "version": ""},
                        {"unit": "openvpn@ivan", "package": "openvpn", "version": "2.5"}]
    data["os"] = "Ubuntu 22.04.5 LTS"
    return data


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_the_question_has_no_trace_of_the_owner(lang: str) -> None:
    host = check_packages(leaky(), host="he3", relay_id=3)
    assert host is not None
    with use_locale(lang):
        text = question(host, "external")
        role = t("packages_ai_role_external")
    assert not [secret for secret in SECRETS if secret in text]
    assert role in text and "Ubuntu 22.04.5 LTS" in text and "- nginx nginx-core 1.18.0-6" in text and "- xray 26.3.27" in text
    assert "🔴 libc6: 1.0-1 → 1.0-2 [security]" in text and "🟢 curl: 1.0-1 → 1.0-2" in text and "libheld1" in text


async def test_the_question_is_a_message_and_a_file(tmp_path: Path) -> None:
    rows = [row(f"lib{i:03d}", used=("nginx",)) for i in range(120)]
    world = World(tmp_path)
    world.write_check(**labelled(rows))
    cb = Callback("pkg:ai:main")
    cb.message = Message()  # type: ignore[assignment]
    await admin_packages.packages_ai(cb, env(world))
    assert len(cb.message.answers) == 1 and len(cb.message.answers[0]) < 4096
    assert t("packages_ai_cut").strip() in cb.message.answers[0]
    (document,) = cb.message.documents
    assert b"lib119" in document and len(document.decode()) > MESSAGE_CHARS
    whole, cut = message_part("short\n")
    assert (whole, cut) == ("short", False)
    world.check.unlink()
    cb = Callback("pkg:ai:main")
    await admin_packages.packages_ai(cb, env(world))
    assert cb.alerts == [(t("packages_ai_empty"), True)]


def test_a_report_names_what_was_left_out() -> None:
    run = {"state": "ok", "installed": ["curl 1"], "left": ["vim"], "because": ["libc6"]}
    text = pv.report_text(RelayRunReport(kind="done", relay_id=3, relay="he3", scope="green", chat_id=1, message_id=2, run=run))
    assert t("packages_plan_left", names="vim", because="libc6") in text and AGENT_PACKAGES_RISK == 19
    assert main_packages({}) is None
