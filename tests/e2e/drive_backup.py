"""Drive the keys, the full backup and the restore through the mock Bot API (tests/e2e/run_*_e2e.sh). Not a test module.

It plays the operator, as tests/e2e/drive_setup.py does: presses the buttons the bot shows
(callback queries injected into the mock), sends a document and a key, and follows the runs in
``wizard_runs``. The bot restarts while a restore runs, so a message is always looked up again by
its buttons, never remembered.

  python3 drive_backup.py issue <operator>               two keys (VLESS REALITY, Hysteria2) through
                                                         the bot's own dialog; prints {key id: link}
  python3 drive_backup.py links <operator> <id>...       «🔑 Конфиг» of each key again; {key id: link}
  python3 drive_backup.py subscription <operator>        «Подтвердить» under the message about the firewall
                                                         of the first setup, «🔗 All-in-One → ✅ Включить
                                                         подписку», then a subscription of the extended
                                                         template; prints its address
  python3 drive_backup.py backup <operator> <out file>   «💾 → 📥 Скачать полный бэкап»: the file the
                                                         bot sends, saved
  python3 drive_backup.py dump-keys                      the keys of the database (JSON), but the
                                                         columns that move by themselves
  python3 drive_backup.py restore <operator> <file> <key>
                                                         «💾 → ♻️ Восстановить»: the file, its key (the
                                                         message must be deleted), the plan, «✅
                                                         Применить», the run, then the IP change it
                                                         starts; prints the runs
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
import sys
import time
import urllib.request
from typing import Any

MOCK = "http://127.0.0.1:8081"
DB = "file:/opt/vpn-service/data/vpn.db?mode=ro"
FIREWALL = "/var/lib/vpn-bot/ufw-deadman.json"
TIMEOUT = 1800
_LINK = re.compile(r"(?:vless|hysteria2)://[^\s<\"']+")
_SUBSCRIPTION = re.compile(r"https://[^\s<\"']+/sub/[\w-]+")


def call(path: str, body: Any = None, *, raw: bytes | None = None) -> Any:
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(f"{MOCK}/_control/{path}", data=data, headers=headers,  # noqa: S310 — the loopback mock
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 — the loopback mock
        payload = resp.read()
    return json.loads(payload) if payload[:1] in (b"{", b"[") else payload


def messages(chat: int) -> list[tuple[int, dict[str, Any]]]:
    return sorted((int(k), m) for k, m in call("messages").items() if k.isdigit() and int(m.get("chat_id", 0)) == chat)


def deleted() -> list[int]:
    return list(call("messages").get("deleted") or [])


def find_button(chat: int, prefix: str, after: int = 0) -> tuple[int, str] | None:
    for mid, msg in reversed(messages(chat)):
        if mid <= after:
            break
        for b in msg.get("buttons", []):
            if b["data"].startswith(prefix):
                return mid, b["data"]
    return None


def last_id(chat: int) -> int:
    found = messages(chat)
    return found[-1][0] if found else 0


def press(user: int, mid: int, data: str) -> None:
    print(f"press {data} on message {mid}", flush=True)
    call("inject", {"user_id": user, "callback_data": data, "message_id": mid})


def say(user: int, text: str, what: str) -> int:
    print(f"type {what}", flush=True)
    return int(call("inject", {"user_id": user, "text": text})["update_id"])


def wait_for(what: str, check: Any, timeout: float = TIMEOUT) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            got = check()
        except (OSError, ValueError, sqlite3.Error) as exc:
            print(f"  ({what}: {type(exc).__name__}: {exc})", flush=True)
            got = None
        if got:
            return got
        time.sleep(2)
    try:
        said = "\n".join(f"  #{mid}: {str(m.get('text', ''))[:400]!r} {[b['data'] for b in m.get('buttons', [])]}"
                         for mid, m in sorted((int(k), m) for k, m in call("messages").items() if k.isdigit())[-6:])
    except (OSError, ValueError) as exc:
        said = f"  ({type(exc).__name__}: {exc})"
    raise SystemExit(f"E2E FAILURE: timed out waiting for {what}\nthe bot's last messages:\n{said}")


def rows(sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    conn = sqlite3.connect(DB, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(sql, args))
    finally:
        conn.close()


def links_since(chat: int, after: int, what: re.Pattern[str] = _LINK) -> list[str]:
    out = []
    for mid, msg in messages(chat):
        if mid > after:
            out += [html.unescape(m) for m in what.findall(str(msg.get("text", "")))]
    return out


# --------------------------------------------------------------------------- #
def _anchor(user: int) -> int:
    """The answer to /start, a message to press a button on: the main menu, or «Слишком часто» with its
    way to the menu (one /start per 20 s, bot/handlers/start.py). Not simply the last message: the bot
    writes by itself too (after a restore the wizard's «🌐 Смена IP» starts within seconds), and a run
    goes on editing its message over whatever a press showed there."""
    mark = last_id(user)
    say(user, "/start", "/start")
    return int(wait_for("the answer to /start",
                        lambda: find_button(user, "keys:list", mark) or find_button(user, "menu:main", mark), 60)[0])


def _to_the_end(user: int, kind: str, mark: int, *, fingerprint: bool) -> None:
    """The steps every key has after its type, from the note prompt on."""
    say(user, f"ci-{kind}", "the note")
    if fingerprint:
        press(user, *wait_for("the fingerprint step", lambda: find_button(user, "fp:chrome", mark), 60))
    press(user, *wait_for("the expiry step", lambda: find_button(user, "expiry:permanent", mark), 60))
    press(user, *wait_for("the confirmation", lambda: find_button(user, "create:confirm", mark), 60))


def _issue_one(user: int, kind: str, link_prefix: str) -> tuple[int, str]:
    mark = last_id(user)
    ids_before = {r["id"] for r in rows("SELECT id FROM vpn_keys")}
    press(user, _anchor(user), f"keys:create:{kind}")
    # The note prompt: the message turns into it, with «Отмена» (callback "cancel").
    wait_for("the note prompt", lambda: find_button(user, "cancel", mark), 60)
    _to_the_end(user, kind, mark, fingerprint=kind == "xray")

    def issued() -> Any:
        new = [r["id"] for r in rows("SELECT id FROM vpn_keys") if r["id"] not in ids_before]
        found = [link for link in links_since(user, mark) if link.startswith(link_prefix)]
        return (int(new[0]), found[-1]) if new and found else None

    key_id, link = wait_for(f"the {kind} key and its link", issued, 120)
    print(f"issued key #{key_id}: {link[:24]}…", flush=True)
    return key_id, link


# The bot's own rate limits (bot/handlers/keys.py): one key created per 20 s, one «Конфиг» per 5 s.
CREATE_COOLDOWN = 21
SHOW_COOLDOWN = 6


def issue(user: int) -> dict[int, str]:
    out: dict[int, str] = {}
    for n, (kind, prefix) in enumerate((("xray", "vless://"), ("hy2", "hysteria2://"))):
        if n:
            time.sleep(CREATE_COOLDOWN)
        key_id, link = _issue_one(user, kind, prefix)
        out[key_id] = link
    return out


def _applied(user: int, ok: tuple[int, str], mode: str) -> int:
    """«✅ Применить» under a plan, and the run of *mode* up to its end. The run's id."""
    run_id = int(ok[1].rsplit(":", 1)[-1])
    plan = next(m for i, m in messages(user) if i == ok[0])
    print("plan:\n" + html.unescape(re.sub(r"<[^>]+>", "", str(plan.get("text", ""))))[:3000], flush=True)
    press(user, *ok)

    def ended() -> Any:
        # The mode: while a restore's apply lays the backup's database, the row with this id is the
        # SOURCE host's run of the same number (its first setup, long finished) until the helper
        # carries this host's runs over (carry_over_runs) — without the mode the wait ended there.
        found = rows("SELECT state, summary, finished_at FROM wizard_runs WHERE id = ? AND mode = ?", (run_id, mode))
        return found[0] if found and found[0]["finished_at"] else None

    row = wait_for(f"the end of the {mode} run #{run_id}", ended, TIMEOUT)
    print(f"{mode} run #{run_id}: {row['state']} — {row['summary']}", flush=True)
    if row["state"] != "succeeded":
        raise SystemExit(f"E2E FAILURE: the {mode} run ended {row['state']}: {row['summary']}")
    return run_id


def confirm_firewall(user: int) -> None:
    """The first setup switches the firewall on, and that waits for the owner's word (or goes back by itself in
    ten minutes). Until then no plan of the wizard changes the firewall, and the subscription needs a port in it."""
    def waits() -> bool:
        with open(FIREWALL, encoding="utf-8") as fh:
            return bool(json.load(fh)["state"] == "pending")

    if waits():
        press(user, *wait_for("the message about the firewall", lambda: find_button(user, "ufw:ok:"), 90))
        wait_for("the firewall confirmed", lambda: not waits(), 90)


def switch_subscription_on(user: int) -> None:
    anchor = _anchor(user)
    press(user, anchor, "admin:aio:on")
    _applied(user, wait_for("the plan of the subscription", lambda: find_button(user, "wiz:ok:", anchor - 1), 300), "subscription")


def issue_subscription(user: int) -> str:
    """Every kind of key there is: the extended template."""
    mark = last_id(user)
    template = rows("SELECT id FROM bundle_templates WHERE slug = 'extended'")[0]["id"]
    press(user, _anchor(user), "keys:create:bundle")
    step = wait_for("the subscription's first step", lambda: find_button(user, "keys:create:bundle:", mark), 60)
    if step[1].endswith(":ack"):  # AmneziaWG is offered here: a subscription does not hold it
        press(user, *step)
    choice = wait_for("the choice of the template", lambda: find_button(user, f"keys:create:bundle:tpl:{template}", mark), 60)
    press(user, *choice)
    # The same message turns into the note prompt: «Отмена» was there before too.
    wait_for("the note prompt", lambda: not find_button(user, "keys:create:bundle:tpl:", mark) and find_button(user, "cancel", mark), 60)
    _to_the_end(user, "subscription", mark, fingerprint=True)
    return str(wait_for("the subscription's address", lambda: (links_since(user, mark, _SUBSCRIPTION) or [None])[-1], 180))


def _show_one(user: int, key_id: int) -> str:
    mark = last_id(user)
    press(user, _anchor(user), f"key:show:{key_id}")
    return str(wait_for(f"the link of key #{key_id}", lambda: (links_since(user, mark) or [None])[-1], 120))


def links(user: int, ids: list[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    for n, key_id in enumerate(ids):
        if n:
            time.sleep(SHOW_COOLDOWN)
        out[key_id] = _show_one(user, key_id)
    return out


def backup(user: int, out_file: str) -> None:
    before = len(call("documents"))
    press(user, _anchor(user), "bkp:download")

    def sent() -> Any:
        docs = call("documents")[before:]
        return next((d for d in docs if str(d["file_name"]).startswith("vpnbot_full_")), None)

    doc = wait_for("the full backup's file", sent, 900)
    data = call(f"file/{doc['file_id']}")
    assert isinstance(data, bytes) and len(data) == doc["size"], doc
    with open(out_file, "wb") as fh:
        fh.write(data)
    run = rows("SELECT id, state, summary FROM wizard_runs WHERE mode = 'backup' ORDER BY id DESC LIMIT 1")[0]
    print(f"backup run #{run['id']}: {run['state']} — {doc['file_name']} ({doc['size']} bytes)", flush=True)
    if run["state"] != "succeeded":
        raise SystemExit(f"E2E FAILURE: the backup run ended {run['state']}: {run['summary']}")


def restore(user: int, path: str, key: str) -> None:
    with open(path, "rb") as fh:
        data = fh.read()
    press(user, _anchor(user), "bkp:restore")
    wait_for("the upload prompt", lambda: any("vpnbot_full_" in str(m.get("text", "")) for _, m in messages(user)), 60)
    file_id = call("upload?name=vpnbot_full_e2e.tar.gz.enc", raw=data)["file_id"]
    mark = last_id(user)
    print("send the backup as a document", flush=True)
    call("inject", {"user_id": user, "document": {"file_id": file_id}})
    wait_for("the key prompt (a fresh install has no key)",
             lambda: any("OFFSITE_BACKUP_ENCRYPTION_KEY" in str(m.get("text", "")) for i, m in messages(user) if i > mark), 120)
    update_id = say(user, key, "the key")
    key_message = 10_000 + update_id
    wait_for("the key's message deleted", lambda: key_message in deleted(), 60)
    run_id = _applied(user, wait_for("the restore's plan («✅ Применить»)", lambda: find_button(user, "wiz:ok:", mark), 900), "restore")

    def chain_done() -> Any:
        meta = rows("SELECT value FROM schema_meta WHERE key = 'restore_chain'")
        return not meta or not meta[0]["value"]

    wait_for("the IP change after the restore", chain_done, TIMEOUT)
    for r in rows("SELECT id, mode, state, summary FROM wizard_runs WHERE id >= ? ORDER BY id", (run_id,)):
        print(f"run #{r['id']} {r['mode']}: {r['state']} — {str(r['summary'])[:300]}", flush=True)
    for _, m in messages(user)[-4:]:
        print("bot: " + html.unescape(re.sub(r"<[^>]+>", "", str(m.get("text", ""))))[:600], flush=True)


def dump_keys() -> list[dict[str, Any]]:
    """Every key as the database holds it — but the columns that move by themselves (``*_at``,
    ``last_*``): what a restore must give back byte for byte."""
    conn = sqlite3.connect(DB, uri=True, timeout=5)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(vpn_keys)")
                if not r[1].endswith("_at") and not r[1].startswith("last_")]
        names = ", ".join(f'"{c}"' for c in cols)
        return [dict(zip(cols, row, strict=True)) for row in conn.execute(f"SELECT {names} FROM vpn_keys ORDER BY id")]  # noqa: S608 — column names from PRAGMA
    finally:
        conn.close()


def main() -> int:
    if sys.argv[1:2] == ["dump-keys"]:
        print(json.dumps(dump_keys(), sort_keys=True, ensure_ascii=False, indent=1))
        return 0
    verb, user = sys.argv[1], int(sys.argv[2])
    if verb == "issue":
        print("RESULT " + json.dumps(issue(user)), flush=True)
    elif verb == "links":
        print("RESULT " + json.dumps(links(user, [int(x) for x in sys.argv[3:]])), flush=True)
    elif verb == "subscription":
        confirm_firewall(user)
        switch_subscription_on(user)
        print("RESULT " + issue_subscription(user), flush=True)
    elif verb == "backup":
        backup(user, sys.argv[3])
    elif verb == "restore":
        restore(user, sys.argv[3], sys.argv[4])
    else:
        raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
