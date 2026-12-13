"""Unit tests for creating the Juju client SSH key before parallel bootstraps."""

import io
from unittest.mock import AsyncMock, MagicMock

import pytest

from concierge.config.models import ConciergeConfig
from concierge.juju.handler import JujuHandler
from concierge.system.command import Command, CommandError
from concierge.system.dryrun import DryRunWorker


def _provider(name: str, bootstrap: bool = True) -> MagicMock:
    provider = MagicMock()
    provider.name.return_value = name
    provider.cloud_name.return_value = name
    provider.controller_name.return_value = f"concierge-{name}"
    provider.bootstrap.return_value = bootstrap
    provider.group_name.return_value = ""
    provider.model_defaults.return_value = {}
    provider.bootstrap_constraints.return_value = {}
    return provider


def _system(fail_version: bool = False) -> MagicMock:
    system = MagicMock()
    system.username.return_value = "ubuntu"
    system.calls = []

    async def run(cmd: Command) -> bytes:
        system.calls.append(cmd)
        if cmd.args[0] == "version" and fail_version:
            raise CommandError("juju version", 1, "boom")
        if cmd.args[0] == "show-controller":
            name = cmd.args[1]
            if "--format" not in cmd.args:
                raise CommandError("juju", 1, f"ERROR controller {name} not found")
            return b'{"%s": {"details": {"cloud": "x", "uuid": "u"}}}' % name.encode()
        return b""

    system.run = AsyncMock(side_effect=run)
    return system


def _juju_calls(system: MagicMock) -> list[list[str]]:
    return [c.args for c in system.calls if c.executable == "juju"]


class TestCreateClientSSHKey:
    async def test_runs_once_before_any_other_juju_command(self) -> None:
        system = _system()
        handler = JujuHandler(
            system, ConciergeConfig(), [_provider("localhost"), _provider("k8s")]
        )

        await handler._bootstrap()

        calls = _juju_calls(system)
        assert calls[0] == ["version"]
        assert calls.count(["version"]) == 1
        assert sum(1 for c in calls if c[0] == "bootstrap") == 2
        version = system.calls[0]
        assert version.user == "ubuntu"
        assert version.read_only

    async def test_skipped_when_no_provider_bootstraps(self) -> None:
        system = _system()
        handler = JujuHandler(system, ConciergeConfig(), [_provider("lxd", bootstrap=False)])

        await handler._bootstrap()

        assert _juju_calls(system) == []

    async def test_failure_stops_bootstrap(self) -> None:
        system = _system(fail_version=True)
        handler = JujuHandler(system, ConciergeConfig(), [_provider("localhost")])

        with pytest.raises(RuntimeError, match="create the client SSH key"):
            await handler._bootstrap()

        assert _juju_calls(system) == [["version"]]

    async def test_dry_run_tolerates_missing_juju(self) -> None:
        real = _system(fail_version=True)
        out = io.StringIO()
        config = ConciergeConfig()
        config.dry_run = True
        handler = JujuHandler(DryRunWorker(real, out), config, [_provider("localhost")])

        await handler._bootstrap()

        assert _juju_calls(real)[0] == ["version"]
        assert "juju show-controller concierge-localhost" in out.getvalue()
