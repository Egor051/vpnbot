"""The texts the bot said to its users before they became the owner's own (docs/user-texts.md), word for word.

Up to schema 57 they stood in the i18n catalogues, for every bot alike: the rules of one owner, their support
contact, their promises. The migration to schema 58 (``Database._migrate_v58``) writes them into ``user_texts``
of a bot that already has users, so its people go on reading exactly what they read before. A new bot starts
with the neutral placeholders of the catalogues instead.

**This file stays for good, and nobody but the migration imports it.** A backup of schema 57 or older may be
restored years from now, and a bot may be updated over many versions at once: both go through that migration,
and without the file they would lose the owner's words. For the same reason nothing here is ever corrected or
translated anew — it is what was said, not what should be said. The texts are changed in the bot, in
«✏️ Тексты бота».

The form is the one of services/template_text.py: ``**bold**`` instead of a tag, ``{name}`` for a value.
"""

from __future__ import annotations

# {the slot of services/user_texts.py: {the language: the text}}
LEGACY_USER_TEXTS: dict[str, dict[str, str]] = {
    "menu_greeting": {
        "ru": "Доброго времени суток, {name}!",
        "en": "Hello, {name}!",
    },
    "usage_rules": {
        "ru": (
            "ПРАВИЛА ПОЛЬЗОВАНИЯ:\n"
            "🚫🚫🚫 СТРОГО ЗАПРЕЩЕНО СКАЧИВАТЬ И ИСПОЛЬЗОВАТЬ МЕССЕНДЖЕР МАКС НА ТОМ ЖЕ УСТРОЙСТВЕ ГДЕ "
            "ИСПОЛЬЗУЕТСЯ VPN\n"
            "🚫🚫🚫 СТРОГО ЗАПРЕЩЕНО СКАЧИВАТЬ КОНТЕНТ С ТОРРЕНТОВ ЧЕРЕЗ VPN"
        ),
        "en": (
            "USAGE RULES:\n"
            "🚫🚫🚫 STRICTLY PROHIBITED: downloading or using the MAX messenger on the same device where VPN is "
            "used\n"
            "🚫🚫🚫 STRICTLY PROHIBITED: downloading torrent content through VPN"
        ),
    },
    "server_restart_warning": {
        "ru": (
            "**⚠️ Сервер перезагружается {when}. Перезагрузка занимает несколько десятков секунд, в это "
            "время соединение может кратковременно прерваться.**"
        ),
        "en": (
            "**⚠️ The server restarts {when}. The restart takes a few tens of seconds; your connection may "
            "briefly drop during this time.**"
        ),
    },
    "menu_footer": {
        "ru": (
            "✅ Все системы работают в штатном режиме.\n\n"
            "Выберите действие."
        ),
        "en": (
            "✅ All systems operational.\n\n"
            "Choose an action."
        ),
    },
    "one_key_one_device": {
        "ru": "**⚠️ 1 КЛЮЧ ➜ 1 УСТРОЙСТВО**",
        "en": "**⚠️ 1 KEY ➜ 1 DEVICE**",
    },
    "note_create_warning": {
        "ru": "**Рекомендуем не оставлять поле пустым, чтобы не запутаться в ключах.**",
        "en": "**We recommend filling in this field to avoid confusing your keys.**",
    },
    "choose_relay_route": {
        "ru": (
            "**Как подключаться?**\n\n"
            "**Напрямую** — ключ подключается к серверу сам. Обычный вариант.\n\n"
            "**Через relay** — ключ подключается через промежуточный сервер. Выбирайте, если напрямую не "
            "работает или работает плохо."
        ),
        "en": (
            "**How should the key connect?**\n\n"
            "**Direct** — the key connects to the server itself. The usual choice.\n\n"
            "**Via relay** — the key connects through an intermediate server. Pick it if the direct "
            "connection does not work or works poorly."
        ),
    },
    "xhttp_profile_base_desc": {
        "ru": "Универсальный режим. Лучший баланс скорости и стабильности, подходит большинству.",
        "en": "Universal mode. The best balance of speed and stability, suitable for most users.",
    },
    "xhttp_profile_multi_desc": {
        "ru": (
            "Нужен, если связь со временем замедляется или рвётся. Автоматически ротирует фоновые сессии, не "
            "разрывая VPN. Скорость ниже базовой.\n"
            "(Не путайте с закрытием приложения системой из-за экономии батареи)."
        ),
        "en": (
            "Use it if the connection slows down or drops over time. Rotates background sessions "
            "automatically without tearing down the VPN. Slower than Basic.\n"
            "(Not to be confused with the system killing the app to save battery)."
        ),
    },
    "xhttp_profile_antisib_desc": {
        "ru": (
            "Режим \"последней надежды\". Помогает, если VPN сбрасывается в самую первую секунду подключения. "
            "Включайте только если другие пресеты не работают — это самый медленный режим."
        ),
        "en": (
            "The \"last resort\" mode. Helps when the VPN is dropped in the very first second of the "
            "connection. Turn it on only if no other preset works — it is the slowest mode."
        ),
    },
    "xray_config_hint": {
        "ru": "Добавьте ссылку в клиент с поддержкой VLESS/REALITY.",
        "en": "Add the link to a VLESS/REALITY-compatible client.",
    },
    "awg_config_hint": {
        "ru": "Добавьте ссылку в клиент AmneziaVPN или используйте файл конфигурации.",
        "en": "Add the link to an AmneziaVPN client or use the configuration file.",
    },
    "hy2_config_hint": {
        "ru": "Добавьте ссылку в клиент с поддержкой Hysteria2 (например, NekoBox или Hiddify).",
        "en": "Add the link to a Hysteria2-capable client (e.g. NekoBox or Hiddify).",
    },
    "bundle_config_hint": {
        "ru": (
            "Добавьте ссылку в клиент как подписку (NekoBox, Hiddify, v2rayNG и т. п.) — клиент сам подтянет "
            "все протоколы и будет обновлять их."
        ),
        "en": (
            "Add the link to your client as a subscription (NekoBox, Hiddify, v2rayNG, …) — the client pulls "
            "in every protocol and keeps them updated."
        ),
    },
    "bundle_config_secret_warning": {
        "ru": "🔒 Ссылка — это ключ доступа. Не пересылайте её никому.",
        "en": "🔒 This link is an access credential. Do not forward it to anyone.",
    },
    "bundle_marks_legend": {
        "ru": (
            "⚠️ **Кружок в конце названия ключа — его средние скорость и отклик:** 🟢 лучше всего, дальше 🟡, "
            "🟠 и 🔴 — хуже. Пробуйте включать ключи именно в этом порядке."
        ),
        "en": (
            "⚠️ **The circle at the end of a key's name is its average speed and latency:** 🟢 is the best, "
            "then 🟡, 🟠 and 🔴 get worse. Try switching the keys on in exactly that order."
        ),
    },
    "rt_key_text": {
        "ru": (
            "📋 **Правила маршрутизации**\n\n"
            "С ними российские и другие выбранные сайты открываются напрямую, а остальное идёт через VPN. ⚠️ "
            "Сайты, которые открываются напрямую, видят ваш настоящий IP.\n\n"
            "В каком приложении у вас ключ?"
        ),
        "en": (
            "📋 **Routing rules**\n\n"
            "With them Russian and other chosen sites open direct, and the rest goes through the VPN. ⚠️ The "
            "sites that open direct see your real IP.\n\n"
            "Which app is your key in?"
        ),
    },
    "blocked_no_request": {
        "ru": "Повторная заявка пока не создана. Дождитесь решения администратора.",
        "en": "A new request has not been created yet. Wait for the admin's decision.",
    },
    "blocked_request_created": {
        "ru": "Повторная заявка на доступ создана. Дождитесь решения администратора.",
        "en": "Your new access request has been submitted. Wait for the admin's decision.",
    },
    "blocked_request_pending": {
        "ru": "Ваша повторная заявка уже ожидает решения администратора.",
        "en": "Your new request is already pending admin review.",
    },
    "request_already_processed": {
        "ru": "Заявка уже обработана. Дождитесь решения администратора.",
        "en": "Request already processed. Wait for the admin's decision.",
    },
    "request_created": {
        "ru": "Заявка на доступ создана. Дождитесь решения администратора.",
        "en": "Access request submitted. Wait for the admin's decision.",
    },
    "request_pending": {
        "ru": "Ваша заявка уже ожидает решения администратора.",
        "en": "Your request is already pending admin review.",
    },
    "request_cooldown": {
        "ru": "Новую заявку на доступ можно будет отправить через {hours} ч {minutes} мин.",
        "en": "You can send a new access request in {hours} h {minutes} min.",
    },
    "trial_offer": {
        "ru": "Вы можете запросить пробный доступ на 7 дней. Администратор рассмотрит вашу заявку.",
        "en": "You can request a 7-day trial access. An admin will review your request.",
    },
    "trial_request_submitted": {
        "ru": "Заявка на пробный доступ отправлена. Ожидайте решения администратора.",
        "en": "Trial access request submitted. Waiting for admin's decision.",
    },
    "trial_request_rejected_notify": {
        "ru": "К сожалению, ваша заявка на пробный доступ была отклонена.",
        "en": "Unfortunately, your trial access request was rejected.",
    },
    "notify_approved": {
        "ru": "Ваша заявка одобрена. Отправьте /start, чтобы открыть меню.",
        "en": "Your request has been approved. Send /start to open the menu.",
    },
    "notify_rejected": {
        "ru": "Ваша заявка отклонена.",
        "en": "Your request has been rejected.",
    },
    "notify_user_blocked": {
        "ru": "Ваш доступ был заблокирован администратором.",
        "en": "Your access has been blocked by the admin.",
    },
    "blocked_message": {
        "ru": "🚫 Доступ к боту заблокирован. Напишите /start для повторной заявки.",
        "en": "🚫 Bot access is blocked. Send /start to request access again.",
    },
    "blocked_callback": {
        "ru": "🚫 Доступ заблокирован. Напишите /start для повторной заявки.",
        "en": "🚫 Access blocked. Send /start to request access again.",
    },
    "key_expiry_reminder": {
        "ru": "Срок действия {type}-ключа #{id} истекает через {days} {noun}.",
        "en": "Your {type} key #{id} expires in {days} {noun}.",
    },
    "key_expired_revoked": {
        "ru": "Срок действия {type}-ключа #{id} истёк — доступ автоматически отозван.",
        "en": "Your {type} key #{id} has expired — access was automatically revoked.",
    },
    "maintenance_default_banner": {
        "ru": (
            "🛠 Идут технические работы на боте. Бот временно недоступен. Ваш VPN при этом продолжает "
            "работать в штатном режиме — подключение и все сервера доступны как обычно.\n\n"
            "Пожалуйста, попробуйте обратиться к боту позже."
        ),
        "en": (
            "🛠 Maintenance is in progress on the bot. The bot is temporarily unavailable. Your VPN keeps "
            "working as usual — connections and all servers remain fully available.\n\n"
            "Please try reaching the bot again later."
        ),
    },
    "maintenance_default_alert": {
        "ru": (
            "🛠 Идут технические работы на боте. Бот временно недоступен, ваш VPN работает как обычно. "
            "Попробуйте позже."
        ),
        "en": (
            "🛠 Maintenance is in progress on the bot. The bot is temporarily unavailable; your VPN keeps "
            "working as usual. Please try again later."
        ),
    },
    "maintenance_broadcast_on": {
        "ru": (
            "🛠 Уважаемые пользователи!\n\n"
            "{banner}"
        ),
        "en": (
            "🛠 Dear users!\n\n"
            "{banner}"
        ),
    },
    "maintenance_broadcast_off": {
        "ru": "✅ Технические работы завершены. Бот снова доступен. Спасибо за ожидание!",
        "en": "✅ Maintenance is finished. The bot is available again. Thanks for waiting!",
    },
    "faq_connect_apps_awg": {
        "ru": "для AWG — официальный клиент AmneziaVPN",
        "en": "for AWG — the official AmneziaVPN client",
    },
    "faq_connect_apps_links": {
        "ru": "для {protocols} — v2RayTun или Happ (или аналоги, например v2RayNG, NekoBox)",
        "en": "for {protocols} — v2RayTun or Happ (or alternatives such as v2RayNG or NekoBox)",
    },
    "faq_trouble_hy2": {
        "ru": "**Hysteria2:** убедитесь, что ваш клиент поддерживает Hysteria2 (например, NekoBox или Hiddify).",
        "en": "**Hysteria2:** make sure your client supports Hysteria2 (e.g. NekoBox or Hiddify).",
    },
    "faq_device": {
        "ru": (
            "Да: 1 ключ ➜ 1 устройство. Один ключ рассчитан строго на одно устройство. При использовании "
            "одного и того же ключа на нескольких устройствах проблемы возникнут гарантированно: подключение "
            "будет работать нестабильно (устройства разрывают соединение друг у друга), а статистика и "
            "управление доступом будут путаться. Для каждого устройства создавайте отдельный ключ.\n\n"
            "А вот обратное — это нормально: на одном устройстве может быть установлено сразу несколько "
            "ключей (например, для разных протоколов или как запасной вариант), и включать можно любой из "
            "них."
        ),
        "en": (
            "Yes: 1 key ➜ 1 device. One key is meant strictly for one device. Using the same key on multiple "
            "devices will inevitably cause problems: connections become unstable (devices keep dropping each "
            "other), and statistics and access management get mixed up. Create a separate key for each "
            "device.\n\n"
            "The reverse, however, is fine: one device can have several keys installed at once (for example, "
            "for different protocols, or as a backup), and you can enable whichever one you like."
        ),
    },
    "btn_faq_device": {
        "ru": "1 ключ ➜ 1 устройство?",
        "en": "1 key ➜ 1 device?",
    },
    "faq_security_logs": {
        "ru": (
            "**Не ведём логи вашей активности.** Мы не записываем, какие сайты вы открываете, и не храним "
            "содержимое трафика — туннель для нас прозрачен."
        ),
        "en": (
            "**We don't log your activity.** We don't record which sites you open, and we don't store the "
            "contents of your traffic — the tunnel is opaque to us."
        ),
    },
    "faq_security_notes": {
        "ru": (
            "**Заметки к ключам видите только вы** — они нужны лишь чтобы отличать устройства, и никому не "
            "показываются."
        ),
        "en": (
            "**Only you can see your key notes** — they just help you tell devices apart and are not shown "
            "to anyone."
        ),
    },
    "faq_support_contact": {
        "ru": "Техподдержка: @ktotakmoje",
        "en": "Support: @ktotakmoje",
    },
    "faq_support_reply": {
        "ru": "Обычно отвечаем в течение дня.",
        "en": "We usually reply within a day.",
    },
}
