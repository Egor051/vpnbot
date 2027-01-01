
from aiogram.fsm.state import State, StatesGroup


class CreateKeyStates(StatesGroup):
    waiting_xhttp_profile = State()
    # «Подключение: напрямую / через <relay>» — only while a relay is enabled.
    waiting_route = State()
    # All-in-one: basic or extended.
    waiting_bundle_kind = State()
    waiting_note = State()
    waiting_fp = State()
    waiting_mtu = State()
    waiting_mtu_custom = State()
    waiting_expiry = State()
    waiting_custom_days = State()
    confirming = State()


class EditNoteStates(StatesGroup):
    waiting_note = State()
    confirming = State()


class EditFpStates(StatesGroup):
    waiting_fp = State()


class ProxyStates(StatesGroup):
    confirming = State()


class AdminCreateKeyStates(StatesGroup):
    choosing_type = State()
    waiting_xhttp_profile = State()
    # «Подключение: напрямую / через <relay>» — only while a relay is enabled.
    waiting_route = State()
    waiting_note = State()
    waiting_fp = State()
    waiting_mtu = State()
    waiting_mtu_custom = State()
    waiting_expiry = State()
    waiting_custom_days = State()
    confirming = State()


class AdminEditUserNoteStates(StatesGroup):
    waiting_note = State()


class AdminUserSearchStates(StatesGroup):
    """«🔎 Найти» in the users list: waiting for a Telegram id or a username."""

    waiting_query = State()


class AdminAnnouncementStates(StatesGroup):
    choosing_roles = State()
    choosing_protocols = State()
    choosing_transports = State()
    waiting_message = State()
    confirming = State()
    waiting_schedule_time = State()


class MaintenanceStates(StatesGroup):
    waiting_message = State()


class TrialRequestStates(StatesGroup):
    choosing_protocol = State()
    confirming = State()


class WarpConfigStates(StatesGroup):
    waiting_config = State()


class WarpSplitStates(StatesGroup):
    waiting_cidrs = State()
    # New prefix source: slug / title / URL / format, one per line.
    waiting_source = State()


class AdminRelayStates(StatesGroup):
    """The ONE relay screen's typed steps (bot/handlers/admin_relays.py)."""

    # «Добавить relay»: name → public host (→ keep an IPv4?) → the main server's name.
    add_name = State()
    add_host = State()
    add_host_ipv4 = State()
    add_target = State()
    # «🔗 Подключить агент» when the main server's DNS name is not known.
    attach_target = State()
    # Where the new relay stands, how the bot gets in (bot/handlers/admin_relay_setup.py)…
    add_location = State()
    add_way = State()
    # …and what its own installation asks for: the address, the owner's key, the root password.
    setup_address = State()
    setup_key = State()
    setup_password = State()
    # «🔌 Подключить»: the relay's SSH address.
    pair_address = State()
    # «🔢 Другой порт» when nobody reached that address: the port alone.
    pair_port = State()
    # «⚙️ Порты / цель» of a relay with an agent.
    forward = State()
    # «🔑 Добавить мой SSH-ключ»: one public key line.
    ssh_key = State()
    # The relay's reboot offset (minutes after 01:00 UTC), typed.
    reboot_offset = State()
    edit_host = State()
    edit_source_ips = State()
    edit_label = State()
    edit_note = State()


class TotpStates(StatesGroup):
    """The superadmin's TOTP (bot/handlers/security.py, bot/totp_gate.py)."""

    # «Включить TOTP»: the QR/secret are on screen, waiting for the first code.
    enroll_code = State()
    # A dangerous action asked for a code (or a backup code).
    gate_code = State()
    # «Отключить TOTP»: a TOTP code or a backup code.
    disable_code = State()
    # «Перевыпустить резервные коды»: a TOTP code (a backup code is not enough).
    reissue_code = State()


class DisplayZoneStates(StatesGroup):
    """«🕒 Часовой пояс» (bot/handlers/admin_schedule.py): an offset or a zone's name, typed."""

    zone = State()


class RelaySshPortStates(StatesGroup):
    """«🔑 SSH-порт relay» (bot/handlers/ssh_port.py): the new port, typed."""

    port = State()


class AdminFallbackStates(StatesGroup):
    """The switched DNS names' typed steps (bot/handlers/admin_fallback.py)."""

    # A name for the failover set.
    name = State()
    # The DNS API token: the message is deleted as soon as it is read.
    token = State()
    # The main server's / the spare server's IPv4 override ("-" — derived again).
    main_ipv4 = State()
    spare_ipv4 = State()
    # The origin: the name every relay reaches main by.
    origin = State()


class DnsStates(StatesGroup):
    """«🌐 DNS-записи» typed steps (bot/handlers/admin_dns.py)."""

    # One field of the record open (name / content / TTL — which one: the FSM data).
    value = State()
    # «Добавить»: the new record's name, then its content.
    add_name = State()
    add_content = State()
    # The plan shown, before «✅ Применить»: a state of its own so the TOTP gate keeps the
    # plan across the code (require_totp keep_dialog) — no state, and the code clears it.
    plan = State()


class CertStates(StatesGroup):
    """«🔐 Сертификат и DNS» typed steps (bot/handlers/admin_cert.py)."""

    # The names of «Выпустить» (comma-separated).
    names = State()
    # The bot's Cloudflare token: the message is deleted as soon as it is read.
    token = State()


class SiteStates(StatesGroup):
    """«🌐 Сайт» (bot/handlers/admin_site.py)."""

    # The next document is the site's archive (zip / tar.gz), after the TOTP.
    archive = State()


class RestoreStates(StatesGroup):
    """«♻️ Восстановить из бэкапа» (bot/handlers/admin_backup.py)."""

    # The next document is a full backup (vpnbot_full_*.tar.gz.enc), after the TOTP.
    file = State()
    # Its key, when the configured one does not open it (the message is deleted at once).
    key = State()


class SetupStates(StatesGroup):
    """«🧭 Первичная настройка» typed steps (bot/handlers/first_setup.py)."""

    # The domain the server serves.
    domain = State()
    # The bot's Cloudflare token: the message is deleted as soon as it is read.
    token = State()


class ParamStates(StatesGroup):
    """«⚙️ Параметры» (bot/handlers/admin_params.py)."""

    # The value of the parameter named in the step's data, typed.
    value = State()


class RescueStates(StatesGroup):
    """«🛟 Бот-спасатель» (bot/handlers/admin_rescue.py)."""

    # The token of the rescue bot, typed; the message is deleted first.
    token = State()


class IpChangeStates(StatesGroup):
    """«🌐 Смена IP» (bot/handlers/admin_ipchange.py)."""

    # The new address of the main server, typed, after the TOTP.
    new_ip = State()


class PackagesStates(StatesGroup):
    """«📦 Пакеты» → «🏷 Метки» (bot/handlers/admin_packages.py)."""

    # The name of the package whose label the admin wants to set, typed.
    label_name = State()


class DomainStates(StatesGroup):
    """«🌐 Смена домена» (bot/handlers/admin_domain.py)."""

    # The new domain, typed, after the TOTP.
    new_domain = State()


class GeoStates(StatesGroup):
    """«📦 Geo-файлы»: typed inputs."""

    name = State()
    entries = State()
    look = State()


class MiniAppStates(StatesGroup):
    """«🧩 Мини-апп»: the name of an own domain."""

    name = State()


class RoutingStates(StatesGroup):
    """«🧭 Маршрутизация»: the unsaved changes of a profile are in the FSM data; the other states are
    typed inputs."""

    draft = State()
    name = State()
    entries = State()
    dns = State()
    document = State()
    source = State()
    export = State()


class KeyTemplateStates(StatesGroup):
    """«🧩 Шаблоны»: the typed inputs (the template, its member and placeholder ids are in the FSM data)."""

    name = State()
    description = State()
    document = State()
    member_name = State()
    placeholder = State()
    single_name = State()


class AccessStates(StatesGroup):
    """A date or an amount typed for «⏸ Пауза», «⏳ Срок» and «📊 Лимит трафика» of an admin (of what is in the
    FSM data)."""

    pause = State()
    term = State()
    quota = State()


class SubscriptionInfoStates(StatesGroup):
    """«💬 Поддержка и объявление»: the typed texts."""

    support = State()
    announce = State()


class UserTextStates(StatesGroup):
    """«✏️ Тексты бота»: the typed text (which one and in which language is in the FSM data)."""

    text = State()


class KeyTypeStates(StatesGroup):
    """«🔧 Свои типы ключей»: the typed inputs (which type and which setting is in the FSM data)."""

    new_name = State()
    name = State()
    name_template = State()
    value = State()
    document = State()
    source = State()
