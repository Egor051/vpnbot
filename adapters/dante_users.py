
import logging
import re
from pathlib import Path

from adapters.errors import DanteUserError, DanteUserNotFoundError
from adapters.privileged_helpers import PrivilegedHelperRunner
from adapters.shell_runner import ShellRunner

_LOGIN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")

logger = logging.getLogger(__name__)


class DanteUserAdapter:
    def __init__(
        self,
        *,
        shell: ShellRunner,
        login_prefix: str,
        system_user_shell: str,
        helper_runner: PrivilegedHelperRunner | None = None,
        helper_path: Path | None = None,
    ) -> None:
        self.shell = shell
        self.login_prefix = login_prefix
        self.system_user_shell = system_user_shell
        self.helper_runner = helper_runner
        self.helper_path = helper_path or Path("/usr/local/sbin/vpn-bot-socks5-user")

    async def exists(self, login: str) -> bool:
        """Return whether the managed SOCKS5 Linux user exists."""
        self._ensure_managed_login(login)
        if self.helper_runner is not None:
            result = await self.helper_runner.run(self.helper_path, ["exists", login], timeout=10)
            if result.returncode == 0:
                return True
            if result.returncode == 2:
                return False
            raise DanteUserError(f"Не удалось проверить SOCKS5 Linux user через helper: rc={result.returncode}")
        result = await self.shell.run(["getent", "passwd", login], timeout=5, max_output_chars=512)
        if result.returncode == 0:
            return True
        if result.returncode == 2:
            return False
        raise DanteUserError(f"Не удалось проверить SOCKS5 Linux user: rc={result.returncode}")

    async def create_user(self, login: str, password: str) -> None:
        """Create a managed SOCKS5 Linux user and set its password."""
        self._ensure_managed_login(login)
        self._ensure_safe_password(password)
        if await self.exists(login):
            raise DanteUserError("SOCKS5 Linux user уже существует")
        if self.helper_runner is not None:
            created = await self.helper_runner.run(self.helper_path, ["create", login], timeout=20)
            if not created.ok:
                raise DanteUserError(f"Не удалось создать SOCKS5 Linux user через helper: rc={created.returncode}")
            password_set = await self.helper_runner.run(
                self.helper_path,
                ["set-password", login],
                input_text=f"{password}\n",
                timeout=20,
                sensitive_values=(password,),
            )
            if not password_set.ok:
                await self._discard_half_created(login)
                raise DanteUserError(
                    f"Не удалось установить пароль SOCKS5 Linux user через helper: rc={password_set.returncode}"
                )
            return
        created = await self.shell.run(
            ["useradd", "-r", "-s", self.system_user_shell, login],
            timeout=15,
            max_output_chars=1024,
        )
        if not created.ok:
            raise DanteUserError(f"Не удалось создать SOCKS5 Linux user: rc={created.returncode}")
        password_set = await self.shell.run(
            ["chpasswd"],
            input_text=f"{login}:{password}\n",
            timeout=15,
            sensitive_values=(password,),
            max_output_chars=1024,
        )
        if not password_set.ok:
            await self._discard_half_created(login)
            raise DanteUserError(f"Не удалось установить пароль SOCKS5 Linux user: rc={password_set.returncode}")

    async def _discard_half_created(self, login: str) -> None:
        """Remove a user created a moment ago whose password could not be set.

        The create failed as a whole: a Linux user left behind would outlive its
        APPLY_FAILED row, and the startup reconcile used to read it as an applied
        access. Best-effort — the reconcile removes what this could not.
        """
        try:
            await self.delete_user(login)
        except Exception:
            logger.warning(
                "SOCKS5 Linux user %s stays after a failed password set; the startup reconcile removes it",
                login,
                exc_info=True,
            )

    async def set_password(self, login: str, password: str) -> None:
        """A new password for an EXISTING managed SOCKS5 Linux user («🚨 Компрометация»): the
        same stdin path as :meth:`create_user` — the password never reaches an argv."""
        self._ensure_managed_login(login)
        self._ensure_safe_password(password)
        if not await self.exists(login):
            raise DanteUserNotFoundError("SOCKS5 Linux user не найден")
        if self.helper_runner is not None:
            result = await self.helper_runner.run(
                self.helper_path, ["set-password", login], input_text=f"{password}\n", timeout=20,
                sensitive_values=(password,),
            )
            if not result.ok:
                raise DanteUserError(f"Не удалось сменить пароль SOCKS5 Linux user через helper: rc={result.returncode}")
            return
        result = await self.shell.run(
            ["chpasswd"], input_text=f"{login}:{password}\n", timeout=15, sensitive_values=(password,),
            max_output_chars=1024,
        )
        if not result.ok:
            raise DanteUserError(f"Не удалось сменить пароль SOCKS5 Linux user: rc={result.returncode}")

    async def lock_user(self, login: str) -> None:
        """Lock the password of the managed SOCKS5 Linux user."""
        self._ensure_managed_login(login)
        if not await self.exists(login):
            raise DanteUserNotFoundError("SOCKS5 Linux user не найден")
        if self.helper_runner is not None:
            result = await self.helper_runner.run(self.helper_path, ["lock", login], timeout=20)
            if not result.ok:
                raise DanteUserError(f"Не удалось заблокировать SOCKS5 Linux user через helper: rc={result.returncode}")
            return
        result = await self.shell.run(["passwd", "-l", login], timeout=15, max_output_chars=1024)
        if not result.ok:
            raise DanteUserError(f"Не удалось заблокировать SOCKS5 Linux user: rc={result.returncode}")

    async def delete_user(self, login: str) -> None:
        """Delete the managed SOCKS5 Linux user if it exists."""
        self._ensure_managed_login(login)
        if not await self.exists(login):
            return
        if self.helper_runner is not None:
            result = await self.helper_runner.run(self.helper_path, ["delete", login], timeout=20)
            if not result.ok:
                raise DanteUserError(f"Не удалось удалить SOCKS5 Linux user через helper: rc={result.returncode}")
            return
        result = await self.shell.run(["userdel", login], timeout=15, max_output_chars=1024)
        if not result.ok:
            raise DanteUserError(f"Не удалось удалить SOCKS5 Linux user: rc={result.returncode}")

    def _ensure_managed_login(self, login: str) -> None:
        if not login.startswith(self.login_prefix):
            raise DanteUserError("SOCKS5 Linux user не принадлежит bot-managed prefix")
        if _LOGIN_RE.fullmatch(login) is None:
            raise DanteUserError("Некорректный SOCKS5 Linux login")

    def _ensure_safe_password(self, password: str) -> None:
        # chpasswd consumes "login:password" lines; a newline/CR/NUL/colon would inject an
        # extra record (e.g. set root's password) on the direct path. The privileged helper
        # enforces this too, but the adapter must not depend on caller discipline.
        if not password:
            raise DanteUserError("SOCKS5 password пустой")
        if any(ch in password for ch in ("\n", "\r", "\x00", ":")):
            raise DanteUserError("SOCKS5 password содержит недопустимые символы")
