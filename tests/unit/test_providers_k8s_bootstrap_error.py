"""Tests for explaining `k8s bootstrap` failures and not retrying pre-init check failures."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from concierge.config.models import ConciergeConfig, ConfigOverrides, K8sConfig, ProviderConfig
from concierge.providers.k8s import K8s, K8sBootstrapError, bootstrap_error
from concierge.system.command import CommandError

PRE_INIT_PREFIX = (
    "Bootstrap config verification failed: pre-init checks failed for node: "
    "Encountered error(s) while verifying port availability for Kubernetes services: "
)


def _k8s(run: AsyncMock) -> K8s:
    worker = MagicMock()
    worker.run = run
    config = ConciergeConfig(
        providers=ProviderConfig(k8s=K8sConfig(enable=True, bootstrap=True)),
        overrides=ConfigOverrides(),
    )
    return K8s(worker, config)


class TestBootstrapError:
    def test_ports_in_use(self) -> None:
        output = (
            PRE_INIT_PREFIX + "port 2379 (needed by: etcd) is already in use\n"
            "port 2380 (needed by: etcd-peer) is already in use"
        )
        err = bootstrap_error(CommandError("k8s bootstrap", 1, output))

        assert isinstance(err, K8sBootstrapError)
        for want in (
            "2379 (needed by etcd)",
            "2380 (needed by etcd-peer)",
            "ss -lntp",
            "separately installed etcd",
        ):
            assert want in str(err)

    def test_names_the_service_not_the_squatter(self) -> None:
        output = PRE_INIT_PREFIX + "port 6443 (needed by: kube-apiserver) is already in use"
        err = bootstrap_error(CommandError("k8s bootstrap", 1, output))

        assert "6443 (needed by kube-apiserver)" in str(err)
        # The etcd advice would send the reader after something irrelevant on 6443.
        assert "separately installed etcd" not in str(err)

    def test_keeps_the_cause(self) -> None:
        original = CommandError(
            "k8s bootstrap", 1, "port 2379 (needed by: etcd) is already in use"
        )
        err = bootstrap_error(original)

        assert isinstance(err, CommandError)
        assert err.command == original.command
        assert err.returncode == original.returncode
        assert err.output == original.output
        assert str(original) in str(err)

    def test_unrecognised_output(self) -> None:
        original = CommandError("k8s bootstrap", 1, "something else went wrong")
        assert bootstrap_error(original) is original


class TestRunBootstrap:
    async def test_pre_init_failure_is_not_retried(self) -> None:
        output = PRE_INIT_PREFIX + "port 2379 (needed by: etcd) is already in use"
        run = AsyncMock(side_effect=CommandError("k8s bootstrap", 1, output))
        k8s = _k8s(run)

        with pytest.raises(K8sBootstrapError, match="2379 \\(needed by etcd\\)") as exc_info:
            await k8s._run_bootstrap(["bootstrap"])

        assert run.call_count == 1
        assert isinstance(exc_info.value.__cause__, CommandError)

    async def test_pre_init_failure_without_ports_is_not_retried(self) -> None:
        output = "Bootstrap config verification failed: pre-init checks failed for node"
        run = AsyncMock(side_effect=CommandError("k8s bootstrap", 1, output))
        k8s = _k8s(run)

        with pytest.raises(CommandError) as exc_info:
            await k8s._run_bootstrap(["bootstrap"])

        assert not isinstance(exc_info.value, K8sBootstrapError)
        assert exc_info.value.output == output
        assert run.call_count == 1

    async def test_transient_failure_is_retried(self) -> None:
        run = AsyncMock(side_effect=[CommandError("k8s bootstrap", 1, "not ready"), b""])
        k8s = _k8s(run)

        await k8s._run_bootstrap(["bootstrap"])

        assert run.call_count == 2
        cmd = run.call_args.args[0]
        assert cmd.permanent_error == "pre-init checks failed"
