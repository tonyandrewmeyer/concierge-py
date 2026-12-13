"""Unit tests for the DebHandler."""

import io
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from concierge.packages.deb_handler import DebHandler
from concierge.system.command import Command, CommandError
from concierge.system.dryrun import DryRunWorker

VERSION_QUERY = ["--show", "--showformat=${Version}\\n"]

APT_ENV_PREFIX = "DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a"


def _make_handler(
    packages: list[str], version_output: bytes = b"1.0-1\n", version_error: bool = False
) -> tuple[DebHandler, MagicMock]:
    async def run(cmd: Command) -> bytes:
        if cmd.executable == "dpkg-query":
            if version_error:
                raise CommandError(cmd.command_string, 1, "dpkg-query: no packages found")
            return version_output
        return b""

    worker = MagicMock()
    worker.run = AsyncMock(side_effect=run)
    return DebHandler(worker, packages), worker


def _commands(worker: MagicMock) -> list[Command]:
    return [call.args[0] for call in worker.run.await_args_list]


class TestDebHandlerCommands:
    """Tests that DebHandler emits non-interactive apt-get commands.

    All apt-get invocations must carry the non-interactive environment
    (`DEBIAN_FRONTEND` and `NEEDRESTART_MODE`), and installs must additionally
    keep dpkg from prompting on conffile conflicts. Without these, a real
    `concierge prepare` run has been observed to hang forever on the
    needrestart "which services should be restarted?" post-invoke dialog.
    """

    @pytest.mark.asyncio
    async def test_prepare_runs_update_then_install_non_interactively(self) -> None:
        handler, worker = _make_handler(["cowsay", "python3-venv"])

        await handler.prepare()

        commands = _commands(worker)
        assert [c.executable for c in commands] == [
            "apt-get",
            "apt-get",
            "dpkg-query",
            "apt-get",
            "dpkg-query",
        ]
        assert [c.args for c in commands if c.executable == "dpkg-query"] == [
            [*VERSION_QUERY, "cowsay"],
            [*VERSION_QUERY, "python3-venv"],
        ]
        assert all(c.read_only for c in commands if c.executable == "dpkg-query")
        commands = [c for c in commands if c.executable == "apt-get"]
        assert [c.args for c in commands] == [
            ["-y", "update"],
            [
                "-y",
                "install",
                "-o",
                "Dpkg::Options::=--force-confdef",
                "-o",
                "Dpkg::Options::=--force-confold",
                "cowsay",
            ],
            [
                "-y",
                "install",
                "-o",
                "Dpkg::Options::=--force-confdef",
                "-o",
                "Dpkg::Options::=--force-confold",
                "python3-venv",
            ],
        ]
        for c in commands:
            assert c.env == ["DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_MODE=a"]
            assert c.command_string.startswith(APT_ENV_PREFIX + " ")

    @pytest.mark.asyncio
    async def test_restore_runs_remove_then_autoremove_non_interactively(self) -> None:
        handler, worker = _make_handler(["cowsay", "python3-venv"])

        await handler.restore()

        commands = _commands(worker)
        assert [c.executable for c in commands] == ["apt-get", "apt-get", "apt-get"]
        assert [c.args for c in commands] == [
            ["-y", "remove", "cowsay"],
            ["-y", "remove", "python3-venv"],
            ["-y", "autoremove"],
        ]
        for c in commands:
            assert c.env == ["DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_MODE=a"]
            assert c.command_string.startswith(APT_ENV_PREFIX + " ")

    @pytest.mark.asyncio
    async def test_prepare_with_no_packages_is_a_no_op(self) -> None:
        handler, worker = _make_handler([])

        await handler.prepare()

        worker.run.assert_not_awaited()


class TestDebHandlerLogsVersion:
    """Tests that the installed apt package version is logged when it can be found."""

    @pytest.mark.asyncio
    async def test_logs_installed_version(self, caplog: pytest.LogCaptureFixture) -> None:
        handler, _ = _make_handler(["cowsay"], version_output=b"3.03+dfsg2-8\n")

        with caplog.at_level(logging.INFO):
            await handler.prepare()

        assert "Installed apt package [package=cowsay version=3.03+dfsg2-8]" in caplog.text

    @pytest.mark.asyncio
    async def test_logs_without_version_when_lookup_fails(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        handler, _ = _make_handler(["cowsay"], version_error=True)

        with caplog.at_level(logging.INFO):
            await handler.prepare()

        assert "Installed apt package [package=cowsay]" in caplog.text
        assert "version=" not in caplog.text

    @pytest.mark.parametrize(
        "output",
        [
            b"",
            b"dpkg-query: warning: something odd\n3.03+dfsg2-8\n",
            b"3.03+dfsg2-8 3.03+dfsg2-9",
            b"2.39-0ubuntu8\n2.39-0ubuntu8\n",
        ],
        ids=["empty", "stderr mixed in", "several versions", "several lines"],
    )
    @pytest.mark.asyncio
    async def test_logs_without_version_on_unexpected_output(
        self, output: bytes, caplog: pytest.LogCaptureFixture
    ) -> None:
        handler, _ = _make_handler(["cowsay"], version_output=output)

        with caplog.at_level(logging.INFO):
            await handler.prepare()

        assert "Installed apt package [package=cowsay]" in caplog.text
        assert "version=" not in caplog.text

    @pytest.mark.asyncio
    async def test_skips_lookup_when_info_is_off(self, caplog: pytest.LogCaptureFixture) -> None:
        handler, worker = _make_handler(["cowsay"])

        with caplog.at_level(logging.WARNING, logger="concierge.packages.deb_handler"):
            await handler.prepare()

        assert "dpkg-query" not in [c.executable for c in _commands(worker)]

    @pytest.mark.asyncio
    async def test_skips_lookup_in_dry_run(self, caplog: pytest.LogCaptureFixture) -> None:
        _, real = _make_handler([])
        handler = DebHandler(DryRunWorker(real, io.StringIO()), ["cowsay"])

        with caplog.at_level(logging.INFO):
            await handler.prepare()

        real.run.assert_not_awaited()
        assert "Installed apt package [package=cowsay]" in caplog.text
