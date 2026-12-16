"""The size limit of the subscription endpoint's ``hosts.json`` (audit Z10 → Z06).

The endpoint writes the file (``subscription_server/hosts.py``) and the bot reads it
(``services/domain_change.read_sub_hosts``). Both use this one constant: the writer never
writes more, so the reader never sees a file it must cut into invalid JSON.
"""

from __future__ import annotations

HOSTS_FILE_MAX_BYTES = 4 * 1024 * 1024
