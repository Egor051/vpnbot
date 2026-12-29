"""The one definition of which traffic rows count as an account's traffic: all of it, ever.

The personal cabinet, the user card, a subscription's screen, the dashboard and the
``Subscription-Userinfo`` header of the subscription endpoint all show the traffic of an
account. Each used to count it its own way, and later the cabinet printed two figures, «по
текущим ключам» beside «за всё время»: the same account still read as two numbers, and a
client app showed only one of them. Now there is one figure, deleted keys included, and no
parameter: a caller cannot forget an argument and get an incomplete sum.

A key's bytes are counted once. A deleted key's traffic lives in
``deleted_key_traffic_archive``, so ``vpn_keys`` rows with ``status = 'deleted'`` are left
out: counting such a row too would count it twice. Today the two sets do not overlap in
practice (deletion archives the totals and drops the stats row), but nothing enforced that —
hence the guard rather than a comment.
"""

from __future__ import annotations

from models.enums import VpnKeyStatus

#: Columns every row of :func:`traffic_rows_query` carries, so each caller can
#: aggregate the same dataset its own way (per owner, per protocol, or a plain
#: sum) without a second query shape to keep in step.
ROW_COLUMNS = ("owner_user_id", "key_type", "username", "downloaded_bytes", "uploaded_bytes")


def traffic_rows_query(*, owner_user_id: int | None = None) -> tuple[str, tuple[object, ...]]:
    """Return ``(sql, params)`` for a subquery yielding one row per traffic record.

    The keys that exist, then the archive of the deleted ones; *owner_user_id* limits both
    to one account. The SQL is a parenthesised ``SELECT`` meant to be embedded as a derived
    table: ``f"SELECT SUM(...) FROM {sql}"``. Every figure is an aggregate of this one
    query, so they cannot drift apart the way hand-written queries did.
    """
    live_owner = archive_owner = ""
    params: list[object] = [VpnKeyStatus.DELETED.value]
    if owner_user_id is not None:
        live_owner = "AND k.owner_user_id = ?"
        archive_owner = "WHERE a.owner_user_id = ?"
        params += [owner_user_id, owner_user_id]
    sql = f"""(
        SELECT k.owner_user_id                    AS owner_user_id,
               k.key_type                         AS key_type,
               COALESCE(u.username, k.username)   AS username,
               t.downloaded_bytes                 AS downloaded_bytes,
               t.uploaded_bytes                   AS uploaded_bytes
        FROM vpn_key_traffic_stats t
        JOIN vpn_keys k ON k.id = t.key_id
        LEFT JOIN users u ON u.telegram_user_id = k.owner_user_id
        WHERE k.status <> ? {live_owner}
        UNION ALL
        SELECT a.owner_user_id                                        AS owner_user_id,
               a.key_type                                             AS key_type,
               COALESCE(u.username, CAST(a.owner_user_id AS TEXT))    AS username,
               a.downloaded_bytes                                     AS downloaded_bytes,
               a.uploaded_bytes                                       AS uploaded_bytes
        FROM deleted_key_traffic_archive a
        LEFT JOIN users u ON u.telegram_user_id = a.owner_user_id
        {archive_owner}
    )"""
    return sql, tuple(params)
