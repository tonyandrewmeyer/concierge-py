"""Unit tests for choosing and checking the K8s pod and service CIDRs."""

import ipaddress
import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from concierge.config.models import ConciergeConfig, K8sConfig, LXDConfig, ProviderConfig
from concierge.core.plan import Plan
from concierge.providers.k8s import K8S_BOOTSTRAP_CONFIG_PATH, K8s, build_k8s_bootstrap_config
from concierge.providers.k8s_cidrs import (
    check_service_cidr_family,
    cluster_cidrs,
    parse_host_address,
    parse_ip_routes,
    validate_k8s_cidrs,
)
from concierge.system.command import Command, CommandError

IP_ROUTE = ["-json", "-4", "route", "show", "table", "all"]
IP_ADDRESS = ["-json", "address", "show"]

IPV4_HOST_ADDRESSES = json.dumps(
    [
        {"ifname": "lo", "addr_info": [{"local": "127.0.0.1"}, {"local": "::1"}]},
        {"ifname": "eth1", "addr_info": []},
        {"ifname": "eth0", "addr_info": [{"local": "10.0.0.5"}, {"local": "2001:db8::5"}]},
    ]
).encode()
IPV6_HOST_ADDRESSES = json.dumps(
    [
        {"ifname": "lo", "addr_info": [{"local": "127.0.0.1"}, {"local": "::1"}]},
        {"ifname": "eth0", "addr_info": [{"local": "fe80::5"}, {"local": "2001:db8::5"}]},
    ]
).encode()


def _routes_json(*dsts: str) -> bytes:
    return json.dumps([{"dst": dst, "dev": "eth0", "flags": []} for dst in dsts]).encode()


def _networks(*cidrs: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return [ipaddress.ip_network(c) for c in cidrs]


class TestParseIPRoutes:
    def test_parses_destinations_and_skips_broad_routes(self) -> None:
        output = json.dumps(
            [
                {"dst": "default", "gateway": "10.1.0.1", "dev": "eth0"},
                {"dst": "100.100.100.100", "dev": "tailscale0", "table": "52"},
                {"dst": "10.1.0.0/16", "dev": "eth0", "scope": "link"},
                {"type": "local", "dst": "10.1.0.4", "dev": "eth0", "table": "local"},
                {"dst": "0.0.0.0/1", "dev": "wg0"},
                {"dst": "10.205.224.7/24", "dev": "lxdbr0"},
            ]
        ).encode()

        assert [str(r) for r in parse_ip_routes(output)] == [
            "100.100.100.100/32",
            "10.1.0.0/16",
            "10.1.0.4/32",
            "10.205.224.0/24",
        ]

    def test_empty_output(self) -> None:
        assert parse_ip_routes(b"  \n") == []

    def test_invalid_output(self) -> None:
        with pytest.raises(ValueError, match="failed to parse routes"):
            parse_ip_routes(b"not json")


class TestClusterCIDRs:
    @pytest.mark.parametrize(
        ("routes", "pod_cidr", "service_cidr", "want_pod", "want_service", "want_log"),
        [
            pytest.param(
                ["192.168.1.0/24", "10.205.224.0/24"], "", "", "", "", "", id="no overlap"
            ),
            pytest.param(
                ["10.1.0.0/16", "10.1.0.4/32"],
                "",
                "",
                "10.100.0.0/16",
                "",
                "The default K8s pod-cidr overlaps a network the host is on",
                id="GitHub-hosted runner network moves the pod range",
            ),
            pytest.param(
                ["10.1.42.0/24"], "", "", "10.100.0.0/16", "", "", id="smaller overlap moves"
            ),
            pytest.param(
                ["10.0.0.0/9"], "", "", "10.200.0.0/16", "", "", id="skips overlapping candidates"
            ),
            pytest.param(
                ["10.152.0.0/16"], "", "", "", "10.202.0.0/24", "", id="service range moves"
            ),
            pytest.param(
                ["10.0.0.0/8", "172.16.0.0/12"],
                "",
                "",
                "",
                "",
                "so do all the alternatives concierge tries",
                id="all candidates overlapping falls back to the default",
            ),
            pytest.param(
                ["10.100.0.0/16"],
                "10.100.0.0/16",
                "10.152.185.0/24",
                "10.100.0.0/16",
                "10.152.185.0/24",
                "The configured K8s pod-cidr overlaps a network the host is on",
                id="configured values are kept even when they overlap",
            ),
            pytest.param(
                ["10.152.185.0/24"],
                "",
                "10.152.185.0/24",
                "",
                "10.152.185.0/24",
                "The configured K8s service-cidr overlaps a network the host is on",
                id="configured service range overlap is warned about",
            ),
            pytest.param(
                ["10.152.183.0/24"],
                "10.152.184.0/24",
                "",
                "10.152.184.0/24",
                "10.202.0.0/24",
                "",
                id="alternative service range avoids a configured pod range",
            ),
            pytest.param(
                ["10.1.0.0/16"],
                "",
                "10.100.0.0/24",
                "10.200.0.0/16",
                "10.100.0.0/24",
                "The default K8s pod-cidr overlaps a network the host is on",
                id="alternative pod range avoids a configured service range",
            ),
            pytest.param(
                ["192.168.1.0/24"],
                "",
                "10.1.0.0/24",
                "10.100.0.0/16",
                "10.1.0.0/24",
                "The default K8s pod-cidr overlaps the service-cidr",
                id="pod range moves off a configured service range without blaming the host",
            ),
        ],
    )
    def test_cluster_cidrs(
        self,
        routes: list[str],
        pod_cidr: str,
        service_cidr: str,
        want_pod: str,
        want_service: str,
        want_log: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.INFO):
            got = cluster_cidrs(pod_cidr, service_cidr, _networks(*routes))

        assert got == (want_pod, want_service)
        assert want_log in caplog.text

    def test_without_routes_still_avoids_the_other_range(self) -> None:
        assert cluster_cidrs("", "10.1.0.0/24", []) == ("10.100.0.0/16", "10.1.0.0/24")


class TestValidateK8sCIDRs:
    @pytest.mark.parametrize(
        ("pod_cidr", "service_cidr"),
        [
            ("", ""),
            ("10.100.0.0/16", ""),
            ("", "10.152.184.0/24"),
            ("10.100.0.0/16", "10.152.183.0/24"),
            # Dual-stack: one IPv4 and one IPv6 CIDR, in either order.
            ("10.100.0.0/16,fd01::/108", "10.152.183.0/24,fd98::/108"),
            ("fd01::/108,10.100.0.0/16", ""),
        ],
    )
    def test_valid(self, pod_cidr: str, service_cidr: str) -> None:
        validate_k8s_cidrs(pod_cidr, service_cidr)

    @pytest.mark.parametrize(
        ("pod_cidr", "service_cidr", "message"),
        [
            ("10.100.0.0", "", "is not a CIDR"),
            ("10.100.0.0/33", "", "is not a CIDR"),
            ("", "not a cidr", "is not a CIDR"),
            ("10.100.0.0/16,", "", "is not a CIDR"),
            ("10.100.0.0/16,10.101.0.0/16", "", "expected one CIDR"),
            ("10.100.0.0/16,fd01::/108,10.101.0.0/16", "", "expected one CIDR"),
            # The pod and service ranges can't overlap.
            ("10.0.0.0/8", "10.152.183.0/24", "overlap"),
            ("10.100.0.0/16,fd01::/64", "10.152.183.0/24,fd01::/108", "overlap"),
        ],
    )
    def test_invalid(self, pod_cidr: str, service_cidr: str, message: str) -> None:
        with pytest.raises(ValueError, match=message):
            validate_k8s_cidrs(pod_cidr, service_cidr)


class TestPlanValidatesK8sCIDRs:
    @pytest.mark.asyncio
    async def test_rejected_before_anything_runs(self) -> None:
        worker = MagicMock()
        worker.run = AsyncMock(return_value=b"")
        config = ConciergeConfig(
            providers=ProviderConfig(k8s=K8sConfig(enable=True, pod_cidr="not a cidr"))
        )
        plan = Plan(config, worker)

        with pytest.raises(ValueError, match="invalid k8s pod-cidr"):
            await plan.execute("prepare")

        worker.run.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_ignored_without_k8s(self) -> None:
        config = ConciergeConfig(
            providers=ProviderConfig(
                lxd=LXDConfig(enable=True), k8s=K8sConfig(pod_cidr="not a cidr")
            )
        )
        with patch("concierge.core.plan.create_provider", return_value=None):
            plan = Plan(config, MagicMock())
        await plan._validate()


class TestHostAddress:
    def test_first_global_unicast_address(self) -> None:
        assert str(parse_host_address(IPV4_HOST_ADDRESSES)) == "10.0.0.5"
        assert str(parse_host_address(IPV6_HOST_ADDRESSES)) == "2001:db8::5"

    @pytest.mark.parametrize(
        "output",
        [b"not json", b'[{"ifname":"lo","addr_info":[{"local":"127.0.0.1"}]}]'],
        ids=["not JSON", "only loopback"],
    )
    def test_no_address(self, output: bytes) -> None:
        with pytest.raises(ValueError):
            parse_host_address(output)


class TestCheckServiceCIDRFamily:
    @pytest.mark.parametrize(
        ("service_cidr", "addresses"),
        [
            ("10.152.184.0/24", IPV4_HOST_ADDRESSES),
            ("10.152.184.0/24,fd98::/108", IPV4_HOST_ADDRESSES),
            ("fd98::/108", IPV6_HOST_ADDRESSES),
            ("fd98::/108,10.152.184.0/24", IPV6_HOST_ADDRESSES),
        ],
    )
    def test_matching_family(self, service_cidr: str, addresses: bytes) -> None:
        check_service_cidr_family(service_cidr, parse_host_address(addresses))

    @pytest.mark.parametrize(
        ("service_cidr", "addresses", "family"),
        [
            ("fd98::/108", IPV4_HOST_ADDRESSES, "IPv4"),
            ("fd98::/108,10.152.184.0/24", IPV4_HOST_ADDRESSES, "IPv4"),
            ("10.152.184.0/24", IPV6_HOST_ADDRESSES, "IPv6"),
        ],
    )
    def test_mismatched_family(self, service_cidr: str, addresses: bytes, family: str) -> None:
        with pytest.raises(ValueError, match=f"must start with an {family} CIDR"):
            check_service_cidr_family(service_cidr, parse_host_address(addresses))


def _k8s(
    *,
    pod_cidr: str = "",
    service_cidr: str = "",
    routes: bytes | Exception = b"[]",
    addresses: bytes | Exception = IPV4_HOST_ADDRESSES,
) -> tuple[K8s, MagicMock, list[Command]]:
    commands: list[Command] = []

    async def run(cmd: Command) -> bytes:
        commands.append(cmd)
        if cmd.executable == "ip":
            result = routes if cmd.args == IP_ROUTE else addresses
            if isinstance(result, Exception):
                raise result
            return result
        return b""

    worker = MagicMock()
    worker.run = AsyncMock(side_effect=run)
    worker.write_file = AsyncMock()
    worker.remove_path = AsyncMock()
    worker.home_dir = MagicMock(return_value=Path("/home/test-user"))
    config = ConciergeConfig(
        providers=ProviderConfig(
            k8s=K8sConfig(
                enable=True, bootstrap=True, pod_cidr=pod_cidr, service_cidr=service_cidr
            )
        )
    )
    return K8s(worker, config), worker, commands


def _k8s_commands(commands: list[Command]) -> list[list[str]]:
    return [c.args for c in commands if c.executable == "k8s"]


class TestK8sBootstrapCIDRs:
    @pytest.mark.asyncio
    async def test_plain_bootstrap_without_overlap(self) -> None:
        k8s, worker, commands = _k8s(routes=_routes_json("default", "192.168.1.0/24"))

        await k8s._bootstrap_cluster()

        assert _k8s_commands(commands) == [["bootstrap"]]
        worker.write_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_overlapping_pod_cidr_is_moved(self) -> None:
        k8s, worker, commands = _k8s(routes=_routes_json("default", "10.1.0.0/20"))

        await k8s._bootstrap_cluster()

        assert _k8s_commands(commands) == [["bootstrap", "--file", str(K8S_BOOTSTRAP_CONFIG_PATH)]]
        path, contents = worker.write_file.await_args.args
        assert path == K8S_BOOTSTRAP_CONFIG_PATH
        config = yaml.safe_load(contents)
        assert config["pod-cidr"] == "10.100.0.0/16"
        assert "service-cidr" not in config
        assert "extra-node-containerd-config" not in config
        assert config["cluster-config"]["network"] == {"enabled": True}
        worker.remove_path.assert_awaited_once_with(K8S_BOOTSTRAP_CONFIG_PATH)

    @pytest.mark.asyncio
    async def test_configured_cidrs_are_used(self) -> None:
        k8s, worker, _ = _k8s(pod_cidr="10.100.0.0/16", service_cidr="10.152.184.0/24")

        await k8s._bootstrap_cluster()

        config = yaml.safe_load(worker.write_file.await_args.args[1])
        assert config["pod-cidr"] == "10.100.0.0/16"
        assert config["service-cidr"] == "10.152.184.0/24"

    @pytest.mark.asyncio
    async def test_route_lookup_failure_still_avoids_the_other_range(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        k8s, worker, _ = _k8s(
            service_cidr="10.1.0.0/24", routes=CommandError("ip route", 1, "ip failed")
        )

        with caplog.at_level(logging.INFO):
            await k8s._bootstrap_cluster()

        assert "Failed to read the host's routes" in caplog.text
        config = yaml.safe_load(worker.write_file.await_args.args[1])
        assert config["pod-cidr"] == "10.100.0.0/16"

    @pytest.mark.asyncio
    async def test_already_bootstrapped_warns(self, caplog: pytest.LogCaptureFixture) -> None:
        k8s, _, commands = _k8s(pod_cidr="10.100.0.0/16")
        k8s._needs_bootstrap = AsyncMock(return_value=False)  # type: ignore[method-assign]

        with patch("concierge.providers.k8s.run_with_retries", AsyncMock(return_value=b"")):
            await k8s._init()

        assert "pod-cidr and service-cidr are only applied at bootstrap" in caplog.text
        assert ["-json", "-4", "route", "show", "table", "all"] not in [c.args for c in commands]

    @pytest.mark.asyncio
    async def test_restore_always_removes_bootstrap_config(self) -> None:
        k8s, worker, _ = _k8s()

        await k8s.restore()

        assert K8S_BOOTSTRAP_CONFIG_PATH in [c.args[0] for c in worker.remove_path.await_args_list]

    def test_build_config_without_auth_or_cidrs(self) -> None:
        config = yaml.safe_load(build_k8s_bootstrap_config([]))
        assert set(config) == {"cluster-config"}


class TestK8sPrepareChecksServiceCIDRFamily:
    @pytest.mark.asyncio
    async def test_mismatch_fails_before_install(self) -> None:
        k8s, _, _ = _k8s(service_cidr="fd98::/108")
        k8s._needs_bootstrap = AsyncMock(return_value=True)  # type: ignore[method-assign]
        k8s._install = AsyncMock()  # type: ignore[method-assign]

        with pytest.raises(ValueError, match="must start with an IPv4 CIDR"):
            await k8s.prepare()

        k8s._install.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_runs_before_k8s_is_installed(self) -> None:
        k8s, worker, _ = _k8s(service_cidr="fd98::/108")
        run = worker.run.side_effect

        async def run_without_k8s(cmd: Command) -> bytes:
            if cmd.executable == "k8s":
                raise CommandError("k8s status", 127, "/bin/bash: line 1: k8s: command not found")
            return await run(cmd)

        worker.run = AsyncMock(side_effect=run_without_k8s)

        with pytest.raises(ValueError, match="must start with an IPv4 CIDR"):
            await k8s._check_service_cidr_family()

    @pytest.mark.asyncio
    async def test_skipped_when_already_bootstrapped(self) -> None:
        k8s, _, commands = _k8s(service_cidr="fd98::/108")
        k8s._needs_bootstrap = AsyncMock(return_value=False)  # type: ignore[method-assign]

        await k8s._check_service_cidr_family()

        assert commands == []

    @pytest.mark.asyncio
    async def test_unknown_address_is_not_an_error(self, caplog: pytest.LogCaptureFixture) -> None:
        k8s, _, _ = _k8s(service_cidr="fd98::/108", addresses=b"not json")
        k8s._needs_bootstrap = AsyncMock(return_value=True)  # type: ignore[method-assign]

        await k8s._check_service_cidr_family()

        assert "Failed to read the host's address" in caplog.text


class TestK8sCIDRConfig:
    def test_from_dict(self) -> None:
        config = ConciergeConfig.from_dict(
            {
                "providers": {
                    "k8s": {"pod-cidr": "10.100.0.0/16", "service-cidr": "10.152.184.0/24"}
                }
            }
        )
        assert config.providers.k8s.pod_cidr == "10.100.0.0/16"
        assert config.providers.k8s.service_cidr == "10.152.184.0/24"
