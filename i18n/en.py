
STRINGS: dict[str, str] = {
    # ── misc ──────────────────────────────────────────────────────────────────
    "none": "none",
    "no_data": "no data",
    "unavailable": "unavailable",
    "not_set": "not set",
    "not_specified": "not specified",
    # ── value formatting (utils/formatting.py) ─────────────────────────────────
    "fmt_expiry_permanent": "permanent",
    "fmt_expiry_date": "{day} {month} {year}",
    # The label of UTC+3 (utils/display_time.py); every other offset is «UTC+5».
    "tz_msk": "MSK",
    "fmt_unknown_user": "unknown user",
    "fmt_month_1": "January",
    "fmt_month_2": "February",
    "fmt_month_3": "March",
    "fmt_month_4": "April",
    "fmt_month_5": "May",
    "fmt_month_6": "June",
    "fmt_month_7": "July",
    "fmt_month_8": "August",
    "fmt_month_9": "September",
    "fmt_month_10": "October",
    "fmt_month_11": "November",
    "fmt_month_12": "December",
    # ── slash command menu descriptions (Telegram set_my_commands) ────────────
    "cmd_desc_start": "Start and register",
    "cmd_desc_menu": "Main menu",
    "cmd_desc_settings": "Settings",
    "cmd_desc_help": "Help and FAQ",
    "cmd_desc_faq": "Frequently asked questions",
    "cmd_desc_cancel": "Cancel the current action",
    "cmd_desc_admin": "Admin panel",
    "cmd_desc_moderator": "Moderator panel",
    "cmd_desc_warp_split_list": "WARP split: list rules",
    "cmd_desc_warp_split_add": "WARP split: add a rule",
    "cmd_desc_warp_split_del": "WARP split: delete a rule",
    "cmd_desc_warp_split_reload": "WARP split: reload",
    # ── role labels ───────────────────────────────────────────────────────────
    "role_superadmin": "superadmin",
    "role_approved": "approved",
    "role_pending": "pending",
    "role_blocked": "blocked",
    "role_moderator": "moderator",
    # ── VPN key status labels ─────────────────────────────────────────────────
    "key_status_pending_apply": "applying",
    "key_status_active": "active",
    "key_status_apply_failed": "apply failed",
    "key_status_pending_revoke": "revoking",
    "key_status_revoked": "revoked",
    "key_status_pending_delete": "deleting",
    "key_status_delete_failed": "delete failed",
    "key_status_deleted": "deleted",
    "key_status_failed": "failed",
    # ── warnings / banners ────────────────────────────────────────────────────
    "one_key_one_device": "<b>⚠️ 1 KEY ➜ 1 DEVICE</b>",
    "note_create_warning": "<b>We recommend filling in this field to avoid confusing your keys.</b>",
    "server_restart_warning": (
        "<b>⚠️ The server restarts {when}. "
        "The restart takes a few tens of seconds; your connection may briefly drop during this time.</b>"
    ),
    # ── common field labels ───────────────────────────────────────────────────
    "field_status": "Status",
    "field_label": "Label",
    "field_created": "Created",
    "field_updated": "Updated",
    "field_expires": "Expires",
    "field_note": "Note",
    "config_card_title_awg": "AWG key #{id}",
    "config_card_title_hy2": "Hysteria2 key #{id}",
    "field_ip": "IP",
    "field_pubkey": "Public key",
    "field_owner": "Owner",
    "field_type": "Type",
    "field_downloaded": "Downloaded",
    "field_uploaded": "Uploaded",
    "field_updated_at": "Updated at",
    "field_reason": "Reason",
    "field_tg_id": "Telegram ID",
    "field_username": "Username",
    "field_role": "Role",
    "field_name": "Name",
    "field_current_role": "Current role",
    "field_host": "Host",
    "field_port": "Port",
    "field_login": "Login",
    "field_password": "Password",
    "field_description": "Description",
    "field_issued": "Issued",
    "field_activated": "Activated",
    "field_last_shown": "Last shown",
    "field_revoked": "Revoked",
    "field_deleted": "Deleted",
    # ── main menu ─────────────────────────────────────────────────────────────
    "usage_rules": (
        "USAGE RULES:\n"
        "🚫🚫🚫 STRICTLY PROHIBITED: downloading or using the MAX messenger on the same device where VPN is used\n"
        "🚫🚫🚫 STRICTLY PROHIBITED: downloading torrent content through VPN"
    ),
    "main_menu_text": "Hello, {name}!\n\n{rules}\n\n{warning}\n\n✅ All systems operational.\n\nChoose an action.",
    # ── keys page ─────────────────────────────────────────────────────────────
    "keys_user_title": "<b>User's keys</b>",
    "keys_my_title": "<b>My keys</b>",
    "keys_page_empty": "No keys on this page.",
    "keys_page_title": "{title} · page {page}",
    # ── key creation ──────────────────────────────────────────────────────────
    "create_confirm_title": "<b>Confirm key creation</b>",
    "field_expires_at": "Valid until",
    # ── note confirm ─────────────────────────────────────────────────────────
    "note_confirm_title": "<b>Confirm note</b>",
    "note_confirm_key": "Key",
    "note_confirm_new_note": "New note",
    # ── config hints ─────────────────────────────────────────────────────────
    "xray_config_hint": "Add the link to a VLESS/REALITY-compatible client.",
    "awg_config_hint": "Add the link to an AmneziaVPN client or use the configuration file.",
    "hy2_config_hint": "Add the link to a Hysteria2-capable client (e.g. NekoBox or Hiddify).",
    # ── traffic stats ─────────────────────────────────────────────────────────
    "stats_block_title": "<b>Statistics</b>",
    "stats_unavailable_now": "Stats are currently unavailable. Last successful snapshot:",
    "stats_not_available_yet": "Stats are not available yet.",
    "stats_keys_title": "<b>Key statistics</b>",
    "stats_keys_empty": "<b>Key statistics</b>\n\nNo keys on this page.",
    "stats_unavailable_short": "stats not available yet",
    # Appended to figures that ARE printed: the totals are real, the backend just
    # did not confirm them on the last poll.
    "stats_stale_mark": "data is stale (last successful snapshot {at})",
    "stats_stale_mark_no_time": "data is stale",
    "stats_updated_fmt": " · updated {at}",
    "stats_attempt_fmt": " · attempt {at}",
    "stats_note": "Note",
    # ── access requests ───────────────────────────────────────────────────────
    "request_title": "<b>Request #{id}</b>",
    "requests_page_empty": "<b>Access requests</b>\n\nNo new requests.",
    "requests_page_title": "<b>Access requests</b> · page {page}",
    "decision_confirm_approve": "approve",
    "decision_confirm_reject": "reject",
    "decision_confirm_title": "<b>Confirm action: {action}</b>",
    # ── user card ─────────────────────────────────────────────────────────────
    "user_card_title": "<b>User</b>",
    "user_keys_title": "<b>Keys</b>",
    "user_no_keys": "No keys.",
    # ── users page ────────────────────────────────────────────────────────────
    "users_title": "<b>Users</b>",
    "users_empty": "No users on this page.",
    "users_page_title": "<b>Users</b> · page {page}",
    "users_key_count": "keys",
    # ── block / unblock ───────────────────────────────────────────────────────
    "block_confirm_title": "<b>Confirm user block</b>",
    "block_keys_to_check": "Keys to check/revoke: {count}",
    "block_action_warning": (
        "This action will block bot access and attempt to revoke VPN keys. "
        "If some VPN keys cannot be disabled automatically, manual server-side verification will be required."
    ),
    "unblock_confirm_title": "<b>Confirm user unblock</b>",
    "unblock_manual_check": "<b>Manual VPN check required</b>",
    "unblock_manual_check_desc": "There may be previously active or problematic VPN keys.",
    "unblock_warning_last_error": "Last block error: {at}",
    "unblock_no_auto_fix": "Unblocking will restore bot access, but will not fix Xray/AWG on the server automatically.",
    "unblock_reason_revoke_errors": "the previous block ended with revoke errors: {count}",
    "unblock_reason_live_access": "keys/accesses in states where access may remain: {count}",
    "unblock_reason_static_mtproto": "static MTProto is deactivated, but the shared secret works until MTPROTO_SECRET is rotated: {count}",
    "unblock_confirm_success": "After confirmation, the user will regain access to the bot.",
    "unblock_success": "User unblocked. Unfinished dialogs were reset, flows will restart.",
    "unblock_vpn_check_warning": (
        "Warning: before unblocking, there were signs of incomplete VPN access revocation. "
        "Check Xray/AWG runtime and config manually."
    ),
    # ── audit log ─────────────────────────────────────────────────────────────
    "audit_title": "<b>Action logs</b>",
    "audit_empty": "No entries on this page.",
    "audit_page_title": "<b>Action logs</b> · page {page}",
    "audit_system": "system",
    "audit_created_xray": " created Xray key {label}",
    "audit_created_xray_nolabel": " created Xray key",
    "audit_created_awg": " created AWG key {label}",
    "audit_created_awg_nolabel": " created AWG key",
    "audit_viewed_user_stats": " viewed statistics for user {user}",
    "audit_changed_role": " changed user role",
    "audit_blocked_user": " blocked user",
    "audit_unblocked_user": " unblocked user",
    "audit_access_request_repeat": " submitted a repeat access request",
    "audit_access_request": " submitted an access request",
    "audit_access_approved": " approved access request",
    "audit_access_rejected": " rejected access request",
    "audit_action_generic": " performed action {action}",
    "audit_owner_suffix": " for {owner}",
    # ── proxy texts ───────────────────────────────────────────────────────────
    "proxy_title": "<b>Proxy</b>",
    "proxy_not_configured": "No proxies are configured.",
    "proxy_no_accesses": "<b>Proxy</b>\n\nYou don't have any proxy access yet.",
    "proxy_unavailable": "<b>Proxy</b>\n\nProxy services are currently unavailable.",
    "mtproto_managed_note": (
        "This is personal MTProto access. "
        "When the user is blocked, this MTProto secret will be revoked."
    ),
    "mtproto_static_note": (
        "This is shared MTProto access. "
        "Individual server-side revoke in static mode is not possible."
    ),
    "mtproto_variant1": "Option 1 — standard, try this first:",
    "mtproto_variant2": "Option 2 — with random padding dd, if option 1 doesn't work:",
    "mtproto_try_note": "Try option 1 first. If it doesn't work or media loads slowly, try option 2 with dd.",
    "mtproto_single_link": "Proxy link:",
    "mtproto_secret_class_line": "• static secret: {value}",
    "mtproto_secret_class_plain": "32 hex digits",
    "mtproto_secret_class_dd": "with the dd prefix (links use the key without it)",
    "mtproto_secret_class_ee": "fake-TLS (ee): one link, no dd option",
    "mtproto_secret_class_invalid": "⚠️ in no known format — static links are off; fix MTPROTO_SECRET",
    "mtproto_secret_class_empty": "not set",
    "socks5_tg_link": "➕ Add the proxy to Telegram",
    # ── proxy user stats ─────────────────────────────────────────────────────
    "proxy_user_stats_title": "<b>Proxy statistics</b>",
    "proxy_no_issued": "You don't have any issued proxies yet.",
    "proxy_active_header": "<b>Active proxies:</b>",
    "proxy_no_active": "No active proxies.",
    "proxy_recent_errors_header": "<b>Recent issuance errors:</b>",
    "proxy_hidden_old": "Older failed attempts hidden: {n}.",
    "proxy_traffic_header": "<b>Traffic:</b>",
    "proxy_traffic_unavailable": "Per-user traffic accounting for {proxies} is unavailable; no estimated figures are shown.",
    "proxy_traffic_unavailable_generic": "Per-user traffic accounting for proxies is unavailable; no estimated figures are shown.",
    # ── proxy admin stats ─────────────────────────────────────────────────────
    "proxy_stats_no_users": "No users with proxy accesses.",
    "proxy_stats_hidden_users": "More users hidden: {n}.",
    "proxy_stats_traffic_note": "Traffic: per-user traffic accounting for SOCKS5/MTProto is unavailable; no estimated figures are shown.",
    "proxy_socks5_traffic_note": "Traffic: stats unavailable for this proxy type without per-login Dante accounting.",
    # ── proxy stat access lines ───────────────────────────────────────────────
    "proxy_stat_status": "Status",
    "proxy_stat_issued": "Issued",
    "proxy_stat_activated": "Activated",
    "proxy_stat_last_shown": "Last shown",
    "proxy_stat_revoked": "Revoked",
    "proxy_stat_deleted": "Deleted",
    "proxy_stat_type": "Type",
    # ── announcement batches ─────────────────────────────────────────────────
    "announce_batches_title": "<b>Pending announcements</b>",
    "announce_batches_empty": "<b>Pending announcements</b>\n\nNo pending announcement records.",
    "announce_batch_title": "<b>Batch #{id}</b>",
    "announce_batch_total": "Recipients",
    "announce_batch_sent": "Delivered",
    "announce_batch_failed": "Failed",
    "announce_batch_skipped": "Skipped",
    "announce_batch_blocked": "Blocked the bot",
    "announce_batch_pending": "Queued",
    "announce_batch_scheduled": "Scheduled for",
    # ── private chat guard ────────────────────────────────────────────────────
    "private_only_text": "This operation is available in private chat with the bot only.",
    "admin_private_only_text": "Admin panel is available in private chat with the bot only.",
    # ── FAQ ───────────────────────────────────────────────────────────────────
    "faq_page_title": "<b>Frequently Asked Questions</b> · page {page} of {total}",
    # FAQ texts that name protocols are split into per-protocol fragments; the
    # variants and the order they are glued in live in bot/protocol_texts.py.
    "faq_connect_intro_file": (
        "After creating a key, the bot will provide the configuration. Copy it into a suitable VPN app "
        "or import the file if available."
    ),
    "faq_connect_intro": "After creating a key, the bot will provide the configuration. Copy it into a suitable VPN app.",
    "faq_connect_delivery_xray_hy2_awg": (
        "Depending on the client, a key is added either via a link (profile) or via a config file: "
        "Xray and Hysteria2 keys are issued as a link, AWG as a link or a file."
    ),
    "faq_connect_delivery_xray_awg": (
        "Depending on the client, a key is added either via a link (profile) or via a config file: "
        "Xray keys are issued as a link, AWG as a link or a file."
    ),
    "faq_connect_delivery_hy2_awg": (
        "Depending on the client, a key is added either via a link (profile) or via a config file: "
        "Hysteria2 keys are issued as a link, AWG as a link or a file."
    ),
    "faq_connect_delivery_awg": (
        "Depending on the client, an AWG key is added either via a link (profile) or via a config file."
    ),
    "faq_connect_delivery_link": "The key is added to the app via a link (profile).",
    "faq_connect_enable": "After importing, enable the connection in your app.",
    "faq_connect_apps": "<b>Recommended apps:</b> {apps}.",
    "faq_connect_apps_awg": "for AWG — the official AmneziaVPN client",
    "faq_connect_apps_links": "for {protocols} — v2RayTun or Happ (or alternatives such as v2RayNG or NekoBox)",
    "faq_connect_tip_protocols_transports": (
        "<b>Tip:</b> keep several different keys — with different protocols and/or transports "
        "(e.g. {examples}). If one of them starts to degrade due to blocking, "
        "you can switch to another and won't be left without a connection."
    ),
    "faq_connect_tip_protocols": (
        "<b>Tip:</b> keep several different keys — with different protocols "
        "(e.g. {examples}). If one of them starts to degrade due to blocking, "
        "you can switch to another and won't be left without a connection."
    ),
    "faq_connect_tip_transports": (
        "<b>Tip:</b> keep several different keys — with different transports "
        "(e.g. {examples}). If one of them starts to degrade due to blocking, "
        "you can switch to another and won't be left without a connection."
    ),
    "faq_connect_bundle_xray_hy2": (
        "The most convenient way to do "
        "this is an All-in-One key: one subscription link covering both Xray and Hysteria2 — the client "
        "fetches both, and you can switch between them right in the app without creating new keys."
    ),
    "faq_connect_bundle_xray_transports": (
        "The most convenient way to do "
        "this is an All-in-One key: one subscription link covering every Xray transport — the client "
        "fetches them all, and you can switch between them right in the app without creating new keys."
    ),
    "faq_connect_bundle_no_awg": (
        "AWG isn't part of the subscription (a WireGuard config can't be delivered as a link), so you'll "
        "still need a separate key for it."
    ),
    "faq_trouble_general": (
        "Check your internet, the imported profile, the access expiry date, and whether the same key "
        "is being used on another device. Also try toggling the VPN app off and on. If that doesn't help, "
        "try enabling and disabling airplane mode or restarting the device."
    ),
    "faq_trouble_awg": (
        "<b>AWG:</b> if the connection is unstable or won't connect, try creating a new AWG key "
        "and choosing a lower MTU — 1280 — during creation."
    ),
    "faq_trouble_xray_transport": (
        "<b>Xray:</b> if the connection won't establish, update your VPN app to the latest version "
        "and try creating a new Xray key with a different transport (TCP / XHTTP) — the transport choice "
        "is offered during key creation."
    ),
    "faq_trouble_xray": "<b>Xray:</b> if the connection won't establish, update your VPN app to the latest version.",
    "faq_trouble_xray_fingerprint": (
        "When creating new Xray keys, pick the Firefox or Edge fingerprint "
        "right away — those are the most stable options. Changing the fingerprint on an already-created "
        "key is not recommended: it won't fix a connection problem and can even make things worse."
    ),
    "faq_trouble_hy2": "<b>Hysteria2:</b> make sure your client supports Hysteria2 (e.g. NekoBox or Hiddify).",
    "faq_trouble_hy2_udp_switch_xray_awg": (
        "The protocol runs over UDP — if your network throttles or blocks it, try a different network "
        "(e.g. mobile instead of Wi-Fi) or switch to an Xray/AWG key."
    ),
    "faq_trouble_hy2_udp_switch_xray": (
        "The protocol runs over UDP — if your network throttles or blocks it, try a different network "
        "(e.g. mobile instead of Wi-Fi) or switch to an Xray key."
    ),
    "faq_trouble_hy2_udp_switch_awg": (
        "The protocol runs over UDP — if your network throttles or blocks it, try a different network "
        "(e.g. mobile instead of Wi-Fi) or switch to an AWG key."
    ),
    "faq_trouble_hy2_udp": (
        "The protocol runs over UDP — if your network throttles or blocks it, try a different network "
        "(e.g. mobile instead of Wi-Fi)."
    ),
    "faq_trouble_hy2_no_mtu_fp": "MTU and fingerprint settings don't apply to Hysteria2.",
    "faq_trouble_hy2_no_fp": "The fingerprint setting doesn't apply to Hysteria2.",
    "faq_trouble_hy2_no_mtu": "The MTU setting doesn't apply to Hysteria2.",
    "faq_trouble_support": "If the problem persists, contact support.",
    "faq_key_statuses": (
        "<b>Active</b> — the key is working.\n"
        "<b>Applying / Revoking / Deleting</b> — an operation is in progress, please wait.\n"
        "<b>Revoked</b> — the key is disabled on the server; stats and note are kept in the bot.\n"
        "<b>Deleted</b> — the key is fully removed along with its statistics.\n"
        "<b>Failed</b> — something went wrong; contact support."
    ),
    "faq_revoke_delete": (
        "<b>Revoke</b> — irreversibly disables the key on the server. "
        "Stats and note are kept in the bot; the key remains visible in the list with the \"Revoked\" status.\n\n"
        "<b>Delete</b> — irreversibly removes the key along with its stats and note from the bot."
    ),
    "faq_expired": (
        "Create a new key via \"Create key\". "
        "The validity period is chosen at creation time: 7 days, 30 days, custom, or permanent. "
        "Extending an existing key is not possible."
    ),
    "faq_device": (
        "Yes: 1 key ➜ 1 device. One key is meant strictly for one device. Using the same key on multiple "
        "devices will inevitably cause problems: connections become unstable (devices keep dropping each "
        "other), and statistics and access management get mixed up. Create a separate key for each device.\n\n"
        "The reverse, however, is fine: one device can have several keys installed at once (for example, "
        "for different protocols, or as a backup), and you can enable whichever one you like."
    ),
    "faq_stats": (
        "Open \"My keys\", select the key, and tap \"Statistics\". "
        "You'll see incoming and outgoing traffic volumes. Data is updated automatically."
    ),
    "faq_choice_xray_best_transport": (
        "<b>Xray (VLESS + REALITY)</b> — the best at bypassing blocks and DPI, especially with "
        "the right config (transport and fingerprint) chosen. The trade-off is a connection that "
        "can be slower and have higher latency. A solid choice for everyday use."
    ),
    "faq_choice_xray_best": (
        "<b>Xray (VLESS + REALITY)</b> — the best at bypassing blocks and DPI, especially with "
        "the right config (fingerprint) chosen. The trade-off is a connection that "
        "can be slower and have higher latency. A solid choice for everyday use."
    ),
    "faq_choice_xray_solo_transport": (
        "<b>Xray (VLESS + REALITY)</b> — good at bypassing blocks and DPI, especially with "
        "the right config (transport and fingerprint) chosen. The trade-off is a connection that "
        "can be slower and have higher latency. A solid choice for everyday use."
    ),
    "faq_choice_xray_solo": (
        "<b>Xray (VLESS + REALITY)</b> — good at bypassing blocks and DPI, especially with "
        "the right config (fingerprint) chosen. The trade-off is a connection that "
        "can be slower and have higher latency. A solid choice for everyday use."
    ),
    "faq_choice_awg": (
        "<b>AWG (AmneziaWG)</b> — based on WireGuard: gives minimal, stable latency. "
        "It's easy to block on some networks though, so it's best suited for gaming or calls "
        "on a home connection with no blocking."
    ),
    "faq_choice_hy2_vs_awg": (
        "<b>Hysteria2</b> — runs on the same transport as AWG, so it delivers the same low "
        "latency, but disguises itself better as regular web traffic and holds up better on "
        "unstable networks — which also means higher speed in those conditions."
    ),
    "faq_choice_hy2": (
        "<b>Hysteria2</b> — runs over UDP (QUIC), so it delivers low latency, disguises itself "
        "well as regular web traffic and holds up well on unstable networks — which also means "
        "higher speed in those conditions."
    ),
    "faq_choice_hy2_vs_xray": "On some networks it can still fall short of Xray.",
    "faq_choice_start_xray": "If you're not sure what to choose, start with Xray — it's more reliable under blocking.",
    "faq_choice_start_hy2": (
        "If you're not sure what to choose, start with Hysteria2 — it copes better with blocking "
        "and unstable connections."
    ),
    "faq_choice_pick_awg": "If minimal latency matters and there's no blocking, go with AWG.",
    "faq_choice_pick_hy2": "On flaky mobile connections with packet loss, try Hysteria2.",
    "faq_fingerprint_intro": (
        "A fingerprint is an imitation of the TLS stack of a popular browser or device. "
        "Xray pretends to be a regular browser so its traffic looks like ordinary HTTPS. "
        "This makes it harder to detect and block VPN traffic."
    ),
    "faq_fingerprint_options": (
        "<b>Firefox</b> and <b>Randomized</b> — a good choice for most cases. "
        "Note: Randomized is less stable than real fingerprints.\n"
        "<b>Chrome / Safari / iOS / Android / Edge / 360 / QQ</b> — alternatives if Firefox doesn't work.\n"
        "<b>Random</b> — a random fingerprint from the list is picked each time.\n"
        "<b>Randomized</b> — a random fingerprint with randomized TLS parameters; maximally obfuscates the pattern."
    ),
    "faq_fingerprint_scope_awg": "The fingerprint applies only to Xray keys and has no effect on AWG.",
    "faq_fingerprint_scope": "The fingerprint applies only to Xray keys.",
    "faq_mtu": (
        "MTU is the maximum network packet size. It applies only to AWG keys.\n\n"
        "The recommended value of 1280 works in most cases. "
        "Increase it (e.g. to 1370 or 1420) if the connection is stable but speed seems low."
    ),
    "faq_note_why": (
        "A note helps you identify which device a key belongs to — for example, \"Laptop\" or \"Phone\". "
        "Without a note, it's easy to mix up multiple keys."
    ),
    "faq_proxy_intro_both": "The Proxy section offers two types:",
    "faq_proxy_intro_one": "The Proxy section offers one type:",
    "faq_proxy_socks5": "<b>SOCKS5</b> — a universal proxy for browsers and apps that support manual proxy settings.",
    "faq_proxy_mtproto": "<b>MTProto</b> — a proxy specifically for Telegram when it's blocked without VPN.",
    "faq_proxy_independent": "Proxies work independently from VPN keys.",
    "faq_settings": (
        "The Settings section holds your personal preferences:\n\n"
        "👤 <b>Personal cabinet</b> — your profile and stats: role, registration date, number of "
        "active keys and proxy accesses, total traffic.\n\n"
        "🌐 <b>Language</b> — the bot interface language (Russian or English), for you only.\n\n"
        "🔔 <b>Expiry notifications</b> — reminders that a key is about to expire; you can turn them "
        "off. The message about an already-expired key being auto-revoked is sent regardless."
    ),
    "faq_server_restart": (
        "Yes, this is expected. The server restarts {when}. "
        "The restart takes a few tens of seconds — the connection briefly drops and reconnects automatically."
    ),
    "faq_security_logs": (
        "<b>We don't log your activity.</b> We don't record which sites you open, and we don't "
        "store the contents of your traffic — the tunnel is opaque to us."
    ),
    "faq_security_encryption_many": (
        "<b>Encryption.</b> The connection is protected by modern protocols ({protocols}), "
        "and the traffic can't be read from the outside."
    ),
    "faq_security_encryption_one": (
        "<b>Encryption.</b> The connection is protected by a modern protocol ({protocols}), "
        "and the traffic can't be read from the outside."
    ),
    "faq_security_notes": (
        "<b>Only you can see your key notes</b> — they just help you tell devices apart and are "
        "not shown to anyone."
    ),
    "faq_security_contact": "Still have privacy questions? Contact support.",
    "faq_support_contact": "Support: @ktotakmoje",
    "faq_support_include": "To help you faster, please include up front:",
    "faq_support_key_type": "• the key type ({protocols}) and its number;",
    "faq_support_key_number": "• the key number;",
    "faq_support_device_tried": (
        "• your device and app;\n"
        "• what you've already tried (see \"Why doesn't it work?\")."
    ),
    "faq_support_reply": "We usually reply within a day.",
    # Conjunctions for lists of protocol names built at render time.
    "list_and": "and",
    "list_or": "or",
    "faq_not_found": "Answer not found.",
    # ── errors ────────────────────────────────────────────────────────────────
    "internal_error": "An internal error occurred. Please try again later.",
    "message_truncated_suffix": "...truncated",
    "cancel_done": "Operation cancelled.",
    # ── start handler ─────────────────────────────────────────────────────────
    "blocked_no_request": "A new request has not been created yet. Wait for the admin's decision.",
    "blocked_request_created": "Your new access request has been submitted. Wait for the admin's decision.",
    "blocked_request_pending": "Your new request is already pending admin review.",
    "request_already_processed": "Request already processed. Wait for the admin's decision.",
    "request_created": "Access request submitted. Wait for the admin's decision.",
    "superadmin_claim_success": "✅ Done: you are now the superadmin of this bot. Continue the setup in the admin panel: /admin",
    "superadmin_claim_failed": "This link is invalid or has already been used.",
    "request_pending": "Your request is already pending admin review.",
    "request_cooldown": "You can send a new access request in {hours} h {minutes} min.",
    "trial_key_active": "You have an active trial key:\n\n{key_text}",
    "trial_offer": "You can request a 7-day trial access. An admin will review your request.",
    "notify_admin_new_request": (
        "<b>New access request</b>\n"
        "Telegram ID: <code>{user_id}</code>\n"
        "Username: {username}\n"
        "Request: #{request_id}"
    ),
    # ── admin handler ─────────────────────────────────────────────────────────
    "admin_panel_title": "Admin panel:",
    "moderator_panel_title": "Moderator panel:",
    "announce_prompt": "Send the announcement message. It will be delivered to approved users unchanged after confirmation.",
    "announce_confirm_prompt": "Send this announcement to users?\nRecipients among approved users: {count}\nThe message will be sent without any additional signature.",
    "announce_choose_roles": "Step 1/3. Choose recipient roles (multiple allowed), then \"Next\", or \"All roles\".",
    "announce_choose_protocols": "Step 2/3. Choose protocols (active access required), then \"Next\", or \"All protocols\".",
    "announce_choose_transports": "Step 3/3. Choose the VLESS transport, then \"Next\", or \"Any transport\".",
    "announce_confirm_prompt_segmented": "Send this announcement?\n{segment}\nRecipients: {count}\nThe message will be sent without any additional signature.",
    "seg_role_approved": "Approved",
    "seg_role_moderator": "Moderators",
    "seg_role_pending": "Pending",
    "seg_role_superadmin": "Superadmins",
    "seg_all": "all",
    "seg_select_one": "Select at least one option or tap \"All\".",
    "seg_summary_roles": "Roles: {value}",
    "seg_summary_protocols": "Protocols: {value}",
    "seg_summary_transports": "Transport: {value}",
    "btn_seg_all": "✅ All",
    "btn_seg_next": "Next ➡️",
    "announce_sending": "Sending...",
    "announce_sent": "Announcement sent.\nRecipients: {total}\nSuccessful: {success}\nFailed: {failed}\nBlocked the bot (skipped): {blocked}",
    "announce_cancelled": "Cancelled",
    "announce_stale": "Announcement already sent or expired.",
    "announce_schedule_prompt": "Enter send date and time in DD.MM.YYYY HH:MM format ({zone}):",
    "announce_invalid_time": "Invalid format or time in the past.\nEnter date and time in DD.MM.YYYY HH:MM format ({zone}):",
    "announce_session_expired": "Session expired, please start over.",
    "announce_scheduled": "Announcement scheduled.\nBatch #{batch_id}\nRecipients: {total}\nSend time: {time}",
    "announce_update_list": "Updating list...",
    "batch_cancelled": "Batch #{id} cancelled.",
    "batch_already_cancelled": "Batch #{id} was already cancelled.",
    "batch_resume_sending": "Resuming delivery...",
    "batch_processed": "Batch #{id} processed.\nRecipients: {total}; successful: {success}; failed: {failed}; blocked the bot (skipped): {blocked}.",
    "request_already_processed_msg": "Request already processed.",
    "request_approved_msg": "Request approved.",
    "request_rejected_msg": "Request rejected.",
    "notify_approved": "Your request has been approved. Send /start to open the menu.",
    "notify_rejected": "Your request has been rejected.",
    "user_approved_msg": "User approved.",
    "processing": "Processing...",
    "blocking": "Blocking...",
    "unblocking": "Unblocking...",
    "user_already_blocked": "User is already blocked.",
    "user_already_unblocked": "User is not blocked.",
    "user_role_changed_since": "The user's role has changed since — nothing was done. The current actions are below.",
    "user_blocked_success": "User blocked.\nVPN keys disabled: {keys}\nProxy accesses disabled: {proxies}\nErrors: 0\nThe user can now only use /start to submit a new request.",
    "user_blocked_with_errors": "User blocked in the bot, but not all server access could be revoked automatically.\nVPN keys disabled: {keys}\nProxy accesses disabled: {proxies}\nErrors: {errors}\nCheck Xray/AWG/SOCKS5/MTProto runtime and config manually.",
    "static_mtproto_block_warning": "⚠️ MTProto is running in static mode: the shared secret remains active for all users. To revoke access rotate MTPROTO_SECRET and restart the proxy.",
    "notify_user_blocked": "Your access has been blocked by the admin.",
    "action_stale": "Action expired, please start over",
    "action_stale_msg": "Action expired, please start over.",
    "mtu_invalid": "Invalid MTU value: {min}–{max}",
    "mtu_prompt": "Choose MTU for the key:",
    "mtu_custom_prompt": "Enter MTU ({min} to {max}):",
    "mtu_enter_integer": "Enter an integer between {min} and {max}:",
    "fp_prompt": "Choose fingerprint for the key:",
    "fp_change_prompt": "Select new fingerprint:",
    "fp_invalid": "Unsupported fingerprint value",
    "fp_updated": "Fingerprint updated.",
    "expiry_invalid": "Invalid period: 1–{max} days",
    "expiry_prompt": "Choose key validity period:",
    "expiry_custom_prompt": "Enter number of days (1 to {max}):",
    "days_enter_integer": "Enter an integer number of days (1 to {max}):",
    "days_enter_range": "Enter a number from 1 to {max}:",
    "key_note_prompt": "Enter a note for the key or send <code>-</code> to leave it empty.",
    "choose_key_type": "Choose protocol:",
    "choose_vless_transport": "Choose VLESS transport:",
    "btn_vless_tcp": "VLESS (TCP) (basic)",
    "btn_vless_http": "VLESS (HTTP) (alternative)",
    "vless_http_unavailable": "VLESS (HTTP) is temporarily unavailable.",
    "choose_xhttp_profile": "Choose the XHTTP transport profile:",
    "xhttp_profile_invalid": "Unknown transport profile.",
    "xhttp_profile_base_name": "📄 Basic (recommended)",
    "xhttp_profile_base_desc": "Universal mode. The best balance of speed and stability, suitable for most users.",
    "xhttp_profile_multi_name": "🔀 Multi-connection",
    "xhttp_profile_multi_desc": (
        "Use it if the connection slows down or drops over time. Rotates background "
        "sessions automatically without tearing down the VPN. Slower than Basic.\n"
        "(Not to be confused with the system killing the app to save battery)."
    ),
    "xhttp_profile_antisib_name": "🛡 Anti-blocking",
    "xhttp_profile_antisib_desc": (
        "The \"last resort\" mode. Helps when the VPN is dropped in the very first "
        "second of the connection. Turn it on only if no other preset works — "
        "it is the slowest mode."
    ),
    "creating_key": "Creating key...",
    "key_unknown_type": "Unknown key type.",
    "admin_delivered_awg": "Admin has issued you AWG key #{id}.\n\n{config_text}",
    "admin_delivered_xray": "Admin has issued you Xray key #{id}.\n\n{config_text}",
    "trial_no_pending": "No pending trial access requests.",
    "trial_list_title": "<b>Trial access requests:</b>",
    "trial_approved_msg": "Trial key issued. Config sent to user.",
    "trial_rejected_msg": "Trial access request rejected.",
    "trial_quota_resetting": "Resetting quota...",
    "trial_quota_reset": "Trial access quota reset.",
    "updating_stats": "Updating statistics...",
    "updating_proxy_status": "Updating status...",
    "updating_server_status": "Updating server status...",
    "updating_diagnostics": "Updating diagnostics...",
    "updating_proxy_stats": "Updating proxy statistics...",
    "moderator_role_removed": "Moderator role removed. User is now a regular approved user.",
    "moderator_role_assigned": "User set as moderator.",
    "admin_unote_current": " Current: <code>{note}</code>",
    "admin_unote_prompt": "Enter a note for user <code>{user_id}</code> or send <code>-</code> to clear it.{current}",
    "cannot_issue_to_blocked": "Cannot issue a key to a blocked user",
    # ── keys handler ──────────────────────────────────────────────────────────
    "revoke_prompt": "Revoke key #{key_id}? Access will be disabled.",
    "delete_prompt": (
        "Permanently delete key #{key_id}? Access will be disabled on the server, "
        "the key record and its statistics will be removed from the bot. This action cannot be undone."
    ),
    "executing": "Executing...",
    "config_already_sent": "The configuration file has already been sent.",
    "key_revoked": "Key revoked.",
    "key_deleted": "Key permanently deleted.",
    "key_deleted_with_list": "Key permanently deleted.\n\n{list}",
    # ── all-in-one subscription (bundles) ─────────────────────────────────────
    # ── relay ("via relay" keys) ─────────────────────────────────────────────
    "relay_marker": "via relay",
    "choose_relay_route": (
        "<b>How should the key connect?</b>\n\n"
        "<b>Direct</b> — the key connects to the server itself. The usual choice.\n\n"
        "<b>Via relay</b> — the key connects through an intermediate server. "
        "Pick it if the direct connection does not work or works poorly."
    ),
    "btn_route_direct": "Direct",
    "btn_route_via": "Via {label}",
    "relay_unavailable": "This relay is currently unavailable. Choose another way to connect.",
    "err_relay_unavailable": (
        "Relay «{relay}» is currently unavailable, so this key's link cannot be shown. "
        "Contact the administrator."
    ),
    "relay_alert_down": "🔴 <b>Relay «{label}» ({name}) is down</b>\n{reason}. Direct keys are not affected.\nCheck: {host}:{port}",
    "relay_alert_recovered": "🟢 <b>Relay «{label}» ({name}) is fine again</b>\n{reason}\nCheck: {host}:{port}",
    # ── host invariants (scripts/vpn-bot-host-check, docs/host-state.md) ────────
    "host_check_alert": (
        "🛑 <b>Host state: the {role} server changed</b>\n"
        "Check of {at}: BEATEN/MISMATCH {fatal}, LATENT {latent}. New:\n"
        "{lines}\n\n"
        "BEATEN/MISMATCH — a value the repo sets is not in effect; the next deploy stops in Phase 1. "
        "LATENT — right now, but it flips once the winning file is gone. "
        "Rows: /var/lib/vpn-bot-host-check/last.json, docs/host-state.md."
    ),
    "host_check_finding": "• <b>{verdict}</b> {family} {setting}{text}",
    "host_check_alert_more": "• … and {count} more (see last.json)",
    "host_check_cleared": (
        "✅ <b>Host state: the {role} server is back in line</b>\n"
        "Check of {at}: no BEATEN/MISMATCH any more."
    ),
    # ── SSH port migration (SSH_PORT, docs/host-state.md#the-ssh-port) ──────────
    "ssh_port_started": (
        "🔐 <b>The SSH port is moving: {old} → {new}</b>\n"
        "SSH is on port {new} too now — connect there with a new session and press «Confirm».\n"
        "Port {old} stays open and closes only once {new} is proven to work from outside: "
        "this confirmation, a connection from outside in the sshd log, or main's probe (relay). "
        "Phase 1 since {since}."
    ),
    "ssh_port_done": (
        "✅ <b>The SSH port moved: {old} → {new}</b>\n"
        "Proof: {proof}. Port {old} is closed ({at})."
    ),
    "ssh_port_cancelled": (
        "↩️ <b>SSH port move called off</b>\n"
        "SSH_PORT is {old} again: port {new} was dropped, {old} was never closed."
    ),
    "btn_ssh_port_confirm": "✅ Confirm: I am in on port {port}",
    "ssh_port_confirmed_alert": "Done: port {port} confirmed. The old port closes now.",
    "ssh_port_confirmed": "🔐 Port {port} confirmed.\n<code>{line}</code>",
    "ssh_port_confirm_stale": "This SSH port migration is not waiting for a confirmation any more.",
    "ssh_port_confirm_failed": "vpn-bot-ssh-port refused the confirmation — the bot's log says why.",
    # ── UFW (docs/host-state.md#the-firewall-ufw) ────────────────────────────
    "ufw_deadman_pending": (
        "🧱 <b>UFW: a change waits for a confirmation</b>\n"
        "{changes}\n"
        "Connect to SSH (port {ports}) with a <b>new</b> connection and press «Confirm». "
        "A connection from outside in the sshd log counts too. Without a proof the change is reverted at {deadline}."
    ),
    "ufw_deadman_confirmed": "✅ <b>UFW: the change is confirmed</b>\n{changes}\nProof: {proof} ({at}).",
    "ufw_deadman_reverted": (
        "↩️ <b>UFW: the change was reverted</b>\n{changes}\n"
        "There was no proof — the previous policy is back ({at}). The next apply tries again."
    ),
    "btn_ufw_confirm": "✅ Confirm: SSH answers",
    "ufw_confirmed_alert": "Done: the UFW change stays.",
    "ufw_confirmed": "🧱 UFW change confirmed.\n<code>{line}</code>",
    "ufw_confirm_stale": "This UFW policy change is not waiting for a confirmation any more.",
    "ufw_confirm_failed": "vpn-bot-ufw-apply refused the confirmation — the bot's log says why.",
    "module_firewall_ok": "🧱 UFW: {summary}",
    "module_firewall_failed": (
        "⚠️ UFW did not converge on the set: {summary}. The protocol is switched; the next deploy catches the "
        "firewall up (bot.log has the details)."
    ),
    "module_uninstall_ufw_by_helper": (
        "• vpn-bot-ufw-apply removes the protocol's rules right after the removal: the marker takes the module "
        "out of the UFW set"
    ),
    # ── the relay screen (admin → «🛰 Relays») ─────────────────────────────────
    "btn_relays": "🛰 Relays",
    "relays_title": "<b>🛰 Relays</b>",
    "relays_intro": "A relay is an intermediate server that forwards traffic to this server; a key «via relay» differs from a direct one only by the address in its link and a marker in its name. Every relay is here — installed by the bot or set up by hand. The bot looks after a relay with an agent itself over SSH (update, ports and target, removal from its host); a relay without one works as before — an agent can be connected from its page, the keys do not change. A new relay is added with one command: «➕ Add a relay».",
    "relays_empty": "No relays yet. «➕ Add a relay» gives one command for a new server — then the relay can be chosen when a key is created.",
    "relays_list_line": "{icon} <b>{label}</b> · {name} → {host}\n{state} · active keys: {keys}\nHanding out keys: {policy}\nHealth: {health}\nManaged: {managed}",
    "relay_state_on": "enabled",
    "relay_state_off": "disabled",
    "relay_health_none": "not yet",
    "relay_card_title": "<b>🛰 Relay «{label}»</b>",
    "relay_field_name": "Name",
    "relay_name_immutable": "(cannot be changed)",
    "relay_field_label": "Marker in key names",
    "relay_field_host": "Host for links",
    "relay_field_source_ips": "Source IPs",
    "relay_field_state": "State",
    "relay_field_policy": "Handing out keys",
    "relay_field_keys": "Active keys",
    "relay_field_health": "Health",
    "relay_field_note": "Note",
    "btn_relay_add": "➕ Add a relay",
    "btn_relays_back": "⬅️ Back to relays",
    "btn_relay_edit_host": "✏️ Host for links",
    "btn_relay_edit_src": "✏️ Source IPs",
    "btn_relay_edit_label": "✏️ Rename",
    "btn_relay_edit_note": "✏️ Note",
    "btn_relay_disable": "⏸ Disable",
    "btn_relay_enable": "▶️ Enable",
    "btn_relay_check": "🔍 Check now",
    "btn_relay_delete": "🗑 Delete",
    "btn_relay_add_source_ip": "➕ Add {ip} to source IPs",
    "btn_relay_delete_confirm": "🗑 Delete the relay",
    "btn_relay_delete_with_keys": "🗑 Delete the keys and the relay",
    "btn_relay_disable_instead": "⏸ Disable instead of deleting",
    "relay_add_name_prompt": "<b>New relay — step 1 of 3: name</b>\n\nThe name is written into every key of this relay and never changes afterwards. Lowercase Latin letters, digits and hyphens, up to 32 characters — e.g. <code>ru2</code> or <code>msk-2</code>. Send a name or press the button.",
    "relay_add_host_prompt": "<b>Step 2 of 3: the host for links of relay {name}</b>\n\nThe relay's public DNS name — what the keys' links will point at, e.g. <code>relay.example.net</code> (an A record to the relay's IP, not proxied). Moving the relay to another IP is then an A-record change, not a re-import of keys. An IPv4 address works too, but a burned IP has to be changed at every client. The address for SSH is asked separately, at the end.",
    "relay_try_again": "Please try again.",
    "relay_saved": "✅ Saved.",
    "relay_saved_short": "Saved",
    "relay_unchanged": "Nothing changed.",
    "relay_host_changed": (
        "✅ Host changed to {host}.\n\n"
        "Subscriptions already point at the new address. Single relay keys ({count}) have to be "
        "re-imported — their links still hold the old address. Use a DNS name to avoid this."
    ),
    "relay_suggest_source_ip": (
        "ℹ️ The host is the IPv4 address {ip}, which is not among the source IPs. A relay usually "
        "sends its traffic from that same address — you can add it with the button below."
    ),
    "relay_edit_host_prompt": "New host for links of «{label}» (now {value}): a DNS name (better) or an IPv4 address. Subscriptions follow it by themselves, single keys have to be re-imported.",
    "relay_edit_src_prompt": (
        "New source IPs for «{label}» (now {value}): IPv4 or CIDR, comma-separated. "
        "The whole list is replaced."
    ),
    "relay_edit_label_prompt": "New name (marker) for «{label}» (now {value}) — how the relay is shown in lists and in key names, right before the flag: up to 16 characters, emoji allowed, e.g. <code>🇷🇺➜</code>. The name {name} in the keys does not change.",
    "relay_edit_note_prompt": (
        "Note for «{label}» (now {value}), on one line. Send <code>-</code> to clear it."
    ),
    "relay_check_running": "Checking…",
    "relay_delete_confirm": "Delete relay «{label}» ({name})? No keys go through it.",
    "relay_delete_impact": (
        "<b>Keys issued through relay «{label}» ({name}): {keys}</b>, of them {bundle_keys} "
        "in subscriptions ({bundles}).\n\n"
        "<b>Delete the keys and the relay</b> — each key is deleted exactly as from its own screen; "
        "subscriptions keep their other keys.\n"
        "<b>Disable instead of deleting</b> — the keys are kept but do not work until the relay is enabled again."
    ),
    "relay_deleting": "Deleting…",
    "relay_deleted": "🗑 Relay «{label}» deleted. Keys deleted: {count}.",
    "relay_delete_failed": (
        "⚠️ Relay «{label}» was not deleted.\n"
        "Keys deleted: {deleted}, left: {remaining}.\n"
        "Key #{key_id} could not be deleted: {error}\n\n"
        "Repeat the deletion to continue."
    ),
    "relay_delete_blocked": (
        "⚠️ Relay «{label}» was not deleted: {remaining} keys still go through it. Repeat the deletion."
    ),
    "relay_disabled_instead": "⏸ Relay «{label}» disabled, the keys are kept.",
    "err_relay_not_found": "Relay not found — it may have been deleted already.",
    "err_relay_name_invalid": (
        "«{value}» is not a valid name: lowercase Latin letters, digits and hyphens, "
        "starting with a letter or digit, up to 32 characters."
    ),
    "err_relay_name_taken": "A relay named «{value}» already exists.",
    "err_relay_name_used_by_keys": (
        "The name «{value}» is already written into keys (deleted ones included). Pick another one — "
        "otherwise those old keys would start pointing at the new relay."
    ),
    "err_relay_label_invalid": (
        "«{value}» is not a valid marker: 1 to 16 characters on one line, no control characters."
    ),
    "err_relay_label_taken": "The marker «{value}» is already used by another relay.",
    "err_relay_host_invalid": "«{value}» is neither a DNS name nor an IPv4 address (IPv6 is not supported).",
    "err_relay_host_required": "Enter the relay's host.",
    "err_relay_source_ips_invalid": (
        "«{value}» is neither an IPv4 address nor a CIDR network. Example: 203.0.113.7 or 203.0.113.0/28 "
        "(IPv6 is not supported)."
    ),
    "err_relay_source_ips_required": "Enter at least one address.",
    "err_relay_note_invalid": "The note must be a single line of at most {max} characters.",
    "err_relay_key_type_undeletable": "This key cannot be deleted together with the relay.",
    # ── the ONE relay screen: agent, pairing, health (bot/handlers/admin_relays.py) ──
    "relays_pending_title": "<b>Waiting to connect:</b>",
    "relay_pending_line_new": "⏳ {name} — a new relay, the code is valid until {until}",
    "relay_pending_line_attach": "⏳ {name} — an agent to connect, the code is valid until {until}",
    "relay_health_line": "{icon} {reason} ({time})",
    "relay_reason_ok": "TCP ✓ · UDP {udp}",
    "relay_reason_ok_agent": "TCP ✓ · UDP {udp} · agent ✓",
    "relay_reason_behind_hub": "behind the hub: fallback mode, not reachable from main directly — expected, no alerts",
    "relay_reason_tcp_down": "TCP {port} through the relay fails — keys through the relay do not work",
    "relay_reason_udp_down": "UDP {port} (Hysteria2) through the relay fails",
    "relay_reason_tcp_udp_down": "TCP {port} and UDP {udp_port} through the relay fail — keys through the relay do not work",
    "relay_reason_agent_unreachable": "traffic passes, but the agent does not answer: {error}",
    "relay_reason_agent_check": "traffic passes, but the check on the relay itself (vpn-relay-apply check) failed: exit {rc}",
    "relay_alert_warn": "🟡 <b>Relay «{label}» ({name}): {reason}</b>\nKeys through the relay work; the bot cannot manage the relay until the agent answers.\nCheck: {host}:{port}",
    "relay_field_managed": "Managed",
    "relay_managed_agent": "agent {version}",
    "relay_managed_none": "⚠️ no agent",
    "relay_managed_uninstalled": "⚠️ uninstalled on the relay, the record is left",
    "relay_no_agent_hint": "The relay was set up by hand: the bot edits its fields but cannot update it, change its target or ports or remove it from its host. «🔗 Connect an agent» gives one command for that server — the name, the host for links, the marker and the keys stay the same.",
    "relay_attach_pending": "⏳ The agent code is valid until {until} — «⏳ Agent code».",
    "relay_agent_block": "SSH: {ssh} · target: {target} · {ports}",
    "relay_agent_status_none": "The agent's status has not been asked yet — «🔍 Check now».",
    "relay_agent_status_at": "The agent's status as of {at}:",
    "relay_agent_status_live": "• DNAT currently to {target}",
    "relay_agent_status_units": "• units: {units}",
    "relay_agent_status_check": "• vpn-relay-apply check: exit {rc}",
    "relay_agent_status_version": "• version: {version}",
    "relay_agent_status_update": "• last update: {state} — {message}",
    "relay_agent_status_input": "• input filter: {status}",
    "relay_agent_status_personal_keys": "• root's personal SSH keys (no command=): {count}",
    "relay_agent_status_jump": "• jump line (hub): {open}",
    "relay_route_hub_flag": "🛟 SSH to the agent goes through hub {hub} («via hub»)",
    "relay_route_hub_mode": "🛟 SSH to the agent goes through hub {hub} (fallback mode)",
    "relay_route_no_hub": "⚠️ SSH to the agent must go through the hub, but there is no hub — assign one in «🛟 Fallback mode»",
    "btn_relay_via_hub_on": "🛟 Via hub: on",
    "btn_relay_via_hub_off": "🛟 Via hub: off",
    "btn_relay_input_confirm": "🛡 Confirm the input filter",
    "relay_via_hub_saved_on": "✅ «{label}»: the agent is always reached through the hub.",
    "relay_via_hub_saved_off": "✅ «{label}»: the agent is reached directly (through the hub only in the fallback mode).",
    "relay_via_hub_sync_failed": "⚠️ The hub's jump line could not be written: {error}\nThe bot writes it on the first call through the hub.",
    "relay_input_confirming": "Confirming the input filter…",
    "relay_input_confirmed": "✅ The input filter is confirmed by a new SSH session of the bot: {status}",
    "relay_input_confirm_failed": "❌ The input filter could not be confirmed: {error}",
    "relay_host_ipv4_hint": "⚠️ The host for links is an IPv4 address: if it gets blocked, every client has to change it. A DNS name is better («✏️ Host for links»).",
    "relay_host_ipv4_warning": "⚠️ This is an IPv4 address: if it gets blocked, every client has to change it. With a DNS name an A-record change is enough.",
    "btn_relay_attach": "🔗 Connect an agent (keys stay the same)",
    "btn_relay_attach_code": "⏳ Agent code",
    "btn_relay_agent_update": "⬆️ Update the agent",
    "btn_relay_agent_forward": "⚙️ Ports / target",
    "btn_relay_detach": "🔌 Disconnect the agent",
    "btn_relay_detach_keep": "🔌 Disconnect, leave the relay as it is",
    "btn_relay_detach_uninstall": "🧹 Disconnect and uninstall on the relay",
    "btn_relay_delete_uninstall": "🗑 Uninstall on the relay and delete",
    "btn_relay_delete_with_keys_uninstall": "🗑 Uninstall on the relay, delete the keys and the relay",
    "btn_relay_delete_record": "🗑 Delete only the record",
    "btn_relay_page": "🛰 Relay page",
    "btn_relay_back_short": "↩️ Back",
    "btn_relay_connect": "🔌 Connect",
    "btn_relay_cancel_pairing": "✖️ Cancel the code",
    "btn_relay_retry": "🔌 Connect again",
    "btn_relay_use_name": "Use «{name}»",
    "btn_relay_use_target": "🎯 {target}",
    "btn_relay_keep_ipv4": "Keep the IP {host}",
    "relay_add_host_ipv4": "⚠️ {host} is an IPv4 address. If it gets blocked, every client has to change it (single keys by a re-import). With a DNS name an A-record change is enough.\n\nSend a DNS name or keep the IP with the button.",
    "relay_add_target_prompt": "<b>Step 3 of 3: where to forward</b>\n\nRelay <b>{name}</b> (links → {host}) will forward traffic to the main server by its DNS name (not by IP: a new IP is an A-record change, the relay re-resolves the name itself). Press the button or send another name.",
    "relay_add_target_prompt_none": "<b>Step 3 of 3: where to forward</b>\n\nRelay <b>{name}</b> (links → {host}) forwards traffic to the main server by its DNS name (not by IP). Send this server's DNS name (e.g. <code>vpn.example.com</code>).",
    "relay_attach_target_prompt": "Relay «{label}» forwards traffic to the main server by its DNS name. Send this server's DNS name (e.g. <code>vpn.example.com</code>) — the agent gets it.",
    "relay_pairing_new": "🛰 <b>New relay {name}</b>\nLinks → <code>{host}</code> · target: <code>{target}</code> · {ports} · the code is valid until {until}\n\n1. On the new server (Ubuntu 24.04, root) run one line:\n{command}\n\n2. The installer asks only for this code (it is already in the line) and prints the relay's address for SSH at the end.\n3. Press «🔌 Connect» and send that address — the bot connects over SSH, checks TCP and UDP and adds the relay.",
    "relay_pairing_attach": "🔗 <b>An agent for relay «{label}» ({name})</b>\nTarget: <code>{target}</code> · {ports} · the code is valid until {until}\n\nThe relay's name, host for links, marker and keys stay the same.\n\n1. On that relay (root) run one line — the installer adopts a relay set up by hand (the old files and tables go to /var/backups/vpn-relay/, forwarding is not interrupted):\n{command}\n\n2. Press «🔌 Connect» and send the relay's address for SSH the installer prints. It must equal the relay's host or be in its source IPs — the bot refuses another server.",
    "relay_pairing_cancelled": "Code cancelled",
    "relay_ask_address": "Send the relay's address for SSH: <code>IP</code> or <code>IP:ssh-port</code> (or a DNS name). The installer printed it at the end.",
    "relay_connecting": "⏳ Connecting to the relay over SSH, checking TCP and UDP…",
    "relay_paired": "✅ <b>Relay «{label}» ({name}) added</b>\nLinks → <code>{host}</code> · SSH: <code>{ssh}</code>\nCheck through the relay: {checks}\nSource IPs (excluded from the anomaly detector): {sources}\n{health}",
    "relay_paired_health_on": "Health check: every {interval} s — traffic and the agent, an alert to the superadmins when the state changes.",
    "relay_paired_health_off": "The health check is off (RELAY_HEALTH_INTERVAL=0 in .env) — there will be no alerts.",
    "relay_paired_host_mismatch": "⚠️ The host for links {host} points at {resolved} right now, not at this relay. Keys through the relay will not work until the A record is fixed.",
    "relay_host_unresolved": "nothing (the name does not resolve)",
    "relay_attached": "✅ <b>Agent connected to relay «{label}» ({name})</b>\nThe name, the host for links (<code>{host}</code>), the marker and the keys did not change.\nSSH: <code>{ssh}</code> · check through the relay: {checks}\n{sources}\n{health}",
    "relay_attached_sources_added": "Source IPs extended with: {sources}",
    "relay_attached_sources_same": "Source IPs did not change.",
    "relay_checks": "TCP: {tcp}, UDP: {udp}",
    "relay_checks_via_hub": "TCP: {tcp}, UDP: {udp} (the relay's own check, via the hub)",
    "relay_checks_ok": "ok",
    "relay_checks_fail": "FAIL",
    "relay_check_failed_pairing": "❌ The relay answered, but traffic through it does not reach this server: {checks}.\nNothing was changed. Check the main server's firewall and the relay provider's, then connect again.",
    "relay_connect_failed": "❌ Could not connect: {error}\nNothing was changed.",
    "relay_reauth": "The TOTP confirmation expired — start the action again with its button.",
    "relay_check_result": "{icon} {host}: {reason}",
    "relay_update_title": "<b>⬆️ Updating relay {name}</b>",
    "relay_update_legacy": "agent {version} — the step-by-step progress appears after this update",
    "relay_update_plan_note": "A deploy of the newest release on the relay: the tests run on the relay itself (~13 min on 1 vCPU; skipped right after a green CHECK=1). Any failure rolls the relay back to the previous version.",
    "btn_relay_update_confirm": "✅ Confirm",
    "relay_agent_updating": "Updating the agent…",
    "relay_agent_updated": "✅ Update: {message}",
    "relay_agent_update_failed": "❌ The update failed: {error}",
    "relay_agent_update_failed_cause": "❌ The relay update did not go through.",
    "deploy_report_ok": "✅ The update is installed: {old} → {new}.",
    "deploy_report_ok_plain": "✅ The update is installed.",
    "deploy_report_rollback_ok": "✅ The previous version is back: {old} → {new}.",
    "deploy_report_rollback_ok_plain": "✅ The previous version is back.",
    "deploy_report_undone_plain": "↩️ The update failed, the previous version is back.",
    "deploy_report_rollback_plan": "{old} runs now. The rollback puts {new} back.",
    "deploy_report_rollback_plan_plain": "A rollback to an earlier version of the bot.",
    "deploy_fail_cause": "<b>Cause:</b> {cause}",
    "deploy_fail_step": "Deploy step: {step}",
    "deploy_fail_step_unknown": "Deploy step: unknown (neither the deploy's marker nor the result's text names it)",
    "deploy_fail_lines": "Lines from the deploy log:",
    "deploy_fail_findings": "<b>Host check findings:</b>",
    "deploy_finding_beaten": "• {setting}: {file}:{line} = {value} beats the repo value {repo_value} of {repo_file}",
    "deploy_tests_oom_peak_mib": "{n} MiB",
    "deploy_fail_log": "Full log on the server: {path}",
    "deploy_reason_busy": "another deploy is already running (the lock is held) — wait for it to finish and retry",
    "deploy_reason_fetch": "git fetch failed — the server cannot reach the repository",
    "deploy_reason_dns": "DNS does not work on the server (names do not resolve; nothing changed)",
    "deploy_reason_egress": "the server cannot reach most of the internet — its hoster's problem (nothing changed)",
    "deploy_reason_preflight": "a deploy precondition failed (before the tests; nothing changed)",
    "deploy_reason_no_venv": "the test venv could not be built (no ensurepip / python3-venv, or PyPI unreachable; nothing changed)",
    "deploy_reason_tests": "the release's tests failed on the server (ruff / compileall / pytest; nothing changed)",
    "deploy_reason_checks": "a Phase 1 check stopped the deploy (drift, host files, SSH, …; nothing changed)",
    "deploy_reason_upstream": "after the restart the upstream (main) stopped answering from the relay — rolled back",
    "deploy_reason_rolled_back": "a Phase 2 step failed — rolled back to the previous version",
    "deploy_reason_failed": "the deploy ended with an error",
    "deploy_reason_timeout": "the deploy did not finish in time (it may still run: systemctl status vpn-bot-deploy)",
    "deploy_reason_tests_oom": "tests: the memory limit was exceeded — pytest was killed in its own cgroup (production untouched), no re-run: not a flaky test; Phase 1 stopped, nothing changed",
    "deploy_reason_oom_killed": "the deploy was killed for lack of memory (OOM): systemd stopped vpn-bot-deploy and no deploy result was printed",
    "deploy_reason_stalled": "the deploy printed nothing for too long — it looks hung; stopped waiting, the deploy itself was not stopped (systemctl status vpn-bot-deploy)",
    "deploy_fail_step_oom_killed": "Deploy step: the deploy was killed for lack of memory (OOM) before its result marker (journalctl -u vpn-bot-deploy)",
    "deploy_tests_oom_at": "Tests: memory limit exceeded at test {n} of {total}: {nodeid}",
    "deploy_tests_oom_collecting": "Tests: memory limit exceeded while collecting the tests",
    "deploy_tests_oom_before": "Tests: memory limit exceeded before the first test started",
    "deploy_tests_oom_limit": "Limit: MemoryMax={memory_max}, MemorySwapMax={swap_max}; peak: {peak}",
    "deploy_tests_oom_peak_unknown": "unknown (no memory.peak)",
    "deploy_step_preflight": "pre-deploy checks",
    "deploy_step_fetch": "fetching the revision",
    "deploy_step_tests": "tests",
    "deploy_step_checks": "Phase 1 checks",
    "deploy_step_backup": "backup",
    "deploy_step_install": "install",
    "deploy_step_restart": "restart",
    "deploy_step_verify": "verify after the restart",
    "deploy_warn_flaky_tests": "FLAKY TESTS: failed in Phase 1 and passed when only they were run again — the deploy went on, the tests need fixing",
    "deploy_warn_upstream_preexisting": "upstream unreachable before and after the deploy (not caused by it: main does not answer from this relay)",
    "deploy_warn_conntrack_missing": "The <code>conntrack</code> package could not be installed on the relay: after a switch to another upstream clients reconnect after their own timeouts, not at once. The next relay update tries again",
    "deploy_warn_no_personal_key": "<b>root's authorized_keys on the relay holds no personal key of yours</b> — key-only login NOT enabled and the SSH port NOT moved until you add your own key («🔑 Add my SSH key» on the relay's page)",
    "deploy_warn_tests_unlimited": "the tests ran without a memory limit (no cgroup limit on this host; pytest still goes first to the OOM killer)",
    "relay_agent_ask_forward": "Now: {current}\n\nSend the new target and ports in the same form: <code>vpn.example.com tcp=443 udp=443</code> (tcp/udp may be left out — they stay as they are). If the new target does not answer, the relay rolls the change back itself.",
    "relay_agent_applying": "⏳ Applying on the relay…",
    "relay_agent_forward_done": "✅ Forwarding changed.",
    "relay_agent_forward_failed": "❌ Not applied: {error}",
    "relay_agent_forward_format": "Format: <code>vpn.example.com tcp=443 udp=443</code>",
    "relay_detach_confirm": "🔌 <b>Disconnect the agent of relay «{label}» ({name})?</b>\nThe relay and its keys stay; the bot stops managing it over SSH (update, ports, removal from its host) — like a relay set up by hand. An agent can be connected again.\n\n«🧹 Disconnect and uninstall on the relay» also runs uninstall on the relay: its forwarding goes, and keys through the relay stop working until it is set up again.",
    "relay_detaching": "Disconnecting…",
    "relay_detached": "🔌 The agent of relay «{label}» is disconnected. The relay and its keys are in place; nothing was removed on the relay itself.",
    "relay_detached_uninstalled": "🧹 The agent of relay «{label}» is disconnected and the relay was uninstalled: it forwards nothing any more. The relay and its keys stay in the list — switch it off or delete it if it is no longer needed.",
    "relay_detach_uninstall_failed": "❌ The relay did not run uninstall: {error}\nThe agent was not disconnected. It can be disconnected without uninstall.",
    "relay_unreachable": "❌ The relay did not run uninstall: {error}\n\nNothing was deleted. If the relay no longer exists, only the record can be deleted — nothing is removed on the relay itself (its forwarding to this server stays until it is removed by hand, docs/relay.md).",
    "relay_delete_uninstall_first": "Uninstall runs on the relay first (its forwarding to this server, the units, the agent and the bot's key go), then the record is deleted.",
    "relay_delete_no_agent_note": "The relay has no agent: only the record is deleted, nothing is removed on the relay itself.",
    "relay_deleted_record_only": "Nothing was removed on the relay itself — do it by hand (docs/relay.md).",
    "relay_delete_resume_hint": "Uninstall already ran on the relay; deleting again will not repeat it.",
    "relay_attach_other_server": "{value} is another server: it is not the host of relay «{name}» ({host}) and not in its source IPs. The agent was not connected. Run the command on that relay itself and send its address.",
    "relay_agent_already": "Relay {name} already has an agent.",
    "relay_busy": "Relay {name} is busy with another agent operation — try again in a minute.",
    "dangerous_relay_edit": "changing a relay",
    "dangerous_relay_delete": "deleting a relay",
    "dangerous_relay_connect": "connecting a relay with a pairing code",
    "dangerous_relay_detach": "disconnecting a relay's agent",
    # ── all-in-one kinds ──────────────────────────────────────────────────────
    "field_bundle_kind": "Kind",
    "bundle_kind_prompt": "<b>Choose the subscription kind:</b>",
    "bundle_kind_basic": "Basic",
    "bundle_kind_basic_desc_pair": "{members} — the two main protocols. Fits most people.",
    "bundle_kind_basic_desc_single": "{members} — the main protocol. Fits most people.",
    "bundle_kind_extended": "Extended",
    "bundle_kind_extended_desc": (
        "{members}. Key names carry "
        "circles — from the fastest to the slowest."
    ),
    # Composition members as the kind descriptions name them ({members} above).
    "bundle_part_vless_tcp": "VLESS (TCP)",
    "bundle_part_hysteria2": "Hysteria2",
    "bundle_part_hysteria2_alt": "Hysteria2 (as an alternative)",
    "bundle_part_vless_http": "three special VLESS (HTTP) profiles",
    "bundle_kind_relay_note": (
        "ℹ️ Every key of the subscription also gets a copy through each relay: {relays}."
    ),
    "bundle_kind_relay_note_some": "ℹ️ The subscription has keys through relays: {relays}.",
    "bundle_tpl_relays_every": "↳ Every key also through relays: {relays}.",
    "bundle_tpl_relays_some": "↳ Has keys through relays: {relays}.",
    "bundle_title": "All-in-One #{id}",
    "bundle_type_label": "All-in-One",
    "bundle_composition": "Contents",
    # «Состав» when the subscription serves nothing (bot/bundles.py: every server hidden
    # by its policy is served anyway — fail-open —, so: no active child, every relay off).
    "bundle_composition_nothing_served": "the subscription serves no key right now",
    "bundle_awg_separate": (
        "ℹ️ AmneziaWG is not part of the set and is issued as a separate key: "
        "a WireGuard config cannot be delivered over a subscription link."
    ),
    "bundle_marks_legend": (
        "⚠️ <b>The circle at the end of a key's name is its average speed and latency:</b> "
        "🟢 is the best, then 🟡, 🟠 and 🔴 get worse. "
        "Try switching the keys on in exactly that order."
    ),
    "bundle_fp_prompt": "Choose a fingerprint — it applies to every VLESS key in the subscription:",
    "bundle_fp_change_prompt": "Choose a new fingerprint — it applies to every VLESS key in the subscription:",
    "bundle_fp_updated": "Fingerprint updated on {count} subscription keys.",
    "bundle_create_confirm_title": "<b>Confirm subscription creation</b>",
    "creating_bundle": "Creating the subscription...",
    "bundle_created_title": "<b>Subscription created.</b>",
    "bundle_created_skipped": "Left out of the subscription (protocol currently disabled): {skipped}",
    "bundle_create_failed": "Could not create the subscription — please try again later.",
    "bundle_config_hint": (
        "Add the link to your client as a subscription (NekoBox, Hiddify, v2rayNG, …) — "
        "the client pulls in every protocol and keeps them updated."
    ),
    "bundle_config_secret_warning": "🔒 This link is an access credential. Do not forward it to anyone.",
    "bundle_config_unavailable": (
        "The public subscription address is not configured. Contact the administrator — "
        "the link can only be issued once the endpoint is published."
    ),
    "bundle_stats_title": "<b>Statistics for {title}</b>",
    "bundle_stats_total": "<b>Subscription total</b>",
    "bundle_stats_by_protocol": "<b>By protocol</b>",
    "bundle_stats_unavailable": "statistics unavailable",
    "bundle_stats_empty": "The subscription has no keys.",
    "bundle_revoke_prompt": (
        "Revoke subscription #{bundle_id}? All of its keys will be revoked and "
        "the subscription link will stop working."
    ),
    "bundle_delete_prompt": (
        "Permanently delete subscription #{bundle_id}? All of its keys will be disabled on the "
        "server and removed from the bot along with their statistics. This cannot be undone."
    ),
    "bundle_revoked": "Subscription revoked.",
    "bundle_deleted": "Subscription permanently deleted.",
    "unknown_action": "Unknown action",
    "edit_note_prompt": "New note for {type} #{id}. Send <code>-</code> to clear it.",
    "saving": "Saving...",
    "note_updated": "Note updated.",
    "trial_already_used": "You have already used your trial access.",
    "trial_choose_protocol": "Choose protocol for the trial key (7 days):",
    "trial_request_submitted": "Trial access request submitted. Waiting for admin's decision.",
    "trial_key_delivered_awg": "Your trial AWG key #{id} ({days} days). Use this file to connect.",
    "trial_key_delivered": "Your trial {label} key #{id} ({days} days) is approved!\n\n{config_text}",
    "trial_request_rejected_notify": "Unfortunately, your trial access request was rejected.",
    "trial_request_sent": "Request submitted!",
    "trial_no_access": "No access to this key.",
    "ensure_send_start": "Send /start first to create an access request",
    "access_not_approved": "Access not yet approved. Wait for the admin's decision.",
    "invalid_callback_btn": "Invalid callback button",
    "revoke_context_stale": "Revoke context expired, please reopen the key list",
    "delete_context_stale": "Delete context expired, please reopen the key list",
    "trial_admin_notify": (
        "<b>New trial key request</b>\n"
        "Telegram ID: <code>{user_id}</code>\n"
        "Protocol: {protocol}\n"
        "Request: #{req_id}"
    ),
    # ── proxy handler ─────────────────────────────────────────────────────────
    "socks5_unavailable": "SOCKS5 is currently unavailable",
    "mtproto_unavailable": "MTProto is currently unavailable",
    "proxy_action_stale": "Action expired",
    "proxy_stale_retry": "Action expired. Go back to the Proxy section and try again.",
    "executing_proxy": "Executing...",
    "proxy_unknown_type": "Unknown proxy type.",
    "proxy_cancelled": "Cancelled",
    "proxy_confirm_socks5": (
        "<b>Confirm SOCKS5 issuance</b>\n\n"
        "A personal Dante Linux user and SOCKS5 password will be created."
    ),
    "proxy_confirm_mtproto_managed": (
        "<b>Confirm MTProto issuance</b>\n\n"
        "An individual MTProto secret will be created. After MTProxy applies it, the user will receive "
        "a standard link and a link with random padding dd."
    ),
    "proxy_confirm_mtproto_static": (
        "<b>Confirm MTProto issuance</b>\n\n"
        "The bot will show static Telegram MTProto Proxy links. "
        "With a shared secret, individual server-side revoke for MTProto is not possible."
    ),
    # ── keyboard buttons (common) ─────────────────────────────────────────────
    "btn_my_keys": "🔑 My keys",
    "btn_create_key": "➕ Create key",
    "btn_proxy": "🌐 Proxy",
    "btn_help": "❓ Help",
    "btn_admin_panel": "🛡 Admin panel",
    "btn_back_to_menu": "Main menu",
    "btn_back_to_faq": "Back to FAQ",
    "btn_cancel": "Cancel",
    "btn_confirm": "Confirm",
    "btn_prev": "Previous",
    "btn_next": "Next",
    "btn_faq_connect": "How to connect?",
    "btn_faq_trouble": "Why doesn't it work?",
    "btn_faq_key_statuses": "What do key statuses mean?",
    "btn_faq_revoke_delete": "Revoke vs delete a key?",
    "btn_faq_expired": "What if my key has expired?",
    "btn_faq_device": "1 key ➜ 1 device?",
    "btn_faq_stats": "How to check key statistics?",
    "btn_faq_choice": "Which protocol to choose?",
    "btn_faq_fingerprint": "What is a fingerprint?",
    "btn_faq_mtu": "What is MTU?",
    "btn_faq_note_why": "Why add a note to a key?",
    "btn_faq_proxy": "What is a proxy?",
    "btn_faq_settings": "What's in Settings?",
    "btn_faq_server_restart": "Server restarting — is that normal?",
    "btn_faq_security": "Security & privacy",
    "btn_faq_support": "Support",
    "btn_keyboard_placeholder": "Choose an action",
    # ── settings & personal cabinet ───────────────────────────────────────────
    "btn_settings": "⚙️ Settings",
    "btn_settings_cabinet": "👤 Personal cabinet",
    "btn_settings_language": "🌐 Language: {lang}",
    "btn_settings_notifications": "Expiry notifications",
    "btn_back_to_settings": "‹ Back to settings",
    "lang_name_ru": "Русский",
    "lang_name_en": "English",
    "settings_title": "<b>⚙️ Settings</b>",
    "settings_intro": (
        "Your personal settings live here. Below is what each button does:\n\n"
        "👤 <b>Personal cabinet</b> — your profile and personal statistics: role, "
        "registration date, number of active keys and proxy accesses, total traffic.\n\n"
        "🌐 <b>Language</b> — the bot's interface language. Switches all messages and "
        "buttons between Russian and English for you only.\n\n"
        "🔔 <b>Expiry notifications</b> — reminders that a key is about to expire. You can "
        "turn them off if you don't need them. The notice about an already-expired key being "
        "automatically revoked is always delivered."
    ),
    "cabinet_title": "<b>👤 Personal cabinet</b>",
    "field_registered": "Registered",
    "cabinet_active_keys": "Active keys: {total}",
    "cabinet_active_keys_by_protocol": "Active keys: {total} ({protocols})",
    # Two scopes, always both, always labelled — see bot.formatters.owner_traffic_lines.
    "traffic_scopes_title": "<b>Traffic</b>",
    "traffic_scope_current": "  Current keys: ↓ {down} · ↑ {up} · total {total}",
    "traffic_scope_all_time": "  All time (including deleted keys): ↓ {down} · ↑ {up} · total {total}",
    "cabinet_proxy_count": "Proxy accesses: {count}",
    "settings_language_changed": "Language changed",
    "settings_notifications_on": "Expiry notifications enabled",
    "settings_notifications_off": "Expiry notifications disabled",
    "key_expiry_reminder": "Your {type} key #{id} expires in {days} {noun}.",
    "key_expired_revoked": "Your {type} key #{id} has expired — access was automatically revoked.",
    # ── keyboard buttons (admin) ──────────────────────────────────────────────
    "btn_approve": "Approve",
    "btn_reject": "Reject",
    "btn_server_status": "🖥 Server status",
    "btn_access_requests": "📋 Access requests",
    "btn_users": "👥 Users",
    "btn_key_stats": "📈 Key statistics",
    "btn_proxy_status": "🌐 Proxy: status & stats",
    "btn_modules": "⚙️ Protocol modules",
    "btn_maintenance": "🛠 Maintenance mode",
    "btn_backend_diagnostics": "🔍 Backend diagnostics",
    "btn_action_logs": "📜 Action logs",
    "btn_issue_key_to_user": "🔑 Issue key to user",
    "btn_trial_accesses": "🧪 Trial accesses",
    "btn_announcement": "📢 Announcement",
    "btn_announcement_recovery": "🔄 Announcement recovery",
    "btn_db_backup": "💾 Backup and restore",
    "btn_send_now": "Send now",
    "btn_schedule": "Schedule",
    "btn_approve_user": "Approve user",
    "btn_block": "Block",
    "btn_unblock": "Unblock",
    "btn_issue_key": "Issue key",
    "btn_reset_trial": "Reset trial access",
    "btn_user_keys": "User's keys",
    "btn_edit_note_user": "Edit note",
    "btn_set_moderator": "Set as moderator",
    "btn_remove_moderator": "Remove moderator role",
    "btn_to_users": "To users",
    "btn_block_confirm": "Confirm block",
    "btn_unblock_confirm": "Confirm unblock",
    "btn_refresh": "Refresh",
    "btn_anomaly_dismiss": "✅ I've read it",
    "btn_warp_alert_dismiss": "✅ Got it",
    # ── anomaly alert rolled up onto an all-in-one bundle ──────────────────────
    # Only the BUNDLE alert is translated. The per-key alert next to it is still
    # composed from literals in services/anomaly_detection.py and is deliberately
    # left byte-identical, so a single-key alert reads exactly as it always has.
    "anomaly_bundle_title": "⚠️ <b>Anomaly: bundle #{bundle_id} ({label})</b>",
    "anomaly_bundle_protocols": "Bundle keys affected: <b>{count}</b> ({names})",
    "anomaly_bundle_counts": "In the last {window}: <b>{nets} unique networks</b> ({ips} IP)",
    "anomaly_bundle_counts_concurrent": (
        "In the last {window}: <b>{nets} unique networks</b> ({ips} IP) "
        "(over the full {full_window}: {all_nets} networks / {all_ips} IP)"
    ),
    "anomaly_bundle_owner": "Owner: {owner}",
    "anomaly_bundle_networks": "Networks: <code>{groups}</code>",
    "anomaly_bundle_networks_window": "Networks ({window}): <code>{groups}</code>",
    "anomaly_bundle_auto_revoked": "🔒 <b>Bundle keys revoked automatically: {count}</b>",
    "anomaly_bundle_revoke_failed": "⚠️ Auto-revoke failed ({count}): {error}",
    "anomaly_bundle_hysteria_conns": (
        "Concurrent connections (HYSTERIA2): <b>{count}</b> (threshold: {threshold})"
    ),
    "anomaly_key_title": "⚠️ <b>Anomaly: key #{id} ({protocol})</b>",
    "anomaly_key_conns": "Concurrent connections: <b>{count}</b> (limit: {threshold})",
    "anomaly_key_revoked": "🔒 <b>The key was revoked automatically</b>",
    "anomaly_key_revoke_failed": "⚠️ Auto-revoke failed: {error}",
    "stats_err_backend": "Could not get the data from the service. Try again later.",
    "stats_err_awg_no_key": "The database has no public key of this AWG key, its traffic cannot be counted.",
    "stats_err_awg_not_running": "The running AWG does not know this key, its traffic cannot be counted.",
    "stats_err_xray_no_label": "The database has no label of this Xray key, its traffic cannot be counted.",
    "stats_err_hy2_no_label": "The database has no label of this Hysteria2 key, its traffic cannot be counted.",
    "uptime_days": "{n}d",
    "uptime_hours": "{n}h",
    "uptime_minutes": "{n}m",
    "config_file_caption": "Configuration file: {name}",
    "config_sent_as_file": "The config is sent as a file: it is too long for a message.",
    "anomaly_window_minutes": "{value} min",
    "anomaly_window_seconds": "{value} sec",
    # ── server status panel ───────────────────────────────────────────────────
    "server_status_title": "REAL-TIME SERVER STATUS",
    "server_status_updated_at": "updated {time}",
    "server_status_cpu_hypervisor": "hypervisor",
    "server_status_disk_label": "Disk",
    "server_status_disk_value": "{used} GB used of {total} GB",
    "server_status_network_label": "Network activity",
    "server_status_net_in": "Inbound",
    "server_status_net_out": "Outbound",
    "server_status_swap_label": "Swap",
    "server_status_swap_off": "off",
    "server_status_online_label": "Online clients",
    "server_status_online_collecting": "collecting…",
    "server_status_loadavg_label": "Load average (1/5/15m)",
    "server_status_uptime_label": "Uptime",
    "server_status_net_avg": "avg",
    "server_status_net_peak": "peak",
    "btn_server_status_detailed_on": "🔬 Detailed metrics: ON",
    "btn_server_status_detailed_off": "🔬 Detailed metrics: OFF",
    # ── maintenance mode ──────────────────────────────────────────────────────
    "btn_maintenance_enable": "🛠 Enable maintenance mode",
    "btn_maintenance_disable": "✅ End maintenance",
    "btn_maintenance_skip_text": "No text (default)",
    "maintenance_panel_title": "<b>🛠 Maintenance mode</b>",
    "maintenance_status_on": "Status: 🔴 ON",
    "maintenance_status_off": "Status: 🟢 off",
    "maintenance_started_at": "Enabled: {time}",
    "maintenance_current_banner": "Banner shown to users:\n{banner}",
    "maintenance_enable_prompt": (
        "Send the banner text users will see during maintenance, "
        "or tap \"No text\" to show the default message."
    ),
    "maintenance_default_banner": (
        "🛠 Maintenance is in progress on the bot. The bot is temporarily unavailable. "
        "Your VPN keeps working as usual — connections and all servers "
        "remain fully available.\n\n"
        "Please try reaching the bot again later."
    ),
    "maintenance_default_alert": "🛠 Maintenance is in progress on the bot. The bot is temporarily unavailable; your VPN keeps working as usual. Please try again later.",
    "maintenance_enabling": "Enabling maintenance mode…",
    "maintenance_disabling": "Ending maintenance…",
    "maintenance_broadcast_on": "🛠 Dear users!\n\n{banner}",
    "maintenance_banner_invalid": "The banner must be a single text message: not a command, at most {max} characters. Send the text or press «No text (default)».",
    "maintenance_broadcast_off": "✅ Maintenance is finished. The bot is available again. Thanks for waiting!",
    "maintenance_enabled_ok": "Maintenance mode enabled. Users notified: {count}.",
    "maintenance_disabled_ok": "Maintenance mode disabled. Users notified: {count}.",
    # ── keyboard buttons (keys) ───────────────────────────────────────────────
    "btn_back": "Back",
    "btn_config": "Config",
    "btn_revoke": "Revoke",
    "btn_delete": "Delete",
    "btn_edit_note_key": "Edit note",
    "btn_to_list": "Back to list",
    "btn_mtu_recommended": "1280 (recommended)",
    "btn_enter_manually": "Enter manually",
    "btn_fp_firefox": "Firefox (recommended)",
    "btn_fp_random": "Random — random from list (not recommended)",
    "btn_fp_randomized": "Randomized — fully randomized params",
    "btn_change_fp": "Change Fingerprint",
    "btn_open_key": "Open key",
    "btn_permanent": "Permanent",
    "btn_7_days": "7 days",
    "btn_30_days": "30 days",
    "btn_enter_days": "Enter number of days",
    "btn_get_config": "Get config",
    "btn_request_trial": "Request trial access (7 days)",
    "btn_all_in_one": "All-in-One (one link for every protocol)",
    "btn_understood": "✅ Got it",
    # ── keyboard buttons (proxy) ──────────────────────────────────────────────
    "btn_get_socks5": "Get SOCKS5",
    "btn_get_mtproto": "Get MTProto",
    "btn_go_back": "Back",
    "btn_back_to_proxy": "Back to Proxy",
    # ── Protocol modules panel ────────────────────────────────────────────────
    "btn_module_disable": "Disable",
    "btn_module_enable": "Enable",
    "btn_module_disable_step1": "Yes, disable →",
    "btn_module_disable_step2": "⚠️ CONFIRM DELETION",
    "btn_module_enable_confirm": "Enable protocol",
    "btn_modules_back": "← Back to modules",
    "modules_panel_title": (
        "<b>⚙️ Protocol modules</b>\n\n"
        "<b>Disable</b> revokes every client's access both on the server (Xray client, AWG peer, "
        "Dante user, MTProto secret in managed mode) and in the bot: Xray/AWG/Hysteria2 keys are deleted "
        "from the database (traffic is archived), SOCKS5/MTProto proxy accesses stay in the database "
        "marked as deleted. The protocol's service, configs, binaries, units and firewall rules stay on "
        "the server — you can re-enable the protocol at any time.\n"
        "⚠️ MTProto in static mode: the shared secret keeps working — to revoke access, "
        "rotate MTPROTO_SECRET and restart the proxy.\n\n"
        "<b>Disable and remove from the server</b> revokes access the same way, then removes from the "
        "server what the protocol's manifest lists: units, files and directories, UFW rules, packages, "
        "service users. A plan with sizes and the backup path comes first; any error rolls everything "
        "back from the backup. Shared parts of the host (nginx, certificates, WARP, SSH) are not touched. "
        "A removed protocol comes back only by reinstalling it.\n\n"
        "✅ enabled · ❌ disabled · 🗑 removed from the server"
    ),
    "module_disable_confirm1": (
        "<b>⚠️ Disable protocol {label}</b>\n\n"
        "<b>Disable only</b>:\n"
        "• revokes each client's access on the server (Xray client, AWG peer, Dante user, "
        "MTProto secret in managed mode)\n"
        "• permanently deletes Xray/AWG/Hysteria2 keys from the bot database (traffic is archived) "
        "and marks SOCKS5/MTProto proxy accesses as deleted (the records stay in the database)\n"
        "• removes all buttons and mentions of the protocol\n"
        "• leaves the service, configs, binaries, units and firewall on the server as they are — the "
        "protocol can be re-enabled; the shared MTProto secret in static mode keeps working until you "
        "rotate MTPROTO_SECRET and restart the proxy\n\n"
        "<b>Disable and remove from the server</b>:\n"
        "• the same, then removal from the server strictly by the protocol's manifest\n"
        "• a plan first (what is removed, what is kept as shared, the backup path), then a separate confirmation\n"
        "• the protocol comes back only by reinstalling it\n\n"
        "What should be done?"
    ),
    "module_disable_confirm2": (
        "<b>🛑 FINAL CONFIRMATION — {label}</b>\n\n"
        "This protocol's keys will be deleted from the bot database, SOCKS5/MTProto proxy accesses "
        "marked as deleted. <b>The access already issued cannot be restored</b>: after re-enabling the "
        "protocol, access has to be issued again.\n"
        "On the server the protocol's service and files stay — only the clients' access is removed.\n"
        "Click the button below to confirm."
    ),
    "module_enable_confirm": (
        "<b>Enable protocol {label}?</b>\n\n"
        "The protocol will become available to users again. Old data will not be restored."
    ),
    "module_disabling": "Disabling protocol...",
    "module_enabling": "Enabling protocol...",
    "module_disabled_ok": "✅ Protocol <b>{label}</b> disabled. Records deleted: {deleted}.",
    "module_disabled_partial": (
        "⚠️ Records that could not be revoked on the server: <b>{failed}</b>. They remain in the database "
        "(usually in DELETE_FAILED status, REVOKE_FAILED for MTProto) and access may persist; "
        "see bot.log."
    ),
    "module_enabled_ok": "✅ Protocol <b>{label}</b> enabled.",
    # ── Protocol uninstall (removal from the server) ─────────────────────────
    "btn_module_disable_only": "Disable only",
    "btn_module_disable_uninstall": "🗑 Disable and remove from the server",
    "btn_module_uninstall": "🗑 Remove from the server: {label}",
    "btn_module_enable_locked": "🔒 Enable",
    "btn_module_uninstall_confirm": "⚠️ CONFIRM REMOVAL FROM THE SERVER",
    "btn_module_uninstall_refresh": "🔄 Refresh the plan",
    "module_uninstall_planning": "Building the removal plan…",
    "module_uninstall_running": "Removing the protocol from the server…",
    "module_uninstall_plan_title": "<b>🗑 Removal from the server — {label}</b>",
    "module_uninstall_plan_header": "On the server: {state} · plan <code>{sha}</code>",
    "module_uninstall_state_installed": "installed",
    "module_uninstall_state_partial": "partly removed",
    "module_uninstall_state_uninstalled": "removed",
    "module_uninstall_section_units": "<b>Units</b>",
    "module_uninstall_section_files": "<b>Files and directories</b>",
    "module_uninstall_section_ufw": "<b>UFW rules</b>",
    "module_uninstall_section_packages": "<b>Packages (apt-get purge)</b>",
    "module_uninstall_section_users": "<b>Users (userdel, no -r)</b>",
    "module_uninstall_section_env": "<b>.env</b>",
    "module_uninstall_section_absent": "<b>Already absent</b>",
    "module_uninstall_section_shared": "<b>Skipped as shared</b>",
    "module_uninstall_section_kept": "<b>Kept</b>",
    "module_uninstall_section_blocking": "<b>⛔ Blocks the removal</b>",
    "module_uninstall_section_warnings": "<b>⚠️ Warnings</b>",
    "module_uninstall_unit_template": "{unit} — a template, removed together with its file",
    "module_uninstall_dir_line": "{path}/ — the whole directory: {entries} entries, {size}",
    "module_uninstall_awg_group": "{count} files matching the AWG pattern in {dir} ({size}): {names}",
    "module_uninstall_env_set_false": "{var}=false — exactly one line is replaced",
    "module_uninstall_env_append": "{var}=false — one line is appended",
    "module_uninstall_env_already_false": "{var} is already false",
    "module_uninstall_marker_line": "Marker: <code>{path}</code>",
    "module_uninstall_relays_warning": (
        "The database has relays ({relays}): once Xray is removed, their VLESS keys stop working."
    ),
    "module_uninstall_backup_line": (
        "Backup: <code>{dir}/&lt;protocol&gt;-&lt;UTC&gt;.tar.gz</code> (≈ {size} uncompressed), root 0600."
    ),
    "module_uninstall_purge_note": (
        "Before the removal the bot revokes every client of the protocol (as with «Disable only»). "
        "If a single record cannot be revoked, the removal from the server does not start."
    ),
    "module_uninstall_nothing_to_do": "The protocol is already removed from the server — nothing to do.",
    "module_uninstall_blocked_note": "The removal is impossible until the findings above are fixed.",
    "module_uninstall_more": "… and {count} more",
    "module_uninstall_truncated": "… the plan is shortened; the full one is in the helper output on the server.",
    "module_uninstall_ok": "✅ Protocol <b>{label}</b> removed from the server. Records revoked: {purged}.",
    "module_uninstall_nothing_done": "ℹ️ Protocol <b>{label}</b> was already removed from the server — nothing changed.",
    "module_uninstall_failed_rolled_back": (
        "❌ Removing <b>{label}</b> failed at step «{step}». The changes on the server were rolled back from the backup."
    ),
    "module_uninstall_failed_rollback_incomplete": (
        "🛑 Removing <b>{label}</b> failed at step «{step}», and the rollback did NOT fully succeed — "
        "check the server by hand."
    ),
    "module_uninstall_failed_nothing_changed": (
        "❌ Removing <b>{label}</b> did not start (step «{step}»). Nothing changed on the server."
    ),
    "module_uninstall_section_removed": "<b>Removed</b> ({count})",
    "module_uninstall_section_absent_count": "<b>Already absent</b> ({count})",
    "module_uninstall_section_skipped_count": "<b>Skipped</b> ({count})",
    "module_uninstall_section_errors": "<b>Errors</b>",
    "module_uninstall_section_rollback_errors": "<b>Rollback errors</b>",
    "module_uninstall_report_backup": "Backup: <code>{path}</code>",
    "module_uninstall_report_rollback": "Manual rollback: <code>{command}</code>",
    "module_uninstall_plan_expired": "The plan is out of date or gone — open it again.",
    "module_uninstall_plan_changed": "The removal plan is out of date: the server changed. The new plan is below — confirm it again.",
    "module_uninstall_purge_failed": (
        "{failed} records could not be revoked — the removal from the server did not start. See bot.log."
    ),
    "module_uninstall_busy": "A protocol removal is already running.",
    "module_uninstall_blocked": "The plan has blocking findings — the removal is impossible.",
    "module_uninstall_helper_timeout": (
        "The removal helper did not answer in time — check /var/log/vpn-bot-uninstall.log on the server."
    ),
    "module_uninstall_helper_missing": "The removal helper is missing: {path}",
    "module_uninstall_helper_failed": "The removal helper exited with code {code} and no answer: {detail}",
    "module_uninstall_helper_refused": "The removal helper refused: {error} {detail}",
    "module_enable_blocked_uninstalled": "The protocol was removed from the server; it has to be reinstalled.",
    "backend_uninstalled_blocked": "{label} was removed from the server: no operations until it is reinstalled.",
    "backend_degraded_blocked": (
        "{label} operations are temporarily blocked: the backend is degraded ({reason}). "
        "Check the config/runtime on the server and restart the bot once it has recovered."
    ),
    "module_status_uninstalled_short": "removed from the server",
    "module_uninstall_step_backup": "backup",
    "module_uninstall_step_units": "units",
    "module_uninstall_step_files": "files",
    "module_uninstall_step_ufw": "UFW",
    "module_uninstall_step_packages": "packages",
    "module_uninstall_step_users": "users",
    "module_uninstall_step_env": ".env",
    "module_uninstall_step_marker": "marker",
    "module_uninstall_step_signal": "interruption",
    # ── admin «All-in-One» section: bulk composition reconcile ─────────────────
    "btn_admin_bundles": "🔗 All-in-One",
    "btn_aio_sync": "🔄 Sync subscriptions with the settings",
    "btn_aio_run": "✅ Run",
    "btn_aio_back": "← Back to All-in-One",
    "aio_panel_title": "<b>🔗 All-in-One</b>\n\n<b>🔄 Sync subscriptions with the settings</b> — every active subscription gets exactly what its template gives under the current settings: missing keys are created, and keys no longer in the set (a protocol switched off, a relay removed, a template changed) are <b>deleted</b>. The plan shows what will disappear.\n\n<b>🧩 Templates</b> — which keys a subscription gets, what they are called, moving subscriptions from one template to another.\n\n<b>🖥 Servers</b> — what the bot hands out through main and each relay: in subscriptions and as single keys; closing a server and revoking its keys.\n\nUsers keep their subscription link. A plan is shown first; nothing changes until you confirm.",
    "aio_basic_removed": "This button is gone — move the subscriptions to a template instead.",
    "aio_mode_top": "Sync of subscriptions with the settings",
    "aio_planning": "Working out the plan…",
    "aio_started": "Started",
    "aio_already_running": "A subscription reconcile is already running — wait for it to finish.",
    "aio_plan_header": (
        "<b>{title}: plan</b>\n\n"
        "Active subscriptions: {total}\n"
        "To be changed: {planned}\n"
        "• keys to create: {create}\n"
        "• keys to delete: {delete}\n"
        "• kind changes: {kinds}\n"
        "Already in shape: {noop}\n"
        "To be skipped: {skipped}"
    ),
    "aio_plan_note_top": "Missing keys will be created, and keys the template does not hold now will be deleted. The subscription link does not change. Every VLESS key created or deleted applies the Xray config.",
    "aio_lost_title": "⚠️ <b>Keys will disappear from subscriptions</b> (in brackets — from how many):",
    "aio_lost_main": "main (direct)",
    "aio_lost_relay": "relay {relay}",
    "aio_plan_nothing": "Nothing to change.",
    "aio_step_plan": "Check (dry run)",
    "aio_step_apply": "Applying to subscriptions",
    "aio_step_report": "Report",
    "aio_steps_title": "<b>Steps</b>",
    "aio_run_started": "<b>{title}</b>\n\nRunning…",
    "aio_run_progress": "<b>{title}</b>\n\nRunning… subscriptions processed: {done} of {total}",
    "aio_report_header": (
        "<b>{title}: done</b>\n\n"
        "Subscriptions processed: {total}\n"
        "✅ Changed: {applied} (keys created: {created}, deleted: {deleted})\n"
        "➖ Unchanged: {noop}\n"
        "⏭ Skipped: {skipped}\n"
        "❌ Errors: {failed}"
    ),
    "aio_report_retry_hint": "Running it again finishes what failed and leaves subscriptions already in shape alone.",
    "aio_report_stopped": "⏹ The run stopped with the bot. Subscriptions not processed: {remaining}.",
    "aio_report_paused": "⏸ The bot is restarting. The work goes on by itself in this message; subscriptions left: {remaining}.",
    "aio_failed": "<b>{title}</b>\n\n❌ Could not run: {error}",
    "aio_skipped_title": "<b>Skipped:</b>",
    "aio_failed_title": "<b>Errors:</b>",
    "aio_list_more": "… and {count} more",
    "aio_state_failed": "creating a key failed, changes rolled back",
    "aio_state_partial": "stopped while deleting ({done} of {total} deleted)",
    "aio_state_rollback_failed": "creating failed, the rollback could not remove keys {ids}",
    "aio_reason_not_active": "subscription is not active",
    "aio_reason_no_members": "no protocol is enabled",
    "aio_reason_unsupported_child": "a key of a protocol a subscription cannot hold",
    "aio_reason_no_active_children": "no active keys",
    "aio_reason_duplicate_member": "duplicate member",
    "aio_reason_mixed_expiry": "keys have different expiry dates",
    "aio_reason_expired": "expired",
    "aio_reason_inactive_child": "a member key is not active",
    "aio_reason_backend_degraded": "backend is degraded",
    # ── WARP routing module ───────────────────────────────────────────────────
    "btn_warp": "📡 WARP tunnel",
    "btn_warp_upload": "📤 Upload config",
    "btn_warp_replace": "📤 Replace config",
    "btn_warp_delete": "🗑 Delete config",
    "btn_warp_enable": "🟢 Enable",
    "btn_warp_disable": "🔴 Disable",
    "btn_warp_restart": "🔄 Restart",
    "btn_warp_iface_restart": "🔁 Apply the config (restart the tunnel)",
    "btn_warp_settings": "⚙️ Settings",
    "btn_warp_split": "🌐 Split routes",
    "btn_warp_killswitch_enable": "🛡 Enable kill-switch",
    "btn_warp_killswitch_disable": "🛡 Disable kill-switch",
    "warp_title": "📡 <b>Outbound IP masking</b>",
    "warp_settings_title": "⚙️ <b>WARP Settings</b>",
    "warp_status_disabled": "Status: 🔴 Disabled",
    "warp_intro": (
        "Hides the server's outbound IP for spy apps:\n"
        "routes their traffic through an AmneziaWG tunnel.\n"
        "On connection loss it falls back to the direct path."
    ),
    "warp_no_config_hint": "Upload a config to enable the module.",
    "warp_label_module": "Module:",
    "warp_label_tunnel": "Tunnel:",
    "warp_label_routes": "Routes:",
    "warp_label_handshake": "Handshake:",
    "warp_label_fails": "Consecutive failures:",
    "warp_module_on": "✅ Enabled",
    "warp_module_off": "🔴 Disabled",
    "warp_tunnel_up": "🟢 Up",
    "warp_tunnel_down": "🔴 Unreachable",
    "warp_routes_active": "✅ Active ({count} CIDR)",
    "warp_routes_fallback": "⚠️ Fallback (traffic → direct)",
    "warp_routes_inactive": "⏸ Inactive",
    "warp_routes_off": "⚪ Disabled (all traffic direct)",
    "warp_routes_unverified": "(actual table not read)",
    "warp_routes_drift": "⚠️ Out of sync (set to: {marker}, in table: {table}, in list: {count})",
    "warp_routes_hint": (
        "ℹ️ The On/Off/Restart buttons control the split <b>routes</b> (table T), "
        "not the tunnel: the <code>out-warp</code> interface is owned by systemd."
    ),
    "warp_handshake_never": "no data",
    "warp_ago_seconds": "{n} sec ago",
    "warp_ago_minutes": "{n} min ago",
    "warp_ago_hours": "{n} h ago",
    "warp_ago_days": "{n} d ago",
    "warp_settings_config": "Config:",
    "warp_settings_iface": "Interface:",
    "warp_settings_routes": "Routes:",
    "warp_settings_killswitch": "Kill-switch:",
    "warp_killswitch_on": "🛡 on",
    "warp_killswitch_off": "⚪ off",
    "warp_killswitch_hint": (
        "🛡 Kill-switch: on tunnel-down, traffic is <b>blocked</b> instead of leaving "
        "directly on the real IP. Off by default.\n"
        "ℹ️ Effective in legacy mode (bot-managed routes). In observer mode systemd "
        "owns the routes — blocking is provided by <code>warp-failsafe</code>."
    ),
    "warp_upload_prompt": (
        "Send the AmneziaWG configuration file (<code>.conf</code>) as a document.\n\n"
        "It must contain the AmneziaWG fields (Jc, S1, S2) and a non-empty AllowedIPs. "
        "Whose outbound IP to mask (the spy apps' addresses) is decided by your AllowedIPs."
    ),
    "warp_upload_not_document": "Please send the <code>.conf</code> file as a document.",
    "warp_upload_too_large": "The configuration file is too large.",
    "warp_upload_read_failed": "Could not read the file. Please try again.",
    "warp_config_invalid": "❌ Config rejected: {error}",
    "warp_config_err_control_chars": (
        "the config contains control characters (NUL, \\v, \\f and the like) — awg-quick "
        "reads such lines differently from this check, so they are refused"
    ),
    "warp_config_err_non_ascii_key": "the config has a key with non-ASCII characters",
    "warp_config_err_hooks": (
        "the config must not contain PreUp/PostUp/PreDown/PostDown directives "
        "(they run as root when the interface comes up)"
    ),
    "warp_config_err_no_section": "the config has no {section} section",
    "warp_config_err_no_field": "the config is missing the required field {field}",
    "warp_config_err_plain_wireguard": (
        "this is a plain WireGuard config, not AmneziaWG (missing fields: {fields}). "
        "Upload the config in the extended AmneziaWG format."
    ),
    "warp_config_err_no_allowed_ips": "the config has no non-empty AllowedIPs",
    "warp_config_err_bad_cidr": "AllowedIPs contains invalid CIDRs: {cidrs}",
    "warp_config_err_before_section": "line {line}: text before the first section of the config",
    "warp_config_err_unknown_section": "line {line}: unknown section header (only [Interface] and [Peer] are allowed)",
    "warp_config_err_duplicate_interface": "line {line}: a second [Interface] section",
    "warp_config_err_not_key_value": "line {line}: expected a “key = value” line",
    "warp_config_err_unknown_key": (
        "line {line}: the key {name} is not allowed in this section — a WARP config may carry only "
        "AmneziaWG client keys"
    ),
    # warp/manager.py: errors and admin alerts of the WARP tunnel (audit Z11-027)
    "warp_err_remove_failed": "Could not remove the WARP config files",
    "warp_err_with_detail": "{what}: {detail}",
    "warp_err_awg_quick_missing": (
        "The awg-quick binary was not found. Install AmneziaWG on the server "
        "to use the WARP tunnel."
    ),
    "warp_err_no_config": "No WARP config is uploaded.",
    "warp_err_up_failed": "Could not bring up the out-warp interface",
    "warp_err_routes_not_installed": (
        "The out-warp interface is up, but the routes were not installed — masking is not active"
    ),
    "warp_err_install_failed": "Could not install the WARP config",
    "warp_alert_down_observer": (
        "🔴 <b>WARP tunnel unreachable</b>\n"
        "The monitor gets no answer from the tunnel. The routes are managed by systemd "
        "(<code>warp-routes.service</code>) — check "
        "<code>awg-quick@out-warp</code>."
    ),
    "warp_alert_down_killswitch": (
        "🔴 <b>WARP tunnel unreachable</b>\n"
        "Kill-switch is on — traffic is blocked (it does not leave directly with the real IP)."
    ),
    "warp_alert_down_direct": "🔴 <b>WARP tunnel unreachable</b>\nRoutes removed — traffic goes direct.",
    "warp_alert_recovered_observer": "🟢 <b>WARP tunnel recovered</b>\nThe tunnel answers again.",
    "warp_alert_recovered_routes": "🟢 <b>WARP tunnel recovered</b>\nRoutes restored.",
    "warp_alert_degraded": (
        "🟠 <b>WARP tunnel degraded</b>\n"
        "Probe loss ≈ {loss}%. The routes are untouched — this is only a "
        "warning; check <code>awg-quick@out-warp</code>."
    ),
    "warp_alert_degraded_cleared": "🟢 <b>WARP tunnel healthy</b>\nThe degradation is over.",
    "warp_alert_routes_missing": (
        "🔴 <b>WARP routing rules are gone</b>\n"
        "The tunnel is alive, but <code>ip rule from &lt;src&gt;</code> are missing — "
        "client traffic bypasses WARP. systemd owns the rules "
        "(<code>warp-routes-reassert.timer</code> re-applies them) — check "
        "<code>systemd-networkd</code> and the <code>10-keep-foreign-rules.conf</code> drop-in."
    ),
    "warp_alert_routes_restored": (
        "🟢 <b>WARP routing rules restored</b>\n"
        "The source rules are back — client traffic is masked again."
    ),
    # warp/split_manager.py: guards, refusals, rollback alerts, per-prefix notes
    "warp_split_guard_loopback": "loopback (127.0.0.0/8)",
    "warp_split_guard_link_local": "link-local (169.254.0.0/16)",
    "warp_split_guard_multicast": "multicast (224.0.0.0/4)",
    "warp_split_guard_warp_tunnel": "WARP tunnel range (172.16.0.0/12) — would break the tunnel",
    "warp_split_guard_awg_subnet": "AWG client subnet ({network})",
    "warp_split_guard_wan": "server {iface} network ({network}) — would break SSH",
    "warp_split_guard_gateway": "default gateway ({gateway}) — would break the host's uplink",
    "warp_split_guard_endpoint": "WARP endpoint ({endpoint}) — would create a routing loop",
    "warp_split_special_this_network": "\"this network\" (0.0.0.0/8)",
    "warp_split_special_cgnat": "carrier-grade NAT shared space (100.64.0.0/10)",
    "warp_split_special_private": "private network (192.168.0.0/16)",
    "warp_split_special_benchmark": "benchmarking range (198.18.0.0/15)",
    "warp_split_special_reserved": "reserved class E (240.0.0.0/4)",
    "warp_split_filtered_special": (
        "⚠️ Left out of the list: {count} prefix(es) in special-purpose ranges "
        "(0/8, 100.64/10, 192.168/16, 198.18/15, 240/4): {sample}"
    ),
    "warp_split_err_cap": (
        "{count} prefixes exceeds the limit of {limit} (WARP_SPLIT_MAX_PREFIXES) — nothing was applied"
    ),
    "warp_split_err_nothing_to_reapply": "list is empty — nothing to re-apply",
    "warp_split_err_empty_list": "refusing to write empty list (would blackhole traffic)",
    "warp_split_err_only_special": (
        "every entry ({count}) is in a special-purpose range — "
        "an empty list is not written"
    ),
    "warp_split_err_helper_failed": "apply helper failed (rc={rc}): {detail}",
    "warp_split_err_del_to_empty": (
        "the removal would empty the list — refused. "
        "For full-tunnel: turn split off (systemctl disable vpn-bot-warp-split). "
        "For all-direct: keep at least one sentinel prefix."
    ),
    "warp_split_err_invalid_cidr": "{token}: not a network address (CIDR)",
    "warp_split_err_ipv4_only": "{token}: only IPv4 is supported",
    "warp_split_err_default_route": (
        "{token}: default route rejected — use the WARP module toggle for full-tunnel"
    ),
    "warp_split_err_too_broad": (
        "{token}: prefix shorter than /{min_prefixlen} "
        "(WARP_SPLIT_MIN_PREFIXLEN) — refusing to route that much of the internet"
    ),
    "warp_split_err_overlaps": "{token}: overlaps {network} ({reason})",
    "warp_split_alert_no_previous": (
        "WARP split apply failed and there is no previous list to restore: {detail}"
    ),
    "warp_split_alert_rollback_crashed": "WARP split rollback itself failed ({error}) after: {detail}",
    "warp_split_alert_rollback_failed": (
        "WARP split apply failed AND the rollback failed "
        "(rc={rc}) — the routed list may be inconsistent. "
        "Original failure: {detail}"
    ),
    "warp_split_alert_restored": "WARP split apply failed, previous list restored. Reason: {detail}",
    "warp_split_note_no_mask": "no mask — give one, e.g. {token}/32",
    "warp_split_note_invalid_cidr": "not a network address (CIDR)",
    "warp_split_note_ipv4_only": "IPv4 only (IPv6 is not supported)",
    "warp_split_note_host_bits": "host bits corrected: {token} → {canonical}",
    "warp_split_note_default_route": "0.0.0.0/0 rejected — use the WARP module toggle for full-tunnel",
    "warp_split_note_too_broad": (
        "mask shorter than /{min_prefixlen} (WARP_SPLIT_MIN_PREFIXLEN) — "
        "too large a block for a split rule"
    ),
    "warp_split_note_overlaps": "overlaps {network} ({reason})",
    "warp_config_installed": "✅ Config installed, routes: {count}",
    "warp_config_saved_observer_button": (
        "✅ Config saved, routes: {count}.\n"
        "⚠️ The tunnel still runs the previous config: systemd owns it (observer mode), "
        "so the new one takes effect when <code>{unit}</code> restarts. "
        "The button below restarts it — a brief interruption of WARP traffic."
    ),
    "warp_config_saved_observer_manual": (
        "✅ Config saved, routes: {count}.\n"
        "⚠️ The tunnel still runs the previous config: systemd owns it (observer mode), "
        "so the new one takes effect when <code>{unit}</code> restarts. "
        "The bot has no right to restart it in this mode; on the server: "
        "<code>sudo systemctl restart {unit}</code>."
    ),
    "warp_iface_restarted": "✅ <code>{unit}</code> restarted: the tunnel runs the new config.",
    "warp_err_iface_restart_unavailable": (
        "the bot cannot restart {unit} here (not observer mode, or not running as root)"
    ),
    "warp_err_iface_restart_failed": "restarting {unit} failed: {detail}",
    "warp_delete_confirm": "Delete the WARP config and disable the module?",
    "warp_deleted": "🗑 Config deleted, module disabled.",
    "warp_enabled_ok": "✅ WARP module enabled.",
    "warp_disabled_ok": "🔴 WARP module disabled.",
    "warp_restarted_ok": "🔄 WARP module restarted.",
    "warp_last_error": "⚠️ {error}",
    "warp_processing": "Working…",
    # ── Dashboard ────────────────────────────────────────────────────────────
    "btn_dashboard": "📊 Dashboard",
    "btn_dashboard_refresh": "🔄 Refresh",
    "dashboard_refreshing": "Refreshing…",
    # "📊 Traffic" block: every figure is ↓ + ↑ including deleted keys.
    "dashboard_traffic_title": "<b>📊 Traffic</b> (including deleted keys)",
    "dashboard_traffic_total": "  Total (all time): <b>{total}</b>  (Xray: {xray} | AWG: {awg} | Hy2: {hy2})",
    "dashboard_traffic_period": "  By period:",
    "dashboard_traffic_window": "{days}d: {value}",
    "dashboard_traffic_since": "    (data since {since})",
    "dashboard_traffic_no_data": "    no data for the period",
    "dashboard_traffic_avg": "  Average per key: {avg}",
    "dashboard_traffic_top": "  Top 5 all time:",
    # ── Announcement batches ─────────────────────────────────────────────────
    "btn_batch_continue": "▶️ Continue #{id}",
    "btn_batch_retry": "🔁 Retry errors #{id}",
    "btn_batch_cancel": "🚫 Cancel #{id}",
    # ── WARP split routes ────────────────────────────────────────────────────
    "btn_warp_split_add": "➕ Add",
    "btn_warp_split_apply": "🔄 Apply",
    "btn_yes": "✅ Yes",
    "btn_no": "❌ No",
    "warp_split_panel_title": "<b>WARP split routes</b> — prefixes: {count}",
    "warp_split_empty_hint": "The list is empty. Tap \"➕ Add\" to add the first prefix.",
    "warp_split_add_prompt": (
        "Send one or more IPv4 CIDRs (separated by spaces, commas or newlines).\n"
        "The mask is required, e.g.: <code>91.108.4.0/22 142.250.0.0/15</code>\n\n"
        "Tap the button below or send /cancel to abort."
    ),
    "warp_split_no_cidr": "No CIDR found. Send prefix(es) or tap \"Cancel\".",
    "warp_split_delete_confirm": "Remove prefix {cidr} from the split routes list?",
    "warp_split_apply_empty": "The list is empty — nothing to apply. Add at least one prefix.",
    "warp_split_applied": "🔄 WARP split routing restarted. Prefixes applied: {count}.",
    "warp_split_reject": "Rejected: {error}",
    "warp_split_apply_error": "Apply error: {error}",
    "warp_split_list_empty": "The split routes list is empty or the file does not exist.",
    "warp_split_list_header": "<b>Split routes list</b> — prefixes: {count}",
    "warp_split_list_file_caption": "<b>Split routes list</b> — prefixes: {count}. The list is long, so it is sent as a file.",
    "warp_split_add_usage": (
        "Usage: /warp_split_add &lt;cidr&gt; [&lt;cidr&gt; ...]\n"
        "Example: /warp_split_add 91.108.4.0/22 142.250.0.0/15\n"
        "The mask is required (a bare IP is rejected)."
    ),
    "warp_split_del_usage": (
        "Usage: /warp_split_del &lt;cidr&gt; [&lt;cidr&gt; ...]\n"
        "Example: /warp_split_del 91.108.4.0/22"
    ),
    "warp_split_no_tokens": "No tokens to parse were found.",
    "warp_split_reload_empty": (
        "The list is empty or the file does not exist — reload is not possible.\n"
        "Add at least one prefix with /warp_split_add."
    ),
    "warp_split_reload_error": "Reload error: {error}",
    "warp_split_reloaded": (
        "WARP split routing restarted.\n"
        "Applied {count} prefixes from the current file."
    ),
    "warp_split_report_added": "✓ added {cidr}",
    "warp_split_report_added_note": "✓ added {cidr} ({note})",
    "warp_split_report_dup": "— already present {cidr}",
    "warp_split_report_rejected": "✗ rejected {cidr} — {note}",
    "warp_split_report_removed": "✓ removed {cidr}",
    "warp_split_report_not_found": "— not found {cidr}{note}",
    "warp_split_report_from_feed": "— not removed {cidr}: it comes from feed {origin}. Exclude it with 🚫 in «Split routes»",
    "warp_split_report_more": "… and {count} more (report shortened)",
    "warp_split_report_unchanged": "List unchanged.",
    "warp_split_report_applied_add": "Applied: +{count} prefixes, WARP split routing restarted.",
    "warp_split_report_applied_del": "Applied: -{count} prefixes, WARP split routing restarted.",
    "warp_split_report_unchanged_identical": (
        "Nothing changed — the file already holds exactly these prefixes, so apply was not called."
    ),
    # ── split: prefix sources ─────────────────────────────────────────────────
    "btn_warp_split_sources": "📡 Sources",
    "btn_warp_split_source_refresh": "🔄 Refresh now",
    "btn_warp_split_source_refresh_all": "🔄 Refresh all",
    "btn_warp_split_source_on": "✅ On",
    "btn_warp_split_source_off": "⛔ Off",
    "btn_warp_split_source_add": "➕ Add URL",
    "btn_warp_split_source_del": "🗑 Delete",
    "btn_warp_split_migrate": "📥 Move manual → feed",
    "warp_split_sources_title": "<b>Prefix sources</b> — total: {count}",
    "warp_split_sources_empty": "No sources yet. Use «➕ Add URL» to connect the first one.",
    "warp_split_source_line": (
        "{state} <b>{title}</b> (<code>{slug}</code>)\n"
        "  {mode} · prefixes: {count} · refreshed: {updated}"
    ),
    "warp_split_source_mode_add": "added",
    "warp_split_source_mode_subtract_all": "subtracted from the whole list",
    "warp_split_source_mode_subtract_scope": "subtracted from {scope}",
    "warp_split_source_never": "never",
    "warp_split_source_error_line": "  ⚠️ error: {error}",
    "warp_split_source_goog_warning": (
        "⚠️ <b>Careful.</b> <code>google-goog</code> is EVERY prefix Google announces, "
        "including the GCP customer ranges — other people's cloud servers would be routed "
        "through your tunnel. To avoid that, enable <code>google-cloud</code> as well; it "
        "subtracts exactly those GCP ranges."
    ),
    "warp_split_source_scope_inert": (
        "ℹ️ The scoped subtraction currently changes nothing: the same prefixes also exist "
        "as manual entries, and the manual copies re-introduce exactly what is being carved "
        "out. Use «📥 Move manual → feed»."
    ),
    "warp_split_preview_title": "<b>Preview of the change</b>",
    "warp_split_preview_counts": "Was: {before} · will be: {after} ({delta})",
    "warp_split_preview_subtract": (
        "Subtraction effect: −{addresses} addresses / {prefixes} prefixes "
        "(before subtraction {before}, after {after}, after collapse {collapsed})"
    ),
    "warp_split_preview_added": "Added ({count}): {sample}",
    "warp_split_preview_removed": "Removed ({count}): {sample}",
    "warp_split_preview_identical": "No change — the list stays as it is.",
    "warp_split_preview_confirm": "Apply these changes?",
    "warp_split_refresh_done": "✅ Refreshed. {delta}, now {count} prefixes.",
    "warp_split_refresh_sources": "Sources: {summary}",
    "warp_split_refresh_blocked": "⛔ Update not applied: {reason}",
    "warp_split_source_deleted": "Source {slug} deleted.",
    "warp_split_source_delete_confirm": (
        "Delete source <code>{slug}</code>? Its prefixes will leave the list on the "
        "next apply."
    ),
    "warp_split_source_enabled": "Source {slug} enabled.",
    "warp_split_source_disabled": "Source {slug} disabled.",
    "warp_split_source_add_prompt": (
        "Send the source description on four lines:\n"
        "<code>slug</code>\n<code>title</code>\n<code>URL</code>\n"
        "<code>format</code> — <code>cidr_text</code> or <code>google_json</code>\n\n"
        "An optional fifth line, <code>subtract</code> or <code>subtract:slug</code>, "
        "makes the source subtract instead of add."
    ),
    "warp_split_source_add_usage": (
        "At least four lines are needed: slug, title, URL, format. Try again or press "
        "«Cancel»."
    ),
    "warp_split_source_added": (
        "Source <code>{slug}</code> added, disabled for now. Enable it and press "
        "«🔄 Refresh now» to see the delta."
    ),
    "warp_split_source_add_error": "Source not added: {error}",
    "warp_split_source_https_only": (
        "the URL must start with https:// — a feed over plain http can be rewritten by anyone "
        "on the way"
    ),
    "warp_split_source_http_warning": (
        "  ⚠️ fetched over plain http: anyone on the way can change it. Add the same feed over "
        "https and delete this one."
    ),
    "warp_split_exclude_confirm": (
        "Prefix {cidr} came from source <code>{origin}</code>.\n\n"
        "Deleting it would achieve nothing — the next refresh brings it straight back. "
        "Instead it is recorded as an exclusion and subtracted on every refresh. "
        "Continue?"
    ),
    "warp_split_excluded": "Prefix {cidr} added to the exclusions.",
    "warp_split_origin_manual": "manual",
    "warp_split_migrate_confirm": (
        "The manual prefixes already covered by an enabled source ({count} of them) will "
        "be dropped. This is what makes a scoped subtraction take effect. Continue?"
    ),
    "warp_split_migrate_none": (
        "Nothing to move: no manual prefix is covered by an enabled source."
    ),
    "warp_split_migrated": "Moved from manual into feeds: {count} prefix(es).",
    # ── supervised unattended refresh (approval card, holds, history) ─────────
    "btn_warp_split_pending_apply": "✅ Apply",
    "btn_warp_split_pending_reject": "🚫 Decline",
    "btn_warp_split_pending_full": "📄 Show in full",
    "btn_warp_split_history": "🕓 History",
    "warp_split_card_title": (
        "🛑 <b>The split list wants to change</b> — approval required (mode: {mode})"
    ),
    "warp_split_card_counts": (
        "Prefixes: {before} → {after} ({delta})\n"
        "Addresses: {addr_before} → {addr_after} ({addr_delta})"
    ),
    "warp_split_card_pure": (
        "The routed address space is identical — only the number of prefixes needed to "
        "express it changed."
    ),
    "warp_split_card_added": "+{count}: {sample}",
    "warp_split_card_removed": "−{count}: {sample}",
    "warp_split_card_source": (
        "{slug}: {p_before} → {p_after} prefixes, {a_before} → {a_after} addresses"
    ),
    "warp_split_card_source_new": (
        "{slug}: {prefixes} prefixes / {addresses} addresses (no baseline yet)"
    ),
    "warp_split_applied_auto": "✅ <b>Split list updated automatically</b>",
    "warp_split_applied_approved": "✅ <b>Split list applied after approval</b>",
    "warp_split_hold_shrink_add": (
        "source <code>{slug}</code> lost {pct}% of its coverage ({before} → {after} addresses)"
    ),
    "warp_split_hold_shrink_subtract": (
        "the subtracted source <code>{slug}</code> lost {pct}% of its coverage "
        "({before} → {after} addresses) — less is being subtracted, so MORE foreign "
        "address space would enter the tunnel"
    ),
    "warp_split_hold_growth": (
        "the merged list would grow by {pct}% ({before} → {after} addresses)"
    ),
    "warp_split_hold_empty": "source <code>{slug}</code> published no usable prefix on this run",
    "warp_split_hold_stale": (
        "source <code>{slug}</code> has not been confirmed for {days} day(s) — the state "
        "is incomplete"
    ),
    "warp_split_hold_streak": "the same candidate has not been seen enough times in a row yet",
    "warp_split_hold_review": (
        "review mode: every change is applied by hand. Nothing suspicious was found in this one."
    ),
    "warp_split_alert_feed_failed": "⚠️ WARP split source <code>{slug}</code> failed to load: {error}",
    "warp_split_exclude_invalid": "not a valid IPv4 CIDR to exclude: {cidr}",
    "warp_split_alert_fail_streak": (
        "⚠️ Split feed <code>{slug}</code> has failed {count} runs in a row: {error}\n"
        "The list keeps using its last good contribution."
    ),
    "warp_split_alert_stale": (
        "⚠️ Split feed <code>{slug}</code> has not been confirmed for {days} day(s) — the "
        "merged list is being computed from a stale copy."
    ),
    "warp_split_pending_applied": "✅ Applied. {delta}, now {count} prefixes.",
    "warp_split_pending_declined": (
        "🚫 Declined. Nothing was applied, and the comparison baseline was left where it "
        "was — so the same change will be offered again on the next run."
    ),
    "warp_split_pending_none": "There is no change waiting for approval.",
    "warp_split_pending_stale": (
        "⛔ Nothing was applied: {error}\n"
        "Open «Sources» → «Refresh all» to recompute and decide again."
    ),
    "warp_split_pending_full_title": "<b>Candidate in full</b> — {count} prefixes",
    "warp_split_pending_full_counts": "Added: {added}, removed: {removed}",
    "warp_split_pending_full_added": "<b>Added:</b>",
    "warp_split_pending_full_removed": "<b>Removed:</b>",
    "warp_split_history_title": "<b>Refresh history</b> (mode: {mode})",
    "warp_split_history_line": "{ts} · {mode} · {decision} {detail}",
    "warp_split_history_empty": "No unattended runs have been recorded yet.",
    "protocol_unavailable": "This protocol is currently unavailable. Go back to the menu and pick another.",
    # ── note input validation ─────────────────────────────────────────────────
    "note_no_newlines": "The note must not contain line breaks. Enter it on a single line.",
    "note_too_long": "The note is too long (maximum {max} characters). Shorten it and try again.",
    # ── access gate (blocked user) ────────────────────────────────────────────
    "blocked_message": "🚫 Bot access is blocked. Send /start to request access again.",
    "blocked_callback": "🚫 Access blocked. Send /start to request access again.",
    # ── service-layer error messages (P7-003) ─────────────────────────────────
    "err_user_not_found": "User not found",
    "err_key_not_found": "Key not found",
    "err_awg_restore_no_data": (
        "The AWG key cannot be restored: the database has no public key or client IP for it."
    ),
    "err_awg_reconcile_no_data": (
        "The AWG key cannot be checked: the database has neither its public key nor the client IP."
    ),
    "err_awg_peer_missing": "The AWG config was applied, but the key is still missing from the running AWG.",
    "err_awg_client_not_ipv4": "The AWG config is damaged: the client IP must be IPv4.",
    "err_awg_client_ip_bad": "The AWG config is damaged: the client IP is not valid.",
    "err_awg_client_mtu_bad": "The AWG config is damaged: the client MTU is not valid.",
    "err_awg_client_key_bad": "The AWG config is damaged: the client's private key is not valid.",
    "err_awg_client_key_missing": "The AWG config is damaged: the client's private key is missing.",
    "err_awg_network_bad": "AWG_NETWORK and AWG_SERVER_ADDRESS in .env must be IPv4 values.",
    "err_awg_network_ipv4_only": "AWG_NETWORK supports IPv4 only.",
    "err_awg_address_outside": "AWG_SERVER_ADDRESS must be inside AWG_NETWORK.",
    "err_awg_address_reserved": "AWG_SERVER_ADDRESS cannot be the network or the broadcast address.",
    "err_awg_address_differs": "AWG_SERVER_ADDRESS differs from the server's address in the AWG config.",
    "err_awg_config_address_bad": "The interface address in the AWG config is not valid.",
    "err_awg_config_no_ipv4": "The AWG config has no IPv4 address of the server.",
    "err_awg_reconcile_foreign": (
        "The AWG check stopped: the public key in the config belongs to another key in the database."
    ),
    "err_awg_no_port": (
        "The AWG port is unknown: AWG_ENDPOINT_PORT is not in .env and ListenPort is not in the server config."
    ),
    "err_awg_no_server_key": (
        "The AWG server's public key is unknown: neither AWG_SERVER_PUBLIC_KEY in .env nor the server config has it."
    ),
    "err_awg_no_unique_key": "Could not create a unique AWG key. Try again.",
    "err_awg_no_unique_label": "Could not create a unique label for the AWG key. Try again.",
    "err_awg_delete_unsafe": (
        "The AWG key cannot be deleted safely: the database has no public key for it and the AWG config does not show one."
    ),
    "err_announcement_delivery_done": (
        "The delivery of announcement #{announcement_id} to user {user_id} is already finished."
    ),
    "err_hy2_not_active": "The Hysteria2 key is not active.",
    "err_mtproto_incomplete": "The data of the MTProto access is incomplete. Contact the administrator.",
    "err_mtproto_mismatch": (
        "The secret of the MTProto access differs from the recorded one. Contact the administrator."
    ),
    "err_mtproto_runtime_mismatch": (
        "The secret in the running MTProto differs from the recorded one. Contact the administrator."
    ),
    "err_mtproto_create_failed": "The MTProto access could not be created. Contact the administrator.",
    "err_mtproto_revoke_failed": "The MTProto access could not be revoked. Contact the administrator.",
    "err_mtproto_managed_off": "Personal MTProto secrets are not set up on this server.",
    "err_mtproto_in_progress": "The MTProto access is already being created or revoked. Wait a minute.",
    "err_mtproto_no_unique_secret": "Could not create a unique MTProto secret. Try again.",
    "err_protocol_rights_off": "The rights check of the protocols is not wired. Restart the bot.",
    "err_protocol_cleanup_off": (
        "The protocol cannot be switched off safely: revoking the access on the server is not wired. Restart the bot."
    ),
    "err_proxy_already_deleted": "Proxy access #{access_id} is already deleted.",
    "err_proxy_already_inactive": "Proxy access #{access_id} is already inactive, revoked or deleted.",
    "err_proxy_already_revoked": "Proxy access #{access_id} is already revoked or deleted.",
    "err_socks5_create_failed": "The SOCKS5 access could not be created. Contact the administrator.",
    "err_socks5_failed": "SOCKS5 {login} failed ({error}).",
    "err_socks5_not_active": "The SOCKS5 access is not active.",
    "err_socks5_prefix_long": "SOCKS5_LOGIN_PREFIX in .env is too long for a Linux user name.",
    "err_socks5_no_port": "SOCKS5_PORT is not set in .env.",
    "err_socks5_no_unique_login": "Could not create a unique SOCKS5 login. Try again.",
    "err_key_already_deleted": "VPN key #{key_id} is already deleted.",
    "err_key_already_revoked": "VPN key #{key_id} is already revoked or deleted.",
    "err_xray_restore_no_uuid": "The Xray key cannot be restored: the database has no UUID or label for it.",
    "err_xray_restore_no_short_id": (
        "The Xray key cannot be restored: neither the database nor the settings have a shortId."
    ),
    "err_xray_no_unique_id": "Could not create a unique Xray key. Try again.",
    "err_feed_exists": "The source «{slug}» already exists.",
    "err_feed_no_cache": (
        "The source «{slug}» is on, but it has never given a usable list of subnets. The WARP split list was left as it was."
    ),
    "err_split_state_failed": "The state of WARP split did not change ({verb}, exit {returncode}): {detail}",
    "err_split_merge_changed": (
        "The list changed while the approval was being applied. Nothing was written: refresh the sources and decide again."
    ),
    "err_split_card_stale": (
        "The list is no longer the one in the card. Nothing was applied: refresh the sources and decide again."
    ),
    "err_split_nothing_waiting": "No change is waiting for a decision.",
    "err_role_use_block": "To block the user, press «Block»: the access is revoked with it.",
    "err_request_not_found": "The request is not found.",
    "err_moderator_blocks_moderator": "A moderator cannot block another moderator.",
    "err_hy2_no_unique_label": "Could not create a unique label for the Hysteria2 key. Try again.",
    "err_bundle_no_unique_label": "Could not create a unique label for the subscription. Try again.",
    "err_unknown_protocol": "Unknown protocol: {name}",
    "err_superadmin_block": "A superadmin cannot be blocked.",
    "err_superadmin_block_env": "A superadmin from ADMIN_IDS cannot be blocked.",
    "err_superadmin_role": "The role of a superadmin cannot be changed.",
    "err_superadmin_role_env": "The role of a superadmin from ADMIN_IDS cannot be changed.",
    "err_approve_wrong_role": "The user cannot be approved in their current role.",
    "err_reject_wrong_role": "The user cannot be rejected in their current role.",
    "err_announcement_cancel_state": "The announcement cannot be cancelled in its current state.",
    "err_language_unsupported": "This language is not supported.",
    "err_announcement_not_found": "The announcement is not found.",
    "err_announcement_resume_state": "The announcement cannot be resumed in its current state.",
    "err_announcement_cancelled": "The announcement is cancelled.",
    "err_announcement_finished": "The announcement is already finished.",
    "err_user_blocked": "The user is blocked.",
    "err_user_blocked_unblock_first": "The user is blocked. Unblock them first.",
    "err_protocol_not_in_bundle": "The protocol {value} is not a part of the All-in-One subscription.",
    "err_insufficient_rights": "Insufficient permissions",
    "err_rate_limited": "Too many requests. Try again in {seconds} s.",
    "err_access_blocked": "Access blocked",
    "err_foreign_keys_view": "You cannot view other users' keys",
    "err_foreign_key_view": "You cannot view another user's key",
    "err_foreign_key_manage": "You cannot manage another user's key",
    "err_foreign_stats_view": "You cannot view another user's key statistics",
    "err_note_own_only": "You can only edit notes on your own keys",
    "err_create_for_other": "You cannot create keys for another user",
    "err_guest_admin_only": "Only an administrator can issue keys to guests",
    "err_issue_to_blocked": "You cannot issue a key to a blocked user",
    "err_owner_no_access": "The key owner has no access",
    "err_not_xray_key": "This is not an Xray key",
    "err_not_awg_key": "This is not an AWG key",
    "err_not_hy2_key": "This is not a Hysteria2 key",
    "err_config_active_only": "The configuration is available only for an active key",
    "err_revoke_active_xray_only": "Only an active Xray key can be revoked",
    "err_revoke_active_awg_only": "Only an active AWG key can be revoked",
    "err_revoke_active_hy2_only": "Only an active Hysteria2 key can be revoked",
    "err_fp_active_only": "The fingerprint can be changed only for an active key",
    "err_fp_unsupported": "Unsupported fingerprint",
    "err_hy2_disabled": "Hysteria2 is currently disabled",
    "err_vless_http_disabled": "VLESS (HTTP) is currently disabled",
    "err_xhttp_not_configured": "VLESS (HTTP) transport is unavailable: the XHTTP inbound is not configured",
    "err_subscription_disabled": "The all-in-one subscription is currently disabled",
    "err_bundle_not_found": "Subscription not found",
    "err_bundle_no_backends": "No enabled protocols for an all-in-one subscription",
    "err_foreign_bundle_manage": "You cannot manage another user's subscription",
    "err_bundle_revoke_active_only": "Only an active subscription can be revoked",
    "err_bundle_revoke_partial": "Some subscription keys could not be revoked",
    "err_bundle_fp_active_only": "The fingerprint can be changed only for an active subscription",
    "err_bundle_no_vless": "The subscription has no active VLESS keys",
    "err_bundle_fp_partial": "The fingerprint was not changed on every subscription key",
    "err_bundle_delete_forbidden": "This subscription cannot be deleted",
    "err_bundle_has_keys": "Cannot delete the subscription: keys are still attached to it",
    "err_foreign_bundle_view": "You cannot view someone else's subscription",
    "err_trial_already_used": "You have already used your trial access",
    "err_trial_request_not_found": "Trial access request not found",
    "err_trial_request_processed": "The request has already been processed",
    "err_trial_owner_not_found": "The owner user was not found",
    "err_create_proxy_for_other": "You cannot create a proxy for another user",
    "err_proxy_owner_no_access": "The proxy owner has no access",
    "err_proxy_not_found": "Proxy not found",
    "err_socks5_access_not_found": "SOCKS5 access not found",
    "err_mtproto_access_not_found": "MTProto access not found",
    "err_proxy_access_not_found": "Proxy access not found",
    "err_not_socks5_access": "This is not SOCKS5 access",
    "err_not_mtproto_access": "This is not MTProto access",
    "err_socks5_unavailable": "SOCKS5 is currently unavailable",
    "err_socks5_not_configured": "SOCKS5 is not configured",
    "err_mtproto_unavailable": "MTProto Proxy is currently unavailable",
    "err_mtproto_not_configured": "MTProto Proxy is not configured",
    # ── admin panel audit 2026-11 ─────────────────────────────────────────────
    "dashboard_title": "<b>📊 Dashboard</b>  <i>updated {time}</i>",
    "dashboard_users_header": "<b>👥 Users</b>",
    "dashboard_users_total": "  Total: <b>{total}</b>  (approved: {approved} | pending: {pending} | blocked: {blocked})",
    "dashboard_users_staff": "  Moderators: {moderators} | Admins: {admins}",
    "dashboard_users_new": "  New in 7d: {d7} | in 30d: {d30}",
    "dashboard_users_with_keys": "  With active keys: {count}",
    "dashboard_attention_requests": "⏳ Requests: {count}",
    "dashboard_attention_trials": "⏳ Trials: {count}",
    "dashboard_keys_header": "<b>🔑 VPN keys</b>",
    "dashboard_keys_active": "  Active: <b>{active}</b>  (Xray: {xray} | AWG: {awg} | Hy2: {hy2})  · total: {total}",
    "dashboard_keys_expiring": "  Expiring 7d: {d7} | 30d: {d30}",
    "dashboard_keys_stuck": "  Stuck: {stuck} | Avg per user: {avg}",
    "dashboard_proxy_header": "<b>🌐 Proxy</b>",
    "dashboard_proxy_stuck": "  ⚠️ Stuck: {count}",
    "dashboard_system_header": "<b>⚙️ System</b>",
    "dashboard_warp_on": "on",
    "dashboard_warp_off": "off",
    "dashboard_warp_tunnel": " · tunnel: {state}",
    "dashboard_warp_errors": " · errors: {count}",
    "dashboard_warp_db": "  WARP: {warp} | DB: {db}",
    "dashboard_backup_last": "  Last backup: {age}",
    "dashboard_backup_none": "  Last backup: no data",
    "dashboard_age_minutes": "{n} min ago",
    "dashboard_age_hours": "{n} h ago",
    "dashboard_age_days": "{n} d ago",
    "dashboard_activity_header": "<b>📋 Activity</b>",
    "dashboard_activity_audit": "  Audit 24h: {d1} | 7d: {d7}",
    "dashboard_activity_announcements": "  Announcements in 30d: {count}",
    "dashboard_activity_recent": "  Latest:",
    "proxy_admin_title": "<b>Proxy — status and statistics</b>",
    "word_yes": "yes",
    "word_no": "no",
    "proxy_field_host": "Host",
    "proxy_field_port": "Port",
    "proxy_field_login": "Login",
    "proxy_field_password": "Password",
    "proxy_field_source": "Source",
    "proxy_mode_managed": "managed (a secret of one's own)",
    "proxy_mode_static": "static (one shared secret)",
    "proxy_admin_enabled": "• enabled: {value}",
    "proxy_admin_address": "• host: {host} | port: {port}",
    "proxy_admin_service": "• service: {service} | listening: {listening}",
    "proxy_admin_issued": "• issued: {issued} | active: {active} | revoked: {revoked}",
    "proxy_admin_issued_mtproto": "• issued: {issued} | active: {active} | deactivated: {deactivated}",
    "proxy_admin_managed": "• managed: {issued} issued, {active} active, {revoked} revoked",
    "proxy_admin_mode": "• mode: {value}",
    "proxy_admin_static": "• legacy/static records: {n}",
    "proxy_admin_runtime_secrets": "• runtime secrets: {n}",
    "proxy_admin_pending": "• pending: {n}",
    "proxy_admin_deleted": "• deleted: {n}",
    "proxy_admin_failed": "• failed: {n}",
    "proxy_admin_last_issued": "• last issued: {at}",
    "proxy_admin_user_active": "  active: {value}",
    "proxy_admin_user_failed": "  failed: {n}",
    "diag_module_disabled": "module off",
    "proxy_admin_users_header": "<b>Users</b>",
    "proxy_admin_module_off": "• ⛔ module is switched off in «Protocol modules» — no new accesses are issued",
    "diag_title": "<b>Diagnostics</b>  <b>{overall}</b>",
    "diag_disabled_modules": "<b>Disabled modules:</b>",
    "diag_module_disabled_since": " (since {date})",
    "btn_group_people": "👥 People and access",
    "btn_group_mon": "📊 Monitoring",
    "btn_group_comms": "📢 Broadcasts",
    "btn_group_infra": "🧩 Protocols and routing",
    "btn_group_ops": "🛠 Maintenance",
    "admin_group_people_title": "👥 <b>People and access</b>",
    "admin_group_mon_title": "📊 <b>Monitoring</b>",
    "admin_group_comms_title": "📢 <b>Broadcasts</b>",
    "admin_group_infra_title": "🧩 <b>Protocols and routing</b>",
    "admin_group_ops_title": "🛠 <b>Maintenance</b>",
    "btn_pending_requests": "⏳ Requests: {count}",
    "btn_pending_trials": "🧪 Trials: {count}",
    "btn_moderator_panel": "🛡 Moderator panel",
    "btn_to_requests": "📋 To requests",
    "btn_user_search": "🔎 Find a user",
    "btn_back_to_user": "‹ To the user",
    "user_search_prompt": "Send a Telegram ID or @username (part of the name works too).",
    "user_search_nothing": "Nobody matches «{query}». Try again or go back to the list.",
    "user_search_results": "Matches for «{query}»:",
    "moderator_assign_confirm": "Make {user} a moderator? A moderator handles access requests and can block users.",
    "moderator_remove_confirm": "Remove the moderator role from {user}?",
    "trial_reset_confirm": "Reset the trial for {user}? They will be able to request a trial key again.",
    "admin_delivered_hysteria2": "Admin has issued you Hysteria2 key #{id}.\n\n{config_text}",
    "seg_protocol_off": "off",
    "batch_confirm_resume": "Send broadcast #{id} now?",
    "batch_confirm_retry": "Retry the failed messages of broadcast #{id}?",
    "batch_confirm_cancelbatch": "Cancel broadcast #{id}? The unsent messages will not go out.",
    "maintenance_disable_confirm": "End maintenance mode? Every user will get a notification.",
    "btn_maintenance_disable_confirm": "✅ End and notify",
    "btn_module_env_off": "ℹ️ .env",
    "module_env_off_alert": "{label} is switched off in .env ({flag}=false). The module toggle cannot turn it on: change .env and restart the bot.",
    "warp_disable_confirm": "Turn WARP routing off? All traffic goes direct; the split list is kept.",
    "warp_restart_confirm": "Restart WARP routing? The routes are flushed and re-applied — a short interruption is possible.",
    "warp_iface_restart_confirm": (
        "Restart the WARP tunnel unit so the new config takes effect? "
        "WARP traffic stops for a few seconds while the interface comes back up."
    ),
    "warp_restart_routes_off": "WARP routes are off — nothing to restart. Use «Enable».",
    "warp_killswitch_on_confirm": "Turn the kill-switch on? When the tunnel is down, WARP-routed traffic is blocked instead of going direct.",
    "warp_killswitch_off_confirm": "Turn the kill-switch off? When the tunnel is down, traffic goes direct from the server's real IP.",
    "aio_reason_would_empty": "the subscription would be left with no active key",
    "relay_toggle_enabled_confirm": "Disable relay {label}? {count} active keys use it — their links stop working.",
    # The setup wizard and the TOTP second factor (docs/wizard.md).
    "btn_wizard": "🧙 Setup wizard",
    "btn_security": "🔐 Security",
    "wizard_title": "🧙 <b>Setup wizard</b>\n\nEach mode is a fixed set of root helpers: a plan first (what will change), then apply, verify, and a rollback on failure. A run lives in its own systemd unit and survives a restart of the bot.",
    "wizard_not_installed": "⚠️ The wizard helpers are not installed on this server (/usr/local/sbin/vpn-bot-wizard). The next deploy installs them.",
    "wizard_unavailable": "The setup wizard is not wired.",
    "wizard_active_line": "⏳ Run #{id} is in progress: {mode}. A new one cannot start until it ends.",
    "wizard_daily_line_on": "⏰ Daily self-check: <b>on</b> (a message only when something deviates).",
    "wizard_daily_line_off": "⏰ Daily self-check: off.",
    "wizard_mode_selfcheck": "🩺 Self-check",
    "wizard_mode_dump": "📦 Diagnostic dump",
    "wizard_mode_update": "⬆️ Update the bot",
    "btn_wizard_active": "👁 Run #{id}: {mode}",
    "btn_wizard_history": "📜 History",
    "btn_wizard_daily_on": "⏰ Daily self-check: on",
    "btn_wizard_daily_off": "⏰ Daily self-check: off",
    "btn_wizard_log": "📄 Log",
    "btn_wizard_apply": "✅ Apply",
    "btn_wizard_cancel": "✖️ Cancel",
    "btn_wizard_artifact": "📦 Dump file",
    "btn_wizard_menu": "🧙 Setup wizard",
    "wizard_daily_on": "Daily self-check switched on",
    "wizard_daily_off": "Daily self-check switched off",
    "wizard_started": "Run #{id} started",
    "wizard_confirmed": "Plan confirmed — applying",
    "wizard_cancelled": "Run cancelled",
    "wizard_state_planned": "plan",
    "wizard_state_running": "running",
    "wizard_state_verifying": "verifying",
    "wizard_state_succeeded": "done",
    "wizard_state_rolled_back": "rolled back",
    "wizard_state_failed": "failed",
    "wizard_state_cancelled": "cancelled",
    "wizard_origin_scheduled": "⏰ scheduled",
    "wizard_run_header": "🧙 <b>{mode}</b> · run #{id}\nState: {state}",
    "wizard_update_steps_title": "<b>The deploy's steps</b>",
    "wizard_update_restart_note": "ℹ️ The deploy restarts the bot — that is expected: the run lives in its own unit, and after the restart the bot posts the result right here.",
    "wizard_plan_title": "<b>Plan (what will change):</b>",
    "wizard_plan_confirm_hint": "Apply? The plan is valid for 30 minutes.",
    "wizard_selfcheck_counts": "🟢 {green} · 🟡 {yellow} · 🔴 {red}",
    # Self-check items the helper names by message (scripts/wizard/vpn-bot-wizard-selfcheck MESSAGES; same English text).
    "wizard_dump_ready": "📦 The dump is collected and redacted — the file is below.",
    "wizard_failed_hint": "Details are in the log («📄 Log»).",
    "wizard_scheduled_alert": "🩺 <b>Daily self-check</b> (run #{id}): something deviates.",
    "wizard_scheduled_failed": "🩺 <b>Daily self-check</b> (run #{id}) did not complete: {state}. Details are in the log.",
    "wizard_history_empty": "📜 No wizard runs yet.",
    "wizard_history_title": "📜 <b>Run history</b> ({total} in total):",
    "wizard_artifact_missing": "The file of run #{id} was not found.",
    "wizard_artifact_caption": "📦 Diagnostic dump, run #{id} (secrets redacted)",
    "wizard_param_invalid": "Parameter «{name}» does not fit its type or range.",
    "wizard_unknown_mode": "There is no such wizard mode.",
    "wizard_busy": "Run #{id} ({mode}) is in progress. Only one at a time.",
    "wizard_launch_failed": "The wizard helper could not be launched: {detail}",
    "wizard_run_not_found": "Run not found.",
    "wizard_not_awaiting": "This run is not waiting for a confirmation.",
    "wizard_log_missing": "The log of this run is not available.",
    "dangerous_protocol_uninstall": "removing a protocol from the server",
    "dangerous_protocol_disable": "disabling a protocol and deleting all its keys",
    "dangerous_relay_delete_keys": "deleting a relay together with its keys",
    "dangerous_wizard_dump": "a diagnostic dump of the server",
    "dangerous_wizard_update": "updating the bot",
    "dangerous_relay_pair": "issuing a relay pairing code",
    "dangerous_relay_update": "updating a relay",
    "dangerous_relay_apply": "changing a relay's ports/target",
    "dangerous_relay_uninstall": "uninstall on a relay (removal from its host)",
    "btn_wizard_relay": "🛰 Relay",
    "btn_wizard_relay_ssh_port": "🔑 Relay SSH port",
    "dangerous_relay_ssh_port": "a relay's SSH port",
    "btn_wizard_relay_input_filter": "🛡 Relay input filter",
    "dangerous_relay_harden": "bring a relay to the defaults (input filter, SSH port)",
    "btn_relay_harden": "🛡 Bring to the defaults",
    "btn_relay_harden_named": "🛡 Bring to the defaults: {name}",
    "btn_relay_harden_later": "Later",
    "btn_relay_harden_confirm": "✅ Confirm",
    "btn_relay_harden_to_card": "🛰 To the relay's card",
    "relay_harden_what_ssh": "SSH on 22",
    "relay_harden_what_filter": "the input filter is off",
    "relay_harden_alert": "<b>⚠️ relay {name}: {what} — bring it to the defaults?</b>\n\nThe installer leaves a new relay on its current SSH port and without the input filter, so its first deploy cannot cut the bot off; nothing moves it to the defaults (SSH {port}, filter on) afterwards.\n«🛡 Bring to the defaults»: the input filter first (confirmed by a new ssh session of the bot, a 5-minute dead-man), then SSH moves to {port} (22 closes only once the new port is proven). Each step is rolled back when it fails.\n«Later» — not asked again. The way back: «🧙 Wizard» → «🔑 Relay SSH port» / «🛡 Relay input filter», or the relay's card.",
    "relay_harden_card_line": "⚠️ <b>Not at the defaults:</b> {what} — «🛡 Bring to the defaults»",
    "relay_harden_title": "<b>🛡 Bring relay {name} to the defaults</b>",
    "relay_harden_plan_steps": "Left: {what}. The steps:",
    "relay_harden_plan_note": "The steps run one after another; each is atomic and rolled back when it fails. The filter goes before the port: it closes everything but SSH and reverts by itself (the dead-man), so if the move to {port} fails (the provider blocks the port, say), the relay stays filtered, on 22.",
    "relay_harden_step_filter_on": "input filter: on (apply, a 5-minute dead-man)",
    "relay_harden_step_filter_confirm": "input filter: confirmed by a new ssh session of the bot",
    "relay_harden_step_ssh_set": "SSH: listen on 22 and {port}",
    "relay_harden_step_ssh_finish": "SSH: {port} proven, 22 closed",
    "relay_harden_working": "Bringing the relay to the defaults…",
    "relay_harden_done": "✅ relay {name} is at the defaults: SSH {port}, the input filter on.",
    "relay_harden_failed": "❌ Failed: {error}",
    "relay_harden_later_done": "OK, relay {name} — later. Not asked again; the way back: «🧙 Wizard» → «🔑 Relay SSH port» / «🛡 Relay input filter», or the relay's card.",
    "relay_harden_nothing": "relay {name} is at the defaults already: SSH not on 22, the input filter on.",
    "relay_harden_agent_old": "The agent on relay {name} is {version}: it cannot do this. Update the agent first («⬆️ Update the agent»), then «🛡 Bring to the defaults».",
    "relay_harden_filter_failed": "the input filter on {name} was not confirmed ({error}) — rolled back: RELAY_INPUT_FILTER=off, the table removed.",
    "relay_harden_filter_failed_deadman": "the input filter on {name} was not confirmed ({error}) and could not be rolled back right away — the dead-man removes it within 5 minutes; the relay's .env was not changed.",
    "relay_harden_ssh_failed": "the SSH move to {port} failed ({error}) — rolled back: SSH on 22 alone again.",
    "relay_harden_ssh_failed_stuck": "the SSH move to {port} failed ({error}), and so did the rollback ({rollback}). Check «🔑 Relay SSH port».",
    # A foreign sshd override on a relay (services/relay_sshd_override.py, bot/handlers/relay_sshd.py).
    "btn_relay_ssh_key": "🔑 Add my SSH key",
    "btn_relay_ssh_key_all": "📤 Apply to all relays",
    "dangerous_relay_ssh_key": "adding an SSH key to root's authorized_keys on a relay",
    "relay_ssh_key_ask": "🔑 <b>An SSH key on relay {name}</b>\n\nSend your <b>public</b> key as one line — the contents of the <code>.pub</code> file:\n<code>ssh-ed25519 AAAA… you@laptop</code>\n\nAccepted: ssh-ed25519, ecdsa-sha2-nistp256/384/521 and ssh-rsa of 3072+ bits; no options (command=, from= …). The key goes into root's authorized_keys as a personal key and is kept in the bot: the bot adds it to every new relay at its pairing.",
    "relay_ssh_key_working": "⏳ Adding the key to relay {name}…",
    "relay_ssh_key_added": "✅ Key added to relay {name}: {fingerprint} ({label}, {bits} bits).",
    "relay_ssh_key_present": "☑️ This key is already on relay {name}: {fingerprint} ({label}, {bits} bits) — not added twice.",
    "relay_ssh_key_kept": "The key is kept in the bot: it is added to every new relay at its pairing.",
    "relay_ssh_key_failed": "❌ Key not added: {error}",
    "relay_ssh_key_stale": "This button is stale: the bot no longer keeps this key. Add it again with «🔑 Add my SSH key».",
    "relay_ssh_key_agent_old": "The agent of relay {name} ({version}) cannot add a key yet. «⬆️ Update agent» first: without a personal key the update neither enables key-only login nor moves the SSH port.",
    "relay_ssh_key_all_working": "⏳ Adding key {fingerprint} to every relay…",
    "relay_ssh_key_all_title": "🔑 Key {fingerprint} on the other relays:",
    "relay_ssh_key_all_added": "✅ {name}: added",
    "relay_ssh_key_all_present": "☑️ {name}: already there",
    "relay_ssh_key_all_failed": "⚠️ {name}: {error}",
    "relay_ssh_key_all_none": "No other relay with an agent.",
    "relay_ssh_key_one_line": "Send ONE public key line: the type, the base64 and (optionally) a comment.",
    "relay_ssh_key_private": "That is a PRIVATE key — the message was deleted. Never send it; if it may have reached someone else, make a new one. Send the line of the .pub file.",
    "relay_ssh_key_format": "That is not a public SSH key: send a line like «ssh-ed25519 AAAA… comment».",
    "relay_ssh_key_options": "A line with options (command=, from=, restrict …) is not accepted: send the key itself — «type base64 comment».",
    "relay_ssh_key_type": "Type {type} is not accepted: only ssh-ed25519, ecdsa-sha2-nistp256/384/521 and ssh-rsa of 3072+ bits.",
    "relay_ssh_key_rsa_short": "An ssh-rsa key of {bits} bits is too short: at least {min} are needed. Better make an ssh-ed25519 one.",
    "relay_ssh_key_keygen": "ssh-keygen on relay {name} did not accept the key: {error}",
    "relay_ssh_key_bot_key": "This key is already on relay {name} behind command= (the bot's or the jump key) — it cannot become a personal key.",
    # The relay's scheduled reboot (services/relay_reboot.py, bot/handlers/admin_relays.py).
    "btn_relay_reboot": "🔁 Scheduled reboot",
    "btn_relay_reboot_set": "✏️ Set the offset",
    "btn_relay_reboot_auto": "⚙️ Auto for all relays",
    "dangerous_relay_reboot": "changing the time of a relay's scheduled reboot",
    "relay_agent_status_reboot": "• scheduled reboot: {time}, offset {offset} min{default}, next — {next}",
    "relay_agent_status_reboot_default": ", the default",
    "relay_agent_status_reboot_no_next": "not scheduled",
    "relay_agent_status_reboot_not_installed": "• scheduled reboot: {time}, offset {offset} min{default} — the timer comes with the relay's next update",
    "relay_reboot_warn_invalid": "⚠️ <b>RELAY_REBOOT_OFFSET_MIN in the relay's .env is not a number from 0 to 360</b>: the relay's deploy will stop. Set the offset with «🔁 Scheduled reboot».",
    "relay_reboot_warn_stopped": "⚠️ <b>the scheduled reboot timer is {enabled}/{active}</b> — the relay will not reboot or pick up kernel updates; the next deploy turns it on.",
    "relay_reboot_warn_pending": "• systemd still schedules the reboot at {calendar} — the new time takes effect with the relay's update",
    "relay_reboot_screen": "🔁 <b>Scheduled reboot — {name}</b>\n\nReboots: {days}. The main server at {main_time}, every relay later by its own offset, so main, the hub and the edges never go down together.\n\nNow: {current}\nThe bot's proposal: {auto_time} (offset {auto} min) — in the relays' order, the hub last.\n\nThe reboot is skipped while the relay runs an update, a rollback, a deploy or an SSH port migration; the next one is five days later.",
    "relay_reboot_current": "{time} (offset {offset} min{default})",
    "relay_reboot_current_unknown": "unknown — the agent is older than 11 or no status yet",
    "relay_reboot_current_invalid": "not a number from 0 to 360 in .env",
    "relay_reboot_ask": "✏️ <b>Reboot offset of relay {name}</b>\n\nSend how many minutes after the main server ({main}) this relay reboots — from 0 to 360. For example: 30 → {ex30}, 90 → {ex90}.\nNow: {current}. The bot's proposal: {auto} min.",
    "relay_reboot_working": "⏳ Setting the reboot time on relay {name}…",
    "relay_reboot_done": "✅ relay {name}: scheduled reboot at {time} (offset {minutes} min), {days}.",
    "relay_reboot_done_next": "Next: {next}.",
    "relay_reboot_done_pending": "The relay has no timer yet: the time is in .env and takes effect with the relay's next update.",
    "relay_reboot_failed": "❌ The reboot time was not changed: {error}",
    "relay_reboot_agent_old": "The agent of relay {name} ({version}) cannot change the reboot time yet. «⬆️ Update agent» first.",
    "relay_reboot_bad_offset": "The offset is a whole number of minutes from 0 to {max}, not «{value}».",
    "relay_reboot_auto_working": "⏳ Putting the relays' scheduled reboots in order…",
    "relay_reboot_auto_title": "🔁 <b>Relays' scheduled reboot</b> (the main server — {main}):",
    "relay_reboot_auto_set": "✅ {name}: {time} (offset {minutes} min)",
    "relay_reboot_auto_set_pending": "✅ {name}: {time} (offset {minutes} min) — takes effect with the relay's update",
    "relay_reboot_auto_unchanged": "☑️ {name}: {time} — already so",
    "relay_reboot_auto_failed": "⚠️ {name}: {error}",
    "relay_reboot_auto_none": "No relay with an agent.",
    "dangerous_relay_sshd_override": "moving a foreign sshd override on a relay to /root/attic",
    "dangerous_fallback_proxy_notice": "a broadcast of the new proxy address to proxy users",
    "dangerous_fallback_proxy_reconcile": "bringing the proxies to the hub (the agent's apply on the hub)",
    "btn_relay_sshd_override": "🧹 Remove foreign override: {name}",
    "relay_sshd_override_alert": "<b>⚠️ relay {name}: the foreign file {path} re-opens password login</b>\nIt beats the repo's login keys ({keys}). A hoster's panel usually drops it on a «password reset». While it is there, the relay's deploy stops in Phase 1.",
    "relay_sshd_override_alert_hint": "«🧹 Remove foreign override» moves the file to /root/attic (never deletes it), checks sshd -t, reloads ssh and checks sshd -T; any failure puts everything back.",
    "relay_sshd_override_hint": "This is a foreign file in sshd_config.d (not from the repo): it beats a repo login key. «🧹 Remove foreign override» moves it to /root/attic and reloads ssh — rolled back on any failure.",
    "relay_sshd_override_title": "<b>🧹 Foreign sshd override on relay {name}</b>",
    "relay_sshd_override_plan": "The file {path} beats the repo's login keys.\nWhat happens: the agent runs the host check again and removes the file only if the check names it; moves it to {attic} (never deletes it), checks sshd -t, reloads ssh and compares sshd -T with the repo's values. Any failure puts the file back.\nPrecondition: root's authorized_keys holds your own key (a line without command=) — otherwise refused, so you do not lose your way in.",
    "relay_sshd_override_confirm_hint": "Confirm?",
    "relay_sshd_override_confirm_code": "The TOTP code is the confirmation.",
    "relay_sshd_override_step": "move {path} to /root/attic, sshd -t, reload ssh, sshd -T",
    "relay_sshd_override_working": "Removing the foreign override…",
    "relay_sshd_override_done": "✅ {path} moved to {moved}; sshd checked and reloaded, login is key-only again.",
    "relay_sshd_override_still": "⚠️ Another foreign file still beats the key: {paths} — remove it too.",
    "relay_sshd_override_failed": "❌ Failed: {error}",
    "relay_sshd_override_error": "the agent did not remove {path}: {error}",
    "relay_personal_key_card_warning": "🔒 <b>No personal SSH key of yours on the relay!</b> root's authorized_keys holds only the bot's keys (command=). Until it does, a deploy neither enables key-only login nor moves the SSH port: with the password off, only the bot could get in. <b>Add your own key: «🔑 Add my SSH key».</b>",
    "relay_net_card_ok": "• relay network: ✅ DNS and internet access are fine",
    "relay_net_card_dns": "• relay network: ❌ <b>DNS does not work</b> ({name} does not resolve) since {since} — a relay update will not start",
    "relay_net_card_egress": "• relay network: ❌ <b>no connection to most of the internet</b> since {since} ({reached} of {total} reachable; unreachable: {unreachable}) — its hoster's problem; a relay update will not start",
    "relay_net_card_unknown": "• relay network: ❔ the network check did not answer",
    "relay_net_alert_dns": "🌐❌ <b>Relay {label} ({name}): DNS does not work on the server</b>\n\nSince {since} the relay does not resolve {host_name} ({error}).\n\n⚠️ This relay cannot be updated or rolled back now: the bot refuses before any change. The bot never changes the host's DNS — check the resolver with the hoster. If keys through this relay stopped working for users, stop handing them out for now with the button below: no key is deleted (the bot changes nothing by itself).",
    "relay_net_alert_egress": "🌐❌ <b>Relay {label} ({name}): the server cannot reach most of the internet — its hoster's problem</b>\n\nSince {since} the relay reaches {reached} of {total} independent networks; unreachable: {unreachable}.\n\n⚠️ This relay cannot be updated or rolled back now: the bot refuses before any change. If keys through this relay stopped working for users, stop handing them out for now with the button below: no key is deleted (the bot changes nothing by itself).",
    "relay_net_alert_recovered": "🌐✅ Relay {label} ({name}): the network is fine again — DNS and internet access work (the outage began {since}). If you stopped handing out its keys, switch it back on in «🖥 Servers».",
    "relay_personal_key_alert": "🔒 <b>Relay {label} ({name}): no personal SSH key of yours!</b>\n\nroot's authorized_keys holds only the bot's keys (command=) — nobody gets a shell with them. Until there is one, the relay's deploy <b>does not enable</b> key-only login and <b>does not move</b> the SSH port, and the agent refuses a port change.\n\n<b>Add your public key</b> with the button below, or with the password off only the bot can get into the relay.",
    "relay_no_personal_key": "root's authorized_keys on relay {name} holds no personal key of yours (only the bot's command= keys): moving the SSH port would leave a relay only the bot can enter. Add your own key. Nothing was changed.",
    "relay_sshd_override_no_key": "root's authorized_keys on relay {name} holds no key of yours (only the agent's and the jump key) — add your own key, or you will lose your way in. Nothing was changed.",
    "relay_sshd_override_agent_old": "the agent on relay {name} is {version}: it cannot remove an override. Remove {path} by hand (see below), then update the agent.",
    "relay_sshd_override_bad_path": "{path} is not a foreign file in /etc/ssh/sshd_config.d.",
    "relay_sshd_override_stale": "This button is outdated: the bot no longer knows the file. Open the relay's card or «🛡 Bring to defaults» — they check afresh.",
    "relay_sshd_override_manual": "The relay's agent ({version}) cannot remove an override yet, and the update that would bring the new agent is exactly what it stops. Once, by hand, over ssh with your own key:\n<pre>mkdir -m 700 -p /root/attic\n{commands}\nsshd -t &amp;&amp; systemctl reload ssh</pre>then «⬆️ Update agent». From then on the bot removes such a file itself, with a button.",
    "relay_harden_what_sshd": "foreign sshd override ({count})",
    "relay_harden_step_sshd_check": "check for foreign sshd overrides (host check) and move them to /root/attic",
    "relay_update_log_missing": "the relay's update log is unavailable: {error}",
    "relay_update_log_old_agent": "The relay's agent ({version}) does not hand out the update log. It is on the relay itself: /root/deploy-*.log.",
    "relay_update_log_caption": "📄 Update log of relay {name} ({path}, the end of the file; secrets redacted)",
    # One message, one confirmation (bot/totp_gate.py in place; «Update bot» / «Update agent»).
    "totp_gate_in_place": "🔐 Send the code from your authenticator app (or a backup code) — it is the confirmation: {action} starts right away. The message with the code is deleted.",
    "btn_gate_cancel": "✖️ Cancel",
    "totp_gate_undone": "✖️ Cancelled — nothing was started.",
    "wizard_already_running": "Run #{id} ({mode}) is already under way — its result arrives in the same message.",
    "wizard_state_step": "step: {step}",
    "wizard_step_plan": "plan and check",
    "wizard_step_apply": "apply",
    "wizard_step_verify": "verify",
    "wizard_step_rollback": "rollback",
    "wizard_run_header_new": "🧙 <b>{mode}</b>\nState: {state}",
    "wizard_update_plan_note": "Deploys origin/main through scripts/redeploy.sh: first the check (Phase 1: tests and gates, changes nothing), then the install and the restart. Any failure once changes began rolls back to the previous version.",
    "wizard_update_confirm_hint": "Confirm? This is the only confirmation — the run goes on by itself.",
    "wizard_update_confirm_code": "The TOTP code is the confirmation; the run goes on by itself.",
    "btn_wizard_back": "⬅️ Back",
    "relay_update_confirm_hint": "Confirm? This is the only confirmation — the update goes on by itself.",
    "relay_update_confirm_code": "The TOTP code is the confirmation; the update goes on by itself.",
    "btn_relay_update_cancel": "✖️ Cancel",
    "relay_update_already_running": "An update of this relay is already under way — run #{id}. Its result arrives in the same message.",
    "relay_filter_title": "<b>🛡 Relay input filter</b>",
    "relay_filter_intro": "A relay's input filter (table inet vpnrelay_input) lets in only SSH, ICMP and what is allowed explicitly; a new relay is installed without it. «🛡 Bring to the defaults» turns it on (confirmed by a new ssh session of the bot) and moves SSH off 22.",
    "relay_filter_line": "• {name} — filter: {status}",
    "relay_filter_line_unknown": "• {name} — filter: unknown (no agent status)",
    "relay_filter_none": "No relay with an agent.",
    "ssh_port_relay_started": "<b>🔑 Relay {name} listens for SSH on {old} and {new} — confirm closing {old}.</b>\n\nThe move of SSH to port {new} started {since}: both ports are open. «Confirm» — the bot connects to the relay's agent on the NEW port {new} (from main or through the hub); only if that connection gets through is {old} closed. «Keep {old}» — both ports stay, the bot does not ask again (to come back: Setup wizard → «🔑 Relay SSH port»).\n\n⚪ Calling the agent on the new port (the proof)\n⚪ Phase 2 on the relay: the old port closed\n⚪ The hub's jump line\n⚪ Confirming the input filter",
    "btn_relay_ssh_port_confirm": "✅ Confirm closing {old}",
    "btn_relay_ssh_port_keep": "Keep {old}",
    "btn_relay_ssh_port_resume": "↩️ Resume the move",
    "btn_relay_ssh_port_set": "✏️ Change the port",
    "relay_ssh_port_progress": "<b>🔑 Closing the old SSH port (new {port})</b>",
    "relay_ssh_port_plan_title": "<b>The steps of «Confirm»</b>",
    "relay_ssh_port_step_probe": "Calling the agent on the new port (the proof)",
    "relay_ssh_port_step_phase2": "Phase 2 on the relay: the old port closed",
    "relay_ssh_port_step_jump": "The hub's jump line",
    "relay_ssh_port_step_filter": "Confirming the input filter",
    "relay_ssh_port_title": "<b>🔑 Relay SSH port</b>",
    "relay_ssh_port_intro": "The port sshd listens on, on every relay with an agent, and the move to SSH_PORT. The old port closes only after the bot reached the agent on the new one.",
    "relay_ssh_port_none": "No relay with an agent.",
    "relay_ssh_port_line_phase1": "⚠️ {name}: listens on {old} and {new} — waiting for the confirmation to close {old}",
    "relay_ssh_port_line_held": "⏸ {name}: listens on {old} and {new} — {old} kept as you chose",
    "relay_ssh_port_line_steady": "✅ {name}: port {port}",
    "relay_ssh_port_line_unknown": "❔ {name}: the bot uses {port}; the agent did not report the move (update the agent)",
    "relay_ssh_port_relay_title": "<b>🔑 SSH port of relay {name}</b>",
    "relay_ssh_port_bot_port": "The bot connects to the agent on port {port}.",
    "relay_ssh_port_ask": "The relay's new SSH port (1–65535; not a forwarded port). The relay listens on the old one and the new one right away; the old one closes after «Confirm».",
    "relay_ssh_port_bad": "Not usable as the SSH port: {value}",
    "relay_ssh_port_working": "Running on the relay…",
    "relay_ssh_port_finished": "✅ The old port is closed: the relay listens for SSH on {port} only, and the bot uses it.",
    "relay_ssh_port_kept": "⏸ The old port is kept: the relay listens on both, no deploy or timer closes it, the bot does not ask again.",
    "relay_ssh_port_resumed": "↩️ The move goes on: the relay waits for the confirmation to close the old port.",
    "relay_ssh_port_set_done": "✅ The relay listens on the old port and on {port}. To close the old one — «Confirm».",
    "relay_ssh_port_failed": "❌ Not done, nothing closed on the relay: {error}",
    "relay_agent_uninstalled": "The relay was already uninstalled — it forwards nothing any more. What is left: delete the record («🗑 Delete») or disconnect the agent.",
    "relay_agent_unavailable": "Relay management is not wired.",
    "relay_agent_not_managed": "This relay has no agent — connect one from the relay's page.",
    "relay_agent_refused": "The relay refused: {error}",
    "relay_agent_protocol": "Incompatible agent version on the relay ({value}) — update the relay.",
    "relay_agent_mismatch": "The relay was set up with another code ({got}).",
    "relay_agent_bad_forward": "Bad target or ports: {error}",
    "relay_key_missing": "The bot has no SSH key for relays ({path}).",
    "relay_key_unusable": "The bot's SSH key for relays is unreadable or not private ({path}, 0600).",
    "relay_key_create_failed": "Could not create the SSH key for relays ({path}) — create it as root (docs/relay.md).",
    "relay_ssh_bad_host_key": "The relay showed no usable host key.",
    "relay_ssh_bad_host": "The relay's address must be a DNS name or IPv4.",
    "relay_ssh_bad_request": "Internal error: a request outside the agent's list.",
    "relay_ssh_no_client": "No ssh client on the server (apt install openssh-client).",
    "relay_ssh_timeout": "The relay did not answer in time.",
    "relay_ssh_host_key_changed": "The relay's host key changed — this is not the same relay (or it was reinstalled). Delete the record and connect again.",
    "relay_ssh_failed": "SSH: {error}",
    "relay_ssh_dropped": "The SSH connection dropped.",
    "relay_update_detached_checking": "⚠️ The connection to the relay dropped — checking whether the deploy goes on there…",
    "relay_update_detached": "⚠️ Connection to the relay lost, the deploy goes on on the server — following it.",
    "relay_update_followed": "ℹ️ The result came after the connection was lost (the relay's update-status).",
    "relay_update_unconfirmed": "❌ The deploy on the relay is not confirmed: the connection dropped before it started ({error}).",
    "relay_update_follow_timeout": "⚠️ The deploy's result is unknown: the relay did not report one within {minutes} min. Check the relay's card and «📄 Log».",
    "relay_update_attached": "A deploy is already running on the relay (started at {time}) — showing its progress, not starting another.",
    "relay_update_attaching": "A deploy is already running on the relay — attaching to it…",
    "relay_update_resumed": "The bot restarted — following the deploy again.",
    "relay_ssh_host_key_changed_hub": "The host key of the hub ({hub}) or of the relay behind it does not match the pinned one — not the same server (or it was reinstalled).",
    "relay_ssh_not_behind_hub": "{value} is not on hub {hub}'s list — a call through the hub does not go there.",
    "relay_ssh_jump_refused": "Hub {hub} does not let the bot through to {value} (permitopen): the hub's jump line is not the one the bot wrote.",
    "relay_ssh_jump_connect": "Hub {hub} could not reach {value}: {error}",
    "relay_ssh_jump_denied": "Hub {hub} did not accept the bot's jump key: its jump line is missing or holds another key.",
    "relay_hub_route_no_hub": "This relay is managed through the hub, but there is no hub (or it has no agent) — assign one in «🛟 Fallback mode».",
    "relay_jump_too_many": "Too many relays behind the hub ({count}): the jump line holds at most 32.",
    "relay_via_hub_is_hub": "«{name}» is the hub itself: the bot reaches it directly.",
    "relay_agent_outdated": "The agent on «{name}» does not know this request — update it («⬆️ Update the agent»).",
    "relay_pair_check_failed": "The check through the relay failed: {checks}",
    "relay_pair_no_commit": "Could not tell the bot's commit (.git).",
    "relay_pair_no_installer": "The bot's checkout has no scripts/install.sh.",
    "relay_pair_bad_address": "Relay address: IP, IP:port or a DNS name (got «{value}»).",
    "relay_pair_private_address": "{value} is not a public address: send the address the relay is reachable at from outside.",
    "relay_pair_name_pending": "A code is already issued for «{value}» — connect or cancel it.",
    "relay_pair_bad_target": "«{value}» is not the main server's DNS name.",
    "relay_pair_not_pending": "This code was already used, cancelled or has expired.",
    "relay_pair_no_source": "Could not tell the address of relay «{value}».",
    "totp_gate_prompt": "🔐 <b>Confirmation code required</b> — {action}.\n\nSend the 6-digit code from your authenticator app or a backup code. The message with the code will be deleted.",
    "totp_gate_required": "TOTP code required",
    "totp_gate_retry": "🔐 {error}\n\nSend the code again.",
    "totp_gate_ok": "✅ Confirmed. No code is asked for the next 5 minutes.",
    "totp_gate_cancelled": "Cancelled",
    "totp_backup_used": "A backup code was used. Left: {left}.",
    "btn_totp_continue": "▶️ Continue",
    "security_title": "🔐 <b>Security</b>",
    "security_totp_off": "Second factor (TOTP) is <b>off</b>. With it, dangerous actions — removing a protocol, mass deletions, updating the bot and more — require a code from an authenticator app.",
    "security_totp_on": "Second factor (TOTP) is <b>on</b>. Backup codes left: {left}.",
    "security_totp_locked": "⛔ Code entry is locked right now after 5 wrong codes in a row.",
    "btn_totp_enable": "🔐 Enable TOTP",
    "btn_totp_disable": "🚫 Disable TOTP",
    "btn_totp_reissue": "🔑 Reissue backup codes",
    "btn_totp_codes_saved": "✅ I saved the codes",
    "btn_totp_later": "Later",
    "totp_claim_offer": "🔐 We recommend enabling the second factor (TOTP) now: dangerous actions in the bot will then require a code from an authenticator app. You can also do it later — «Admin panel → 🔐 Security».",
    "totp_qr_caption": "Scan the QR with an authenticator app (Google Authenticator, Aegis, 1Password…).",
    "totp_secret_text": "🔐 <b>Setting up TOTP</b>\n\nIf the QR does not scan, enter the secret by hand:\n<code>{secret}</code>\n\nOr the otpauth link:\n<code>{uri}</code>\n\nThen send the <b>current 6-digit code</b> from the app. The messages with the secret will be deleted.",
    "totp_secret_retry": "🔐 {error}\n\nSend the current code from the app again.",
    "totp_enroll_cancelled": "TOTP setup cancelled",
    "totp_enabled_codes_title": "✅ <b>TOTP is on.</b>\n\nBackup codes — each works once. They are shown <b>only now</b>:",
    "totp_reissued_codes_title": "🔑 <b>New backup codes</b> (the old ones no longer work). Shown <b>only now</b>:",
    "totp_codes_warning": "Keep them outside Telegram (a password manager, paper). After you press the button this message is deleted.",
    "totp_codes_deleted": "The message with the codes was deleted",
    "totp_disable_prompt": "🚫 To disable TOTP, send a code from the app or a backup code.",
    "totp_reissue_prompt": "🔑 To reissue the backup codes, send the current code from the app (a backup code does not work here).",
    "totp_disabled_ok": "✅ TOTP is off.",
    "totp_reissued_ok": "✅ Backup codes reissued — the new ones are below.",
    "totp_invalid_code": "Wrong code.",
    "totp_locked": "⛔ Too many wrong codes in a row. Code entry is locked for {minutes} more min.",
    "totp_not_enabled": "TOTP is not enabled.",
    "totp_already_enabled": "TOTP is already enabled.",
    "totp_no_enrollment": "No TOTP setup in progress — start again in «🔐 Security».",
    "totp_unavailable": "TOTP is not wired.",
    "totp_key_missing": "The TOTP key file (/etc/vpn-bot/totp.key) is missing, and the secrets in the database are encrypted with it. Reset TOTP: sudo vpn-bot-totp-reset TELEGRAM_ID (docs/wizard.md).",
    "totp_key_unusable": "The TOTP key file (/etc/vpn-bot/totp.key) is unreadable or not private (needs 0600, owned by the bot's user). Details are in the log.",
    "totp_key_create_failed": "Could not create /etc/vpn-bot/totp.key — the bot cannot write to /etc/vpn-bot (docs/wizard.md#totp).",
    "totp_lock_alert": "⚠️ <b>TOTP</b>: {failures} wrong codes in a row for user <code>{user_id}</code>. Code entry is locked until {until}.",
    # ── «🛟 Fallback mode» (hub) — bot/handlers/admin_fallback.py, docs/relay.md ──
    "btn_fb_open": "🛟 Fallback mode",
    "btn_fb_on": "🟥 Switch the fallback mode on",
    "btn_fb_off": "🟩 Switch the fallback mode off",
    "btn_fb_repeat": "🔁 Repeat (finish it)",
    "btn_fb_setup": "⚙️ Set up the fallback",
    "btn_fb_settings": "⚙️ Settings",
    "btn_fb_auto_on": "🤖 Auto switch: ON",
    "btn_fb_auto_off": "🤖 Auto switch: off",
    "btn_fb_setup_again": "🧭 Setup wizard",
    "btn_fb_setup_skip": "Skip",
    "btn_fb_origin_other": "✏️ Another name",
    "btn_fb_fix_token": "🔑 Set the DNS API token",
    "btn_fb_fix_names": "🧭 Choose names",
    "btn_fb_fix_hub": "🛟 Choose a hub",
    "btn_fb_fix_names_list": "🧭 The names of the set",
    "btn_fb_fix_hub_card": "🛰 The hub's card",
    "btn_fb_on_with_names": "🛟 Enable with these names",
    "btn_fb_cand_add": "✅ Add the checked ones",
    "btn_fb_auto_enable": "🛟 Enable the fallback mode",
    "fb_settings_title": "<b>⚙️ Fallback mode settings</b>",
    "fb_auto_line_on": "🤖 Auto switch: <b>ON</b> — when the RU relays stably cannot reach main, the bot switches by itself and tells you.",
    "fb_auto_line_off": "🤖 Auto switch: off — the bot only offers to switch.",
    "fb_auto_switched_on": "🤖 Auto switch is on.",
    "fb_auto_switched_off": "🤖 Auto switch is off.",
    "fb_setup_needed": "The mode is not set up. It needs:",
    "fb_setup_item_token": "a DNS API token",
    "fb_setup_item_hub": "a hub — a relay outside Russia with an agent",
    "fb_setup_item_names": "the set of names ({count})",
    "fb_setup_step": "<b>Step {step}/{total}</b>",
    "fb_setup_hub_intro": "The hub is a relay with an agent outside Russia: in the fallback mode only it reaches main. Choose one:",
    "fb_setup_country_unknown": "country unknown",
    "fb_setup_hub_none": "No relay with an agent outside Russia. Connect one (🛰 Relay → ➕ Добавить relay) and come back.",
    "fb_setup_done": "✅ All set: the mode can be switched on from the main screen.",
    "fb_setup_fix": "Fix what is marked ❌ with the buttons below and press «Проверить».",
    "fb_setup_names_added": "Names added: {count}.",
    "fb_ask_origin_typed": "Send the origin's DNS name — it always points at main and is never in the set.",
    "fb_token_zone_ok": "The token manages zone {zone} ✅",
    "fb_err_token_zone": "The token does not see the zone of {name}: {error}",
    "fb_cand_intro": "The checked names will be switched to the hub. Uncheck what is not needed — then one confirmation.",
    "fb_cand_none": "Nothing to suggest: add a name by hand.",
    "fb_cand_why_sni": "the Hysteria2 certificate (HYSTERIA2_SNI): hy2 clients reach the server by it",
    "fb_cand_why_subscription": "the subscription's name: clients refresh the subscription by it",
    "fb_cand_why_relay": "the RU relays forward to it ({relays}): after the switch they go to the hub",
    "fb_cand_why_direct": "the direct links (XRAY_PUBLIC_HOST)",
    "fb_cand_title_on": "<b>🛟 Enable the fallback mode</b>\nThe set of names is empty — without it there is nothing to switch.",
    "fb_cand_title_setup": "<b>The set of names</b>",
    "fb_cand_nothing_checked": "No name is checked.",
    "fb_on_not_configured": "The mode is not set up yet: it needs a DNS API token and a hub. Press «⚙️ Set up the fallback».",
    "fb_progress_on": "<b>🛟 Enabling the fallback mode</b>",
    "fb_progress_off": "<b>🛟 Disabling the fallback mode</b>",
    "fb_progress_retry": "<b>🛟 Repeating the switch</b>",
    "fb_step_preflight": "Check (preflight)",
    "fb_step_jump": "The hub's jump line",
    # The proxies through the hub in the fallback mode (services/fallback.py «THE PROXIES», docs/proxy.md).
    "fb_step_proxy": "Proxies through the hub (ports on the hub)",
    "fb_pf_proxy_reach": "{proxy} through the hub: the hub {name} reaches main {main}:{port} (its own check)",
    "fb_pf_proxy_later": "{proxy} ({port}): the port goes onto the hub {name} when the mode is switched on — the hub's apply checks main {main}:{port} and rolls back if it does not answer; the VPN does not wait for it",
    "fb_pf_proxy_ssh": "{proxy}: port {port} is the SSH port of the hub {name} — it will not go through the hub (the agent refuses); change SOCKS5_PORT/MTPROTO_PORT or the hub's SSH port",
    "fb_pf_proxy_not_forwarded": "the mode is on, but the hub {name} does not forward {proxy}:{port} — users get main's address {main}:{port}, unreachable from Russia. The «🔁 Bring the proxies to the hub» button is below",
    "fb_pf_proxy_not_forwarded_failed": "the mode is on, but the hub {name} does not forward {proxy}:{port} — users get main's address {main}:{port}, unreachable from Russia. The last apply on the hub failed: {error}. The «🔁 Bring the proxies to the hub» button is below",
    "fb_route_on": "🧦 {proxy}: port {port} is on the hub now — users see the hub's address (logins/passwords unchanged).",
    "fb_route_off": "🧦 {proxy}: port {port} is off the hub — users see main's address again.",
    "fb_route_failed": "⚠️ {proxy}: port {port} not applied on the hub ({error}) — the proxies keep their address; the VPN is switched.",
    "fb_route_ssh": "⚠️ {proxy}: port {port} is the hub's SSH port — it will not go through the hub.",
    "fb_proxy_via_hub": "🧦 {proxy}: through the hub — {address}",
    "fb_proxy_direct": "🧦 {proxy}: direct — {address}",
    "btn_fb_proxy_reconcile": "🔁 Bring the proxies to the hub",
    "fb_proxy_reconcile_running": "Bringing the proxies to the hub…",
    "fb_proxy_reconcile_nothing": "✅ The proxies are where the mode wants them: nothing to change on the hub.",
    "fb_proxy_reconcile_off": "The mode is off — the proxies go straight to main, the hub has none of their ports.",
    "fb_proxy_reconcile_no_hub": "No hub with an agent — nowhere to bring the proxies.",
    "fb_proxy_reconcile_vpn_gap": "⚠️ The proxies were not brought over: the TCP set of the hub {name} ({have}) lacks the VPN ports {missing} — the bot never sends a set without them. «🔍 Check» first: the hub's forward.",
    "fb_proxy_reconcile_busy": "A switch of the mode is running — the proxies follow after it.",
    "fb_reconcile_failed_on": "⚠️ {proxy}: port {port} not applied on the hub ({error}) — users still get main's address; the hub's VPN ports untouched.",
    "fb_reconcile_failed_off": "⚠️ {proxy}: port {port} could not be taken off the hub ({error}); the hub's VPN ports untouched.",
    "fb_reconcile_deferred": "⏳ {proxy}: port {port} — the last apply on the hub failed ({error}); the bot retries later by itself, «🔁 Bring the proxies to the hub» — at once.",
    "fb_proxy_alert_on": "⚠️ <b>Fallback mode: a proxy is not on the hub</b>\n\nThe mode is on, but the hub {hub} does not forward {proxy}:{port} — users get main's address {main}:{port}, unreachable from Russia. The agent's apply on the hub failed (the hub's VPN ports untouched):\n<code>{error}</code>\n\nThe bot retries by itself in {minutes} min at the earliest. Right away — «🛟 Fallback mode» → «🔍 Check» → «🔁 Bring the proxies to the hub».",
    "fb_proxy_alert_off": "⚠️ <b>Fallback mode is off, but the hub {hub} still forwards {proxy}:{port}</b>\n\nTaking the port off failed (the hub's VPN ports untouched):\n<code>{error}</code>\n\nThe bot retries by itself in {minutes} min at the earliest.",
    "fb_proxy_notice_pending": "📣 The proxy address ({proxies}) changed — users keep the old links. Send them the new one with the button below (optional).",
    "btn_fb_proxy_notice": "📣 Send proxy users the new link",
    "btn_fb_proxy_notice_send": "✅ Send",
    "btn_fb_proxy_notice_skip": "Do not send",
    "fb_proxy_notice_confirm": "<b>📣 Broadcast of the new proxy address</b>\nRecipients: <b>{count}</b> (an active access to a proxy whose address changed). Each gets this message:",
    "fb_proxy_notice_none": "Nothing to send: the proxy address did not change.",
    "fb_proxy_notice_sent": "📣 Sent: {success} of {total} (not delivered: {failed}).",
    "fb_proxy_notice_skipped": "OK, no broadcast. Users see the new address in «Proxy».",
    "fb_proxy_notice_user_title": "📡 <b>The proxy address changed</b>",
    "fb_proxy_notice_user_line": "{proxy}: {address}",
    "fb_proxy_notice_user_tail": "Login and password stay the same — change only the server in your proxy settings. The ready link is in the bot, in «Proxy».",
    "module_hub_followed": "🛟 The fallback mode is on: the hub now follows the proxies.",
    "module_hub_failed": "⚠️ The fallback mode is on, but the hub did not follow the proxies: {error}",
    "fb_step_dns": "Writing the A records",
    "fb_step_verify": "Public resolvers' check",
    "fb_auto_suggest": "<b>🛟 The RU relays cannot reach main</b> for {passes} checks in a row ({minutes} min): {relays}. The hub reaches main. Enable the fallback mode?",
    "fb_auto_switched": "<b>🛟 The fallback mode was enabled automatically</b>: the RU relays could not reach main for {passes} checks in a row ({minutes} min): {relays}. To disable it — by hand on the «🛟 Режим фолбэка» screen.",
    "fb_auto_switched_partial": "<b>🛟 The fallback mode was enabled automatically, but not for every name</b> ({failed}): the RU relays could not reach main for {passes} checks ({minutes} min): {relays}. Open the screen and press «🔁 Повторить».",
    "fb_auto_blocked": "<b>🛟 The automatic switch did not pass the preflight</b>: the RU relays cannot reach main ({relays}). Open «🛟 Режим фолбэка» → «Проверить».",
    "fb_auto_failed": "<b>🛟 The automatic switch failed</b> ({relays}): {error}",
    "btn_fb_preflight": "🔍 Check (changes nothing)",
    "btn_fb_names": "📝 Names",
    "btn_fb_token": "🔑 DNS API token",
    "btn_fb_addr_main": "Main IPv4",
    "btn_fb_addr_hub": "Hub IPv4",
    "btn_fb_direct": "🔗 Direct links' host",
    "btn_fb_sub_on": "🧭 fallback-url in subscriptions: on",
    "btn_fb_sub_off": "🧭 fallback-url in subscriptions: off",
    "btn_fb_refresh": "🔄 Refresh",
    "btn_fb_back": "⬅️ Fallback mode",
    "btn_fb_confirm_on": "✅ Yes, switch everything to the hub",
    "btn_fb_confirm_off": "✅ Yes, switch everything back to main",
    "btn_fb_name_remove": "❌ {name}",
    "btn_fb_name_add": "➕ {name}",
    "btn_fb_name_new": "✏️ Add a name",
    "btn_fb_token_set": "✏️ Set the token",
    "btn_fb_token_delete": "🗑 Delete the token",
    "btn_fb_make_hub": "🛟 Make it the hub",
    "btn_fb_unhub": "🛟 Remove the hub role",
    "btn_fb_origin_use": "Use {name}",
    "dangerous_fallback_switch": "switching the fallback mode",
    "dangerous_fallback_hub": "a relay's hub role",
    "dangerous_fallback_token": "the DNS API token",
    "dangerous_fallback_settings": "fallback mode settings",
    "relay_role_hub": "🛟 <b>Role: hub</b> — in the fallback mode only it reaches main; target: {origin} (the origin, always main's IPv4)",
    "fb_line_off": "🛟 Fallback mode: off",
    "fb_line_on": "🛟 <b>Fallback mode: ON</b> (hub {hub}) — the failover names point at the hub",
    "fb_line_partial": "🛟 ⚠️ <b>Fallback mode: the switch is not finished</b> — names not in place: {count}. Open «🛟 Fallback mode» → «Repeat».",
    "fb_title": "🛟 <b>Fallback mode (hub)</b>",
    "fb_intro": "When main's IP is blocked at the border, every name of the failover set is switched to the hub — a relay outside Russia with a clean IP. Only the hub reaches main; the RU relays follow the A record to the hub by themselves (5-minute timer). Single direct keys with an IPv4 do not move.",
    "fb_state_off": "State: <b>off</b> — the names point at main.",
    "fb_state_on": "State: <b>ON</b> — the names point at the hub.",
    "fb_state_partial": "State: ⚠️ <b>the switch is not finished</b> ({count} names not in place) — «Repeat» finishes it.",
    "fb_state_since": "Changed: {at}",
    "fb_hub_line": "Hub: <b>{name}</b> · host {host} · origin {origin}",
    "fb_hub_none": "Hub: none — «🛟 Make it the hub» on the page of a relay with an agent.",
    "fb_hub_many": "Hub: several enabled ({names}) — only one is supported for now.",
    "fb_addresses": "Addresses: main {main} · hub {hub}",
    "fb_token_set": "DNS API token: set (fingerprint {fp})",
    "fb_token_none": "DNS API token: not set",
    "fb_names_title": "<b>Failover set</b> ({count}):",
    "fb_names_empty": "— empty. Add names in «📝 Names».",
    "fb_name_untouched": "never written by the bot (points at main)",
    "fb_name_applied": "{state} {ip}, {at}",
    "fb_name_state_failover": "at the hub",
    "fb_name_state_normal": "at main",
    "fb_name_error": "the last write failed: {error}",
    "fb_direct_ipv4": "Direct links: host = the IPv4 from .env — a DNS switch does not move them. Single direct keys (VLESS/Hysteria2): {count}.",
    "fb_direct_name": "Direct links: host = {host}. Single direct keys issued before that (imported with the IPv4, they do not move): {count}.",
    "fb_sub_header_on": "fallback-url in subscriptions: on (Happ, with a Provider ID only).",
    "fb_sub_header_uncovered": (
        "fallback-url in subscriptions: on, but not sent — the certificate does not cover {host}. "
        "Issue it with *.domain: «🔐 Certificate and DNS»."
    ),
    "fb_sub_header_off": "fallback-url in subscriptions: off.",
    "fb_sub_header_switched_on": "fallback-url is on: subscriptions carry the header with the hub's address.",
    "fb_sub_header_switched_off": "fallback-url is off.",
    "fb_sub_header_ip_warning": "⚠️ The hub's host is an IPv4: the subscription certificate does not cover it, Happ will refuse the TLS. A name the certificate covers is needed.",
    "fb_checking": "⏳ Checking…",
    "fb_switching": "⏳ Switching the DNS and waiting for public resolvers (up to 30 s)…",
    "fb_switch_failed": "❌ The switch was not done: {error}",
    "fb_confirm_on": "🟥 <b>Switch the fallback mode on?</b>\n\nAll {count} names of the set get the A record of the hub <b>{hub}</b> {ip} (proxied=off, TTL 60). ALL traffic will go through the hub. The preflight runs first — if it fails, the DNS is not touched.",
    "fb_confirm_off": "🟩 <b>Switch the fallback mode off?</b>\n\nAll {count} names of the set get main's A record {ip}.",
    "fb_pf_title_ok": "✅ <b>Preflight passed</b> — ready to switch.",
    "fb_pf_title_fail": "❌ <b>Preflight failed</b> — the DNS is untouched.",
    "fb_pf_names": "names in the set: {count}",
    "fb_pf_token": "DNS API token: {status}",
    "fb_pf_hub": "exactly one enabled hub with an agent: {name} (enabled hubs: {count})",
    "fb_pf_addresses": "the addresses are known and differ: main {main}, hub {hub}",
    "fb_pf_agent": "the hub {name}'s agent answers",
    "fb_pf_agent_failed": "the hub {name}'s agent does not answer: {error}",
    "fb_pf_forward": "the hub {name} forwards the needed ports: needs {want}, has {have}",
    "fb_pf_reach": "the hub {name} reaches main {main} on TCP {ports} (its own check); does not reach: {missing}",
    "fb_pf_loop": "no loop: the origin {origin} is not in the set and points at main {main} (the hub sees: {hub_view}; DoH: {seen})",
    "fb_pf_record_error": "{name}: DNS API: {error}",
    "fb_pf_record_count": "{name}: {count} A records — exactly one is needed",
    "fb_pf_record_proxied": "{name}: the record is proxied by Cloudflare (orange cloud) — switch proxied off",
    "fb_pf_record_foreign": "{name}: the A record points at {value} — neither main nor the hub; the bot will not overwrite it",
    "fb_pf_record_ok": "{name}: one A record {value}, proxied=off",
    "fb_pf_record_aaaa": "{name}: has AAAA ({count}) — IPv6 clients will bypass the hub",
    "fb_report_blocked": "❌ <b>The mode is not on</b>: the preflight failed, the DNS is untouched.",
    "fb_report_on": "🟥 <b>The fallback mode is on.</b>",
    "fb_report_off": "🟩 <b>The fallback mode is off.</b>",
    "fb_report_partial": "⚠️ Not updated: {names}. «Repeat» finishes it.",
    "fb_result_failed": "❌ {name}: {error}",
    "fb_result_propagated": "✅ {name} → {ip} (DoH: {doh})",
    "fb_result_not_yet": "⏳ {name} → {ip} written; resolvers still answer: {doh}",
    "fb_report_not_yet_hint": "The records are updated; resolvers may keep the old answer up to the previous TTL. The RU relays pick the new address up on their timer (up to 5 min).",
    "fb_names_screen_title": "📝 <b>Failover set</b>",
    "fb_names_intro": "Names whose A record is switched between main and the hub. The hub's origin and host are never here (a loop otherwise). Suggestions: HYSTERIA2_SNI and the names relays forward to.",
    "fb_names_candidates": "Suggested: {names}",
    "fb_name_added": "The name is added.",
    "fb_name_removed": "{name} is out of the set.",
    "fb_ask_name": "Send a DNS name for the failover set (e.g. example.net).",
    "fb_ask_main_ipv4": "Send main's IPv4 (the A record in the normal mode) or «-» to take it from XRAY_PUBLIC_HOST / HYSTERIA2_HOST.",
    "fb_ask_hub_ipv4": "Send the hub's public IPv4 (the A record in the fallback mode) or «-» to take it from the hub's host / SSH address.",
    "fb_token_screen": "🔑 <b>DNS API token (Cloudflare)</b>\n\nAn API token with «Zone · Zone · Read» and «Zone · DNS · Edit» on the failover names' zone. It is the bot's one token: acme.sh passes the certificate's DNS-01 with it too. Stored in {path} (0600); logs and the audit carry only a fingerprint. The message with the token is deleted at once.",
    "fb_ask_token": "Send the API token in one message — it is deleted as soon as it is read.",
    "fb_token_saved": "🔑 The token is checked ({status}) and stored.",
    "fb_token_deleted": "The token is deleted.",
    "fb_token_delete_by_hand": "⚠️ The message with the token could not be deleted — delete it by hand.",
    "fb_ask_origin": "Send the hub's origin name — a name that ALWAYS points at main's IPv4 and is never in the failover set (otherwise the hub loops into itself). The bot creates/checks its A record (proxied=off) and re-points the hub to it. Suggested: {suggestion}",
    "fb_hub_assigning": "⏳ The origin record → the hub's agent (apply + its check up to main) → the role…",
    "fb_hub_assigned": "🛟 <b>{name} is the hub.</b> Origin {origin} → {ip} ({created}); the hub forwards to it and reaches main.",
    "fb_hub_record_created": "record created",
    "fb_hub_record_checked": "record checked",
    "fb_hub_failed": "❌ The hub role was not changed: {error}",
    "fb_hub_cleared": "Relay {name} is an ordinary relay again (its forward is unchanged).",
    "relay_is_hub": "Relay {name} is the fallback mode's hub: delete it, detach its agent or change its forward only after «🛟 Remove the hub role» (refused while names point at the hub).",
    "fb_err_hub_in_use": "Failover names point (or may point) at the hub {name} — switch the fallback mode off and finish the switch first.",
    "fb_err_unavailable": "The fallback mode is not wired in this process.",
    "fb_err_bad_name": "«{value}» is not a DNS name (at least two labels, not an IPv4).",
    "fb_err_name_is_hub_host": "{value} is the hub's host: it must always point at the hub, it cannot be in the set.",
    "fb_err_name_is_origin": "{value} is the hub's origin: it always points at main, it cannot be in the set (a loop).",
    "fb_err_name_exists": "{value} is already in the set.",
    "fb_err_name_not_found": "There is no such name in the set.",
    "fb_err_name_points_at_hub": "{value} points at the hub now — switch the fallback mode off first.",
    "fb_err_token_format": "This does not look like an API token (20–200 characters A-Z a-z 0-9 _ . -).",
    "fb_err_token_rejected": "The API refused the token: {error}",
    "fb_err_token_inactive": "The token is not active (status: {status}).",
    "fb_err_token_unwritable": "Could not store the token in {path} — create the directory: install -d -m 0700 -o vpn-bot -g vpn-bot /etc/vpn-bot/dns_failover (and ReadWritePaths=-/etc/vpn-bot/dns_failover in the unit)",
    "fb_err_bad_ipv4": "«{value}» is not a public IPv4.",
    "fb_err_mode_on": "The fallback mode is on — switch it off first.",
    "fb_err_direct_host_resolves": "{value} resolves to {seen}, but must resolve to main {main} (or to the hub). New direct links would lead elsewhere.",
    "fb_err_hub_needs_agent": "Relay {name} has no agent — only a relay with an agent can be the hub.",
    "fb_err_hub_disabled": "Relay {name} is switched off.",
    "fb_err_hub_exists": "There is a hub already: {name}. Only one hub is supported for now.",
    "fb_err_origin_in_set": "{value} is in the failover set — the origin must be outside it (a loop otherwise).",
    "fb_err_origin_is_hub_host": "{value} is the hub's own host: the hub would forward to itself.",
    "fb_err_no_main_ipv4": "Main's IPv4 is unknown — set it with «Main IPv4».",
    "fb_err_origin_not_resolving": "{value} does not resolve to {main} yet (DoH: {seen}) — repeat in a minute.",
    "fb_err_hub_loop": "After the apply the hub {name} looks at {value}, not at main {main} — the role is not given.",
    "fb_err_no_names": "The failover set is empty — add names.",
    "fb_err_no_token": "The DNS API token is not set or unreadable — set it in «🔑 DNS API token».",
    "fb_err_dns": "DNS API: {error}",
    "fb_err_record_count": "{name}: {count} A records — keep one.",
    "fb_err_record_foreign": "{name}: the A record points at {value} — neither main nor the hub, the bot does not overwrite it.",
    # «🔐 Сертификат и DNS» (bot/handlers/admin_cert.py) and the bot's DNS (services/dns.py).
    "wizard_mode_cert": "🔐 Certificate",
    "btn_wizard_cert": "🔐 Certificate and DNS",
    "wizard_mode_not_here": "This mode starts from its own screen: «🔐 Certificate and DNS», «🌐 Site» or «⚙️ Protocol modules» (📦 Install).",
    "dangerous_wizard_cert": "a change of the certificate (issue, renew, adopt, deploy)",
    "dangerous_dns_token": "the Cloudflare token",
    "cert_unavailable": "The certificate and DNS are not available in this process.",
    "cert_title": "🔐 <b>Certificate and DNS</b>\n\nacme.sh issues and renews the domain's TLS certificate; the bot lays it out to its readers (the root helper <code>vpn-bot-cert</code>). Every change is a wizard run: a plan with the diff first, then the confirmation.",
    "cert_status_unavailable": "The certificate's status is not available.",
    "cert_none": "No certificate managed by acme.sh on this server.",
    "cert_domain_line": "<b>Certificate:</b> {name} ({keylen}) — until {until}, {days} days left",
    "cert_san_line": "SAN: {san}",
    "cert_no_wildcard": "🟡 No name {wildcard}: relay addresses and the subscription's backup address under this domain are not covered.",
    "cert_reload_ours": "reloadcmd: ✅ <code>vpn-bot-cert deploy</code> — a renewal reaches every reader",
    "cert_reload_legacy": "reloadcmd: 🟡 the old hook {cmd} — adopt the certificate so the registry manages it",
    "cert_reload_other": "reloadcmd: 🔴 {cmd} — a renewal does not reach every reader",
    "cert_not_adopted": "The acme.sh setup is not adopted by the bot yet: «🔁 Adopt the current certificate» rewrites only its reloadcmd, the certificate is not reissued.",
    "cert_acme_line": "acme.sh: v{version}, {cron}",
    "cert_cron_ok": "renewed by cron ✅",
    "cert_cron_missing": "🔴 no --cron line in root's crontab — nothing renews it",
    "cert_acme_missing": "acme.sh: not installed (an issue installs the pinned release 3.1.1)",
    "cert_consumers_title": "<b>Readers</b>",
    "cert_consumer_ok": "✅ {name}: the copy is current ({action})",
    "cert_consumer_not_taken": "🟡 {name}: the files are current, but its action has not run on them ({action})",
    "cert_consumer_differs": "🟡 {name}: the copy differs from acme.sh's ({action})",
    "cert_consumer_unknown": "⚪ {name}: nothing to compare with ({action})",
    "cert_consumer_inactive": "⏸ {name}: not active — {why}",
    "cert_action_restart": "restart {unit}",
    "cert_action_reload": "nginx -t, reload {unit}",
    "cert_action_try_restart": "restart {unit} if it is running",
    "cert_token_set": "<b>Cloudflare token:</b> 🔑 {fp}",
    "cert_token_none": "<b>Cloudflare token:</b> not set",
    "cert_records_title": "<b>The bot's DNS records</b>",
    "cert_ambiguous": "Any of these acme.sh domains could be the bot's certificate: {names} — pick the one to adopt.",
    "btn_cert_adopt_domain": "🔁 Adopt {name}",
    "cert_pick_stale": "The list of domains changed — open the screen again.",
    "cert_records_none": "— none",
    "cert_record_line": "• {name} → {content} ({purpose}{extra})",
    "cert_record_adopted": ", adopted",
    "cert_purpose_fallback_origin": "the fallback mode's origin",
    "cert_purpose_host": "a name of this server",
    "cert_problems_title": "<b>Findings</b>",
    "btn_cert_adopt": "🔁 Adopt the current certificate",
    "btn_cert_issue": "🆕 Issue / reissue",
    "btn_cert_wild": "🛡 Issue with {name}",
    "btn_cert_renew": "🔄 Check the renewal",
    "btn_cert_deploy": "📦 Lay it out again",
    "btn_cert_token": "🔑 Cloudflare token",
    "btn_cert_refresh": "🔃 Refresh",
    "btn_cert_back": "⬅️ Back",
    "btn_cert_cancel": "✖️ Cancel",
    "cert_issue_title": "🆕 <b>Issue a certificate</b>",
    "cert_issue_names": "Names: {names}",
    "cert_issue_dropped": "The wildcard covers these, they are left out of the request: {names}",
    "cert_issue_name_change": "⚠️ The certificate's current name {current} is not among the names: that is a domain change — the wizard refuses it.",
    "cert_issue_hint": "DNS-01 through Cloudflare with the bot's token, Let's Encrypt. First a plan: what changes in acme.sh and at every reader; applied after the confirmation. Let's Encrypt issues at most 5 certificates for the same names per week.",
    "btn_cert_issue_go": "▶️ Make the plan",
    "btn_cert_names": "✏️ Other names",
    "cert_ask_names": "Send the names, comma-separated (up to 10, each in a Cloudflare zone of the bot's token), e.g. <code>example.net, www.example.net</code>.",
    "cert_try_again": "Try again or press «✖️ Cancel».",
    "cert_offer_wildcard": (
        "🛡 <b>A certificate without {wildcard}</b>\n"
        "\n"
        "The certificate of {domain} does not cover its subdomains. So clients cannot be given a backup "
        "subscription address through a relay whose name is under this domain.\n"
        "\n"
        "A new one can be issued, with {wildcard}. The bot shows the plan first, then makes a trial issue and only "
        "then the real one. The clients' keys do not change. The bot does not remind of this again; the button is in "
        "«🔐 Certificate and DNS»."
    ),
    "cert_token_title": "🔑 <b>Cloudflare token</b>",
    "cert_token_about": "One token per bot: the fallback mode switches its DNS with it, the bot writes its DNS records with it, acme.sh passes DNS-01 with it. The file {path} (0600, owned by the bot's user).\n\nIt needs «Zone · Zone · Read» (the bot finds the zone by its name) and «Zone · DNS · Edit» on the domain's zone. Before it is stored the bot checks it through the API: active, sees the zone, reads its records, and can create and at once delete a TXT record <code>_vpn-bot-token-check.&lt;zone&gt;</code>. A token without these rights is not stored.",
    "cert_token_acme_same": "acme.sh renews with this same token ✅",
    "cert_token_acme_other": "🟡 acme.sh renews with another token ({fp}) — «🔄 Check the renewal» switches it to the bot's",
    "cert_token_acme_none": "🟡 acme.sh renews without the bot's token ({source}) — «🔄 Check the renewal» switches it",
    "btn_cert_token_set": "✏️ Set the token",
    "btn_cert_token_delete": "🗑 Delete the token",
    "cert_ask_token": "Send the Cloudflare token in one message. The message is deleted right after it is read.",
    "cert_token_delete_by_hand": "⚠️ The message with the token could not be deleted — delete it by hand.",
    "cert_token_saved": "✅ Token {fp} stored: zone {zone}, permissions checked.",
    "cert_token_deleted": "The token is deleted.",
    "cert_err_not_installed": "The root helper {path} is not installed — run a deploy.",
    "cert_err_status": "vpn-bot-cert status did not answer: {error}",
    "cert_err_bad_name": "Not a DNS name: {value}",
    "cert_err_names_count": "1 to {max} names, please.",
    "cert_err_no_name": "No name to check the zone with: neither the certificate's nor HYSTERIA2_SNI. Set the names first: «🆕 Issue / reissue» → «✏️ Other names».",
    "cert_err_other_zone": "Not in a Cloudflare zone of the bot's token ({zone}): {names} — the token must see the zone of every name.",
    "dns_err_token_format": "That does not look like a Cloudflare token.",
    "dns_err_bad_name": "Not a DNS name: {value}",
    "dns_err_bad_ipv4": "Not an IPv4 address: {value}",
    "dns_err_token_rejected": "Cloudflare refused the token: {error}",
    "dns_err_token_inactive": "The token is not active (status: {status}).",
    "dns_err_token_no_zone": "The token does not see the zone of {name} — it needs «Zone · Zone · Read» on that zone: {error}",
    "dns_err_token_no_read": "The token cannot read the records of the zone {zone} — it needs «Zone · DNS · Edit» (which includes reading): {error}",
    "dns_err_token_no_edit": "The token has no «Zone · DNS · Edit» on the zone {zone}: {error}",
    "dns_err_token_no_delete": "The token created the probe record {name} but could not delete it (zone {zone}): {error} — delete it at Cloudflare.",
    "dns_err_token_unwritable": "The token cannot be written to {path}.",
    "dns_err_no_token": "The Cloudflare token is not set or cannot be read.",
    "dns_err_api": "Cloudflare API: {error}",
    "dns_err_no_zone": "The bot's Cloudflare token sees no zone of {name}.",
    "dns_err_record_count": "{name}: {count} A records — keep one.",
    "dns_err_record_foreign": "{name}: the A record points at {value} — the bot does not overwrite it.",
    "dns_err_record_other_purpose": "{name}: the bot already owns this record for something else ({purpose}).",
    "dns_err_record_not_owned": "{name}: the bot does not own this record — it does not delete it.",
    "dangerous_dns_record": "a change of a DNS record",
    "cert_token_zones": "Zones the token sees: {zones}",
    "cert_token_zones_more": " and {count} more",
    "btn_dns_records_menu": "🌐 DNS records",
    "dns_title": "<b>🌐 DNS records</b>",
    "dns_zones_about": "The zones the bot's Cloudflare token sees. A, AAAA, CNAME, TXT and MX records can be added, changed and deleted; other types are read-only. Every change is a plan first, then «✅ Apply».",
    "dns_zones_none": "The token sees no zone — it needs «Zone · Zone · Read».",
    "dns_zones_count": "Zones: {count} (page {page} of {pages}).",
    "dns_no_token": "No Cloudflare token is set — set it in «🔑 Cloudflare token».",
    "dns_zone_title": "<b>🌐 Zone {zone}</b>",
    "dns_records_none": "The zone has no records.",
    "dns_records_count": "Records: {count} (page {page} of {pages}).",
    "dns_records_legend": "🤖 — the bot's record (changed only through a warning), 🔗 — clients or relays reach the server through it, 🔒 — read-only.",
    "dns_record_title": "<b>🌐 Record · {zone}</b>",
    "dns_record_read_only": "The bot does not change {type} records — it only shows them.",
    "dns_owned_line": "🤖 <b>The bot's record</b>: {what} ({name}).",
    "dns_owner_host": "the server's domain the bot keeps itself (IP change, domain change)",
    "dns_owner_fallback_origin": "the fallback mode's origin — the hub forwards traffic to this address",
    "dns_owner_failover": "a name of the fallback failover set — the bot switches it between main and the hub",
    "dns_owner_relay_name": "an internal relay's or the proxies' name — the bot moves it to a relay that lives",
    "dns_dependents_title": "🔗 <b>Depends on this record:</b>",
    "dns_dep_xray_host": "the server's address in Xray keys ({detail})",
    "dns_dep_hy2_host": "the server's address in Hysteria2 keys ({detail})",
    "dns_dep_hy2_sni": "the Hysteria2 SNI and the certificate ({detail})",
    "dns_dep_subscription": "the subscription links ({detail})",
    "dns_dep_socks5": "the SOCKS5 proxy's address ({detail})",
    "dns_dep_awg": "the AmneziaWG address in client configs ({detail})",
    "dns_dep_relay_host": "relay «{detail}»: the keys through it point at this name",
    "dns_dep_relay_upstream": "relay «{detail}»: its agent forwards traffic to this name (upstream)",
    "dns_dep_relay_ssh": "relay «{detail}»: the bot manages it over SSH through this name",
    "dns_dependents_more": "…and {count} more",
    "dns_owned_warning_title": "<b>⚠️ This is the bot's record</b>",
    "dns_owned_warning": "⚠️ <b>This breaks:</b> {what}. The bot rewrites the record on its next switch or IP change — or refuses to, if it then points at an address the bot does not know.",
    "btn_dns_owned_ack": "⚠️ I understand, continue",
    "btn_dns_back_card": "⬅️ Back to the record",
    "btn_dns_refresh": "🔄 Refresh",
    "btn_dns_add": "➕ Add a record",
    "btn_dns_zones": "⬅️ Zones",
    "btn_dns_records": "⬅️ Records",
    "btn_dns_edit_name": "✏️ Name",
    "btn_dns_edit_content": "✏️ Value",
    "btn_dns_edit_ttl": "⏱ TTL",
    "btn_dns_proxy_on": "☁️ Turn the proxy on",
    "btn_dns_proxy_off": "☁️ Turn the proxy off",
    "btn_dns_delete": "🗑 Delete",
    "btn_dns_apply": "✅ Apply",
    "btn_dns_apply_owned": "⚠️ Apply — I understand what it breaks",
    "dns_ttl_auto": "TTL auto",
    "dns_ttl_seconds": "TTL {seconds} s",
    "dns_proxied_on": "☁️ proxied",
    "dns_proxied_off": "DNS only",
    "dns_add_type": "The new record's type in the zone <code>{zone}</code>:",
    "dns_ask_name": "The record's name: <code>@</code> — the zone {zone} itself, <code>www</code> — www.zone, or a full name.",
    "dns_ask_ttl": "TTL in seconds (60–86400), e.g. <code>300</code>, <code>5m</code>, <code>1h</code>, or <code>auto</code>.",
    "dns_ask_content_a": "An IPv4 address, e.g. <code>203.0.113.10</code>.",
    "dns_ask_content_aaaa": "An IPv6 address, e.g. <code>2001:db8::10</code>.",
    "dns_ask_content_cname": "The name the record points at, e.g. <code>target.example.net</code>.",
    "dns_ask_content_txt": "The record's text (up to 2048 characters).",
    "dns_ask_content_mx": "The mail server with its priority: <code>10 mail.example.net</code>.",
    "dns_ask_current": "Now: {value}",
    "dns_try_again": "Send the value again or press «Cancel».",
    "dns_plan_title": "<b>🌐 Plan · {zone}</b>",
    "dns_plan_create": "This record will be created:",
    "dns_plan_update": "The record will be changed:",
    "dns_plan_delete": "The record will be deleted:",
    "dns_plan_before": "Before: {record}",
    "dns_plan_after": "After: {record}",
    "dns_plan_hint": "The bot applies exactly this (and refuses if the record changed at Cloudflare meanwhile), reads it back and rolls it back if it did not hold.",
    "dns_done_create": "✅ The record is created and verified.",
    "dns_done_update": "✅ The record is changed and verified.",
    "dns_done_delete": "✅ The record is deleted — Cloudflare no longer serves it.",
    "dns_done_rolled_back": "⚠️ Cloudflare did not confirm the record — the change was rolled back.",
    "dns_done_unverified": "⚠️ Cloudflare did not confirm the result and the rollback failed — check the record at Cloudflare.",
    "dns_error": "❌ {error}",
    "dns_expired": "The screen is out of date — open «🌐 DNS records» again.",
    "dns_err_record_gone": "The record is no longer at Cloudflare.",
    "dns_err_type_change": "A record's type ({type}) does not change — delete it and create a new one.",
    "dns_err_no_change": "{name}: nothing changes.",
    "dns_err_plan_stale": "{name}: the record changed at Cloudflare after the plan — open it again.",
    "dns_err_owned_needs_ack": "{name}: this is the bot's record — it is changed only through the «this breaks…» warning.",
    "dns_err_type_read_only": "The bot does not change {type} records.",
    "dns_err_not_proxiable": "Cloudflare does not proxy {type} records.",
    "dns_err_bad_ttl": "TTL {value}: use auto or {min} to {max} seconds.",
    "dns_err_bad_content": "Not a value of a {type} record: {value}",
    "dns_err_bad_ipv6": "Not an IPv6 address: {value}",
    "dns_err_bad_txt": "A TXT record: 1 to {max} characters, no line breaks.",
    "dns_err_cname_loop": "{name}: a CNAME cannot point at itself.",
    # «📦 Установить» (bot/handlers/admin_modules.py, docs/protocol-install.md).
    "btn_module_install": "📦 Install",
    "install_not_offered": "This protocol is already on the server (or was removed from it — that needs a reinstall).",
    "wizard_mode_protocol": "📦 Protocol install",
    "dangerous_wizard_protocol": "installing a protocol on the server",
    "wizard_install_steps_title": "<b>Install steps</b>",
    "install_step_nginx_pkg": "nginx: the package",
    "install_step_nginx_start": "nginx: start",
    "install_step_cert": "certificate → nginx",
    "install_step_nginx_site": "nginx: decoy site and self-steal 127.0.0.1:8443",
    "install_step_xray_bin": "xray: release binary (sha256)",
    "install_step_xray_units": "xray: systemd units",
    "install_step_xray_config": "xray: config.json (REALITY key, shortId)",
    "install_step_xray_logs": "xray: logs",
    "install_step_env": ".env: XRAY_*",
    "install_step_xray_start": "xray: start",
    "install_step_marker": "the uninstall marker removed",
    "install_step_users": "users (hysteria, vpn-bot)",
    "install_step_hy2_bin": "hysteria: release binary (sha256)",
    "install_step_hy2_units": "hysteria: systemd units",
    "install_step_hy2_config": "hysteria: config.yaml (stats secret)",
    "install_step_hy2_start": "hysteria: the auth endpoint",
    "install_step_hy2_cert": "certificate → hysteria, start",
    "install_step_warp": "WARP: hysteria's traffic marking",
    "install_step_socks_pkg": "SOCKS5: the dante-server package",
    "install_step_socks_config": "SOCKS5: /etc/danted.conf",
    "install_step_socks_dropin": "SOCKS5: the WARP ordering drop-in",
    "install_step_socks_start": "SOCKS5: start",
    "btn_module_reinstall": "♻️ Reinstall",
    "module_reinstall_offer": "<b>{label}</b> was removed from the server. It can be switched on only after a reinstall: «♻️ Reinstall» runs the same install as «📦 Install» (the plan with the changes, then a confirmation). The uninstall marker goes at the end, the module is switched on after a successful check.",
    # «🌐 Сайт» (bot/handlers/admin_site.py, docs/site.md).
    "wizard_mode_site": "🌐 Site",
    "btn_wizard_site": "🌐 Site",
    "dangerous_wizard_site": "deploying or reverting the decoy site",
    "site_unavailable": "The site is not available in this process.",
    "site_title": "🌐 <b>Decoy site</b>\n\nThe static site nginx serves on 127.0.0.1:8443: whoever does not pass REALITY sees it (self-steal), and Hysteria2's masquerade shows the same one. The root helper <code>vpn-bot-site</code> deploys and reverts it; every change is a wizard run: the plan with the diff first, then a confirmation. A deploy changes neither nginx's configuration nor the certificate.",
    "site_status_unavailable": "The site's status is not available.",
    "site_where_line": "<b>Directory:</b> {docroot} · <b>domain:</b> {domain}",
    "site_version_line": "<b>Version:</b> {sha} — {origin}",
    "site_version_deployed": "deployed by the bot {when} (run #{run})",
    "site_version_by_hand": "not deployed by the bot (files of {when})",
    "site_pages_line": "Pages: {pages} · files: {files} · {size}",
    "site_modified_line": "🟡 The files changed after the deploy (e.g. by the vpn-bot-decoy-freshen.sh hook).",
    "site_kept_line": "Kept versions: {n} of {keep} · a revert brings back {target}",
    "site_kept_none": "Kept versions: {n} of {keep} · nothing to revert to (the first deploy keeps the current version)",
    "site_spx_off": "spiderX: off (XRAY_SPIDER_X_POOL is empty) — a deploy does not switch it on",
    "site_spx_missing": "spiderX: 🟡 the pool has {n} paths, but the site has none of these pages: {paths} — the next deploy recomputes the pool",
    "site_spx_ok": "spiderX: ✅ a pool of {n} paths — all of them pages of the site",
    "site_spx_partial": "spiderX: a pool of {n} paths — all on the site, but not the list of its pages; the next deploy recomputes the pool",
    "site_hy2_proxy": "Hysteria2: the masquerade proxies to 127.0.0.1:8443 — the same site",
    "site_hy2_file": "Hysteria2: 🟡 the masquerade reads its own copy {dir} (type: file) — the new site gets there only through vpn-bot-decoy-freshen.sh",
    "site_hy2_other": "Hysteria2: 🟡 the masquerade proxies to {target}, not to this site",
    "site_unfinished_line": "🟡 The previous deploy did not finish — the next run rolls it back first.",
    "site_problems_title": "<b>Why a deploy is not possible now</b>",
    "btn_site_upload": "⬆️ Upload an archive",
    "btn_site_revert": "↩️ Revert to the previous version",
    "btn_site_pages": "📄 List of pages",
    "site_upload_prompt": "⬆️ <b>A new version of the site</b>\n\nSend the archive <b>as a document</b>: zip or tar.gz, up to {max_mb} MiB. index.html must be at the top of the archive (or in its one folder). Static files only: {ext}; no symlinks, hard links or hidden files, at most {depth} levels deep, up to {files} files and {total_mb} MiB unpacked.\n\nRoot unpacks the archive into an isolated directory and checks every entry. Then comes the plan: which files and pages change and how the spiderX pool changes. The deploy happens only after a confirmation.",
    "site_upload_not_document": "An archive is needed as a document (zip or tar.gz), not text or a photo.",
    "site_upload_received": "📦 Archive {name} received (sha256 {digest}…). Preparing the plan…",
    "site_pages_title": "📄 <b>Pages of the site</b> {domain}: {total}",
    "site_pages_more": "… and {n} more (the full list is in the plan of the next deploy)",
    "site_nothing_to_revert": "No kept version — nothing to revert to.",
    "site_size_b": "{n} B",
    "site_size_kib": "{n} KiB",
    "site_size_mib": "{n} MiB",
    "site_err_not_installed": "The root helper {path} is not installed — run the deploy.",
    "site_err_status": "vpn-bot-site status did not answer: {error}",
    "site_err_empty": "The file is empty.",
    "site_err_too_large": "The archive is bigger than {max} MiB — the Bot API does not hand such a file to the bot.",
    "site_err_not_archive": "This is neither a zip nor a tar.gz (the type is told by the file's first bytes, not its name).",
    "site_err_staging": "The upload directory {path} is a symlink; the bot does not write there.",
    "site_err_no_upload": "No archive to deploy — send it again.",
    "install_step_site_stage": "the new version next to the site's directory",
    "install_step_site_swap": "atomic swap of the directory",
    "install_step_site_env": ".env: XRAY_SPIDER_X_POOL — the new site's pages",
    # «🌐 Смена IP» (bot/handlers/admin_ipchange.py, docs/ip-change.md).
    "wizard_mode_ipchange": "🌐 IP change",
    "btn_wizard_ipchange": "🌐 IP change",
    "dangerous_wizard_ipchange": "changing the main server's IP address",
    "dangerous_links_to_name": "putting the direct links on a DNS name",
    "dangerous_ipc_notice": "the «update your key» message to the owners of standalone keys",
    "install_step_ipc_env": ".env: the keys that hold the old address",
    "install_step_ipc_warp": "WARP: the anti-loop route through the new gateway",
    "install_step_ipc_dns": "the bot: A records and the failover set",
    "install_step_ipc_check": "the host: the new address, .env, routes, the listener",
    "install_step_ipc_external": "from outside: a relay sees the new address",
    "install_step_ipc_restart": "the bot and the subscription endpoint restart",
    "ipc_title": "🌐 <b>IP change of the main server</b>\n\nWhen the hoster moves the server to another IPv4, everything that names the old one stops working: links with the address, the bot's A records, the failover set, the WARP route. The change is a wizard run: the plan with the diff first, then a confirmation; a failure rolls everything back.",
    "ipc_expected_line": "Expected address: {expected} (stored {when}, from: {source})",
    "ipc_expected_none": "Expected address: not known yet (it is stored by the first check).",
    "ipc_wan_line": "On the WAN ({device}): {addresses}",
    "ipc_egress_line": "Egress (as the internet sees it): {egress}",
    "ipc_drift_line": "⚠️ <b>The address has changed</b>: {expected} → {observed}",
    "ipc_no_signal_line": "ℹ️ No signal: the interface holds a private address and the egress probe did not answer.",
    "ipc_same_line": "✅ The server is still on {expected}.",
    "ipc_links_name": "Direct links: the DNS name {host} — an address change only moves its A record.",
    "ipc_links_ip": "Direct links: the address from .env — an address change changes every link; standalone keys must be re-imported. «🔗 Links on a DNS name» avoids that.",
    "ipc_notice_pending": "📣 Owners of keys with the old address, not told yet: {owners}.",
    "btn_ipc_plan": "▶️ Make the plan: {old} → {new}",
    "btn_ipc_accept": "✅ {new} is expected",
    "btn_ipc_new": "✏️ Another new address",
    "btn_ipc_links": "🔗 Links on a DNS name",
    "btn_ipc_notify": "📣 Send «update your key» ({owners})",
    "btn_ipc_run": "🌐 Start the IP change",
    "btn_ipc_open": "🌐 IP change",
    "ipc_ask_new": "Send the main server's new IPv4 address (e.g. <code>203.0.113.7</code>). The plan comes first; nothing is changed before «✅ Apply».",
    "ipc_starting": "Planning the move to {new}…",
    "ipc_accepted": "✅ {address} is the expected address now: the detector stops reporting it.",
    "ipc_drift_alert": "🌐 <b>The main server's address has changed</b>\n\nExpected: {expected}\nNow: {observed}\nOn the WAN ({device}): {wan}\nEgress: {egress}\n\nLinks with the old address, the bot's A records and the failover set point at nothing. «🌐 Start the IP change» makes the plan (nothing changes before its confirmation).",
    "ipc_note_notice": "📣 {owners} user(s) have standalone keys whose links carry the old address — «🌐 IP change → 📣 Send «update your key»».",
    "ipc_note_undone": "The bot put back its DNS changes: {n} (to {old}).",
    "ipc_note_undo_failed": "The bot put back {n} DNS change(s), but not all: {errors}",
    "ipc_unavailable": "The IP change is not available in this process.",
    "ipc_err_bad_ipv4": "Not an IPv4 address of a host: {value}",
    "ipc_err_no_old": "The old address is unknown: the bot has no expected address and XRAY_PUBLIC_HOST / HYSTERIA2_HOST is not an IPv4.",
    "ipc_err_same": "{value} is already the expected address.",
    "ipc_err_no_plan": "The bot has no plan of this run — start again.",
    "ipc_err_no_fallback": "The fallback mode's service is not available in this process.",
    "ipc_err_name_unmanaged": "The bot does not manage {value}: an address change would not move its A record. Pick a name of the failover set or one the bot owns.",
    "ipc_err_run_active": "An IP change run is in progress: the links stay as its plan saw them until its report.",
    "ipc_err_links_same": "Direct links already point at {value}.",
    "ipc_links_title": "🔗 <b>Links on a DNS name</b>\n\nLinks whose host is a name survive an address change: only its A record moves. Offered: the names the bot rewrites itself — of the failover set (they also move to the hub in the fallback mode) and the ones it owns.",
    "ipc_links_now_name": "Now: the direct links point at {host}.",
    "ipc_links_now_ip": "Now: the direct links point at {host} (from .env).",
    "ipc_links_impact": "The switch changes the host of every direct VLESS/Hysteria2 link. Subscriptions follow by themselves; standalone direct keys — {keys} of {owners} user(s) — were imported with the address: their owners are told «update your key» right away. Relay keys and AWG do not change.",
    "ipc_links_no_candidates": "No candidate: the failover set is empty and the bot owns no A record. Set up the fallback mode (its names) or the first setup's domain first.",
    "ipc_links_not_resolving": "⚠️ A name that does not resolve to the main server now (or, in the fallback mode, to the hub) cannot be chosen.",
    "ipc_cand_in_set": "failover set: the bot rewrites it, it moves to the hub in the fallback mode",
    "ipc_cand_owned": "the bot's record: rewritten on an IP change, not switched in the fallback mode",
    "btn_ipc_links_use": "🔗 {host}",
    "btn_ipc_links_back": "↩️ Back to the address from .env",
    "btn_ipc_links_go": "✅ Move the links",
    "btn_ipc_links_back_go": "✅ Back to the address",
    "ipc_links_confirm": "Move the direct links to {host}?\n\n• every direct VLESS/Hysteria2 link gets the host {host}; subscriptions follow on their next refresh;\n• standalone direct keys ({keys} of {owners} user(s)) keep the address they were imported with — their owners get «update your key» with a button right away;\n• relay keys and AWG do not change.",
    "ipc_links_not_in_set": "⚠️ The name is not in the failover set: an IP change rewrites it, but in the fallback mode the direct links will not move to the hub.",
    "ipc_links_back_confirm": "Put the direct links back on the address from .env ({address})? Keys imported with {host} keep working while the name resolves; new links get the address and break on the next address change.",
    "ipc_links_switched": "✅ The direct links point at {host}. «Update your key» goes to the owners of {keys} standalone key(s).",
    "ipc_links_reverted": "The direct links point at the address from .env again.",
    "ipc_links_gone": "That name can no longer be chosen (it changed meanwhile) — open the screen again.",
    "ipc_notice_ip": "🌐 The VPN server's address has changed. The keys {keys} carry the old one and no longer connect: open the key and import its link (or QR) again. Subscriptions update by themselves.",
    "ipc_notice_links": "🌐 The VPN server now has a permanent address {host}. Re-import the keys {keys} (open the key — the link or QR) so they survive a change of the server's IP. The old link keeps working until then.",
    "btn_ipc_open_key": "🔑 Key #{id}",
    "ipc_notify_confirm": "Send «update your key» to {owners} user(s) ({keys} key(s))? One message per user, a button per key.",
    "btn_ipc_notify_go": "✅ Send",
    "btn_ipc_notify_drop": "🗑 Do not send",
    "ipc_notice_none": "Nothing to send: no key carries the old address.",
    "ipc_notice_sending": "📣 Sending in the background — a message reports when it is done.",
    "ipc_notice_sent": "📣 «Update your key»: {owners} user(s), {keys} key(s); delivered {sent}, failed {failed}.",
    "ipc_notice_failed": "📣 The message to the owners failed: {error}",
    "ipc_notice_busy": "📣 A broadcast is already running — wait for the message that it is done.",
    "ipc_notice_dropped": "The notice is dropped: nobody is told.",
    # ── «🌐 Смена домена» (bot/handlers/admin_domain.py, docs/domain-change.md) ──
    "wizard_mode_domain": "🌐 Domain change",
    "btn_wizard_domain": "🌐 Domain change",
    "dangerous_wizard_domain": "changing the server's domain",
    "dangerous_domain_finish": "finishing the domain change (the old names stop working)",
    "dangerous_domain_notice": "the «update your key» message to the owners of keys with the old SNI",
    "install_step_dom_dns": "the bot: the new names' A records",
    "install_step_dom_cert": "the certificate (DNS-01, every reader)",
    "install_step_dom_xray": "Xray: REALITY serverNames",
    "install_step_dom_nginx": "nginx: server_name",
    "install_step_dom_env": ".env: XRAY_SNI / HYSTERIA2_SNI",
    "install_step_dom_bot": "the bot: relays, the failover set, the links",
    "install_step_dom_check": "the host: certificate, Xray, nginx, TLS",
    "install_step_dom_external": "outside: DoH and a relay's check",
    "install_step_dom_restart": "restart of the bot and the subscription endpoint",
    "dom_title": "🌐 <b>Domain change</b>\n\nThe server's domain moves in two steps. <b>«Add the new domain»</b> is the grace: the certificate covers both names, REALITY and nginx take both, links and subscriptions give the new one; old links keep working. <b>«Finish»</b> takes the old names out of serverNames, nginx, the certificate and the bot's DNS. Each step is a wizard run: the plan with the diff, a confirmation, a rollback on a failure.",
    "dom_cert_line": "Certificate: {names}",
    "dom_cert_none": "The bot's certificate could not be read: {error}",
    "dom_sni_line": "XRAY_SNI: {xray} · HYSTERIA2_SNI (and the subscription's host): {hy2}",
    "dom_no_grace": "No domain change in progress.",
    "dom_last_done": "The last change: {old} → {new}, finished {when}.",
    "dom_grace_line": "⏳ Grace: {old} → {new}, since {since} ({days} d). Both names work.",
    "dom_counter_title": "📊 <b>Who still comes with the old name</b> (the last {days} d; old {old} / new {new}):",
    "dom_counter_empty": "— no data yet",
    "dom_counter_day": "{day}: XHTTP {xo} / {xn} · subscriptions {so} / {sn}",
    "dom_counter_keys": "Standalone keys (direct and relay) issued before the change: {keys} of {owners} user(s) — their links carry the old SNI.",
    "dom_counter_blind": "ℹ️ Neither Xray nor Hysteria logs the SNI of VLESS-Vision and Hysteria2 clients — the counter does not see them; it sees XHTTP (Xray's error.log) and the subscriptions (the request's Host).",
    "dom_counter_loglevel": "⚠️ Xray's loglevel = {level}: no realName lines — XHTTP is not counted (info is needed).",
    "dom_counter_no_stats": "⚠️ Xray's counter is unavailable: {error}",
    "btn_dom_add": "➕ Add the new domain",
    "btn_dom_notify": "📣 Send «update your key» ({owners})",
    "btn_dom_finish": "🏁 Finish the change",
    "btn_dom_finish_go": "✅ Yes, finish",
    "btn_dom_notify_go": "✅ Send",
    "dom_ask_new": "Send the new domain (one name, e.g. <code>example.net</code>). The certificate's domain now is {old}; each of its names gets a twin in the new domain. The new domain must be in a Cloudflare zone of the bot's token — the same zone as the old one or another (the token must be able to edit both).",
    "dom_starting": "⏳ Planning the move to {new}…",
    "dom_finish_title": "🏁 <b>Finish the change {old} → {new}?</b>",
    "dom_finish_counts": "The last {days} d: XHTTP connections with the old SNI — {xo}, subscriptions through the old host — {so}. Standalone keys with the old SNI: {keys} of {owners} user(s).",
    "dom_finish_warn_users": "⚠️ They stop working after the finish: keys with the old SNI at once, subscriptions with the old host stop refreshing. Send «update your key» first.",
    "dom_finish_what": "Only the old goes: {old} out of Xray's serverNames, nginx's server_name, the certificate's SAN (a reissue), the bot's A records and the failover set. {new} is not touched. Next: the plan with the diff and one more confirmation.",
    "dom_notify_confirm": "📣 Send «update your key» to {owners} user(s) ({keys} key(s) with the old SNI)? One message per owner, a button per key.",
    "dom_notice_keys": "🌐 The VPN server's domain changed: {old} → {host}. Re-import the keys {keys} (open the key — the link or QR). The old link works until the change is finished, then it stops.",
    "dom_note_grace": "⏳ The grace has begun: {old} and {new} both work. The migration counter is on the «🌐 Domain change» screen.",
    "dom_note_done": "✅ The change is finished: {old} is gone, {new} stays.",
    "dom_note_undone": "The bot put back its changes: {n}.",
    "dom_note_undo_failed": "The bot put back {n} change(s), but not all: {errors}",
    "dom_unavailable": "The domain change is not available.",
    "dom_err_no_grace": "No domain change in progress — «Add the new domain» first.",
    "dom_err_grace_active": "A domain change is in progress — finish it on the «🌐 Domain change» screen.",
    "dom_err_bad_name": "Not a DNS name: {value}",
    "dom_err_no_cert": "The bot has no certificate of its own — «🔐 Certificate and DNS» → adopt or issue one.",
    "dom_err_same": "That is the same domain: {value}",
    "dom_err_nested": "{new} and {old}: one name is under the other — a domain change moves between two separate domains.",
    "dom_err_other_zone": "The bot's Cloudflare token sees no zone of the old domain {old}: during the grace the certificate carries {old} and {new}, and DNS-01 of both goes through that token — a move from another DNS provider is not supported.",
    "dom_err_no_plan": "The bot has no plan for this run — start again.",
    "dom_err_plan_changed": "The bot's plan changed after the confirmation — start again.",
    # «🧭 Первичная настройка» (bot/handlers/first_setup.py, docs/first-setup.md).
    "wizard_mode_setup": "🧭 First setup",
    "btn_wizard_first_setup": "🧭 First setup",
    "dangerous_first_setup": "the first setup (A record, certificate, protocol installs, firewall)",
    "setup_offer": "🧭 There is no protocol on the server yet. The <b>first setup</b> walks you through it: domain → Cloudflare token → DNS → certificate → protocols → firewall → TOTP → self-check. Each step first checks what is done already; an interrupted setup goes on where it stopped. Moving from another server — «♻️ Restore from a backup»: the full backup is put in place as a whole.",
    "btn_setup_start": "🧭 Start the first setup",
    "btn_setup_later": "Later",
    "setup_later_hint": "Start it any time: «🧙 Setup wizard → 🧭 First setup».",
    "setup_unavailable": "The first setup is not available in this process.",
    "setup_not_found": "There is no such first setup.",
    "setup_title": "🧭 <b>First setup</b> #{id}",
    "setup_step_domain": "domain",
    "setup_step_token": "Cloudflare token",
    "setup_step_dns": "DNS: A record → this server",
    "setup_step_cert": "certificate",
    "setup_step_protocols": "protocols to install",
    "setup_step_install": "protocol installs",
    "setup_step_ufw": "firewall (UFW)",
    "setup_step_totp": "TOTP (optional)",
    "setup_step_selfcheck": "self-check",
    "setup_ask_domain": "Name the domain the server serves (its A record must point at this server; if it does not, the bot creates it through Cloudflare).",
    "setup_ask_token": "A Cloudflare token for the zone of <code>{domain}</code> is needed («Zone · Zone · Read» and «Zone · DNS · Edit»). The message with it is deleted right after it is read.",
    "setup_ask_protocols": "Pick the protocols. «✅ Continue» is the one confirmation of everything that follows: the certificate, the installs, the firewall.",
    "setup_protocols_chosen": "Chosen: {chosen}",
    "setup_ask_totp": "We recommend the second factor (TOTP). Turn it on with the button below, then press «▶️ TOTP is on» — or skip it.",
    "setup_type_domain": "Send the domain in one message, e.g. <code>vpn.example.com</code>.",
    "setup_type_token": "Send the Cloudflare token in one message — it is deleted right after it is read.",
    "setup_try_again": "Try again.",
    "setup_bad_domain": "«{value}» is not a domain name.",
    "setup_bad_protocol": "No such protocol in the list.",
    "setup_no_protocol": "Pick at least one protocol.",
    "setup_step_stale": "This step is done already — open the setup again.",
    "setup_finished": "The first setup is finished already.",
    "setup_totp_not_on": "TOTP is not on yet: turn it on or skip the step.",
    "setup_no_host_address": "No global IPv4 address of this server was found for the A record.",
    "setup_cannot_install": "The protocol {name} cannot be installed from the bot.",
    "setup_ufw_failed": "vpn-bot-ufw-apply apply did not converge: {summary}",
    "setup_running": "Started: the steps go on by themselves, the runs' reports arrive as messages of their own.",
    "setup_done": "✅ Done: the protocols are installed, the self-check is green. Keys are in the admin panel.",
    "setup_cancelled": "🚫 The first setup was cancelled.",
    "setup_failed": "❌ The step «{step}» failed: {why}\nFix the cause and press «🔁 Retry» — the step checks first what is done already.",
    "setup_waiting_run": "⏳ The step «{step}» waits for a wizard run. {note}",
    "btn_setup_retry": "🔁 Retry",
    "btn_setup_enter_domain": "✏️ Name the domain",
    "btn_setup_enter_token": "🔑 Enter the token",
    "btn_setup_confirm": "✅ Continue",
    "btn_setup_totp_done": "▶️ TOTP is on",
    "btn_setup_totp_skip": "Skip",
    "btn_setup_refresh": "🔄 Refresh",
    "btn_setup_cancel": "✖️ Cancel the setup",
    # ── «💾 Backup and restore» (docs/backup-restore.md) ───────────────────────
    "wizard_mode_backup": "💾 Full backup",
    "wizard_mode_restore": "♻️ Restore",
    "btn_wizard_backup": "💾 Backup and restore",
    "dangerous_wizard_backup": "a full backup of the server into the chat (all its secrets)",
    "dangerous_wizard_restore": "restoring the server from a backup",
    "install_step_rst_snapshot": "this server's snapshot (for the rollback)",
    "install_step_rst_stop": "the bot stopped",
    "install_step_rst_files": "the backup's files",
    "install_step_rst_db": "the database and its migrations",
    "install_step_rst_protocols": "the protocols installed",
    "install_step_rst_accounts": "the SOCKS5 accounts",
    "install_step_rst_start": "the services started",
    "install_step_rst_checks": "the checks",
    "install_step_rst_selfcheck": "the self-check",
    "bkp_unavailable": "The backup is not connected.",
    "bkp_title": "💾 <b>Backup and restore</b>",
    "bkp_holds": (
        "One file — the full snapshot of the server: the database (a consistent snapshot), .env, the configs of the "
        "installed protocols (Xray / Hysteria2 / SOCKS5 / WARP), nginx and the decoy site, the certificate and the "
        "ACME account, the TOTP key, the relays' management SSH key (the pinned host keys are in the database), the "
        "Cloudflare token, the markers, the protocol list and versions. It also keeps (never restores) the host's own "
        "state for a rebuild by hand: SSH, UFW, systemd, cron, sudoers, the UID map, netplan, the helpers."
    ),
    "bkp_key_set": "🔑 Encryption key (OFFSITE_BACKUP_ENCRYPTION_KEY): ✅ set",
    "bkp_key_missing": "🔑 Encryption key (OFFSITE_BACKUP_ENCRYPTION_KEY): ❌ not set — no backup can be downloaded",
    "bkp_auto_on": "⏰ Automatic: every {hours} h to every superadmin",
    "bkp_auto_off": "⏰ Automatic: off",
    "bkp_last": "Last full backup: {when}",
    "bkp_restore_note": (
        "♻️ Restore — on a fresh install (after the claim) or on this one: the bot stops, the backup's state is put in "
        "place, the protocols are installed, the database migrates; a failure puts everything back. When the address "
        "differs, «🌐 IP change» follows by itself, then the relays are re-pointed."
    ),
    "btn_bkp_download": "📥 Download a full backup",
    "btn_bkp_restore": "♻️ Restore from a backup",
    "bkp_no_key_alert": "No OFFSITE_BACKUP_ENCRYPTION_KEY in .env — nothing to encrypt the backup with.",
    "bkp_restore_prompt": (
        "♻️ <b>Restore</b>\n\nSend the full backup file (<code>vpnbot_full_*.tar.gz.enc</code>, up to {max} MB) as a "
        "document. When this server's key does not open it, the bot asks for the key — that message is deleted at "
        "once.\n\nA plan comes first: what is overwritten, which protocols are installed, which database schema. This "
        "server's BOT_TOKEN is kept; the superadmins come from the backup.\n\n"
        "The old formats are taken too — one file at a time: <code>vpnbot_backup_*.db.enc</code> (the database "
        "alone), <code>vpnbot_recovery_*.tar.gz.enc</code> (.env and the configs), <code>vpnbot_system_*.tar.gz.enc</code> "
        "(the host's state); the bot says what each one restores."
    ),
    "bkp_restore_not_document": "A document is needed — the backup file.",
    "bkp_restore_too_big": "The file is larger than {max} MB — the bot cannot download it.",
    "bkp_restore_need_key": (
        "This server's key does not open the backup. Send the OFFSITE_BACKUP_ENCRYPTION_KEY of the server it was "
        "taken on — the message is deleted as soon as it is read."
    ),
    "bkp_restore_key_delete_by_hand": "⚠️ The message with the key could not be deleted — delete it by hand.",
    "bkp_restore_key_again": "Send the key again.",
    "bkp_restore_send_again": "The backup file did not wait for its key — send the file again.",
    "bkp_restore_accepted": "♻️ Backup accepted: taken {created} on {host} ({ip}).",
    "bkp_restore_db": "Database: schema v{schema}, {users} users, {keys} keys, {relays} relays.",
    "bkp_restore_protocols": "Protocols: {protocols}.",
    "bkp_restore_admins": "Superadmins after the restore: {ids}.",
    "bkp_restore_you_admin": "✅ You are one of them.",
    "bkp_restore_not_admin": "⚠️ You are not one of them: after the restore you will have no access to the admin panel.",
    "bkp_restore_planning": "Making the plan…",
    "bkp_legacy_db": (
        "⚠️ <b>Old format: the database alone</b> (taken {created}). It restores: the database — users, keys, relays, "
        "the bot's settings (the schema migrates). Unchanged: .env, the protocols' configs, the certificates, the site."
    ),
    "bkp_legacy_recovery": (
        "⚠️ <b>Old format: the recovery bundle</b> (taken {created}). It restores: {what}. .env — but this server's "
        "BOT_TOKEN and TELEGRAM_API_BASE. Unchanged: the database, the certificates, the site."
    ),
    "bkp_legacy_system": (
        "⚠️ <b>Old format: the system bundle</b> (taken {created}). It restores: {what}. Kept in the backup, not "
        "restored: {kept} file(s) — SSH, systemd, UFW, sudoers, the UID map… Unchanged: the database and .env."
    ),
    "bkp_legacy_nothing": "nothing",
    "bkp_legacy_common": "Nothing is removed; the files keep this server's modes and owners.",
    "bkp_legacy_dropped": "Not restored (this server's own state or outside the registry): {paths}",
    "bkp_legacy_no_bot_id": "⚠️ This format carries no bot id — make sure the backup is this bot's.",
    "fbk_err_key_format": "That is not a Fernet key (44 base64url characters).",
    "fbk_err_decrypt": "Cannot decrypt: another key or a damaged file.",
    "fbk_err_too_old": "The backup is {days} days old — older than {max} days is not accepted.",
    "fbk_err_not_full": "This is not a full backup of the bot (no vpnbot-full format).",
    "fbk_err_damaged": "The backup is damaged: its content or a sha256 does not match.",
    "fbk_err_too_large": "The backup is larger than {max} MB.",
    "fbk_err_format_new": "The backup's format v{got} is newer than this bot knows (v{max}) — update the bot first.",
    "fbk_err_schema_new": "The backup's database schema v{got} is newer than this bot knows (v{max}) — update the bot first.",
    "fbk_err_other_bot": "This is a backup of another bot (id {theirs}); this is bot {ours} — refused.",
    "fbk_err_no_key": "No OFFSITE_BACKUP_ENCRYPTION_KEY — nothing to encrypt the backup with.",
    "fbk_err_need_key": "The key the backup is encrypted with is needed.",
    "fbk_err_staging": "The upload directory {path} is a symlink — refused.",
    "fbk_chain_ipc_starting": "🌐 After the restore: IP change {old} → {new}…",
    "fbk_chain_ipc_failed": "❌ The IP change {old} → {new} after the restore did not succeed — start it from «🌐 IP change».",
    "fbk_chain_done": "✅ The move is done: IP {old} → {new}. Relays with an agent re-pointed:",
    "fbk_chain_no_relays": "No relay with an agent — nothing to re-point.",
    # ── «↩️ Roll back the version» (docs/version-rollback.md) ──────────────────
    "wizard_mode_rollback": "↩️ Roll back the version",
    "dangerous_wizard_rollback": "rolling the bot back to an earlier version",
    "wizard_rollback_list_title": "Deploy backups, newest first. A backup holds the version that ran <b>before</b> the deploy that took it.",
    "wizard_rollback_list_empty": "No deploy backup in /var/backups/vpn-bot — nothing to roll back to.",
    "wizard_rollback_pick_hint": "Pick a backup: its plan comes first (what is undone, what happens to the database), then «✅ Apply».",
    "wizard_rollback_pick_gone": "That backup is no longer offered — open «↩️ Roll back the version» again.",
    "btn_wizard_rollback_pick": "↩️ {n}. {when} · {version}",
    "wizard_rollback_schema": "schema {schema}",
    "wizard_rollback_db_keep": "the database is kept — nothing is lost",
    "wizard_rollback_db_restore": "⚠️ the database goes back to {when}: newer records are lost",
    "wizard_rollback_data_loss": "⚠️ <b>Data loss.</b> The target runs schema {schema_to}, the live database is at {schema_from}: the database is restored from the backup taken at <b>{when}</b>. Every record written after it — keys, users, payments, settings — is gone.",
    "wizard_rollback_db_kept": "🗄 The database is kept: the target runs schema {schema}, as now — no record is lost.",
    "wizard_rollback_reason_unknown_version": "the version it holds is unknown (no .meta, the git reflog does not reach that far)",
    "wizard_rollback_reason_missing_commit": "its version is not in the checkout",
    "wizard_rollback_reason_current": "it holds the version that runs now",
    "wizard_rollback_reason_not_older": "its version is not older than the running one (forward is «⬆️ Update the bot»)",
    "wizard_rollback_reason_schema_unknown": "the schema cannot be read",
    "wizard_rollback_reason_schema_newer": "its version targets a newer schema than the live one",
    "wizard_rollback_reason_schema_mismatch": "its database does not match the schema of its version",
    "wizard_rollback_reason_refused": "refused",
    # ── «🔁 Safe reboot» and the report after a boot (docs/reboot.md) ──────────
    "wizard_mode_reboot": "🔁 Safe reboot",
    "wizard_mode_postboot": "📨 Report after the boot",
    "dangerous_wizard_reboot": "rebooting the server",
    "wizard_reboot_report_note": "📨 The report after the boot comes on its own, to every superadmin.",
    "wizard_reboot_aborted": "🔁 The safe reboot #{id} did <b>not</b> happen: its timer found the gate red — {reason}",
    "wizard_reboot_pending_line": "🔁 The safe reboot #{id} is scheduled — no new run starts until the host is back.",
    "wizard_postboot_title": "📨 <b>Report after the boot</b> (run #{id})",
    "wizard_postboot_after_reboot": "after the safe reboot #{id}",
    "wizard_postboot_after_boot": "after a boot without the wizard (the scheduled even-day-reboot.timer, the hoster, a crash)",
    "wizard_postboot_all_green": "🟢 Everything is as it should be.",
    "wizard_postboot_line_deviations": "📨 Report after a boot: only on a deviation (after «🔁 Safe reboot» — always).",
    "wizard_postboot_line_always": "📨 Report after a boot: always.",
    "btn_wizard_postboot_deviations": "📨 Report after a boot: on a deviation",
    "btn_wizard_postboot_always": "📨 Report after a boot: always",
    "wizard_postboot_set_always": "The report after a boot is sent always",
    "wizard_postboot_set_deviations": "The report after a boot is sent on a deviation only",
    "wizard_postboot_policy_invalid": "Unknown setting of the report after a boot.",
    # ── «↩️ Roll back the release» of a relay (docs/relay.md) ──────────────────
    "btn_relay_agent_rollback": "↩️ Roll back the release",
    "relay_rollback_title": "<b>↩️ Rolling relay {name} back</b>",
    "relay_rollback_plan_note": "Back to the PREVIOUS release (the newest release behind the relay's version — the agent picks it): the same deploy as an update, its tests on the relay, its own rollback on a failure. The relay's host files stay as they are.",
    "relay_agent_rolling_back": "Rolling the relay back…",
    "relay_agent_rolled_back": "↩️ Rollback: {message}",
    "relay_rollback_agent_old": "The relay's agent ({version}) has no rollback — update the agent first.",
    "dangerous_relay_rollback": "rolling a relay back to its previous release",
    # ── TOTP: the gaps of the review (bot/totp_gate.py, bot/totp_policy.py) ─────
    "dangerous_protocol_enable": "enabling a protocol (the backend starts serving, the firewall opens its ports)",
    "dangerous_warp_routes": "the WARP routes (on, off, re-run)",
    "dangerous_warp_killswitch": "the WARP kill-switch",
    "dangerous_warp_config": "the WARP tunnel's config (upload, replace, delete)",
    "dangerous_warp_split": "the WARP split list and its sources",
    "dangerous_maintenance": "the maintenance mode and its broadcast to every user",
    "dangerous_broadcast": "a broadcast to users",
    "dangerous_user_role": "the moderator role",
    "dangerous_user_block": "blocking or unblocking a user",
    "dangerous_bundles_reconcile": "the bulk run over every subscription (All-in-One)",
    "dangerous_ssh_port_confirm": "confirming the server's new SSH port (the old one is closed)",
    "dangerous_ufw_confirm": "confirming a UFW rules change (the dead-man is disarmed)",
    "totp_gate_repeat_command": "Now send the command again.",
    # ── relay pairing: the host key's fingerprint (docs/relay.md) ───────────────
    "relay_host_key_probing": "⏳ Connecting to the relay over SSH, getting its host key…",
    "relay_host_key_check": (
        "🔑 <b>The relay's host key</b> {ssh}\n\n{fingerprint}\n\n"
        "Compare it with the fingerprint the installer printed on the relay at the end "
        "(«Отпечаток SSH-ключа этого relay»). Does it match character for character?\n\n"
        "Until you answer, the key is not stored and the pairing code is not sent to the relay."
    ),
    "btn_relay_host_key_ok": "✅ It matches",
    "btn_relay_host_key_no": "❌ No",
    "relay_host_key_rejected": (
        "❌ Pairing cancelled: fingerprint {fingerprint} not confirmed. The key is not stored.\n\n"
        "Check the relay's address. To connect it, issue a new code and run the installer on the relay again."
    ),
    "relay_host_key_stale": "This button is about another key, or the pairing is over — send the relay's address again.",
    "relay_host_key_unconfirmed": "The relay's key fingerprint is not confirmed — send the relay's address again.",
    # ── «🔑 REALITY rotation», «🚨 Compromise», «⬆️ Xray / Hysteria2» (docs/reality-rotation.md,
    # docs/compromise.md, docs/core-update.md) ─────────────────────────────────
    "wizard_mode_reality": "🔑 REALITY rotation",
    "wizard_mode_compromise": "🚨 Compromise",
    "wizard_mode_core": "⬆️ Xray / Hysteria2",
    "btn_wizard_reality": "🔑 REALITY rotation",
    "btn_wizard_compromise": "🚨 Compromise",
    "btn_wizard_core": "⬆️ Xray / Hysteria2",
    "dangerous_wizard_reality": "rotating REALITY's key or shortId",
    "dangerous_reality_notice": "«update your key» to the owners of links imported by hand",
    "dangerous_wizard_compromise": "rotating the compromised secrets",
    "dangerous_compromise_notice": "the broadcast of the new links after a compromise",
    "dangerous_wizard_core": "updating Xray / Hysteria2",
    "btn_notify_go": "✅ Send",
    "install_step_rea_xray": "Xray: privateKey / shortIds",
    "install_step_rea_env": ".env: the public key / shortId",
    "install_step_rea_bot": "the keys' stored shortId",
    "install_step_rea_check": "config, xray, listener, s_client",
    "install_step_rea_probe": "handshake of a test client",
    "install_step_rea_bot_check": "the bot's check",
    "install_step_rea_restart": "the bot and the subscriptions restart",
    "install_step_cmp_reality": "REALITY: a new key and shortId",
    "install_step_cmp_totp": "TOTP: the key re-encrypted",
    "install_step_cmp_claim": "claim: the leftover file",
    "install_step_cmp_bot": "passwords and tokens (the bot)",
    "install_step_cmp_check": "the host's check",
    "install_step_cmp_bot_check": "the bot's check",
    "install_step_cmp_restart": "the bot and the subscriptions restart",
    "install_step_core_download": "the release: download and sha256",
    "install_step_core_test": "the new binary with the live config",
    "install_step_core_backup": "backup of the old binary",
    "install_step_core_swap": "atomic swap",
    "install_step_core_restart": "restart",
    "install_step_core_check": "version, unit, listener, s_client",
    "install_step_core_probe": "handshake of a test client",
    "rea_title": "<b>🔑 REALITY rotation</b>",
    "rea_not_installed": "⚠️ Xray is not installed on this server: there is nothing to rotate.",
    "rea_public_line": "Public key: {pbk}",
    "rea_sid_line": "Shared shortId: {sid}",
    "rea_managed_line": "XRAY_MANAGE_SHORT_IDS=true: keys with their own shortId keep it — only the shared one rotates.",
    "rea_grace_line": "⏳ Grace: the old shortId {old} still works next to {new} (since {since}).",
    "rea_standalone_line": "Links imported by hand: {keys} standalone VLESS key(s) of {owners} user(s). A new KEY breaks them at once (one privateKey per inbound — no grace); subscriptions follow by themselves.",
    "rea_notice_line": "📣 Waiting to be sent: «update your key» — {keys} key(s) of {owners} user(s).",
    "rea_hint": "Each button builds a plan first (what changes and what breaks), behind TOTP. A new shortId keeps the old one until «🏁 Finish the grace».",
    "btn_rea_both": "🔁 Key and shortId",
    "btn_rea_sid": "🔁 shortId only (with a grace)",
    "btn_rea_key": "🔁 Key only",
    "btn_rea_finish": "🏁 Finish the grace (the old shortId goes)",
    "btn_rea_notify": "📣 Send «update your key» ({keys})",
    "rea_notify_confirm": "📣 Send «update your key» to {owners} user(s) — {keys} link(s) imported by hand? Each message has a button to the new link.",
    "rea_notice_keys": "🔑 The server's REALITY key has changed. Your key(s) {keys} imported by hand no longer connect: open the key and import its link again. Subscriptions update by themselves.",
    "rea_notice_keys_grace": "🔑 The server's REALITY shortId has changed. Your key(s) {keys} still work for now, but import their link again soon: the old shortId will stop working. Subscriptions update by themselves.",
    "rea_unavailable": "The REALITY rotation is not wired in this bot.",
    "rea_err_nothing": "Nothing to rotate: pick the key, the shortId or both.",
    "rea_err_grace_open": "A shortId grace is open — «🏁 Finish the grace» first.",
    "rea_err_no_grace": "No shortId grace is open.",
    "rea_err_no_notice": "There is nothing to send.",
    "cmp_title": "<b>🚨 Compromise</b>",
    "cmp_hint": "Tick what may have leaked. ONE run rotates all of it (a plan first, behind TOTP), ONE broadcast afterwards tells every affected user what to import again.",
    "cmp_cat_hy2": "Hysteria2 passwords",
    "cmp_cat_socks5": "SOCKS5 passwords",
    "cmp_cat_subs": "subscription tokens",
    "cmp_cat_reality": "REALITY (key + shortId, no grace)",
    "cmp_cat_totp": "TOTP key (re-encryption) and claim",
    "cmp_preview_line": "👥 Affects <b>{users}</b> user(s) — they get one message with the new links.",
    "cmp_preview_none": "Nothing is ticked.",
    "cmp_pending_line": "📣 Waiting to be sent: {users} user(s).",
    "btn_cmp_plan": "▶️ Build the plan",
    "btn_cmp_notify": "📣 Send the new links ({users})",
    "cmp_notify_confirm": "📣 Send the new links to {users} user(s)? Each one gets ONE message: what changed for them, a button per link.",
    "cmp_notice_title": "🔐 The server's secrets have been changed for security reasons.",
    "cmp_notice_hy2": "• Hysteria2 key(s) {keys}: a new password — open the key and import its link again.",
    "cmp_notice_xray": "• VLESS key(s) {keys}: a new server key — open the key and import its link again.",
    "cmp_notice_subs": "• Subscription(s) ({count}): a new link — open the subscription and import it again.",
    "cmp_notice_socks5": "• SOCKS5 proxy: a new password — open the proxy and take the new link.",
    "btn_cmp_open_bundle": "📦 Subscription #{id}",
    "btn_cmp_open_proxy": "🧦 Proxy",
    "cmp_notice_sent": "📣 The new links: {users} user(s); delivered {sent}, failed {failed}.",
    "cmp_unavailable": "«Compromise» is not wired in this bot.",
    "cmp_err_nothing": "Tick at least one secret.",
    "cmp_err_no_notice": "There is nothing to send.",
    "core_title": "<b>⬆️ Xray / Hysteria2</b>",
    "core_name_xray": "Xray",
    "core_name_hysteria2": "Hysteria2",
    "core_line": "{name}: {version}",
    "core_line_absent": "{name}: not installed",
    "core_pinned_same": "📌 pinned",
    "core_pinned_other": "⚠️ the bot pinned {pinned}",
    "core_hint": "Choose a core: the latest stable version, the latest pre-release, any version from the list (a downgrade included) or a binary kept on the server (a rollback without a download). The plan downloads the release and checks its sha256 (the release's checksum file and GitHub's digest), refuses a version that would break a feature the config uses, and warns about a downgrade or a pre-release. «✅ Apply» tests the new binary with the live config BEFORE the swap, keeps the previous one, swaps it atomically, restarts and checks the process, the port, the API, the journal and a test client's handshake; a failure puts the old binary back. The units are not touched. Behind TOTP.",
    "core_unavailable": "The update of the cores is not wired in this bot.",
    "core_err_component": "Unknown core.",
    "core_err_not_installed": "This core is not installed — install it from «Protocol modules».",
    "core_name_geodata": "Xray geodata",
    "core_on": "on",
    "core_off": "off",
    "core_settings_line": "🗄 Previous binaries kept: {keep} · 🔔 New-version notice: {notify}",
    "btn_core_open": "{name} ›",
    "btn_core_geodata": "🌍 Update Xray geodata",
    "btn_core_keep": "🗄 Keep previous: {keep}",
    "btn_core_notify_on": "🔔 New versions: notify",
    "btn_core_notify_off": "🔕 New versions: don't notify",
    "core_keep_set": "The next update keeps up to {keep} previous binaries.",
    "core_notify_set_on": "The superadmins get one message about each new stable version.",
    "core_notify_set_off": "New-version notices are off.",
    "core_component_title": "<b>⬆️ {name}</b>",
    "core_installed": "Installed: {version}",
    "core_stable": "{mark} Latest stable: {version} ({date})",
    "core_prerelease": "🧪 Latest pre-release: {version} ({date}) — upstream has not called it stable",
    "core_releases_unknown": "⚠️ The release list was not read: {error}",
    "core_kept_title": "🗄 Kept on the server (a rollback without a download):",
    "core_kept_line": "• {version} — {size} MiB, kept {saved}, sha256 {sha}…",
    "core_kept_none": "🗄 No previous binaries on the server yet: they are kept on an update.",
    "core_component_hint": "⬆️ newer than the installed one, ⬇️ a downgrade (the plan warns), 🧪 a pre-release. The plan refuses a version too old for a feature the live config uses (XHTTP, REALITY target, bbrProfile…).",
    "btn_core_stable": "{mark} {version} — stable",
    "btn_core_pre": "🧪 {version} — pre-release",
    "btn_core_all": "📜 All versions",
    "btn_core_kept": "↩️ {version} — no download",
    "btn_core_back": "⬅️ Back",
    "core_versions_title": "<b>{name} versions</b> — page {page}",
    "core_versions_legend": "⬆️ newer than the installed one · ⬇️ a downgrade · ✅ installed · 🧪 pre-release. Tap a version for its plan.",
    "core_versions_none": "No versions on this page.",
    "core_new_version": "⬆️ A new stable version of {name} is out: {version}.\nUpdate it in «🧙 Setup wizard → ⬆️ Xray / Hysteria2» (a plan, a check with the live config, a rollback on a failure). The notice is switched off there too.",
    "core_err_github": "GitHub did not answer: {error}",
    "core_err_version": "That is not a version of this core.",
    "core_err_page": "No such page.",
    "core_err_keep": "Between 1 and {max} previous binaries can be kept.",
    # «📦 Пакеты» (docs/packages.md; bot/packages_views.py)
    "btn_wizard_packages": "📦 OS packages",
    "wizard_mode_packages": "📦 OS packages",
    "dangerous_wizard_packages": "upgrading the main server's OS packages",
    "dangerous_packages_relay": "upgrading a relay's OS packages",
    "dangerous_packages_settings": "the OS packages mode",
    "packages_unavailable": "OS packages are not connected.",
    "packages_bad_scope": "The scope: security only or all packages.",
    "packages_bad_mode": "No such mode.",
    # ── the schedule and the time zone (docs/timezone.md) ─────────────────────
    "reboot_days": "days 5, 10, 15, 20, 25, 30",
    "reboot_days_before": "the evening before days 5, 10, 15, 20, 25, 30",
    "server_restart_when": "on dates that are multiples of five at {time} {zone}",
    "server_restart_when_before": "on the eve of dates that are multiples of five at {time} {zone}",
    "btn_schedule_screen": "🗓 Schedule",
    "btn_schedule_fix": "🛠 Fix: the nearest free window",
    "btn_schedule_reload": "🔃 Refresh the screen",
    "btn_timezone": "🕒 Time zone",
    "btn_timezone_other": "✏️ Another zone",
    "btn_window_hours": "{hours} h",
    "sched_title": "🗓 <b>Schedule</b>",
    "sched_zone": "Times are {zone}, UTC in brackets. The servers' timers run in UTC.",
    "sched_window": "🔧 <b>Upgrade window:</b> {window}\nMode: {mode}",
    "sched_conflict": "⚠️ A scheduled reboot falls into the upgrade window: <b>{names}</b>.",
    "sched_conflict_free": "The nearest free one: {window}.",
    "sched_conflict_where": "Change it: «Admin panel → Maintenance → 🗓 Schedule».",
    "sched_fixed": "The window was moved",
    "sched_reboots": "🔁 <b>Scheduled reboots</b> — {days}:",
    "sched_reboot_line": "• {name}: {time}",
    "sched_reboot_next": ", next {next}",
    "sched_reboot_none": "• {name}: none planned",
    "sched_reboot_unknown": "• {name}: unknown — an agent before 11, or no status yet",
    "sched_hub": "hub",
    "sched_backup": "💾 <b>Backup:</b> every {hours} h, the last one {last}",
    "sched_backup_next": ", the next about {next}",
    "sched_backup_off": "💾 <b>Scheduled backup:</b> off",
    "sched_daily": "🩺 <b>Every day on the main server</b> (at a random moment within the interval):",
    "sched_daily_line": "• {what}: {when}",
    "sched_daily_host_check": "the host's state check",
    "sched_daily_pkg_check": "the OS updates check",
    "sched_daily_ip2asn": "the ip2asn database update",
    "window_title": "🔧 <b>Upgrade window</b>",
    "window_now": "Now: {window}",
    "window_hint": (
        "In this window the bot installs the security updates by itself, when the mode is «auto security in the window».\n"
        "Choose the length, then the start (times are {zone}). ⛔ — a scheduled reboot falls into that window."
    ),
    "tz_title": "🕒 <b>Time zone</b>",
    "tz_now": "Now: {zone}\nLocal time: {time}\nUTC: {utc}",
    "tz_hint": (
        "The bot shows every time to every user in this zone, and reads typed ones in it. "
        "Key terms, scheduled announcements, the upgrade window and the timers do not move: only the display changes.\n"
        "«✏️ Another zone» takes an offset (+5:30) or a name (Europe/Berlin) — a name follows summer time."
    ),
    "tz_ask": "Send an offset from UTC (for example <code>+5:30</code>) or a zone's name (<code>Europe/Berlin</code>).",
    "tz_bad": "No such zone: «{value}». Send an offset from -12 to +14 (for example +5:30) or a name like Europe/Berlin.",
    "tz_set": "Time zone: {zone}",
    "tz_unavailable": "The time zone setting is not available.",
    "packages_window_busy": "A scheduled reboot falls into this window: {names}. The upgrade and the reboot would get in each other's way.",
    "packages_window_none": "There is no free window this long — choose a shorter one.",
    "packages_bad_window": "The maintenance window: hour 0–23, length 1, 2, 3, 4 or 6 h.",
    "packages_relay_busy": "A packages upgrade runs on {name} already — wait for its report.",
    "relay_packages_refused": "{name}: the packages upgrade did not start — {error}",
    "packages_title": "<b>📦 OS packages</b>",
    "packages_host_line": "{name}: 🔒 security {security} · 🐧 kernel {kernel} · other {other}",
    "packages_host_ok": "{name}: ✅ up to date",
    "packages_host_error": "{name}: ❌ the check failed — {error}",
    "packages_host_none": "{name}: no data — no check yet (or the relay's agent is older than 14: «⬆️ Update the agent»)",
    "packages_broken_count": "⚠️ apt sources with an error: {n}",
    "packages_uu_short": "🤖 unattended-upgrades",
    "packages_reboot_short": "🔁 reboot required",
    "packages_settings_line": "Mode: <b>{mode}</b> · maintenance window: {window}",
    "packages_mode_off": "off",
    "packages_mode_notify": "notify only",
    "packages_mode_confirm": "on confirmation",
    "packages_mode_auto_security": "auto security in the window",
    "packages_hint": (
        "The check runs by itself daily (apt-get update and a simulated upgrade — nothing is installed). "
        "An upgrade: plan → TOTP → «✅ Apply»; your configs stay (the new versions next to them, .dpkg-dist), "
        "the services on old libraries are restarted (the bot too). Relays go one at a time, a report each."
    ),
    "btn_packages_host": "📦 {name}",
    "btn_packages_relays_security": "⬆️ Security on every relay",
    "btn_packages_relays_all": "⬆️ All packages on every relay",
    "btn_packages_mode": "⚙️ Mode: {mode}",
    "btn_packages_window": "🔧 Upgrade window",
    "btn_packages_refresh": "🔄 Check now",
    "btn_packages_security": "⬆️ Security only",
    "btn_packages_all": "⬆️ All packages",
    "btn_packages_reboot": "🔁 Safe reboot",
    "btn_packages_back": "⬅️ To the packages",
    "btn_packages_open": "📦 Open",
    "packages_host_title": "<b>📦 OS packages: {name}</b>",
    "packages_checked": "Checked: {when}",
    "packages_error": "❌ The check failed: {error}",
    "packages_nothing": "✅ Nothing to upgrade.",
    "packages_class_security": "🔒 security ({n}): {names}",
    "packages_class_kernel": "🐧 kernel ({n}): {names}",
    "packages_class_other": "📦 other ({n}): {names}",
    "packages_more": " and {n} more",
    "packages_broken_line": "⚠️ an apt source fails and is left out: {source}",
    "packages_broken_count_line": "⚠️ apt sources with an error: {n} — the details with «🔄 Check now»",
    "packages_uu_on": "🤖 unattended-upgrades is on: it installs security updates itself, the bot does not in the window",
    "packages_uu_last": " (last run {at})",
    "packages_reboot_line": "🔁 A reboot is required: {reasons}",
    "packages_reboot_blocked": "⛔ The reboot is blocked: {why}",
    "packages_reboot_blocked_dkms": "the amneziawg module is not built for the new kernel",
    "packages_host_hint_main": "An upgrade is a wizard run: a plan with a fresh check first, then «✅ Apply».",
    "packages_host_hint_relay": "Before an upgrade the agent checks the relay's network (DNS and the way out) — without it, nothing starts.",
    "packages_refreshing": "⏳ Checking the packages on {name} (apt-get update) — this can take a couple of minutes…",
    "packages_refreshed": "✅ The check is fresh.",
    "packages_refresh_failed": "❌ The check failed: {error}",
    "packages_scope_security": "security only",
    "packages_scope_all": "all packages",
    "packages_relay_started": "⏳ {name}: the packages upgrade ({scope}) is starting — its report appears here.",
    "packages_relays_started": "⏳ The packages upgrade ({scope}) on {n} relay(s), one at a time — each one's report appears here.",
    "packages_no_relays": "No relay with an agent.",
    "packages_relay_progress": "⏳ {name} ({scope}): {step} — {done}/{planned}",
    "packages_relay_done_ok": "✅ {name}: packages upgraded ({scope}) — {n} installed",
    "packages_relay_done_noop": "✅ {name}: nothing to upgrade ({scope})",
    "packages_relay_done_failed": "❌ {name}: the packages upgrade ({scope}) failed — {reason}: {message}",
    "packages_relay_refused": "⛔ {name}: the packages upgrade ({scope}) did not start — {reason}",
    "packages_relay_lost": "⚠️ {name}: the packages upgrade ({scope}) was not confirmed ({outcome}) — see «📦 OS packages»",
    "packages_relay_waiting": "Still watching: the next relays are not upgraded until it is known how this one ended (a day at most). Is the relay gone? Detach its agent and the queue goes on.",
    "packages_relay_stopped": "A day later the result is still unknown — the queue is stopped, not upgraded: {n}.",
    "packages_relay_remaining": "Next in the queue: {n}",
    "packages_run_conffiles": "Your config versions kept (the package's next to them, .dpkg-dist): {files}",
    "packages_run_restarted": "Restarted: {units}",
    "packages_run_restart_failed": "❗ Did not restart: {units}",
    "packages_run_failed_units": "Failed units: {units} (new since the upgrade: {new})",
    "packages_run_system": "System state: {state}",
    "packages_run_reboot_relay": "🔁 A reboot is required ({reasons}) — the relay reboots in its scheduled slot",
    "packages_refused_busy": "an update of the relay runs — the packages wait",
    "packages_refused_running": "a packages upgrade runs already",
    "packages_refused_dpkg_lock": "a package manager runs already (the dpkg lock) — unattended-upgrades, say",
    "packages_refused_dpkg_audit": "some packages are half-configured — press «🩹 Finish it»",
    "packages_refused_disk": "too little free disk space",
    "packages_refused_outdated": "the relay's agent is outdated — «⬆️ Update the agent»",
    "packages_refused_other": "an error on the relay",
    # what the upgrade of a relay waits for, and the queue
    "packages_busy_now": "⏳ The packages of <b>{name}</b> are being upgraded now ({scope}).",
    "packages_busy_queue": "In the queue: {names}",
    "packages_busy_covered": "Everything you chose is being upgraded or waits already.",
    "packages_busy_offer": "Relays are upgraded one at a time. Put your choice in the queue?",
    "packages_queued": "➕ In the queue ({scope}): {names} — after {running}, {ahead} more before them. The progress appears here.",
    "packages_queue_nothing": "Nothing to add: your choice is being upgraded or waits already after {running}.",
    "btn_packages_queue": "➕ Queue it",
    "btn_packages_reload": "🔃 Refresh the screen",
    "btn_packages_repair": "🩹 Finish it",
    "packages_ago_now": "just now",
    "packages_ago_minutes": "{n} min ago",
    "packages_ago_hours": "{n} h ago",
    "packages_ago_days": "{n} d ago",
    "packages_repair_short": "🩹 the upgrade is not finished",
    "packages_repair_line": "🩹 The last upgrade broke off, or some packages are half-configured — «🩹 Finish it» configures them and upgrades again.",
    "packages_reboot_skipped_line": "⏭ The scheduled reboot of {when} was skipped: {reasons}",
    "packages_notice_reboot_skipped": (
        "⏭ <b>{name}</b>: the scheduled reboot of {when} was skipped — {reasons}.\n"
        "A reboot into half-done packages is dangerous. «🩹 Finish it» first."
    ),
    "packages_refused_systemd": "systemd on the relay does not answer now — nothing was started, try again in a minute",
    "packages_run_stopped_at": "It stopped at: {step} · {done} of {planned} package(s)",
    "packages_run_end": "Why it stopped: {cause}",
    "packages_run_log": "The last lines of its log are below.",
    "packages_relay_corrected": "✏️ Corrected: the result came later, the «failed» before it was wrong.",
    "packages_relay_ended": "☑️ {name}: the packages upgrade ({scope}) is over — its report is in the message below.",
    "packages_relay_repairing": "⏳ {name}: configuring the packages and upgrading again ({scope}) — the report appears here.",
    "packages_reason_kernel": "the kernel",
    "packages_reason_glibc": "glibc (systemd is degraded until the reboot)",
    "packages_reason_systemd": "systemd",
    "packages_reason_dbus": "dbus",
    "packages_reason_other": "other packages",
    "packages_mode_set": "Mode: {mode}",
    "packages_window_set": "Maintenance window: {window}",
    "packages_notice_updates": "📦 <b>{name}</b>: package updates — 🔒 security {security} · 🐧 kernel {kernel} · other {other}",
    "packages_notice_uu": "unattended-upgrades installs the security updates on this server itself.",
    "packages_notice_auto": "The security updates will be installed automatically in the window {window}.",
    "packages_notice_reboot": "🔁 <b>{name}</b>: a reboot is required — {reasons}",
    "packages_notice_reboot_main": "«🔁 Safe reboot» checks first that the amneziawg module is built for the kernel that boots.",
    "packages_notice_reboot_relay": "The relay reboots in its scheduled slot.",
    "packages_reboot_after_run": "🔁 A reboot is required: {reasons} — «🔁 Safe reboot» (the wizard or «📦 OS packages»).",
    # ── subscription and key templates (PR-7) ──
    "dangerous_key_templates_apply": "applying a template to issued subscriptions (keys created and revoked)",
    "btn_srv_section": "🖥 Servers",
    "btn_srv_page": "🖥 Handing out keys",
    "btn_srv_relay": "🛰 Relay settings",
    "btn_srv_subs_on": "✅ Hand out in subscriptions",
    "btn_srv_subs_off": "🚫 Not in subscriptions",
    "btn_srv_hide": "🙈 Hidden in templates: {count}",
    "btn_srv_add": "➕ Add its keys to subscriptions",
    "btn_srv_who_approved": "🔑 Everyone",
    "btn_srv_who_admins": "🔑 Admins",
    "btn_srv_who_nobody": "🔑 Nobody",
    "btn_srv_close": "🚫 Close the server and revoke keys",
    "btn_srv_scope_all": "🚫 Everything",
    "btn_srv_scope_subs": "📦 Subscriptions only",
    "btn_srv_scope_singles": "🔑 Single keys only",
    "btn_srv_close_go": "🚫 Close and revoke",
    "btn_srv_finish": "🔁 Finish revoking (left: {count})",
    "btn_srv_retry": "🔁 Finish",
    "btn_srv_open": "▶️ Open again",
    "btn_srv_notice": "📨 Offer a replacement ({count})",
    "btn_srv_notice_go": "📨 Send ({count})",
    "srv_menu_title": "<b>🖥 Servers</b>\n\nWhat the bot hands out through each server. Addresses, SSH, ports and the agent of a relay are in «🛰 Relays».",
    "srv_menu_line": "{icon} <b>{title}</b> · keys: {keys}\nIn subscriptions: {subs}\nSingle keys: {singles}",
    "srv_policy_line": "subscriptions — {subs}, single keys — {singles}",
    "srv_main_suffix": " (direct)",
    "srv_subs_on": "✅ yes",
    "srv_subs_kept": "🔸 only the keys issued already",
    "srv_subs_off": "🚫 no",
    "srv_subs_closed": "🚫 closed",
    "srv_who_approved": "everyone",
    "srv_who_admins": "admins only",
    "srv_who_nobody": "nobody",
    "srv_who_closed": "🚫 closed",
    "srv_page": "{icon} <b>{title}</b>\nKeys in subscriptions: {keys} (subscriptions: {bundles}), single keys: {singles}",
    "srv_row_subs": "In subscriptions: {state}",
    "srv_row_singles": "Single keys: {state}",
    "srv_row_protocols": "Protocols: {state}",
    "srv_hidden_in": " (hidden in templates: {names})",
    "srv_protocol_off_everywhere": "⛔ — the protocol is off for every server at once, in «⚙️ Protocol modules».",
    "srv_relay_off": "⚠️ The relay is off: keys through it neither work nor are issued, whatever is set here.",
    "srv_one_path": "⚠️ Subscriptions get keys through one server only. If it stops working, everyone loses access.",
    "srv_no_path": "⚠️ No server gives keys to new subscriptions.",
    "srv_main_note": "ℹ️ Only what is handed out changes here: the ports of main stay open. A key «via a relay» can technically work directly too, if somebody changes the address in it by hand.",
    "srv_moved": "ℹ️ This setting is here now, in «🖥 Servers». The button changed nothing.",
    "srv_saved": "Saved",
    "srv_hide_title": "<b>{title}: hidden in which templates</b>\n\n👁 — the subscriptions of the template get and show the keys of the server\n🙈 — they do not\n\nThe keys themselves are not deleted: switch it back and everything returns.",
    "srv_subs_now_on": "✅ Subscriptions get keys through {title} again.",
    "srv_subs_now_off": "Subscriptions no longer get or show the keys of this server. The keys themselves are not deleted: switch it back and everything returns.",
    "srv_opened": "▶️ {title}: keys are handed out again as before the closing. Revoked keys do not come back, new ones are created instead.",
    "srv_offer_keys": "Subscriptions issued earlier may have no keys of this server. Add them now? A plan is shown first.",
    "srv_close_scope_title": "<b>🚫 Close: {title}</b>\n\nFirst the bot stops handing out keys through this server, then it revokes the issued ones. People keep their subscription links. A plan is shown before anything runs.\n\nWhat to close?",
    "srv_scope_all": "subscriptions and single keys",
    "srv_scope_subs": "subscriptions only",
    "srv_scope_singles": "single keys only",
    "srv_close_plan_title": "<b>🚫 {title}: the plan of the closing</b>\nWhat is closed: {scope}",
    "srv_close_plan_bundles": "Subscriptions changed: {bundles} (keys deleted: {delete}, created on other servers: {create})",
    "srv_close_plan_singles": "Single keys revoked: {count}",
    "srv_close_plan_people": "People affected: {count}",
    "srv_close_plan_cut_off": "⚠️ Left without any access: {count}",
    "srv_close_plan_nobody_cut_off": "✅ Nobody is left without any access.",
    "srv_close_plan_empty": "⚠️ No new subscription can be created from these templates: {names}.",
    "srv_close_plan_note": "Handing out stops first, then the keys are revoked. A revoked key cannot be restored. A subscription is never left empty: if there is nothing to replace its keys with, it keeps the old ones, and the report says so.",
    "srv_close_run": "Closing the server",
    "srv_paused": "⏸ The bot is restarting. The work goes on by itself in this message; left: {remaining}.",
    "srv_close_report": "<b>🚫 {title}: closed</b>\nNo longer handed out: {scope}",
    "srv_close_report_bundles": "Subscriptions changed: {bundles} (keys deleted: {deleted}, created on other servers: {created})",
    "srv_close_report_singles": "Single keys revoked: {count}",
    "srv_close_report_failed": "❌ Could not revoke: {count}",
    "srv_close_report_retry": "Handing out is closed already. Another run does the rest.",
    "srv_close_report_notice": "People who lost single keys: {count}. They can be sent one message that offers to create a new key.",
    "srv_add_plan": "<b>{title}: keys in subscriptions, the plan</b>\n\nActive subscriptions: {total}\nGet keys: {planned} (keys created: {create})\nNeed nothing: {noop}\nSkipped: {skipped}",
    "srv_add_cleanup": "Keys of this server whose deletion did not finish earlier are cleaned up: {count}.",
    "srv_add_note": "Subscriptions get the keys of this server their template gives. Their other keys and their links do not change.",
    "srv_add_run": "Adding keys to subscriptions",
    "srv_notice_plan": "<b>📨 Offer a replacement</b>\n\n{title}: the keys are revoked. Recipients: {count}, each gets one message like this:\n\n<blockquote>{text}</blockquote>",
    "srv_notice": "⚠️ The connection via «{server}» is closed; these keys of yours no longer work: {keys}.\n\nCreate a new key, the bot will offer another connection.",
    "srv_notice_main": "⚠️ The direct connection is closed; these keys of yours no longer work: {keys}.\n\nCreate a new key, the bot will offer another connection.",
    "srv_notice_run": "Sending the messages",
    "srv_notice_report": "<b>📨 Done</b>\n\nDelivered: {sent}\nNot delivered: {failed} (for example, the bot is blocked)\n\nNobody is written to twice.",
    "srv_err_gone": "There is no such server any more.",
    "srv_err_closed": "The server is closed. Press «▶️ Open again» first.",
    "srv_err_value": "Unknown value. Open «🖥 Servers» again.",
    "srv_err_would_be_empty": "Not saved: the subscriptions of the templates {templates} would be left without keys. Give them another server or protocol first.",
    "srv_err_not_closed": "The server is not closed, there is nothing to revoke.",
    "srv_err_nobody": "There is nobody to write to: the owners were told already, or no single key was revoked.",
    "srv_err_no_replacement": "No replacement can be offered: no server gives single keys to users.",
    "err_srv_refuses": "«{server}» does not issue such keys now. Choose another connection.",
    "err_srv_no_routes": "No server issues such keys now. Choose another protocol.",
    "err_srv_add_off": "The server «{server}» gives no keys to subscriptions. Switch it on first, on its page in «🖥 Servers».",
    "dangerous_server_rules": "what the bot hands out through a server",
    "dangerous_server_close": "closing a server and revoking its keys",
    "btn_tpl_section": "🧩 Subscription and key templates",
    "btn_tpl_new": "➕ New template",
    "btn_tpl_base_empty": "▫️ Empty",
    "btn_tpl_base_basic": "🏭 Basic (factory)",
    "btn_tpl_base_extended": "🏭 Extended (factory)",
    "btn_tpl_placeholders": "🔤 Placeholders",
    "btn_tpl_singles": "🔑 Single keys",
    "btn_tpl_rename": "✏️ Name",
    "btn_tpl_describe": "📝 Description",
    "btn_tpl_members": "🧱 Members",
    "btn_tpl_kind": "🎨 Style: {kind}",
    "btn_tpl_visibility": "👁 Offered to: {who}",
    "btn_tpl_default": "⭐ Make it the default",
    "btn_tpl_copy": "📋 Copy",
    "btn_tpl_restore": "↩️ Restore the factory look",
    "btn_tpl_restore_yes": "↩️ Yes, restore",
    "btn_tpl_desc_auto": "↩️ Back to automatic",
    "btn_tpl_apply": "🔁 Apply to existing ({count})",
    "btn_tpl_move": "↪️ Move subscriptions ({count})",
    "btn_tpl_delete": "🗑 Delete",
    "btn_tpl_delete_yes": "🗑 Yes, delete",
    "btn_tpl_delete_move": "🗑 Move the subscriptions ({count}) to «{name}» and delete",
    "btn_tpl_confirm_names": "✅ Save",
    "btn_tpl_member_add": "➕ Add a member",
    "btn_tpl_up": "⬆️ Up",
    "btn_tpl_down": "⬇️ Down",
    "btn_tpl_member_name": "✏️ Name template",
    "btn_tpl_member_name_reset": "↩️ Name as today",
    "btn_tpl_member_remove": "🗑 Remove from the template",
    "btn_tpl_ph_add": "➕ Add or change",
    "btn_tpl_ph_delete": "🗑 {name}",
    "tpl_member_xray_tcp": "VLESS TCP",
    "tpl_member_xray_http_base": "XHTTP base",
    "tpl_member_xray_http_multi": "XHTTP multi",
    "tpl_member_xray_http_antisib": "XHTTP antisib",
    "tpl_member_hysteria2": "Hysteria2",
    "tpl_route_direct": "direct",
    "tpl_route_relays": "through every relay «in subscriptions»",
    "tpl_route_relay": "through relay {relay}",
    "tpl_route_internal": "through any internal relay",
    "tpl_route_external": "through any external relay",
    "tpl_vis_approved": "every user",
    "tpl_vis_admins": "admins only",
    "tpl_yes": "yes",
    "tpl_no": "no",
    "tpl_saved": "Saved",
    "tpl_created": "Template created",
    "tpl_deleted": "Deleted",
    "tpl_unavailable": "Templates are not available.",
    "tpl_menu_title": "<b>🧩 Subscription and key templates</b>",
    "tpl_menu_intro": "A subscription template says which keys a subscription holds, what the client calls them and what a user reads when choosing. Every template can be changed and deleted; «Basic» and «Extended» can be put back to their factory look. ⭐ is the default, the number on a button counts its active subscriptions.",
    "tpl_menu_row": "• {marks}<b>{name}</b> — {who}, subscriptions: {count}",
    "tpl_empty_mark": "empty",
    "tpl_new_name": "New template",
    "tpl_new_ask": "What should the new template start from? The factory sets are always here, even when «Basic» and «Extended» are changed or deleted. «📋 Copy» on a template's card copies an existing one.",
    "tpl_created_hidden": "✅ The template is created. Only admins see it so far: when it is ready, open it with «👁 Offered to».",
    "tpl_card_title": "<b>🧩 {name}</b>",
    "tpl_card_desc": "📝 {language}: {text}",
    "tpl_desc_auto": "automatic description",
    "tpl_card_empty": "<b>No members</b> yet: add keys — until then the template is offered to nobody.",
    "tpl_card_fields": "Style: {kind}\nOffered to: {who}\nDefault: {default}\nActive subscriptions: {count}",
    "tpl_card_members": "<b>Members</b> (the order is the client's order):",
    "tpl_card_preview": "<b>Names in the client</b> (a sample key, the relays «in subscriptions» now):",
    "tpl_preview_empty": "(empty)",
    "tpl_card_in_use": "A change of members does not touch issued subscriptions — «🔁 Apply to existing» does. A change of names and order only reaches them at their next update, after a confirmation.",
    "tpl_name_style": "the style's name ({text})",
    "tpl_name_help": "Placeholders: {builtin}. Your own: {own}.\n<code>{{rand}}</code> — the key's random tag (stored, the same at every update), <code>{{rand:N}}</code> — its first N characters; <code>{{proto}}</code> — the protocol, <code>{{profile}}</code> — the XHTTP profile, <code>{{route}}</code> — main or the relay's name, <code>{{relay}}</code> — the relay's marker, <code>{{flag}}</code> — the exit country's flag, <code>{{mark}}</code> — the coloured circle, <code>{{n}}</code> — the number in the subscription, <code>{{label}}</code> — the key's internal label.",
    "tpl_name_ask": "Send the template's new name (up to 40 characters).",
    "tpl_desc_ask": "Send the new description ({language}). The current text is below: copy it and change it.\n\n• up to {max} characters, several lines and emoji are fine;\n• formatting: bold, italic and a link — with Telegram's own tools or as <code>**bold**</code>, <code>__italic__</code>, <code>[text](https://example.com)</code>;\n• <code>{{protocols}}</code> — this template's protocols switched on now.\n\nThe whole screen is shown before it is saved.",
    "tpl_lang_ru": "🇷🇺 Russian",
    "tpl_lang_en": "🇬🇧 English",
    "tpl_desc_title": "<b>📝 The description of «{name}»</b>",
    "tpl_desc_intro": "It is shown on the «Choose the subscription kind» screen. Each language has its own; without one the automatic text is shown. It does not affect issued subscriptions and keys.",
    "tpl_desc_confirm": "☝️ This is the screen a user will see. Save it? You can also send another text.",
    "tpl_desc_not_offered": "ℹ️ Users are not shown this template now: it is empty or all its keys are switched off.",
    "tpl_try_again": "Send it again or press «Cancel».",
    "tpl_delete_ask": "Delete the template «{name}»? No active subscription uses it; issued keys are not affected.",
    "tpl_delete_default_ask": "«{name}» is the default template. Which one becomes the default instead?",
    "tpl_delete_move_ask": "Active subscriptions made from «{name}»: {count}. Move them to another template — «{name}» is deleted after that. A plan comes first.",
    "tpl_deleted_after_move": "🗑 The template is deleted.",
    "tpl_not_deleted": "⚠️ The template is not deleted: it still has subscriptions, or it became the default. Repeat the delete — it finishes the rest.",
    "tpl_restore_ask": "Put «{name}» back to its factory look? Its members, key names, order, style and name become the factory ones. The description, who sees it and the default mark stay.",
    "tpl_restore_in_use": "Active subscriptions: {count}. The names and the order of their keys change at the next update, the keys themselves only through «🔁 Apply to existing».",
    "tpl_restored": "✅ The template has its factory look again.",
    "tpl_members_title": "<b>🧱 Members of «{name}»</b>",
    "tpl_members_hint": "Press a member to move it, name it or remove it.",
    "tpl_member_title": "<b>Member {n}</b>: {member} · {route}",
    "tpl_member_add_ask": "Which key to add?",
    "tpl_member_route_ask": "{member}: how does it connect?",
    "tpl_member_name_ask": "Send the name template — text with placeholders in curly braces. It changes only the key's display name in the client; the keys' internal labels stay.",
    "tpl_confirm_names": "The names or the order of the keys change in {count} active subscriptions — users see that at their next subscription update. Keys and subscription links stay. Save?",
    "tpl_names_saved": "✅ Saved: subscriptions get the new names at their next update.",
    "tpl_nothing_pending": "Nothing to confirm — the change is saved already or outdated.",
    "tpl_apply_title": "Applying the template «{name}»",
    "tpl_move_title": "Moving the subscriptions of «{name}» → «{target}»",
    "tpl_delete_title": "Moving the subscriptions of «{name}» → «{target}» and deleting the template",
    "tpl_run_title": "Work on subscriptions",
    "tpl_move_ask": "Which template to move the subscriptions to? A plan comes first.",
    "tpl_plan_header": "<b>{title}: plan</b>\n\nActive subscriptions: {total}\nTo change: {planned}\n• keys to create: {create}\n• keys to revoke: {delete}\nAlready as wanted: {noop}\nTo skip: {skipped}",
    "tpl_plan_changes": "<b>Changes per subscription</b> (+ create, − revoke):",
    "tpl_plan_only_template": "the template only",
    "tpl_plan_note": "Each subscription changes atomically: when a key cannot be created, what was created is rolled back, the subscription stays as it was and the others go on. The subscription link stays.",
    "tpl_ph_title": "<b>🔤 Placeholders</b>",
    "tpl_ph_intro": "Your own placeholder is a name and a value (text or emoji) to use in name templates. Each server (main or a relay) can have its own value.",
    "tpl_ph_none": "No placeholders of your own yet.",
    "tpl_ph_ask": "Send «name = value» — the value for every server, or «name@server = value» — for one (server: main or a relay's name; an empty value removes it). The name: Latin letters, digits and _, starting with a letter.",
    "tpl_sg_title": "<b>🔑 Single keys</b>",
    "tpl_sg_intro": "Which keys a user may issue to themselves in «Create key» and what they are called. Admins get all of them.",
    "tpl_sg_one": "<b>{member}</b>\nOffered to: {who}\nName: {name}",
    "tpl_sg_name_today": "as today",
    "tpl_sg_no_n": "The n placeholder is not available in a single key.",
    "tpl_single_not_offered": "This key type is not offered now.",
    "tpl_none_offered": "No subscription set is offered to you now.",
    "tpl_not_offered": "This set is not offered to you.",
    "tpl_err_members": "The template's members are damaged.",
    "tpl_err_member": "Unknown key in the members: {member}.",
    "tpl_err_route": "Unknown route: {route}.",
    "tpl_err_name_empty": "The name template is empty.",
    "tpl_err_name_long": "The name template is longer than {max} characters.",
    "tpl_err_name_control": "The name template has control characters.",
    "tpl_err_braces": "Unbalanced curly braces in the name template.",
    "tpl_err_rand_len": "rand:N — N from 1 to {max}.",
    "tpl_err_unknown": "Unknown placeholder: {{{name}}}.",
    "tpl_err_ph_name": "Not a valid placeholder name: {name} (Latin letters, digits and _, starting with a letter; not a built-in one).",
    "tpl_err_ph_value": "A placeholder value: up to {max} characters, no curly braces or control characters.",
    "tpl_err_ph_server": "Unknown server: {server} (main or a relay's name).",
    "tpl_err_ph_input": "Not understood. The form: name = value or name@server = value.",
    "tpl_err_ph_many": "At most {max} placeholders.",
    "tpl_err_ph_in_use": "The placeholder {name} is in use: {where}.",
    "tpl_err_name_renders_empty": "A key's name from this template comes out empty.",
    "tpl_err_name_renders_long": "A key's name from this template is longer than {max} characters ({got}).",
    "tpl_err_name_renders_bytes": "A key's name in the link (percent-encoded) is longer than {max} bytes.",
    "tpl_err_missing": "Template not found.",
    "tpl_err_default": "This is the default template. Make another one the default first.",
    "tpl_err_last": "The last template cannot be deleted: a subscription is made from a template.",
    "tpl_err_no_target": "There is no other template with keys: create one first.",
    "tpl_err_empty": "This template has no keys: it cannot be the default or take subscriptions.",
    "tpl_err_not_factory": "Only «Basic» and «Extended» have a factory look.",
    "tpl_err_in_use": "Active subscriptions made from this template: {count}. It can be deleted together with a move of them to another template.",
    "tpl_err_tname": "A template name: 1 to {max} characters.",
    "tpl_err_desc": "A description: up to {max} characters without the formatting ({got} now); link addresses have a limit too.",
    "tpl_err_desc_empty": "The description is empty. To drop yours, press «↩️ Back to automatic».",
    "tpl_err_desc_control": "The description has control characters.",
    "tpl_err_desc_placeholder": "Unknown placeholder {{{name}}}. A description knows only {known}.",
    "tpl_err_screen": "The choice screen would not fit one Telegram message: {got} of {max} characters. Shorten the templates' descriptions.",
    "tpl_err_tname_taken": "A template «{name}» exists already.",
    "tpl_err_duplicate": "This member is there already: {member} · {route}.",
    "tpl_err_no_members": "The default template, or one with active subscriptions, cannot be left without keys.",
    "tpl_err_many_members": "A template holds at most {max} keys.",
    "tpl_doc_field_name": "template|name",
    "tpl_doc_field_version": "version",
    "tpl_doc_field_kind": "style",
    "tpl_doc_field_visibility": "access",
    "tpl_doc_field_description": "description ru",
    "tpl_doc_field_description_en": "description|description en",
    "tpl_doc_kind_basic": "basic",
    "tpl_doc_kind_extended": "extended",
    "tpl_doc_who_everybody": "everyone|everybody|all",
    "tpl_doc_who_admins": "admins|admins only",
    "tpl_doc_route_direct": "direct|main",
    "tpl_doc_route_relays": "all relays|every relay|relays",
    "tpl_doc_route_internal": "relays in Russia|internal relays|relays:internal",
    "tpl_doc_route_external": "relays abroad|external relays|relays:external",
    "tpl_doc_help_template": "A line: key | route | name. The order of the lines is the order of the keys in the client.\nAn empty name is the style's name. An empty description is the automatic one.\nStart a further line of a description with two spaces.\nKeys: {members}\nRoutes: {routes}",
    "tpl_doc_help_placeholders": "name = value is for every server, name@server = value for one (main or a relay's name).\nA line you delete deletes the placeholder.",
    "tpl_doc_help_singles": "A line: key | who may issue it | name. An empty name is today's name.",
    "tpl_doc_ask_template": "📝 <b>The text of “{name}”</b>\n\nCopy the text below or open the file, change it and send it back as a message or a .txt file. Before anything is saved the bot shows what changes.",
    "tpl_doc_ask_new": "📝 <b>A new template from text</b>\n\nBelow is a sample. Change it and send it as a message or a .txt file. Before anything is saved the bot shows what came out.",
    "tpl_doc_ask_placeholders": "📝 <b>The placeholders as text</b>\n\nChange the text below and send it back as a message or a .txt file. Before anything is saved the bot shows what changes.",
    "tpl_doc_ask_singles": "📝 <b>The single keys as text</b>\n\nChange the text below and send it back as a message or a .txt file. Before anything is saved the bot shows what changes.",
    "tpl_doc_file_caption": "The same text as a file.",
    "tpl_doc_file_only": "The text does not fit one message. Change the file and send it back as a file.",
    "tpl_doc_new_name": "New template",
    "tpl_doc_problems": "❌ <b>Not saved, errors: {count}</b>",
    "tpl_doc_problem": "• line {line}: {text}",
    "tpl_doc_problem_whole": "• {text}",
    "tpl_doc_problems_again": "Fix them and send the whole text again.",
    "tpl_doc_same": "Nothing changes.",
    "tpl_doc_stale": "⚠️ <b>This was changed while you were editing.</b> Below is the difference between what is saved now and your text. “Save” replaces what is saved with your text.",
    "tpl_doc_err_stale": "This was changed while you were looking. Nothing is saved.",
    "tpl_doc_diff_title": "📝 <b>What changes: {name}</b>",
    "tpl_doc_diff_new": "📝 <b>A new template: {name}</b>",
    "tpl_doc_diff_placeholders": "the placeholders",
    "tpl_doc_diff_singles": "the single keys",
    "tpl_doc_diff_field": "✏️ {name}: {old} → {new}",
    "tpl_doc_diff_added": "➕ {name}: {new}",
    "tpl_doc_diff_removed": "➖ {name}: {old}",
    "tpl_doc_diff_renamed": "✏️ {name}: {old} → {new}",
    "tpl_doc_diff_order": "🔀 New order: {order}",
    "tpl_doc_by_style": "by the style",
    "tpl_doc_nothing": "empty",
    "tpl_doc_names": "<b>Names in the client:</b>",
    "tpl_doc_fields": "Style: {kind}. Access: {who}.",
    "tpl_doc_renames": "⚠️ Subscriptions with this template: {count}. The names and the order of the keys they already have change at their next update.",
    "tpl_doc_apply_later": "The keys of the issued subscriptions ({count}) do not change until you press “🔁 Apply to existing”: the bot offers it right after the save.",
    "tpl_doc_saved_apply": "✅ The template “{name}” is saved.\n\nSubscriptions with it: {count}. Their keys are still the old ones. Apply the new composition?",
    "tpl_doc_err_nothing": "Send the text as a message or a .txt file.",
    "tpl_doc_err_cut": "The text is too long for one message: Telegram may have split it. Send it as a .txt file.",
    "tpl_doc_err_file_size": "The file is too large: up to {max} KB.",
    "tpl_doc_err_file_encoding": "The file cannot be read as text. Save it as plain text in UTF-8.",
    "tpl_doc_err_whole": "There is no “{field}: …” line. Send the whole text, not a part of it.",
    "tpl_doc_err_field": "unknown field “{value}”. There are: {known}.",
    "tpl_doc_err_line": "not understood: “{value}”. A key's line is: key | route | name. Start a line of a description with two spaces.",
    "tpl_doc_err_columns": "no route in “{value}”. It should be: key | route | name.",
    "tpl_doc_err_member": "unknown key “{value}”. There are: {known}.",
    "tpl_doc_err_route": "unknown route “{value}”. There are: {known}.",
    "tpl_doc_err_value": "{field}: unknown value “{value}”. There are: {known}.",
    "tpl_doc_err_twice": "“{field}” is already on line {first}.",
    "tpl_doc_err_placeholder": "not understood: “{value}”. It should be: name = value or name@server = value.",
    "tpl_doc_err_single": "not understood: “{value}”. It should be: key | who may issue it | name.",
    "tpl_personal_name": "Personal No. {id}",
    "tpl_personal_done": "✅ The subscription has a template of its own now, with nobody else on it. Its keys and its link are the same. Change the composition and press “🔁 Apply to existing”.",
    "tpl_err_personal_empty": "The subscription has no active keys to make a template of.",
    "btn_tpl_text": "📝 Edit as text",
    "btn_tpl_from_text": "📝 From text",
    "btn_tpl_to_card": "To the template",
    "btn_tpl_personal": "🧩 Make a personal template of this subscription",
    # ── relay roles and the internal relays' failover (docs/relay-roles.md) ──
    "btn_rf_open": "🧭 Roles and failover",
    "btn_rf_back": "⬅️ To roles and failover",
    "btn_rf_internal": "🏠 {name} — in Russia",
    "btn_rf_external": "🌍 {name} — abroad",
    "btn_rf_roles": "🧭 Change roles",
    "btn_rf_on": "▶️ Turn automatic switching on",
    "btn_rf_on_ok": "✅ Turn on",
    "btn_rf_off": "⏹ Turn automatic switching off",
    "btn_rf_off_ok": "✅ Turn off",
    "btn_rf_return": "↩️ Return to main",
    "btn_rf_return_named": "↩️ {name}: return to main",
    "btn_rf_numbers": "🔢 Thresholds",
    "btn_rf_order": "🔀 Order",
    "btn_rf_num_fails": "failures: {value}",
    "btn_rf_num_window": "window: {value}",
    "btn_rf_num_interval": "pause: {value}",
    "btn_rf_num_back": "return: {value}",
    "btn_rf_proxy_on": "🧦 SOCKS5 through a relay: on",
    "btn_rf_proxy_off": "🧦 SOCKS5 through a relay: off",
    "btn_rf_proxy_turn_on": "✅ Hand out proxies through the relay",
    "btn_rf_proxy_turn_off": "⏹ Proxies back to the main server",
    "btn_rf_backup_on": "📄 Backup subscription address: on",
    "btn_rf_backup_off": "📄 Backup subscription address: off",
    "btn_rf_backup_turn_on": "✅ Add the backup address",
    "btn_rf_check": "🔍 Check from Russia now",
    "btn_rf_cert": "🔐 Issue with *.domain",
    "btn_rf_names_home": "↩️ Return the names",
    "btn_rf_names_home_named": "↩️ Return the names of relay {name}",
    "rf_title": "🧭 <b>Relay roles and failover</b>",
    "rf_mode_internal": "Mode: 🏠 there is an internal relay (in Russia).",
    "rf_mode_legacy": "Mode: 🌍 external relays only — everything as before.",
    "rf_mode_unknown": "❔ Without a role: {count}.",
    "rf_legacy_text": (
        "There is no internal relay, so there is no automatic switching, no proxies through a relay and no "
        "checks from Russia. The fallback is switched by you, as before: «🛟 Fallback mode»."
    ),
    "rf_unknown_relay": "❔ <b>{label}</b> ({name}) — no role, country by IP: {country}",
    "rf_unknown_ask": (
        "Choose where the relay stands: internal — in Russia, clients connect to it; external — abroad, a "
        "backup way."
    ),
    "rf_internal_title": "<b>Internal</b> (in Russia, clients connect to them)",
    "rf_external_title": "<b>External</b> (abroad; the order is the priority after main)",
    "rf_role_internal": "🏠 internal (in Russia)",
    "rf_role_external": "🌍 external (abroad)",
    "rf_role_unknown": "❔ not set — «🧭 Roles and failover»",
    "rf_role_saved": "✅ {name}: {role}.",
    "rf_roles_text": (
        "Where each relay stands. With automatic switching on, the relay is set up for its new role at once."
    ),
    "rf_upstream_main": "main",
    "rf_probe_ok": "answers",
    "rf_probe_none": "not checked yet",
    "rf_stage_dns": "the name does not resolve",
    "rf_stage_tcp": "no connection",
    "rf_stage_tls": "TLS does not pass",
    "rf_stage_cert": "the certificate does not match the name",
    "rf_stage_http": "the site did not answer",
    "rf_stage_cut": "the transfer is cut off",
    "rf_stage_port": "port {port}/tcp is closed",
    "rf_stage_unknown": "does not answer",
    "rf_relay_now": "now through: {current} · {status} · {at}",
    "rf_relay_on_main": "through the main server, does not switch by itself",
    "rf_relay_not_yet": "⏳ not set up yet — the bot will finish it by itself",
    "rf_relay_last_switch": "switched {at}: {before} → {after} ({why})",
    "rf_why_admin": "by the button",
    "rf_why_back": "main is stable",
    "rf_status_ok": "✅ works",
    "rf_status_failing": "⚠️ the upstream does not answer, the relay is counting",
    "rf_status_network": "🟠 the relay's own network is broken — no switching",
    "rf_status_waiting": "⏳ waits out the pause between switches",
    "rf_status_dead": "❌ no live upstream",
    "rf_status_switch_failed": "❌ could not switch",
    "rf_no_conntrack": "⚠️ no conntrack on the relay: clients do not reconnect at once — update the relay.",
    "rf_line_failover_on": "✅ Automatic switching is on: the relay leaves a dead upstream by itself.",
    "rf_line_failover_off": "⏹ Automatic switching is off.",
    "rf_numbers_line": (
        "Threshold: {fails} failures in a row within {window}, at least {interval} between switches, "
        "automatic return: {back}."
    ),
    "rf_back_off": "off",
    "rf_back_after": "after {after} of stable work",
    "rf_minutes": "{n} min",
    "rf_hours": "{n} h",
    "rf_line_proxy_on": "🧦 SOCKS5 is handed out through the relay: {name}",
    "rf_line_proxy_off": "🧦 SOCKS5 is handed out with the main server's address.",
    "rf_line_backup_on": "📄 Backup subscription address: {host}",
    "rf_line_backup_none": "📄 The backup subscription address is on, but no internal relay has a DNS name.",
    "rf_line_backup_uncovered": (
        "📄 The backup subscription address is on, but clients do not get it: the certificate does not cover {host}. "
        "Press «🔐 Issue with *.domain»."
    ),
    "rf_line_backup_unread": (
        "📄 The backup subscription address is on, but clients do not get it: the subscription's certificate could not "
        "be read, so whether it covers {host} is not known."
    ),
    "rf_line_backup_off": "📄 No backup subscription address.",
    "rf_line_checks_ok": "🔍 From Russia (relay {by}) everything is reachable.",
    "rf_line_checks_bad": "🔍 From Russia (relay {by}), problems: {count} — «Check from Russia now».",
    "rf_name_away": "↪️ {name} was moved to {ip} ({at})",
    "rf_name_failed": "⚠️ {name}: {error}",
    "rf_single_internal": (
        "ℹ️ There is one internal relay: if it dies itself, there is nowhere to move the names — you only "
        "get an alert."
    ),
    "rf_plan_title": "<b>What changes on the relays</b>",
    "rf_plan_add": "adds ports {ports}",
    "rf_plan_drop": "removes ports {ports}",
    "rf_plan_upstreams": "upstreams: {names}",
    "rf_plan_backup": "📄 Subscriptions get a backup address: {host}. A button of its own turns it off.",
    "rf_backup_confirm": (
        "Add a second update address to the subscriptions, through the internal relay? Clients in Russia need "
        "it when the usual one is unreachable."
    ),
    "rf_backup_risk": (
        "⚠️ The backup address is the relay's name. Whoever has root on the relay can get a certificate for "
        "that name, read the tokens of the subscriptions updated through it and take their VPN keys. Turn it "
        "on if you trust the relay as much as the main server."
    ),
    "rf_backup_after_reissue": (
        "🔐 The certificate does not cover {host} yet. Clients get this address after a reissue with *.domain."
    ),
    "rf_plan_nothing": "no change",
    "rf_off_confirm": (
        "Turn automatic switching off? Every internal relay returns to the main server, even if it is "
        "unreachable from Russia now. The proxies and the backup subscription address do not change."
    ),
    "rf_progress_on": "▶️ <b>Turning automatic switching on</b>",
    "rf_progress_off": "⏹ <b>Turning automatic switching off</b>",
    "rf_progress_proxy": "🧦 <b>Moving SOCKS5 to the relay</b>",
    "rf_step_ports": "the SOCKS5 port on the relays",
    "rf_step_dns": "the proxies' DNS name",
    "rf_step_links": "the links",
    "rf_done": "✅ Done.",
    "rf_done_partly": (
        "⚠️ The setting is saved, but not every relay took it. The bot tries again by itself once the cause "
        "is gone:"
    ),
    "rf_saved": "Saved",
    "rf_working": "Working…",
    "rf_return_confirm": (
        "Return {name} to the main server? The relay checks it first; if it does not answer, the relay stays "
        "on its present upstream. Connections through the relay drop and come back at once."
    ),
    "rf_returned": "✅ {name} works through the main server again.",
    "rf_numbers_text": (
        "The relay checks the upstreams every 30 seconds.\n"
        "• <b>failures</b> — how many in a row make an upstream dead\n"
        "• <b>window</b> — how soon they have to add up\n"
        "• <b>pause</b> — the least time between two switches\n"
        "• <b>return</b> — go back to main after it has been stable for this long"
    ),
    "rf_order_text": (
        "Where a relay goes from a dead upstream. The main server is always first, then this order. Tap one "
        "to move it up."
    ),
    "rf_proxy_text_off": (
        "SOCKS5 is handed out with the main server's address now. Turned on, the internal relay forwards the "
        "proxy's port to its present upstream, and the links carry the DNS name {name}. When a relay changes "
        "or dies, the bot moves the name and the links stay the same.\n"
        "\n"
        "The links change only after the port answers and the name is visible in DNS. Old links keep working.\n"
        "\n"
        "⚠️ SOCKS5 sends the login and the password unencrypted: whoever has root on the relay can read them. "
        "Turn it on if you trust the relay as much as the main server."
    ),
    "rf_proxy_text_on": "SOCKS5 is handed out through the internal relay, the address in the links: {name}.",
    "rf_proxy_notice_hint": "The proxy links changed. The users get one message with the new link only if you send it.",
    "rf_proxy_on_done": "✅ SOCKS5 is handed out through the relay: {name}",
    "rf_proxy_off_done": (
        "✅ SOCKS5 is handed out with the main server's address again. The former name points at it too."
    ),
    "rf_proxy_failed": "❌ The links did not change: {error}",
    "rf_backup_on_done": "✅ Subscriptions have a second address, through {host}. Clients get it at their next update.",
    "rf_backup_on_waits": "✅ The backup address is on; clients do not get it yet. The reason is below.",
    "rf_backup_off_done": "✅ The backup subscription address is removed.",
    "rf_names_moved": "The names {names} were moved to relay {target}.",
    "rf_names_back": "✅ Names returned: {names}",
    "rf_names_none": "The relay has no names the bot can move: it is set by an IP address.",
    "rf_names_still_away": "Its names still point at another relay: {names}",
    "rf_alert_switched": (
        "🔀 Relay <b>{label}</b> ({name}) switched by itself: {from} → {to}.\n"
        "The cause: {why}.\n"
        "Time: {since}\n"
        "\n"
        "It does not return by itself while its present upstream lives."
    ),
    "rf_alert_returned": (
        "✅ Relay <b>{label}</b> ({name}) returned to the main server by itself ({from} → {to}, {since})."
    ),
    "rf_alert_dead": "❌ Relay <b>{label}</b> ({name}) finds no live upstream.\n{upstreams}",
    "rf_alert_switch_failed": "❌ Relay <b>{label}</b> ({name}) could not switch: {error}\n{upstreams}",
    "rf_alert_trouble_over": "✅ Relay <b>{label}</b> ({name}) works again, its upstream: {current}.",
    "rf_alert_relay_dead": "❌ Internal relay <b>{label}</b> ({name}) does not answer.",
    "rf_alert_names_moved_late": (
        "↪️ Internal relay <b>{label}</b> ({name}) still does not answer, {target} is alive now."
    ),
    "rf_alert_names_moved_retry": (
        "↪️ Internal relay <b>{label}</b> ({name}) still does not answer. The bot moved names it could not move "
        "at first."
    ),
    "rf_names_retry": "The bot tries the names marked ⚠️ again by itself while the relay does not answer.",
    "rf_alert_relay_dead_single": (
        "❌ Internal relay <b>{label}</b> ({name}) does not answer, and there is no other working internal "
        "relay: nowhere to move the names. Clients in Russia only have the direct way."
    ),
    "rf_alert_relay_back": "✅ Internal relay <b>{label}</b> ({name}) answers again.",
    "rf_ru_title": "🔍 <b>The check from Russia</b>, relay {by}",
    "rf_ru_check_url_main": "subscription, the main address",
    "rf_ru_check_url_backup": "subscription, the backup address",
    "rf_ru_check_direct": "keys, direct",
    "rf_ru_check_relay": "keys through relay {name}",
    "rf_ru_all_ok": "✅ The subscription's addresses are reachable, there are at least two ways to the keys.",
    "rf_ru_backup_off": "ℹ️ The backup subscription address is off.",
    "rf_ru_limited": "ℹ️ There is one internal relay, so it cannot check the client's way to itself.",
    "rf_ru_nobody": "Nobody can check: no internal relay with agent 15+ answered, or its own network is broken.",
    "rf_ru_alert": "⚠️ <b>Not everything is reachable from Russia</b>",
    "rf_ru_by": "Checked by relay {by}.",
    "rf_ru_recovered": (
        "✅ Everything is reachable from Russia again: the subscription's addresses and the ways to the keys. "
        "Checked by relay {by}."
    ),
    "rf_ru_problem_url_main": "The subscription's main address {host}: {why}",
    "rf_ru_problem_url_backup": "The subscription's backup address {host}: {why}",
    "rf_ru_problem_no_backup": (
        "There is no backup subscription address: no internal relay has a DNS name and the subscription's "
        "port."
    ),
    "rf_ru_problem_backup_cert": (
        "Clients do not get the subscription's backup address {host}: the certificate does not cover it. Issue the "
        "certificate with *.domain."
    ),
    "rf_ru_problem_backup_unread": (
        "Clients do not get the subscription's backup address {host}: the subscription's certificate could not be read."
    ),
    "rf_ru_problem_paths": (
        "Template «{template}» (subscriptions: {count}): live ways to the keys — {ways}. Not working: {bad}"
    ),
    "rf_ru_problem_no_path": (
        "Template «{template}»: subscriptions without a single working key — {count}, all their relays are "
        "off or deleted. Switch a relay on, or add another way to the template and press «🔁 Apply to existing»."
    ),
    "rf_ru_problem_one_path": (
        "Template «{template}» (subscriptions: {count}): there is only one way to the keys. Add a relay to "
        "it and press «🔁 Apply to existing»."
    ),
    "rf_block_no_agent": "relay {name} has no agent — connect it",
    "rf_block_old_agent": "relay {name} has agent {have}, {need} is needed — update the relay",
    "rf_block_ssh_port": "SSH of relay {name} listens on port {port}, which has to be forwarded — change the SSH port",
    "rf_err_unavailable": "Relay roles are not wired in this process.",
    "rf_err_role": "An unknown relay role.",
    "rf_err_hub_external": "Relay {name} is the hub, and a hub is always external.",
    "rf_err_not_external": "This relay is not external.",
    "rf_err_number": "The value is not allowed.",
    "rf_err_window": "{fails} checks do not fit in this window: at least {min} s are needed.",
    "rf_err_no_sub_port": "The subscription has no public port (SUBSCRIPTION_PUBLIC_PORT).",
    "rf_err_no_named_internal": (
        "No internal relay has a DNS name: the subscription's certificate does not match an IP address. Give "
        "the relay a name."
    ),
    "rf_err_no_internal": "There is no enabled internal relay.",
    "rf_err_no_external": "There is no enabled external relay: nowhere to switch.",
    "rf_err_all_blocked": "No internal relay is ready yet — the causes are above.",
    "rf_err_no_domain": "The server has no domain, there is nowhere to take a name for the proxies.",
    "rf_err_proxy_names_taken": "The proxies' names are taken by other records: {names}.",
    "rf_err_busy": "The proxies are already being moved — wait for the report.",
    "rf_err_no_socks": "SOCKS5 is off on the server.",
    "rf_err_socks_unreachable": "Relay {name} did not reach SOCKS5 at {target}:{port}.",
    "rf_err_name_not_resolving": (
        "The name {name} does not point at {ip} in public DNS yet — try again in a couple of minutes."
    ),
    "rf_err_no_ipv4": "The IPv4 address of relay {name} is not known.",
    "relay_failover_main_dead": (
        "Relay {name} checked the main server, and it does not answer ({stage}: {error}). The relay stays on "
        "its present upstream."
    ),
    "relay_field_location": "Role",
    "relay_agent_status_upstream": "• the upstream the relay chose: {name} ({at})",
    "bundle_config_backup": "The backup address of the same subscription — if the main one does not open:",
    "dangerous_relay_failover": "relay roles and failover",
}
