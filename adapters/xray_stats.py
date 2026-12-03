
import json
import logging

from adapters.shell_runner import ShellRunner

logger = logging.getLogger(__name__)

MACHINE_OUTPUT_LIMIT = 1024 * 1024
# How much of a failed statsquery's output goes into the error (and so the log):
# the reason is in the first lines; the rest of a megabyte only bloats bot.log.
_ERROR_OUTPUT_CHARS = 500


class XrayStatsUnavailable(RuntimeError):
    pass


class XrayStatsAdapter:
    def __init__(self, *, shell: ShellRunner, stats_server: str) -> None:
        self.shell = shell
        self.stats_server = stats_server.strip()

    async def query_all(self) -> dict[str, int]:
        """Query the Xray stats API and return all counters as a name-to-value map."""
        if not self.stats_server:
            raise XrayStatsUnavailable("XRAY_STATS_SERVER не задан, Xray stats API не настроен")
        result = await self.shell.run(
            ["xray", "api", "statsquery", f"--server={self.stats_server}"],
            timeout=15,
            max_output_chars=MACHINE_OUTPUT_LIMIT,
        )
        if not result.ok:
            output = (result.stderr or result.stdout).strip()
            if len(output) > _ERROR_OUTPUT_CHARS:
                output = output[:_ERROR_OUTPUT_CHARS] + "…"
            raise XrayStatsUnavailable(f"Xray stats API недоступен: {output}")
        return self.parse_statsquery_output(result.stdout)

    @staticmethod
    def parse_statsquery_output(text: str) -> dict[str, int]:
        """Parse xray statsquery JSON output into a name-to-value counter map."""
        if not text.strip():
            return {}
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise XrayStatsUnavailable("Xray stats API вернул невалидный JSON") from exc
        stats = data.get("stat") if isinstance(data, dict) else None
        if not isinstance(stats, list):
            return {}
        result: dict[str, int] = {}
        for item in stats:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            value = item.get("value")
            if not isinstance(name, str):
                continue
            if value is None:
                # protobuf3 does not serialise zero-valued fields, so a counter that
                # legitimately sits at 0 comes back from `xray api statsquery` with no
                # "value" key at all (item.get -> None). That is the normal steady
                # state of every inbound without traffic, not an anomaly: record 0 and
                # stay quiet. Warning here filled bot.log with thousands of lines.
                result[name] = 0
                continue
            try:
                result[name] = int(value)
            except (TypeError, ValueError):
                logger.warning("Xray stats: нечисловое значение счётчика %r=%r, использую 0", name, value)
                result[name] = 0
        return result
