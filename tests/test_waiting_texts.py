"""One view of waiting: whoever waits sees bot/progress.py, and nothing else says «wait».

The bot used to have three: a line «⏳ …» that stood still, a toast «Выполняю…» over a silent
screen, and the list of steps with moving stars. A text that says «wait» by itself is how the
first two come back, so a new one fails here. A text that names a STATE (a request that waits for
an admin, a code that waits to be used, a grace period) is not work: it is listed below with why.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from i18n import en, ru

ROOT = Path(__file__).resolve().parent.parent
CATALOGUES = {"ru": ru.STRINGS, "en": en.STRINGS}

# «⏳», or a line that trails off: «Выполняю…», "Executing...".
_WAITS = re.compile(r"⏳|(?:…|\.\.\.)(?:</?\w+>|[\s»”\"')])*$", re.MULTILINE)

# key → why it is not a wait of the bot's own work.
EXCEPTIONS = {
    # Requests and codes that wait for a person.
    "relay_pending_line_new": "a pairing code nobody used yet",
    "relay_pending_line_attach": "a pairing code nobody used yet",
    "relay_attach_pending": "a pairing code nobody used yet",
    "btn_relay_attach_code": "a pairing code nobody used yet",
    "dashboard_attention_requests": "requests an admin has to look at",
    "dashboard_attention_trials": "trial requests an admin has to look at",
    "btn_pending_requests": "requests an admin has to look at",
    "mapp_waiting": "GitHub's certificate: hours, looked at in the background",
    "mapp_moving": "GitHub's certificate: hours, looked at in the background",
    "mapp_never": "a state: the page was never checked",
    # Grace periods and what the calendar or another run holds back.
    "dom_grace_line": "a grace period",
    "dom_note_grace": "a grace period",
    "rea_grace_line": "a grace period",
    "fb_result_not_yet": "a result: resolvers still answer the old address",
    "rf_status_waiting": "a pause between two switches",
    "setup_waiting_run": "a step whose run has a message of its own",
    "wizard_active_line": "another run has a message of its own",
    "packages_busy_now": "another run has a message of its own",
    "packages_security_state_waits": "a state: the server does not answer",
    "geo_busy": "another update has a message of its own",
    "backend_attention_start": "a state: the bot reconciles at its next start",
    "backend_check_busy": "another run has a message of its own",
    "tpl_route_choose": "a button: the servers are ticked on the screen it opens",
    "param_group_expiry": "the icon of a group of settings",
    "btn_acc_term": "a button: the icon of a term, as of its settings",
    "acc_term_title": "a title: the icon of a term, as of its settings",
    # Under the list of steps itself.
    "relay_update_detached_checking": "the footer of the relay update's own progress",
    # Not about time: an example, a cut value, a quotation.
    "core_kept_line": "a cut sha256",
    "rt_err_url": "an example of an address",
    "rt_err_doh": "an example of an address",
}


def _said_to_wait() -> set[str]:
    return {key for catalogue in CATALOGUES.values() for key, text in catalogue.items() if _WAITS.search(text)}


def test_no_text_says_wait_outside_the_one_view() -> None:
    new = sorted(_said_to_wait() - EXCEPTIONS.keys())
    assert not new, (
        f"{new}: a text of waiting. Show the work with bot.progress.working() / reading() — the steps move there, "
        "and nothing blinks when it takes under a second. A state rather than work goes to EXCEPTIONS, with why."
    )


def test_every_exception_is_still_needed() -> None:
    assert not sorted(EXCEPTIONS.keys() - _said_to_wait()), "gone or reworded: drop it from EXCEPTIONS"


@pytest.mark.parametrize("text", [
    "⏳ Проверяю", "Выполняю…", "Executing...", "<b>Удаляю</b>…", "Заголовок\n\nСобираю план…", "<i>Считаю план…</i>",
], ids=["hourglass", "ru", "en", "tag_before", "second_line", "tag_after"])
def test_the_guard_sees_a_text_of_waiting(text: str) -> None:
    assert _WAITS.search(text)


@pytest.mark.parametrize("text", ["Готово.", "Имена: a, b … и ещё 3", "«сломает…», но можно"], ids=["done", "cut_list", "quote"])
def test_the_guard_leaves_other_texts(text: str) -> None:
    assert not _WAITS.search(text)


# ── the code: no waiting text outside the catalogues, no second animation ────


def _strings(path: Path) -> Iterator[tuple[int, str]]:
    """The string constants of *path* but its docstrings."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {
        id(node.body[0].value) for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body and isinstance(node.body[0], ast.Expr)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            yield node.lineno, node.value


# The icon of a state, never a line of its own.
_ICONS = {("bot/keyboards/admin_relays.py", "⏳ "), ("bot/wizard_views.py", "⏳")}


def test_the_code_has_no_waiting_text_of_its_own() -> None:
    found = [
        f"{path.relative_to(ROOT)}:{line}: {text!r}"
        for folder in ("bot", "services") for path in sorted((ROOT / folder).rglob("*.py"))
        for line, text in _strings(path)
        if (_WAITS.search(text) and re.search(r"⏳|\w\w", text)) and (str(path.relative_to(ROOT)), text) not in _ICONS
    ]
    assert not found, f"{found}: texts live in i18n/, waiting in bot/progress.py"


def test_a_press_is_never_answered_with_the_name_of_its_work() -> None:
    """The toast «Проверяю» over a silent screen: the press is answered plainly, the message shows
    the steps. Told by the grammar, for a text the dots of which were left out."""
    verb = re.compile(r"^\W*\w+(?:яю|аю|ую|юсь|ожу|ажу|ишу|ущу|ычу)\b", re.IGNORECASE)
    toasts = set()
    for path in sorted((ROOT / "bot").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "safe_callback_answer"):
                continue
            for arg in node.args[1:]:
                if (isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == "t"
                        and arg.args and isinstance(arg.args[0], ast.Constant)):
                    toasts.add(str(arg.args[0].value))
    assert toasts, "the scan finds the toasts"
    assert not sorted(key for key in toasts if verb.search(ru.STRINGS[key]))


# ── the stages a service tells are the steps its screen lists ────────────────


def _calls(tree: ast.AST) -> Iterator[tuple[ast.Call, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield node, node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")


def _told_by_services() -> dict[str, set[str]]:
    """Method of a service that takes ``on_stage`` → the stages it tells, those of the methods it
    passes its ``on_stage`` to included."""
    told: dict[str, set[str]] = {}
    passes: dict[str, set[str]] = {}
    for path in sorted((ROOT / "services").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if not any(arg.arg == "on_stage" for arg in [*node.args.args, *node.args.kwonlyargs]):
                continue
            own, on = told.setdefault(node.name, set()), passes.setdefault(node.name, set())
            for call, name in _calls(node):
                if name == "on_stage" and isinstance(call.args[0], ast.Constant):
                    own.add(str(call.args[0].value))
                elif any(isinstance(value, ast.Name) and value.id == "on_stage"
                         for value in [*call.args, *(word.value for word in call.keywords)]):
                    on.add(name)
    for _ in told:  # as deep as the longest chain of them
        for name, others in passes.items():
            told[name] |= {stage for other in others for stage in told.get(other, ())}
    return told


def _listed(tree: ast.AST) -> set[str]:
    """The keys of the steps written there: ``("key", t(…))``, or ``(key, t(…)) for key in ("a", "b")``."""
    keys: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Tuple) and len(node.elts) == 2 and isinstance(node.elts[1], ast.Call):
            if isinstance(node.elts[0], ast.Constant):
                keys.add(str(node.elts[0].value))
        elif isinstance(node, ast.ListComp) and isinstance(node.elt, ast.Tuple) and isinstance(node.generators[0].iter, ast.Tuple):
            keys |= {str(key.value) for key in node.generators[0].iter.elts if isinstance(key, ast.Constant)}
    return keys


def test_every_stage_of_a_service_is_a_step_of_the_screen_that_shows_it() -> None:
    """A stage the list does not have is left out by the view: the screen would stand on the step
    before it."""
    told, seen, unknown = _told_by_services(), 0, []
    for path in sorted((ROOT / "bot").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        # bot/notice_run.py lists the one step of the broadcasts for its callers.
        steps = _listed(tree) | ({"send"} if "notify_in_background" in text else set())
        for call, name in _calls(tree):
            if name in told and any(word.arg == "on_stage" for word in call.keywords):
                assert told[name], f"{name} takes on_stage and tells nothing"
                seen += 1
                unknown += [f"{path.relative_to(ROOT)}:{call.lineno}: {name} → {stage}" for stage in sorted(told[name] - steps)]
    assert seen >= 20, "the scan finds the calls"
    assert not unknown
