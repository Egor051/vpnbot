"""The other half of the TOTP inventory: staff handlers that need NO code, and why.

Every handler of ``bot/handlers/*`` that checks a staff role (``require_superadmin``
or ``require_moderator_or_admin``, directly or through a helper of the bot) is
either GATED — it reaches :func:`bot.totp_gate.require_totp`,
:func:`~bot.totp_gate.require_totp_in_place`,
:func:`~bot.totp_gate.require_totp_message` or :func:`~bot.totp_gate.still_elevated`
— or listed HERE with the reason it changes nothing that needs the second factor.
tests/test_totp_policy.py walks every router and fails on a handler that is neither,
on an entry here whose handler is gone, and on an entry here whose handler is gated
after all (one place decides).

A reason starts with its kind:

* ``view:`` — shows or navigates; nothing is written (a screen, a list, a plan, a
  confirmation screen whose «Да» is gated, a redacted log);
* ``step:`` — one step of a dialog: the FSM draft only (a choice, a typed value);
  the dialog's action itself is gated;
* ``safe:`` — writes something, but nothing a second factor must stand in front of:
  the state of the server and who has access stay as they are, or the write only
  takes back an offer (a cancel, a dismissal), or it is routine user management a
  moderator does without TOTP too (see the reason).

Keys are ``<module>.<function>`` under ``bot.handlers``. Handlers of a user's own
things (``keys``, ``key_bundles``, ``proxy``, ``settings``, ``start``, ``common``)
check ownership, not a staff role, and are not in this inventory: the factor is the
superadmin's, for the server and for other people's access.
"""

from __future__ import annotations

UNGATED_STAFF_HANDLERS: dict[str, str] = {
    # ── the panel, its sections, the moderator panel ─────────────────────────────
    "admin.admin_command": "view: /admin opens the panel",
    "admin.moderator_command": "view: /moderator opens the moderator panel",
    "admin.admin_panel": "view: the panel of the actor's role",
    "admin.admin_group": "view: a section of the panel",
    "admin.moderator_panel_callback": "view: the moderator panel",
    "admin.admin_audit": "view: the audit log",
    "admin.admin_stats": "view: the traffic statistics",
    "admin.admin_proxy_combined": "view: the proxy overview",
    "admin.admin_backend_diagnostics": "view: the backends' health, read-only probes",
    "backend_buttons.backend_check": "safe: the reconcile every start of the bot does, asked for now; a unit that is down is started",
    "callbacks.cancel_callback": "safe: «Отмена» ends whatever dialog is open; nothing is applied",
    # ── announcements: the dialog is a draft; sending / scheduling is gated (broadcast) ─
    "admin.admin_announcement_start": "step: the announcement dialog starts (audience roles)",
    "admin.admin_announcement_toggle_role": "step: the audience draft (a role)",
    "admin.admin_announcement_roles_done": "step: the audience draft (roles chosen)",
    "admin.admin_announcement_back_to_roles": "step: the audience draft (back)",
    "admin.admin_announcement_toggle_protocol": "step: the audience draft (a protocol)",
    "admin.admin_announcement_protocols_done": "step: the audience draft (protocols chosen)",
    "admin.admin_announcement_back_to_protocols": "step: the audience draft (back)",
    "admin.admin_announcement_toggle_transport": "step: the audience draft (a transport)",
    "admin.admin_announcement_transports_done": "step: the audience draft (transports chosen)",
    "admin.admin_announcement_message": "step: the message to send is remembered; «📤 Отправить» is gated",
    "admin.admin_announcement_cancel": "safe: the announcement dialog is dropped; nothing is sent",
    "admin.admin_announcement_batches": "view: the unfinished broadcasts",
    "admin.admin_announcement_batch_confirm": "view: the confirmation of a batch action; resume / retry are gated",
    # ── people: access decisions are routine (moderators make them without TOTP) ──
    "admin.admin_requests": "view: the access requests",
    "admin.admin_request_detail": "view: one access request",
    "admin.admin_approve": "view: the confirmation of an access decision",
    "admin.admin_reject": "view: the confirmation of an access decision",
    "admin.admin_access_decision_confirm": (
        "safe: an access request decided — routine, moderators do it without TOTP; audited, undone by a block"
    ),
    "admin.admin_users": "view: the user list",
    "admin.admin_users_find": "step: the user search asks for a query",
    "admin.admin_users_find_query": "view: the search result",
    "admin.admin_user_detail": "view: a user's card",
    "admin.admin_user_approve": (
        "safe: a user approved — the same access a moderator grants without TOTP; audited, undone by a block"
    ),
    "admin.admin_set_moderator_confirm": "view: the confirmation of the role change; the change is gated (user_role)",
    "admin.admin_block_user": "view: the confirmation of a block; the block is gated (user_block)",
    "admin.admin_unblock_user": "view: the confirmation of an unblock; the unblock is gated (user_block)",
    "admin.admin_user_keys": "view: a user's keys",
    # ── the pause, the term and the traffic limit of ONE person: undone by the next press ──
    "admin_access.access_card": "view: back to the card of a person, a subscription or a key",
    "admin_access.access_pause_menu": "view: until when to pause",
    "admin_access.access_pause": "safe: a pause — reversible, a moderator sets it without TOTP too; audited, the person is told",
    "admin_access.access_resume": "safe: a pause is lifted — reversible, a moderator does it without TOTP too; audited",
    "admin_access.access_pause_date": "step: the pause asks for a date",
    "admin_access.access_pause_typed": "safe: a pause until a typed date — as admin_access.access_pause",
    "admin_access.access_term_menu": "view: how much longer",
    "admin_access.access_term": "safe: the term of one person's access — changed back the same way; audited, the person is told",
    "admin_access.access_term_date": "step: the term asks for a date",
    "admin_access.access_term_typed": "safe: the term to a typed date — as admin_access.access_term",
    "admin_access.access_quota_menu": "view: the traffic limit",
    "admin_access.access_quota": "safe: the traffic limit of one person — changed back the same way; audited",
    "admin_access.access_usage_reset": "safe: the traffic one person has used counts from zero; audited, no access is closed by it",
    "admin_access.access_quota_own": "step: the traffic limit asks for an amount",
    "admin_access.access_quota_typed": "safe: the traffic limit, a typed amount — as admin_access.access_quota",
    # A user's own devices go through the same handlers; the staff role is checked for anybody else's.
    "devices.devices_list": "view: the devices of a user",
    "devices.device_unbind_ask": "view: the confirmation of the unbinding",
    "devices.device_unbind": "safe: one device gives its place back and takes the next free one by itself; audited",
    "devices.device_limit_menu": "view: the device limit of a user",
    "devices.device_limit": "safe: the device limit of one user — changed back the same way, who is bound stays; audited",
    "admin.admin_edit_user_note": "step: the user's note asks for the text",
    "admin.admin_edit_user_note_input": "safe: the admin's private note on a user; no access or server state",
    "admin.admin_trial_list": "view: the trial requests",
    "admin.admin_trial_approve": "safe: a trial key granted — routine access management, time-limited, audited",
    "admin.admin_trial_reject": "safe: a trial request declined — no access is granted",
    "admin.admin_trial_reset_confirm": "view: the confirmation of a trial reset",
    "admin.admin_trial_reset": "safe: the user may ask for a trial again — no access is granted by it",
    # ── issuing a key for a user: routine; the key is per user and revocable ─────
    "admin.admin_issue_choose_user": "step: the key dialog (the owner)",
    "admin.admin_issue_user_selected": "step: the key dialog (the owner chosen)",
    "admin.admin_issue_proto_vless": "step: the key dialog (the protocol)",
    "admin.admin_issue_type_selected": "step: the key dialog (the type)",
    "admin.admin_issue_own_type": "step: the key dialog (one of the admin's own key types)",
    "admin.admin_issue_route": "step: the key dialog (direct or through a relay)",
    "admin.admin_issue_xhttp_profile": "step: the key dialog (the key's own XHTTP profile; the server's inbound stays)",
    "admin.admin_issue_fp": "step: the key dialog (the key's own fingerprint; the server stays)",
    "admin.admin_issue_mtu": "step: the key dialog (MTU)",
    "admin.admin_issue_mtu_custom_request": "step: the key dialog (asks for an MTU)",
    "admin.admin_issue_mtu_custom": "step: the key dialog (a typed MTU)",
    "admin.admin_issue_expiry": "step: the key dialog (the expiry)",
    "admin.admin_issue_expiry_custom": "step: the key dialog (asks for days)",
    "admin.admin_issue_custom_days": "step: the key dialog (typed days)",
    "admin.admin_issue_note": "step: the key dialog (the note)",
    "admin.admin_issue_confirm": (
        "safe: one key for one user — routine access management, revocable, audited; the server's settings stay"
    ),
    "admin_backup.backup_menu": "view: the backup and restore screen",
    # ── «✏️ Тексты бота» (docs/user-texts.md): words for the users, no access and no server state ─
    "admin_user_texts.texts_menu": "view: the groups of the texts",
    "admin_user_texts.texts_group": "view: a group's texts",
    "admin_user_texts.text_card": "view: a text, where it is seen and what can be done with it",
    "admin_user_texts.text_view": "view: the screen as a user sees it",
    "admin_user_texts.text_ask": "step: asks for the new text",
    "admin_user_texts.text_input": "step: the preview of the whole screen; nothing is saved",
    "admin_user_texts.text_save": "safe: a text for the users; the one before it stays, audited",
    "admin_user_texts.text_hide": "safe: a text is left out of its screen or shown again; audited",
    "admin_user_texts.text_previous": "safe: the text there was before; audited",
    "admin_user_texts.text_reset_ask": "view: the confirmation of the placeholder",
    "admin_user_texts.text_reset": "safe: the placeholder again; the text stays as the previous one, audited",
    # ── All-in-One ──────────────────────────────────────────────────────────────
    "admin_bundles.admin_bundles_panel": "view: the bulk operation and the way to the templates",
    # «💬 Поддержка и объявление»: words for the users in their apps, no access and no server state
    "admin_subscription_info.info_menu": "view: what the apps show of a subscription besides its servers",
    "admin_subscription_info.info_ask": "step: asks for the support link or the announcement",
    "admin_subscription_info.info_input": "safe: a link and a text for the users — as admin_user_texts.text_save; audited",
    "admin_subscription_info.info_set": "safe: a text for the users taken away, or the address of their page in the apps; audited",
    "admin_bundles.subscription_on": "view: the plan of switching the subscription on, read-only; «Применить» under it is gated (wizard_subscription)",
    "admin_bundles.subscription_off": "view: what stops working; switching off under it is gated (wizard_subscription)",
    "admin_bundles.admin_bundles_removed": "view: an alert under a button of an older bot; nothing is planned or written",
    "admin_bundles.admin_bundles_plan": "view: a dry run (nothing written); the run is gated (bundles_reconcile)",
    # ── templates (docs/key-templates.md): offers and names; the apply / move is gated ─
    "admin_key_templates.tpl_menu": "view: the templates",
    "admin_key_templates.tpl_card": "view: a template, its members and the preview of its names",
    "admin_key_templates.tpl_new": "view: what a new template starts from",
    "admin_key_templates.tpl_new_from": (
        "safe: a new template, empty or a factory composition — only admins see it, no subscription uses it; audited"
    ),
    "admin_key_templates.tpl_copy": "safe: a copy of a template — no subscription uses it yet; audited",
    "admin_key_templates.tpl_visibility": (
        "safe: who is offered the template for a NEW subscription; issued keys and access stay; audited"
    ),
    "admin_key_templates.tpl_kind": "safe: the template's style for NEW subscriptions; existing ones change only by the gated apply",
    "admin_key_templates.tpl_order": (
        "safe: in which order a client lists the keys — no key is made or revoked; of a template in use it asks first; audited"
    ),
    "admin_key_templates.tpl_default": "safe: which template is offered first; nothing issued changes; audited",
    "admin_key_templates.tpl_auto": "view: what «⚡️ Авто» of a template does and whether it is on",
    "admin_key_templates.tpl_auto_set": (
        "safe: in which form Happ and INCY get the same keys — none is made or revoked, the same button takes it back; audited"
    ),
    "admin_key_templates.tpl_restore_ask": "view: the confirmation of the factory look",
    "admin_key_templates.tpl_restore": (
        "safe: a seeded template's members and names for NEW subscriptions; issued ones change display names only, "
        "their keys by the gated apply; audited"
    ),
    "admin_key_templates.tpl_delete_ask": (
        "view: the next step of a delete; the move of a used template's subscriptions is gated (key_templates_apply)"
    ),
    "admin_key_templates.tpl_delete_default": "safe: which template is offered first (its predecessor is being deleted); audited",
    "admin_key_templates.tpl_delete": "safe: a template no active subscription uses is deleted; audited",
    "admin_key_templates.tpl_edit_ask": "step: asks for the template's name",
    "admin_key_templates.tpl_name_input": "safe: the template's own name (a label on the admin's and the user's buttons)",
    "admin_key_templates.tpl_description": "view: the descriptions on the choice screen, by language",
    "admin_key_templates.tpl_description_ask": "step: asks for a description",
    "admin_key_templates.tpl_desc_input": "step: the preview of the choice screen; nothing is saved",
    "admin_key_templates.tpl_description_save": "safe: the template's description (a text on the choice screen); audited",
    "admin_key_templates.tpl_description_auto": "safe: back to the automatic description on the choice screen; audited",
    "admin_template_text.template_text_ask": "step: sends the template as text and asks for it back",
    "admin_template_text.template_text_new": "step: sends a sample and asks for a new template's text",
    "admin_template_text.settings_text_ask": "step: sends the placeholders or the single keys as text",
    "admin_template_text.document_input": "step: reads the text, shows the errors or the difference; nothing is saved",
    "admin_template_text.document_save": (
        "safe: the same saves as the buttons make — a template for NEW subscriptions, display names, who is offered "
        "a type; issued keys change only by the gated apply (key_templates_apply); audited"
    ),
    "admin_template_text.personal_template": (
        "safe: a template of the keys a subscription has and only it on that template — no key and no name changes; audited"
    ),
    "admin_key_templates.tpl_members": "view: the members editor",
    "admin_key_templates.tpl_member": "view: one member",
    "admin_key_templates.tpl_member_change": (
        "safe: the template's members — NEW subscriptions only; issued ones change keys only by the gated apply "
        "(a rename of those in use asks first: display names only)"
    ),
    "admin_key_templates.tpl_member_add": "step: which member to add",
    "admin_key_templates.tpl_member_add_route": "step: the new member's servers",
    "admin_key_templates.tpl_member_key": (
        "safe: another key type in the place of one — NEW subscriptions only; issued ones by the gated apply; audited"
    ),
    "admin_key_templates.tpl_member_servers": (
        "safe: the servers of a template's key — NEW subscriptions only; issued ones by the gated apply; audited"
    ),
    "admin_key_templates.tpl_servers_pick": (
        "safe: the servers ticked one by one, then saved like tpl_member_servers — issued subscriptions by the gated apply"
    ),
    "admin_key_templates.tpl_member_add_done": "safe: a member added — NEW subscriptions only; issued ones by the gated apply",
    "admin_key_templates.tpl_member_name_ask": "step: asks for a member's name template",
    "admin_key_templates.tpl_member_name_input": "safe: a display name template (#fragment only; labels and access stay)",
    "admin_key_templates.tpl_confirm_names": "safe: the confirmed display names (#fragment only) of subscriptions in use",
    "admin_key_templates.tpl_apply_plan": "view: a dry run (nothing written); the run is gated (key_templates_apply)",
    "admin_key_templates.tpl_move_targets": "view: where to move the subscriptions",
    "admin_key_templates.tpl_move_plan": "view: a dry run (nothing written); the run is gated (key_templates_apply)",
    "admin_key_templates.tpl_placeholders": "view: the placeholders",
    "admin_key_templates.tpl_placeholder_ask": "step: asks for a placeholder",
    "admin_key_templates.tpl_placeholder_input": "safe: a placeholder's value — display names only (#fragment)",
    "admin_key_templates.tpl_placeholder_delete": "safe: an unused placeholder removed — display names only",
    "admin_key_templates.tpl_singles": "view: the single key types",
    "admin_key_templates.tpl_single": "view: one single key type",
    "admin_key_templates.tpl_single_change": (
        "safe: who is offered a single key type for a NEW key (issued keys stay), or its display name; audited"
    ),
    "admin_key_templates.tpl_single_name_ask": "step: asks for a single key's name template",
    "admin_key_templates.tpl_single_name_input": "safe: a single key's display name template (#fragment only)",
    # ── the admin's own key types (docs/key-types.md): settings of the client's side of a link; access
    # and the server stay as they are, whatever a type says ─
    "admin_key_types.types_menu": "view: the admin's own key types",
    "admin_key_types.type_new": "view: what a new key type is based on",
    "admin_key_types.type_new_base": "step: asks for the name of a new key type",
    "admin_key_types.type_new_imported": "step: asks for the name of a key type read from a link",
    "admin_key_types.type_new_name_input": "safe: a key type nobody has a key of yet, for the admins only; audited",
    "admin_key_types.type_card": "view: a key type, its settings and what the server decides",
    "admin_key_types.type_copy": "safe: a copy of a key type nobody has a key of yet, for the admins only; audited",
    "admin_key_types.type_setting": "step: one setting of a key type, its choices or the input of it",
    "admin_key_types.type_setting_set": "safe: a client setting in the links of a key type; the access and the server stay; audited",
    "admin_key_types.type_value_input": "safe: a typed client setting of a key type; the access and the server stay; audited",
    "admin_key_types.type_name_ask": "step: asks for a name of a key type",
    "admin_key_types.type_name_input": "safe: what a key type is called; audited",
    "admin_key_types.type_client_name_input": "safe: a display name template (#fragment only); audited",
    "admin_key_types.type_client_name_reset": "safe: a display name back to the style's (#fragment only); audited",
    "admin_key_types.type_visibility": "safe: who may issue single keys of the type; issued ones stay; audited",
    "admin_key_types.type_save": "safe: the confirmed client settings and names of a key type in use; audited",
    "admin_key_types.type_delete_ask": "view: the confirmation of a delete, or where the type is in use",
    "admin_key_types.type_delete": "safe: a key type no template and no live key uses is deleted; audited",
    "admin_key_type_sources.type_text_ask": "step: sends the key type as text and asks for it back",
    "admin_key_type_sources.type_text_new": "step: sends a sample and asks for a new key type's text",
    "admin_key_type_sources.type_text_input": "step: reads the text, shows the errors or the difference; nothing is saved",
    "admin_key_type_sources.type_import_ask": "step: asks for a link or a JSON to take the client settings from",
    "admin_key_type_sources.type_import_input": "step: deletes the message, shows the settings read from it; nothing is saved",
    "admin_key_type_sources.test_key_ask": "step: which server the admin's test key goes to",
    "admin_key_type_sources.test_key_issue": "safe: one single key for the admin themselves, for a day — revocable, audited",
    "admin_key_type_sources.test_key_revoke": "safe: the admin's own single key is revoked; audited",
    # ── certificate ─────────────────────────────────────────────────────────────
    "admin_cert.cert_menu": "view: the certificate screen",
    "admin_cert.cert_issue": "view: what an issue would cover; the run is gated (wizard_cert)",
    "admin_cert.cert_names": "step: asks for the names of the next issue",
    "admin_cert.cert_names_input": "step: the names of the next issue (a draft); the run is gated (wizard_cert)",
    "admin_cert.cert_token": "view: the token screen; setting / deleting it is gated (dns_token)",
    # ── DNS records: screens and the change's draft; «✅ Применить» is gated (dns_record) ─
    "admin_dns.dns_zones": "view: the token's zones",
    "admin_dns.dns_zones_page": "view: another page of the zones",
    "admin_dns.dns_zone": "view: a zone's records",
    "admin_dns.dns_records_page": "view: another page of a zone's records",
    "admin_dns.dns_record": "view: one record, its owners and dependents",
    "admin_dns.dns_card": "view: back to the record's card",
    "admin_dns.dns_back": "view: back to the zone's records",
    "admin_dns.dns_change": "step: which field to change, or the delete's plan; the apply is gated (dns_record)",
    "admin_dns.dns_ack": "step: the «это сломает» warning acknowledged (a draft); the apply is gated (dns_record)",
    "admin_dns.dns_value_input": "step: the new value (a draft) and its plan; the apply is gated (dns_record)",
    "admin_dns.dns_add": "step: the add dialog starts (the type)",
    "admin_dns.dns_add_type": "step: the new record's type (a draft)",
    "admin_dns.dns_add_name_input": "step: the new record's name (a draft)",
    "admin_dns.dns_add_content_input": "step: the new record's content (a draft) and its plan; the apply is gated (dns_record)",
    # ── dashboard ───────────────────────────────────────────────────────────────
    "admin_dashboard.admin_dashboard": "view: the dashboard",
    "admin_dashboard.admin_dashboard_refresh": "view: the dashboard, refreshed",
    "admin_dashboard.admin_server_status": "view: the server status (its sparkline window restarts)",
    "admin_dashboard.admin_server_status_toggle_detailed": "safe: how much the status card samples — monitoring only",
    # ── domain / IP change: screens; runs and notices are gated ──────────────────
    "admin_domain.domain_menu": "view: the domain screen",
    "admin_domain.domain_finish": "view: the confirmation of «Завершить»; the finish is gated (domain_finish)",
    "admin_domain.domain_notify": "view: the confirmation of the notice; sending is gated (domain_notice)",
    "admin_drift.drift_fix": "view: the plan of a fix, read-only; «Применить» under it is gated (wizard_drift)",
    "admin_drift.drift_host_fix": "view: the plan of a fix, read-only; «Применить» under it is gated (wizard_drift)",
    "admin_drift.drift_keep": "view: what stays as it is; the update that leaves it is gated (drift_keep)",
    "admin_drift.drift_ssh_answer": "safe: ends the wait of a gated fix — the settings it put in place stay, or the previous ones return",
    "admin_drift.drift_host_list": "view: the host check's rows as a file",
    "admin_rescue.rescue_menu": "view: the rescue bot's state",
    "admin_rescue.rescue_test": "safe: the rescue bot sends one test message to the one who pressed",
    "admin_rescue.rescue_start": "safe: starts the service of the rescue bot a superadmin has connected",
    "admin_rescue.rescue_off": "view: the confirmation; «Выключить» under it is gated (rescue_change)",
    "admin_modules.admin_module_back": "view: the plan of bringing a removed protocol back, read-only; «Применить» under it is gated (wizard_protoback)",
    "admin_repair.repair_go": "view: the plan of a repair, read-only; «Применить» under it is gated (wizard_repair)",
    "admin_repair.repair_unit_go": "view: the plan of a repair, read-only; «Применить» under it is gated (wizard_repair)",
    "admin_repair.repair_unit_why": "view: a failed unit's last journal lines, from the report",
    "admin_repair.repair_netplan": "view: the plan of a change of IP that rights netplan; «Применить» under it is gated (wizard_ipchange)",
    "admin_repair.repair_legacy_env": "view: the plan that takes old lines out of .env; «Применить» under it is gated (wizard_settings)",
    "admin_repair.repair_optimize_env": "view: the plan that takes PYTHONOPTIMIZE out of .env; «Применить» under it is gated (wizard_settings)",
    "admin_params.params_menu": "view: the groups of parameters",
    "admin_params.params_group": "view: a group's values",
    "admin_params.params_card": "view: one parameter",
    "admin_params.params_pick": "safe: a value into the admin's draft; applying it is gated (wizard_settings)",
    "admin_params.params_reset": "safe: the factory value into the draft; applying it is gated (wizard_settings)",
    "admin_params.params_reset_group": "safe: a group's factory values into the draft; applying is gated (wizard_settings)",
    "admin_params.params_ask": "view: asks for a value",
    "admin_params.params_typed": "safe: a typed value into the draft; applying it is gated (wizard_settings)",
    "admin_params.params_draft": "view: the draft, before and after",
    "admin_params.params_drop": "safe: the draft is dropped; nothing on the server changes",
    "admin_params.params_history": "view: the last changes",
    "admin_params.params_undo": "safe: the previous values into the draft; applying them is gated (wizard_settings)",
    "admin_ipchange.ipchange_menu": "view: the IP change screen",
    "admin_ipchange.ipchange_links": "view: the DNS names direct links could move to",
    "admin_ipchange.ipchange_links_pick": "view: what moving the links does; the move is gated (links_to_name)",
    "admin_ipchange.ipchange_links_back": "view: back to the IP change screen",
    "admin_ipchange.ipchange_notify": "view: the confirmation of the notice; sending is gated (ipc_notice)",
    "admin_ipchange.ipchange_notify_drop": "safe: the pending «обновите ключ» notice is dropped; nothing is sent",
    # ── resilience: screens; every change is gated (relay_failover) ──────────────
    "admin_resilience.resilience_panel": "view: the section's screen",
    "admin_resilience.resilience_more": "view: «⚙️ Дополнительно»",
    "admin_resilience.places": "view: the relays with their two places; setting one is gated",
    "admin_resilience.failover_plan": "view: what switching on would do; «✅ Включить» is gated",
    "admin_resilience.failover_off_confirm": "view: the confirmation; «✅ Выключить» is gated",
    "admin_resilience.return_confirm": "view: the confirmation; the return is gated",
    "admin_resilience.numbers": "view: the thresholds; setting one is gated",
    "admin_resilience.order": "view: the spare servers' order; changing it is gated",
    "admin_resilience.proxy_panel": "view: SOCKS5 through a relay; both switches are gated",
    "admin_resilience.check_now": "safe: an internal relay probes the bot's own addresses; nothing changes",
    "admin_resilience.drill_panel": "view: the drills that can be asked for; starting one is gated",
    "admin_resilience.drill_plan": "view: what the drill does; starting it is gated",
    "admin_resilience.stale_resilience_callback": "view: an old button leads to the section's screen",
    # ── the switched DNS names: screens and drafts; every change is gated (fallback_*) ────
    "admin_fallback.fallback_preflight": "view: the preflight checks, read-only",
    "admin_fallback.fallback_confirm": "view: the switch's plan; the switch is gated (fallback_switch)",
    "admin_fallback.fallback_proxy_notice": "view: the confirmation of the proxy notice; sending is gated",
    "admin_fallback.fallback_proxy_notice_skip": "safe: the pending proxy notice is dropped; nothing is sent",
    "admin_fallback.fallback_candidate_toggle": "step: the names to switch with (a draft); the switch is gated",
    "admin_fallback.fallback_names": "view: the switched names",
    "admin_fallback.fallback_direct": "view: leads to «Смена IP → Ссылки на DNS-имя» (gated there)",
    "admin_fallback.fallback_token": "view: the DNS API token screen; set / delete are gated (fallback_token)",
    # ── maintenance ─────────────────────────────────────────────────────────────
    "admin_maintenance.admin_maintenance_panel": "view: the maintenance screen",
    "admin_maintenance.admin_maintenance_disable_confirm": "view: the confirmation of «off»; «off» is gated (maintenance)",
    # ── modules ─────────────────────────────────────────────────────────────────
    "admin_modules.admin_modules_panel": "view: the modules",
    "admin_modules.admin_module_disable_step1": "view: the first confirmation; the disable is gated (protocol_disable)",
    "admin_modules.admin_module_disable_step2": "view: the second confirmation; the disable is gated (protocol_disable)",
    "admin_modules.admin_module_enable_confirm": "view: the confirmation; the enable is gated (protocol_enable)",
    "admin_modules.admin_module_env_off": "view: what switching the protocol on does; the run is gated (wizard_settings)",
    "admin_modules.admin_module_uninstall_plan": "view: the helper's plan; the removal is gated (protocol_uninstall)",
    # ── relay: screens and drafts; every change is gated (relay_*) ─────────────
    "admin_relays.relays_panel": "view: the relay list",
    "admin_relays.relay_card": "view: a relay's page",
    # ── the mini app (docs/miniapp.md): it only edits a text, the save is the text editor's; what is
    #    written to or deleted from DNS is gated (dns_record) ─────────────────
    "admin_miniapp.editor_open": "view: opens the page of the editor with a template",
    "admin_miniapp.editor_again": "view: opens it with the difference on the screen",
    "admin_miniapp.type_editor_open": "view: opens the page of the editor with a key type",
    "admin_miniapp.type_editor_again": "view: opens it with the key type of the difference on the screen",
    "admin_miniapp.type_editor_cancel": "view: takes the keyboard of the editor away",
    "admin_miniapp.editor_data": "step: the text the page sent, read and shown as a difference; nothing written",
    "admin_miniapp.editor_close": "view: takes the keyboard of the editor away",
    "admin_miniapp.editor_cancel": "view: takes the keyboard of the editor away",
    "admin_miniapp.address_menu": "view: where the page is and whether it opens",
    "admin_miniapp.domain_ask": "step: asks for a name",
    "admin_miniapp.domain_name": "step: checks the name and keeps it; nothing changes until the record is written",
    "admin_miniapp.domain_github": "step: sees whether GitHub knows the name, makes the plan of the record",
    "admin_miniapp.domain_look": "view: looks at DNS, the certificate and the page now",
    "admin_miniapp.domain_leave_plan": "view: what goes from DNS; the delete is gated (dns_record)",
    # ── the geo files (docs/geo-files.md): what the people's apps get is gated (routing) ─
    "admin_geo.geo_menu": "view: what stands and where it is from",
    "admin_geo.geo_plan": "view: what a switch or the release before changes; the run is gated (routing)",
    "admin_geo.geo_update": "safe: the latest release of the one fixed source, checked by its sha256; the schedule takes it by itself anyway",
    "admin_geo.geo_schedule": "safe: when the files are looked for; the files themselves do not change",
    "admin_geo.geo_own": "view: the admin's own categories",
    "admin_geo.geo_own_card": "view: one category",
    "admin_geo.geo_own_new": "step: asks for a name",
    "admin_geo.geo_own_name": "step: the name of a new category; the save is gated (routing)",
    "admin_geo.geo_own_edit": "step: asks for the entries",
    "admin_geo.geo_own_entries": "step: the entries, nothing written; the save is gated (routing)",
    "admin_geo.geo_own_delete_plan": "view: what goes; the delete is gated (routing)",
    "admin_geo.geo_check": "view: fetches the public files as an app would",
    "admin_geo.geo_look_ask": "step: asks for a site or an address",
    "admin_geo.geo_look": "view: which rule takes it",
    # ── the routing rules (docs/routing.md): every change goes into an unsaved copy in the dialog, the
    #    save of it and every switch are gated (routing) ─
    "admin_routing.routing_menu": "view: the profiles and whether the rules are on",
    "admin_routing.routing_switch_plan": "view: what a switch does (nothing written); the switch is gated (routing)",
    "admin_routing.routing_profile": "view: a profile in words, or its unsaved copy dropped",
    "admin_routing.routing_way": "view: the entries of one way",
    "admin_routing.routing_remove": "step: an entry leaves the unsaved copy; the save is gated (routing)",
    "admin_routing.routing_field": "view: the values of a field",
    "admin_routing.routing_set": "step: a value of the unsaved copy; the save is gated (routing)",
    "admin_routing.routing_add_ask": "step: asks for entries",
    "admin_routing.routing_add": "step: entries into the unsaved copy; the save is gated (routing)",
    "admin_routing.routing_dns_ask": "step: asks for a DNS server",
    "admin_routing.routing_dns": "step: a DNS server of the unsaved copy; the save is gated (routing)",
    "admin_routing.routing_name_ask": "step: asks for the name of a new profile",
    "admin_routing.routing_name": "step: the name of a new, unsaved profile; the save is gated (routing)",
    "admin_routing.routing_new": "view: what a new profile starts from",
    "admin_routing.routing_new_from": "step: an unsaved copy of a new profile; the save is gated (routing)",
    "admin_routing.routing_text_ask": "view: the profile as a text",
    "admin_routing.routing_text": "step: the text into the unsaved copy; the save is gated (routing)",
    "admin_routing.routing_import_ask": "step: asks for a link or JSON",
    "admin_routing.routing_import": "step: an import into the unsaved copy; the save is gated (routing)",
    "admin_routing.routing_export": "view: the profile as a link and a file; it holds no secret",
    "admin_routing.routing_review": "view: the difference of the unsaved copy; the save is gated (routing)",
    "admin_routing.routing_profile_plan": "view: what the default one or a delete changes; the run is gated (routing)",
    "admin_routing.template_routing": "view: which rules a template gives; the choice is gated (routing)",
    "admin_servers.servers_menu": "view: what is handed out through each server",
    "admin_servers.server_page": "view: a server's page",
    "admin_servers.server_old_button": "view: a button the section replaced opens the server's page, nothing written",
    "admin_servers.server_hide_list": "view: the templates a server is hidden in; a change is gated (server_rules)",
    "admin_servers.server_close_scope": "view: what of a server to close; the run is gated (server_close)",
    "admin_servers.server_close_plan": "view: the plan of a closing (nothing written); the run is gated (server_close)",
    "admin_servers.server_add_plan": "view: the plan of adding keys (nothing written); the run is gated (bundles_reconcile)",
    "admin_servers.server_notice_plan": "view: the message and its recipients; sending is gated (broadcast)",
    "admin_relays.relay_check_now": "view: one health probe of the relay, read-only",
    "admin_relays.relay_access_check": "view: which own server reaches the relay's SSH port, read-only",
    "admin_relays.relay_reboot": "view: the relay's reboot slot and the bot's proposal; setting either is gated (relay_reboot)",
    "admin_relays.relay_delete_prompt": "view: the deletion choices; each is gated (relay_delete*, relay_uninstall)",
    "admin_relays.relay_add_name": "step: «Добавить relay» (the name); the code is issued gated (relay_pair)",
    "admin_relays.relay_add_suggested_name": "step: «Добавить relay» (the suggested name)",
    "admin_relays.relay_add_host": "step: «Добавить relay» (the public host)",
    "admin_relays.relay_add_keep_ipv4": "step: «Добавить relay» (keep the IPv4 as the host)",
    "admin_relays.relay_agent_update_log": "view: the relay's update log, redacted",
    "admin_relays.relay_detach_prompt": "view: the confirmation of «Отключить агент»; gated (relay_detach)",
    "admin_relays.relay_pairing_view": "view: a pending pairing code",
    "admin_relays.relay_pairing_cancel": "safe: a pending pairing code is withdrawn — an offer taken back",
    "admin_relays.relay_host_key_reject": (
        "safe: «Нет» to the relay's SSH key fingerprint — the pairing is cancelled, no key is pinned"
    ),
    "admin_relay_setup.setup_location": "step: «Добавить relay» (where it stands)",
    "admin_relay_setup.setup_address": "step: the new server's address; what goes there is gated (relay_setup)",
    "admin_relay_setup.setup_address_again": "step: the same address once more, read-only",
    "admin_relay_setup.setup_address_other": "view: the question about the address again",
    "admin_relay_setup.setup_look": "view: the new server's host key, nobody logs in",
    "admin_relay_setup.setup_trust": "step: the fingerprint is confirmed; the installation itself is gated (relay_setup)",
    "admin_relay_setup.setup_log": "view: the end of the installation's log, redacted",
    "admin_relays.stale_relay_callback": "view: an old button leads to the relay list",
    "relay_hardening.relay_harden_later": "safe: the «довести до нормы» reminder is postponed; the relay stays as it is",
    "relay_hardening.relay_filter_list": "view: the relays' input filters",
    "admin_fleet.fleet_menu": "view: the servers and their versions; a run that goes on, in this message",
    "admin_fleet.fleet_notices": "safe: the notice of a new release on / off — a notification setting",
    "admin_fleet.fleet_pick": "safe: ticks servers for a plan that asks for the code",
    "admin_fleet.fleet_run_button": "safe: stop, go on or finish the run that fleet_go's code confirmed; it holds for a day",
    "relay_watch.relay_watch": "view: how this relay watches the main server",
    "ssh_port.relay_ssh_port_list": "view: the relays' SSH ports",
    "ssh_port.relay_ssh_port_card": "view: a relay's SSH port and migration",
    # ── REALITY rotation, compromise, core update: screens; runs and notices are gated ─
    "admin_rotation.reality_menu": "view: the REALITY rotation screen; a rotation is gated (wizard_reality)",
    "admin_rotation.reality_notify": "view: the confirmation of the notice; sending is gated (reality_notice)",
    "admin_rotation.compromise_menu": (
        "view: the compromise checkboxes (the ticks travel in the button) and who is affected; the run is gated"
    ),
    "admin_rotation.compromise_notify": "view: the confirmation of the notice; sending is gated (compromise_notice)",
    "admin_rotation.core_menu": "view: the Xray / Hysteria2 versions; an update is gated (wizard_core)",
    "admin_rotation.core_component": "view: one core's installed, stable, prerelease and kept versions; an update is gated (wizard_core)",
    "admin_rotation.core_versions": "view: a page of a core's GitHub releases; choosing one is gated (wizard_core)",
    "admin_rotation.core_keep": (
        "safe: how many replaced binaries the NEXT update keeps for a rollback without a download — "
        "nothing on the server changes now; audited"
    ),
    "admin_rotation.core_notify": "safe: whether the superadmins are told about a new stable version — a notice only; audited",
    "admin_packages.packages_menu": "view: every host's last OS packages check and the mode; an upgrade or a mode change is gated",
    "admin_packages.packages_host": "view: one host's packages, broken sources, unattended-upgrades, reboot; an upgrade is gated",
    "admin_packages.packages_check_relay": (
        "safe: a fresh packages check on a relay — apt-get update and a SIMULATED upgrade, nothing is installed"
    ),
    "admin_packages.packages_check_main": (
        "safe: the same check on main — a wizard run with check=1 (apt-get update, a SIMULATED upgrade) whose "
        "plan has nothing to confirm; the helper refuses to apply it"
    ),
    "admin_packages.packages_plan": "view: what a relay would install — a SIMULATED upgrade there; the start is gated",
    "admin_packages.packages_relays": "view: which packages to install on every relay; the start is gated",
    "admin_packages.packages_plan_relays": "view: the order of the relays and their counts; the start is gated",
    "admin_packages.packages_notices": "view: what the bot tells of the packages by itself, by level",
    "admin_packages.packages_notices_set": (
        "safe: how much the bot tells of the packages by itself — nothing is installed or opened by it; audited"
    ),
    "admin_packages.packages_ai": "view: the list of packages as a question — no addresses, domains, keys or names",
    "admin_packages.packages_security": "view: who installs the security updates, per server; changing it is gated",
    "admin_packages.packages_security_plan": "view: what a change of who installs them does; the change is gated",
    "admin_packages.packages_labels": "view: the package labels; setting one is gated",
    "admin_packages.packages_label": "view: one package's label and its reason; setting one is gated",
    "admin_packages.packages_label_new": "view: asks for the package's name; setting its label is gated",
    "admin_packages.packages_label_name": "view: opens the typed package's label; setting it is gated",
    # ── schedule and time zone (docs/timezone.md) ───────────────────────────────
    "admin_schedule.schedule_menu": "view: the window, the scheduled reboots, the backup, the daily checks; the fix is gated",
    "admin_schedule.window_menu": "view: the list of the maintenance window's starts; taking one is gated",
    "admin_schedule.zone_menu": "view: the time zone people see and the local time",
    "admin_schedule.zone_set": "safe: the zone times are SHOWN in — no stored moment and no timer moves; audited",
    "admin_schedule.zone_other": "step: asks for the zone's name or offset",
    "admin_schedule.zone_input": "safe: as zone_set, typed; the service checks the role",
    # ── decoy site ──────────────────────────────────────────────────────────────
    "admin_site.site_menu": "view: the site screen",
    "admin_site.site_pages": "view: the site's pages",
    "admin_site.site_kit": "view: the kit of a site with events, the same for everybody; nothing of the live site",
    # ── WARP: screens; every change is gated (warp_*) ───────────────────────────
    "admin_warp.warp_panel": "view: the WARP screen",
    "admin_warp.warp_settings": "view: the WARP settings",
    "admin_warp.warp_action_confirm": "view: the confirmation; the action is gated (warp_routes, warp_killswitch)",
    "admin_warp.warp_delete_confirm": "view: the confirmation; the deletion is gated (warp_config)",
    "admin_warp_split.warp_split_list_cmd": "view: /warp_split_list",
    "admin_warp_split_ui.warp_split_panel": "view: the split list",
    "admin_warp_split_ui.warp_split_del_confirm": "view: the confirmation; the deletion is gated (warp_split)",
    "admin_warp_split_sources.warp_split_sources_panel": "view: the split sources",
    "admin_warp_split_sources.warp_split_source_refresh": "view: one source fetched and its delta shown; nothing applied",
    "admin_warp_split_sources.warp_split_sources_refresh_all": "view: every source fetched and the delta shown; nothing applied",
    "admin_warp_split_sources.warp_split_source_delete_confirm": "view: the confirmation; the deletion is gated",
    "admin_warp_split_sources.warp_split_migrate_confirm": "view: the confirmation; the migration is gated",
    "admin_warp_split_sources.warp_split_exclude_confirm": "view: the confirmation; the exclusion is gated",
    "admin_warp_split_sources.warp_split_pending_reject": (
        "safe: the queued candidate is declined — the routed list stays exactly as it is"
    ),
    "admin_warp_split_sources.warp_split_pending_full": "view: the queued candidate in full",
    "admin_warp_split_sources.warp_split_history": "view: the recent runs",
    # ── the setup wizard: menu and run cards; dangerous modes are gated (wizard_*) ─
    "admin_wizard.wizard_menu": "view: the wizard's menu",
    "admin_wizard.wizard_cancel": "safe: a planned run is cancelled before «Применить» — nothing is applied",
    "admin_wizard.wizard_run_card": "view: a run's card",
    "admin_wizard.wizard_history": "view: the history of the runs",
    "admin_wizard.wizard_send_log": "view: a run's log, redacted (utils/redact)",
    "admin_wizard.wizard_toggle_postboot": "safe: when the report after a boot is sent — a notification setting",
    "admin_wizard.wizard_toggle_schedule": "safe: the daily read-only self-check on / off — monitoring only",
    # ── first setup: the run is a draft until its one gated confirmation ─────────
    "first_setup.setup_start": "step: a setup run is opened as a draft",
    "first_setup.setup_later": "view: how to come back to the setup",
    "first_setup.setup_show": "view: the setup run",
    "first_setup.setup_toggle": "step: the protocols to install (a draft); the confirmation is gated (first_setup)",
    "first_setup.setup_totp": "step: the TOTP step of the setup is marked done or skipped",
    "first_setup.setup_cancel": "safe: the setup draft is cancelled — nothing is applied",
    # ── the factor itself ───────────────────────────────────────────────────────
    "security.security_menu": "view: the security screen",
    "security.totp_enable_start": "safe: enrolling TOTP only adds protection (refused while it is on)",
    "security.totp_enroll_code": "safe: the enrollment confirmed with a code from the new secret",
    "security.totp_enable_cancel": "safe: an unfinished enrollment is dropped",
    "security.totp_codes_saved": "safe: the backup codes' message is deleted",
    "security.totp_code_prompt": "step: asks for the CURRENT code to disable TOTP / reissue the codes",
    "security.totp_disable_code": "safe: disabling needs the current code itself (services/totp.py)",
    "security.totp_reissue_code": "safe: reissuing needs the current code itself (services/totp.py)",
    "security.totp_gate_code": "safe: the gate's own code — it is the second factor",
}
