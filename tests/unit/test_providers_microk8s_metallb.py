"""Unit tests for the MicroK8s MetalLB range, RBAC workaround, and address check."""

import io
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock

import pytest

from concierge.config.models import (
    ConciergeConfig,
    ConfigOverrides,
    LXDConfig,
    MicroK8sConfig,
    ProviderConfig,
)
from concierge.core.plan import Plan
from concierge.providers import microk8s as microk8s_module
from concierge.providers.microk8s import METALLB_CHECK_SERVICE, MicroK8s
from concierge.system.command import Command, CommandError
from concierge.system.dryrun import DryRunWorker

CRD = "customresourcedefinition.apiextensions.k8s.io/configurationstates.metallb.io\n"

Responder = Callable[[Command], bytes]


def _config(
    *, addons: list[str], metallb_ip_range: str = "", override: str = ""
) -> ConciergeConfig:
    return ConciergeConfig(
        providers=ProviderConfig(
            microk8s=MicroK8sConfig(
                enable=True,
                channel="1.36-strict/stable",
                addons=addons,
                metallb_ip_range=metallb_ip_range,
            )
        ),
        overrides=ConfigOverrides(metallb_ip_range=override),
    )


def _worker(responder: Responder | None = None) -> MagicMock:
    """Build a worker that records commands and answers them with responder."""
    worker = MagicMock()
    worker.calls = []

    async def run(cmd: Command) -> bytes:
        worker.calls.append(cmd)
        return responder(cmd) if responder else b""

    worker.run = AsyncMock(side_effect=run)
    worker.username = MagicMock(return_value="ubuntu")
    return worker


def _cluster(
    *,
    crd: bytes = CRD,
    can_i: str = "yes",
    address: bytes = b"10.64.140.43",
    delete_fails_on: int = 0,
) -> Responder:
    """Answer kubectl commands like a MicroK8s cluster with the metallb addon."""
    deletes = 0

    def respond(cmd: Command) -> bytes:
        nonlocal deletes
        args = cmd.args
        if args[:3] == ["kubectl", "get", "crd"]:
            return crd
        if args[:3] == ["kubectl", "auth", "can-i"]:
            if can_i == "yes":
                return b"yes\n"
            raise CommandError(cmd.command_string, 1, f"{can_i}\n")
        if "get" in args and METALLB_CHECK_SERVICE in args:
            return address
        if "logs" in args:
            return b"controller log line\n"
        if "delete" in args:
            deletes += 1
            if deletes == delete_fails_on:
                raise CommandError(cmd.command_string, 1, "boom")
        return b""

    return respond


def _enable_args(worker: MagicMock) -> list[str]:
    return [c.args[1] for c in worker.calls if c.args[:1] == ["enable"]]


def _kubectl_calls(worker: MagicMock, *verbs: str) -> list[list[str]]:
    return [
        c.args
        for c in worker.calls
        if c.args[:1] == ["kubectl"] and all(verb in c.args for verb in verbs)
    ]


@pytest.fixture(autouse=True)
def _fast_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(microk8s_module, "METALLB_CHECK_TIMEOUT", 0.0)
    monkeypatch.setattr(microk8s_module, "METALLB_CHECK_INTERVAL", 0.0)


class TestMetalLBIPRangeValidator:
    @pytest.mark.parametrize(
        ("configured", "override", "addons", "valid"),
        [
            ("", "", [], True),
            ("10.64.140.43-10.64.140.49", "", [], True),
            ("192.168.1.0/28", "", [], True),
            ("10.64.140.43-10.64.140.49,192.168.1.0/28", "", [], True),
            ("fd00::10-fd00::20", "", [], True),
            ("fd00::/120", "", [], True),
            ("10.64.140.43", "", [], False),
            ("10.64.140.49-10.64.140.43", "", [], False),
            ("10.64.140.43-fd00::20", "", [], False),
            ("10.64.140.43-10.64.140.300", "", [], False),
            ("10.64.140.43-10.64.140.49,", "", [], False),
            ("192.168.1.0/255.255.255.0", "", [], False),
            ("auto", "", [], False),
            # The override replaces the configured range.
            ("auto", "10.0.0.1-10.0.0.9", [], True),
            ("10.0.0.1-10.0.0.9", "auto", [], False),
            # A range in the addons list is checked unless the override replaces it.
            ("", "", ["metallb:10.0.0.1-10.0.0.9"], True),
            ("", "", ["metallb:auto"], False),
            ("", "10.0.0.1-10.0.0.9", ["metallb:auto"], True),
            ("", "", ["metallb"], True),
        ],
    )
    async def test_validate(
        self, configured: str, override: str, addons: list[str], valid: bool
    ) -> None:
        config = _config(addons=addons, metallb_ip_range=configured, override=override)
        plan = Plan(config, MagicMock())
        if valid:
            await plan._validate()
        else:
            with pytest.raises(ValueError, match="invalid MetalLB IP range"):
                await plan._validate()

    async def test_ignored_without_microk8s(self) -> None:
        config = ConciergeConfig(
            providers=ProviderConfig(
                lxd=LXDConfig(enable=True),
                microk8s=MicroK8sConfig(metallb_ip_range="auto", addons=["metallb:auto"]),
            ),
        )
        await Plan(config, MagicMock())._validate()


class TestMetalLBIPRange:
    @pytest.mark.parametrize(
        ("configured", "override", "expected"),
        [
            ("", "", ""),
            ("10.0.0.1-10.0.0.9", "", "10.0.0.1-10.0.0.9"),
            ("10.0.0.1-10.0.0.9", "10.1.0.0/28", "10.1.0.0/28"),
        ],
    )
    def test_range(self, configured: str, override: str, expected: str) -> None:
        config = _config(addons=[], metallb_ip_range=configured, override=override)
        assert MicroK8s(_worker(), config).metallb_ip_range == expected

    @pytest.mark.parametrize(
        ("addons", "configured", "override", "expected"),
        [
            (["metallb"], "", "", "metallb:10.64.140.43-10.64.140.49"),
            (["metallb"], "10.0.0.1-10.0.0.9", "", "metallb:10.0.0.1-10.0.0.9"),
            (["metallb:10.2.0.1-10.2.0.9"], "10.0.0.1-10.0.0.9", "", "metallb:10.2.0.1-10.2.0.9"),
            (["metallb:10.2.0.1-10.2.0.9"], "", "10.1.0.0/28", "metallb:10.1.0.0/28"),
            (["metallb"], "10.0.0.1-10.0.0.9", "10.1.0.0/28", "metallb:10.1.0.0/28"),
        ],
    )
    async def test_enable_arg(
        self, addons: list[str], configured: str, override: str, expected: str
    ) -> None:
        worker = _worker(_cluster())
        config = _config(addons=["dns", *addons], metallb_ip_range=configured, override=override)
        await MicroK8s(worker, config)._enable_addons()
        assert _enable_args(worker) == ["dns", expected]


class TestMetalLBWorkaround:
    async def test_no_check_without_metallb(self) -> None:
        worker = _worker(_cluster())
        await MicroK8s(worker, _config(addons=["dns", "rbac"]))._enable_addons()
        assert _kubectl_calls(worker) == []

    async def test_patches_rbac_when_controller_cannot_list(self) -> None:
        worker = _worker(_cluster(can_i="no"))
        await MicroK8s(worker, _config(addons=["rbac", "metallb"]))._enable_addons()

        patches = _kubectl_calls(worker, "patch", "clusterrole")
        assert [p[3] for p in patches] == ["metallb-system:controller", "metallb-system:speaker"]
        assert "configurationstates/status" in patches[0][-1]
        assert len(_kubectl_calls(worker, "rollout", "restart")) == 2
        assert len(_kubectl_calls(worker, "rollout", "status")) == 2
        # The check still runs after the patch.
        assert _kubectl_calls(worker, "create", "service", "loadbalancer")

    async def test_skips_patch_when_controller_can_list(self) -> None:
        worker = _worker(_cluster(can_i="yes"))
        await MicroK8s(worker, _config(addons=["metallb"]))._enable_addons()
        assert _kubectl_calls(worker, "patch") == []
        assert _kubectl_calls(worker, "create", "service", "loadbalancer")

    async def test_skips_patch_without_crd(self) -> None:
        worker = _worker(_cluster(crd=b"", can_i="no"))
        await MicroK8s(worker, _config(addons=["metallb"]))._enable_addons()
        assert _kubectl_calls(worker, "auth") == []
        assert _kubectl_calls(worker, "patch") == []

    async def test_permission_check_fails(self) -> None:
        worker = _worker(_cluster(can_i="error: the server could not be reached"))
        with pytest.raises(RuntimeError, match="MetalLB controller's permissions"):
            await MicroK8s(worker, _config(addons=["metallb"]))._enable_addons()
        assert _kubectl_calls(worker, "patch") == []

    async def test_crd_lookup_fails(self) -> None:
        def respond(cmd: Command) -> bytes:
            if cmd.args[:3] == ["kubectl", "get", "crd"]:
                raise CommandError(cmd.command_string, 1, "connection refused")
            return b""

        worker = _worker(respond)
        with pytest.raises(RuntimeError, match="ConfigurationState CRD"):
            await MicroK8s(worker, _config(addons=["metallb"]))._enable_addons()

    async def test_check_deletes_service_before_and_after(self) -> None:
        worker = _worker(_cluster())
        await MicroK8s(worker, _config(addons=["metallb"]))._enable_addons()

        service_calls = [
            c.args[3]
            for c in worker.calls
            if METALLB_CHECK_SERVICE in c.args and "get" not in c.args
        ]
        assert service_calls == ["delete", "create", "delete"]

    async def test_check_times_out(self) -> None:
        worker = _worker(_cluster(address=b""))
        with pytest.raises(RuntimeError, match="did not assign an address") as exc_info:
            await MicroK8s(worker, _config(addons=["metallb"]))._enable_addons()
        assert "controller log line" in str(exc_info.value)
        # The Service is still cleaned up.
        assert len(_kubectl_calls(worker, "delete", METALLB_CHECK_SERVICE)) == 2

    async def test_check_reports_failed_cleanup(self) -> None:
        worker = _worker(_cluster(delete_fails_on=2))
        with pytest.raises(RuntimeError, match="failed to delete the MetalLB check Service"):
            await MicroK8s(worker, _config(addons=["metallb"]))._enable_addons()

    async def test_dry_run_does_not_patch_or_wait(self) -> None:
        real = _worker(_cluster(can_i="no", address=b""))
        out = io.StringIO()
        microk8s = MicroK8s(DryRunWorker(real, out=out), _config(addons=["metallb"]))

        await microk8s._enable_addons()

        # Only read-only commands reach the real system, and none were needed.
        assert real.calls == []
        printed = out.getvalue()
        assert "patch" not in printed
        assert "create service loadbalancer" in printed
