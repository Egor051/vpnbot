"""Tests for the main WARP panel after the split-routing rewire.

The On/Off/Restart buttons now drive the split ROUTES (WarpSplitManager), the
toggle label flips on the route intent (marker), the status lines come from
``status()``, and the Split-list entry moved into «Настройки WARP». These use
mocked aiogram objects + a fake WarpSplitManager — no Telegram, shell or helper.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import bot.handlers.admin_warp as mod
from bot.details import split_details
from bot.handlers.admin_warp import warp_disable, warp_enable, warp_main_text, warp_restart
from bot.keyboards.warp_keyboard import warp_main_keyboard, warp_settings_keyboard
from i18n import t
from services.errors import AccessDenied
from warp.split_manager import SplitStatus
from warp.state import WarpState


def _split_status(intended: str = "on", *, tunnel_up: bool = True, n_list: int = 2,
                  n_table: int | None = 2, in_sync: bool = True) -> SplitStatus:
    return SplitStatus(
        tunnel_up=tunnel_up,
        intended_state=intended,
        n_list=n_list,
        n_table=n_table,
        in_sync=in_sync,
    )


def _buttons(markup: object) -> list[tuple[str, str | None]]:
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


# ── keyboard: toggle flip + Split moved ───────────────────────────────────────


def test_main_keyboard_on_shows_disable() -> None:
    state = WarpState(enabled=True, routes_count=2)  # config_present (routes_count>0)
    kb = warp_main_keyboard(state, _split_status("on"))
    btns = _buttons(kb)
    assert (t("btn_warp_disable"), "admin:warp:disable") in btns
    assert (t("btn_warp_restart"), "admin:warp:restart") in btns
    assert all(d != "admin:warp:enable" for _, d in btns)
    # Split entry no longer on the main panel.
    assert all(d != "wsplit:p:0" for _, d in btns)


def test_main_keyboard_off_shows_enable() -> None:
    state = WarpState(enabled=True, routes_count=2)
    kb = warp_main_keyboard(state, _split_status("off", n_table=0, n_list=2))
    btns = _buttons(kb)
    assert (t("btn_warp_enable"), "admin:warp:enable") in btns
    # The restart verb always ends ON: offered with the routes off, «restart»
    # switched them on. Only «Включить» is offered there now.
    assert all(d != "admin:warp:restart" for _, d in btns)
    assert all(d != "admin:warp:disable" for _, d in btns)


def test_main_keyboard_no_config_shows_upload_only() -> None:
    state = WarpState(routes_count=0)  # not config_present
    kb = warp_main_keyboard(state, _split_status("on"))
    btns = _buttons(kb)
    assert (t("btn_warp_upload"), "admin:warp:upload") in btns
    assert all(d not in ("admin:warp:enable", "admin:warp:disable") for _, d in btns)
    # Settings is still reachable (it hosts the Split entry).
    assert any(d == "admin:warp:settings" for _, d in btns)


def test_settings_keyboard_has_killswitch_toggle() -> None:
    off = _buttons(warp_settings_keyboard(WarpState(routes_count=2, kill_switch=False)))
    assert (t("btn_warp_killswitch_enable"), "admin:warp:killswitch:toggle") in off
    on = _buttons(warp_settings_keyboard(WarpState(routes_count=2, kill_switch=True)))
    assert (t("btn_warp_killswitch_disable"), "admin:warp:killswitch:toggle") in on


def test_killswitch_toggle_handler_flips_and_persists(monkeypatch) -> None:
    from bot.handlers.admin_warp import warp_killswitch_toggle

    monkeypatch.setattr(mod, "ensure_private_callback", _ok_cb)
    split = _FakeSplit(_split_status("on"))
    warp = _FakeWarp(WarpState(enabled=True, routes_count=2, kill_switch=False))
    cb = _Callback("admin:warp:killswitch:toggle")
    asyncio.run(warp_killswitch_toggle(cb, _services(split, warp)))  # type: ignore[arg-type]
    assert warp._state.kill_switch is True  # flipped on
    assert cb.message.edits  # settings screen re-rendered

    cb2 = _Callback("admin:warp:killswitch:toggle")
    asyncio.run(warp_killswitch_toggle(cb2, _services(split, warp)))  # type: ignore[arg-type]
    assert warp._state.kill_switch is False  # flipped back off


def test_settings_keyboard_hosts_split_entry() -> None:
    btns = _buttons(warp_settings_keyboard(WarpState(routes_count=2)))
    assert (t("btn_warp_split"), "wsplit:p:0") in btns
    # «Заменить конфиг» is its own callback so that its «Назад» returns here.
    assert (t("btn_warp_replace"), "admin:warp:replace") in btns
    assert (t("btn_warp_delete"), "admin:warp:delete") in btns
    # Split sits above the Back button.
    datas = [d for _, d in btns]
    assert datas.index("wsplit:p:0") < datas.index("admin:warp")


# ── text: routes line from status() ───────────────────────────────────────────


def test_text_on_shows_active_count() -> None:
    state = WarpState(enabled=True, routes_count=2)
    text = warp_main_text(state, _split_status("on", n_list=3, n_table=3))
    assert "3 CIDR" in text
    assert "а не туннелем" in text  # the routes-not-tunnel hint


def test_text_off_shows_disabled() -> None:
    state = WarpState(enabled=True, routes_count=2)
    text = warp_main_text(state, _split_status("off", n_table=0, n_list=2))
    assert "напрямую" in text


def test_text_drift_shown_as_warning() -> None:
    state = WarpState(enabled=True, routes_count=2)
    text = warp_main_text(state, _split_status("on", n_list=2, n_table=1, in_sync=False))
    assert "⚠️" in text


# ── handlers: buttons call the split manager ──────────────────────────────────


class _FakeSplit:
    def __init__(self, status: SplitStatus) -> None:
        self._status = status
        self.calls: list[str] = []

    async def enable(self) -> None:
        self.calls.append("enable")

    async def disable(self) -> None:
        self.calls.append("disable")

    async def restart_routes(self) -> None:
        self.calls.append("restart_routes")

    async def status(self) -> SplitStatus:
        return self._status


class _FakeWarp:
    def __init__(self, state: WarpState) -> None:
        self._state = state
        self.last_error: str | None = None

    async def get_state(self) -> WarpState:
        return self._state

    async def set_kill_switch(self, enabled: bool) -> None:
        from dataclasses import replace

        self._state = replace(self._state, kill_switch=enabled)


class _Message:
    def __init__(self) -> None:
        self.from_user = SimpleNamespace(id=1, username="admin", first_name="Admin")
        self.chat = SimpleNamespace(id=1, type="private")
        self.message_id = 7
        self.edits: list[tuple[str, object]] = []
        self.answers: list[str] = []

    async def edit_text(self, text: str, reply_markup: object = None) -> None:
        self.edits.append((text, reply_markup))

    async def answer(self, text: str, reply_markup: object = None) -> None:
        self.answers.append(text)


class _Callback:
    def __init__(self, data: str) -> None:
        self.from_user = SimpleNamespace(id=1, username="admin", first_name="Admin")
        self.message = _Message()
        self.data = data
        self.answers: list[tuple[str, bool | None]] = []
        self.sent: list[str] = []
        self.bot = self

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **kw: object) -> None:
        self.answers.append((text or "", show_alert))

    async def send_message(self, chat_id: int, text: str) -> None:
        self.sent.append(text)


def _services(split: _FakeSplit, warp: _FakeWarp, *, superadmin: bool = True) -> SimpleNamespace:
    class Users:
        async def require_superadmin(self, user_id: int) -> object:
            if not superadmin:
                raise AccessDenied("Нет доступа")
            return SimpleNamespace(id=user_id)

    return SimpleNamespace(users=Users(), warp=warp, warp_split=split)


async def _ok_cb(callback: object, text: str | None = None) -> bool:
    return True


def _run_handler(handler, data, monkeypatch, *, intended="on", superadmin=True):
    monkeypatch.setattr(mod, "ensure_private_callback", _ok_cb)
    split = _FakeSplit(_split_status(intended))
    warp = _FakeWarp(WarpState(enabled=True, routes_count=2))
    cb = _Callback(data)
    asyncio.run(handler(cb, _services(split, warp, superadmin=superadmin)))  # type: ignore[arg-type]
    return split, cb


def test_enable_handler_calls_split_enable(monkeypatch) -> None:
    split, cb = _run_handler(warp_enable, "admin:warp:enable", monkeypatch, intended="on")
    assert split.calls == ["enable"]
    assert cb.message.edits  # panel re-rendered


def test_disable_handler_calls_split_disable(monkeypatch) -> None:
    split, cb = _run_handler(warp_disable, "admin:warp:disable", monkeypatch, intended="off")
    assert split.calls == ["disable"]
    assert cb.message.edits


def test_restart_handler_calls_restart_routes(monkeypatch) -> None:
    split, cb = _run_handler(warp_restart, "admin:warp:restart", monkeypatch, intended="on")
    assert split.calls == ["restart_routes"]
    assert cb.message.edits


def test_enable_gate_blocks_non_superadmin(monkeypatch) -> None:
    split, cb = _run_handler(warp_enable, "admin:warp:enable", monkeypatch, superadmin=False)
    assert split.calls == []  # nothing toggled
    assert cb.answers[-1] == ("Нет доступа", True)


# ── upload: a config pasted as text leaves the chat ───────────────────────────


class _PastedMessage:
    def __init__(self, text: str | None, caption: str | None = None) -> None:
        self.from_user = SimpleNamespace(id=1, username="admin", first_name="Admin")
        self.chat = SimpleNamespace(id=1, type="private")
        self.message_id = 9
        self.text = text
        self.caption = caption
        self.document = None
        self.deleted = False
        self.answers: list[str] = []

    async def delete(self) -> None:
        self.deleted = True

    async def answer(self, text: str, **kw: object) -> None:
        self.answers.append(text)


class _State:
    async def get_data(self) -> dict[str, object]:
        return {}

    async def clear(self) -> None:
        return None


def _paste(message: _PastedMessage, monkeypatch) -> None:
    async def yes(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr(mod, "ensure_private_message", yes)
    monkeypatch.setattr(mod, "still_elevated", yes)
    services = _services(_FakeSplit(_split_status()), _FakeWarp(WarpState()))
    asyncio.run(mod.warp_upload_receive(message, _State(), services, SimpleNamespace()))  # type: ignore[arg-type]


def test_a_config_pasted_as_text_is_deleted(monkeypatch) -> None:
    message = _PastedMessage("[Interface]\nPrivateKey = c2VjcmV0\nAddress = 192.0.2.2/32\n")
    _paste(message, monkeypatch)
    assert message.deleted, "the PrivateKey pasted as text stayed in the chat"
    assert message.answers == [t("warp_upload_not_document")]


def test_a_config_pasted_as_a_caption_is_deleted(monkeypatch) -> None:
    message = _PastedMessage(None, caption="privatekey=c2VjcmV0")
    _paste(message, monkeypatch)
    assert message.deleted


def test_an_ordinary_text_reply_is_kept(monkeypatch) -> None:
    message = _PastedMessage("how do I upload it?")
    _paste(message, monkeypatch)
    assert not message.deleted
    assert message.answers == [t("warp_upload_not_document")]


# ── observer mode: an installed config is not in effect yet (audit Z11-033) ───


class _ObserverWarp(_FakeWarp):
    def __init__(self, *, observer: bool, can_restart: bool, fail: Exception | None = None) -> None:
        super().__init__(WarpState(enabled=True, routes_count=2, config_installed=True))
        self.observer_mode = observer
        self._can_restart = can_restart
        self._fail = fail
        self.interface_unit = "awg-quick@out-warp.service"
        self.restarts = 0

    def can_restart_interface(self) -> bool:
        return self._can_restart

    async def restart_interface(self) -> None:
        if self._fail is not None:
            raise self._fail
        self.restarts += 1


def _panel_keyboard() -> object:
    return mod.warp_main_keyboard(WarpState(config_installed=True), _split_status())


def test_legacy_mode_still_says_installed() -> None:
    text, keyboard = mod.installed_report(_ObserverWarp(observer=False, can_restart=False), 3, _panel_keyboard())  # type: ignore[arg-type]
    assert text == t("warp_config_installed", count=3)
    assert ("admin:warp:iface_restart" not in [data for _, data in _buttons(keyboard)])


def test_observer_mode_says_saved_and_offers_the_restart() -> None:
    warp = _ObserverWarp(observer=True, can_restart=True)
    text, keyboard = mod.installed_report(warp, 3, _panel_keyboard())  # type: ignore[arg-type]
    assert text == t("warp_config_saved_observer_button", count=3, unit="awg-quick@out-warp.service")
    assert _buttons(keyboard)[0] == (t("btn_warp_iface_restart"), "admin:warp:iface_restart")
    # The rest of the panel is still there under it.
    assert _buttons(keyboard)[1:] == _buttons(_panel_keyboard())


def test_observer_mode_without_the_right_names_the_command() -> None:
    warp = _ObserverWarp(observer=True, can_restart=False)
    text, keyboard = mod.installed_report(warp, 3, _panel_keyboard())  # type: ignore[arg-type]
    assert "systemctl restart awg-quick@out-warp.service" in text
    assert "admin:warp:iface_restart" not in [data for _, data in _buttons(keyboard)]


def test_the_restart_button_asks_first(monkeypatch) -> None:
    monkeypatch.setattr(mod, "ensure_private_callback", _ok_cb)
    warp = _ObserverWarp(observer=True, can_restart=True)
    cb = _Callback("admin:warp:iface_restart")
    asyncio.run(mod.warp_action_confirm(cb, _services(_FakeSplit(_split_status()), warp)))  # type: ignore[arg-type]
    assert warp.restarts == 0
    text, markup = cb.message.edits[-1]
    assert text == t("warp_iface_restart_confirm")
    assert ("admin:warp:iface_restart:ok" in [data for _, data in _buttons(markup)])


def test_the_confirmed_restart_restarts_the_unit(monkeypatch) -> None:
    monkeypatch.setattr(mod, "ensure_private_callback", _ok_cb)
    warp = _ObserverWarp(observer=True, can_restart=True)
    cb = _Callback("admin:warp:iface_restart:ok")
    asyncio.run(mod.warp_iface_restart(cb, _services(_FakeSplit(_split_status()), warp)))  # type: ignore[arg-type]
    assert warp.restarts == 1
    assert cb.message.edits[-1][0].startswith(t("warp_iface_restarted", unit="awg-quick@out-warp.service"))


def test_a_failed_restart_is_shown(monkeypatch) -> None:
    from warp.manager import WarpError

    monkeypatch.setattr(mod, "ensure_private_callback", _ok_cb)
    warp = _ObserverWarp(observer=True, can_restart=True, fail=WarpError("restarting failed: boom"))
    cb = _Callback("admin:warp:iface_restart:ok")
    asyncio.run(mod.warp_iface_restart(cb, _services(_FakeSplit(_split_status()), warp)))  # type: ignore[arg-type]
    # The button was answered before the restart: the failure is a message.
    summary, details = split_details(cb.message.answers[-1])
    assert summary and "boom" not in summary, "the summary is in Russian"
    assert "restarting failed: boom" in details, "the cause comes in the technical details"


def test_the_restart_is_superadmin_only(monkeypatch) -> None:
    monkeypatch.setattr(mod, "ensure_private_callback", _ok_cb)
    warp = _ObserverWarp(observer=True, can_restart=True)
    cb = _Callback("admin:warp:iface_restart:ok")
    asyncio.run(mod.warp_iface_restart(cb, _services(_FakeSplit(_split_status()), warp, superadmin=False)))  # type: ignore[arg-type]
    assert warp.restarts == 0
