"""Choosing and checking the pod and service CIDRs that K8s is bootstrapped with."""

import ipaddress
import json
from typing import TYPE_CHECKING

from concierge.core.logging import get_logger
from concierge.system.command import Command

if TYPE_CHECKING:
    from concierge.system.worker import Worker

logger = get_logger(__name__)

type Network = ipaddress.IPv4Network | ipaddress.IPv6Network
type Address = ipaddress.IPv4Address | ipaddress.IPv6Address

# The pod CIDRs concierge considers when none is configured, in order of preference. The
# first is k8s's own default; the others are used only if it overlaps a network the host
# is on (for example, GitHub-hosted runners are on a network inside 10.1.0.0/16).
K8S_POD_CIDR_CANDIDATES = ("10.1.0.0/16", "10.100.0.0/16", "10.200.0.0/16", "172.30.0.0/16")

# The service CIDRs concierge considers when none is configured, in order of preference.
# The first is k8s's own default.
K8S_SERVICE_CIDR_CANDIDATES = (
    "10.152.183.0/24",
    "10.152.184.0/24",
    "10.202.0.0/24",
    "172.31.0.0/24",
)

# Shorter routes, such as the default route and the 0.0.0.0/1 and 128.0.0.0/1 pair that
# some VPNs add, cover everything, so they say nothing about which networks the host is on.
MIN_HOST_ROUTE_BITS = 8


def parse_cluster_cidr(name: str, value: str) -> list[Network]:
    """Parse and validate a k8s pod or service CIDR.

    The value is a single CIDR, or an IPv4 and an IPv6 CIDR separated by a comma for
    dual-stack. An empty value means k8s's default, and gives no networks.

    Raises:
        ValueError: If the value is not valid
    """
    if not value:
        return []

    networks: list[Network] = []
    for item in value.split(","):
        try:
            # ipaddress reads a bare address as a full-length network, which k8s doesn't.
            if "/" not in item:
                raise ValueError(item)
            networks.append(_parse_network(item))
        except ValueError:
            raise ValueError(f"invalid k8s {name} {value!r}: {item!r} is not a CIDR") from None

    if len(networks) > 2 or (len(networks) == 2 and networks[0].version == networks[1].version):
        raise ValueError(
            f"invalid k8s {name} {value!r}: expected one CIDR, or an IPv4 and an IPv6 CIDR "
            "separated by a comma"
        )
    return networks


def validate_k8s_cidrs(pod_cidr: str, service_cidr: str) -> None:
    """Check the configured k8s pod and service CIDRs, including that they don't overlap.

    Raises:
        ValueError: If either is invalid, or they overlap
    """
    pods = parse_cluster_cidr("pod-cidr", pod_cidr)
    services = parse_cluster_cidr("service-cidr", service_cidr)
    for pod in pods:
        for service in services:
            if _overlaps(pod, service):
                raise ValueError(f"k8s pod-cidr '{pod}' and service-cidr '{service}' overlap")


def cluster_cidrs(pod_cidr: str, service_cidr: str, routes: list[Network]) -> tuple[str, str]:
    """Get the pod and service CIDRs to bootstrap K8s with.

    A configured value is used as is. An unconfigured one is left empty, so that k8s uses
    its default, unless the default overlaps a network the host has a route to: pods or
    services given addresses in that range can't reach that network. In that case the
    first candidate that overlaps neither the host's routes nor the other range is used.

    Args:
        pod_cidr: The configured pod CIDR, or "" for the default
        service_cidr: The configured service CIDR, or "" for the default
        routes: The host's routes

    Returns:
        The pod and service CIDRs, each "" to use k8s's default
    """
    _warn_if_overlaps_routes("pod-cidr", pod_cidr, routes)
    _warn_if_overlaps_routes("service-cidr", service_cidr, routes)

    if not pod_cidr:
        other = _parse_cidr_list(service_cidr or K8S_SERVICE_CIDR_CANDIDATES[0])
        pod_cidr = _choose_cidr("pod-cidr", "service-cidr", K8S_POD_CIDR_CANDIDATES, routes, other)
    if not service_cidr:
        other = _parse_cidr_list(pod_cidr or K8S_POD_CIDR_CANDIDATES[0])
        service_cidr = _choose_cidr(
            "service-cidr", "pod-cidr", K8S_SERVICE_CIDR_CANDIDATES, routes, other
        )
    return pod_cidr, service_cidr


async def host_ipv4_routes(system: Worker) -> list[Network]:
    """Get the destinations of the host's IPv4 routes, in all routing tables.

    Very broad routes, such as the default route, are left out.
    """
    cmd = Command(
        executable="ip", args=["-json", "-4", "route", "show", "table", "all"], read_only=True
    )
    return parse_ip_routes(await system.run(cmd))


def parse_ip_routes(output: bytes) -> list[Network]:
    """Parse the output of `ip -json route show`.

    Each route's destination is "default", an address, or a CIDR.

    Raises:
        ValueError: If the output cannot be parsed
    """
    if not output.strip():
        return []

    try:
        entries = json.loads(output)
    except json.JSONDecodeError as e:
        raise ValueError(f"failed to parse routes: {e}") from e
    if not isinstance(entries, list):
        raise ValueError("failed to parse routes: expected a list")

    routes: list[Network] = []
    for entry in entries:
        dst = entry.get("dst", "") if isinstance(entry, dict) else ""
        try:
            # A bare address parses as a network with a full-length prefix.
            network = _parse_network(dst)
        except ValueError:
            # "default", or something else that isn't a destination.
            continue
        if network.prefixlen < MIN_HOST_ROUTE_BITS:
            continue
        routes.append(network)
    return routes


async def host_address(system: Worker) -> Address:
    """Get the address that `k8s bootstrap` gives the node by default.

    That is the first global unicast address on any of the host's interfaces.

    Raises:
        ValueError: If the output cannot be parsed or has no such address
    """
    cmd = Command(executable="ip", args=["-json", "address", "show"], read_only=True)
    return parse_host_address(await system.run(cmd))


def parse_host_address(output: bytes) -> Address:
    """Get the first global unicast address in the output of `ip -json address show`.

    Private addresses count as global unicast; loopback and link-local ones don't.

    Raises:
        ValueError: If the output cannot be parsed or has no such address
    """
    try:
        interfaces = json.loads(output)
    except json.JSONDecodeError as e:
        raise ValueError(f"failed to parse addresses: {e}") from e
    if not isinstance(interfaces, list):
        raise ValueError("failed to parse addresses: expected a list")

    for interface in interfaces:
        if not isinstance(interface, dict):
            continue
        for info in interface.get("addr_info") or []:
            local = info.get("local", "") if isinstance(info, dict) else ""
            try:
                address = ipaddress.ip_address(local)
            except ValueError:
                continue
            if _is_global_unicast(address):
                return address
    raise ValueError("no global unicast address found")


def check_service_cidr_family(service_cidr: str, address: Address) -> None:
    """Check that the first service CIDR is the same IP version as the node's address.

    kube-apiserver refuses to start otherwise, which would only show up once bootstrap
    has been retried for five minutes.

    Raises:
        ValueError: If the IP versions differ
    """
    networks = _parse_cidr_list(service_cidr)
    if networks and networks[0].version != address.version:
        family = f"IPv{address.version}"
        raise ValueError(
            f"k8s service-cidr {service_cidr!r} must start with an {family} CIDR, because the "
            f"machine's address ({address}) is {family}"
        )


def _choose_cidr(
    name: str,
    other_name: str,
    candidates: tuple[str, ...],
    routes: list[Network],
    other: list[Network],
) -> str:
    """Choose a CIDR from the candidates that overlaps neither the routes nor the other range.

    Returns "" if the first (default) candidate fits, so that k8s uses its default, and ""
    with a warning if none fit.
    """
    default = _parse_network(candidates[0])
    for i, candidate in enumerate(candidates):
        network = _parse_network(candidate)
        if _first_overlap(network, routes) or _first_overlap(network, other):
            continue
        if i == 0:
            return ""
        if route := _first_overlap(default, routes):
            logger.info(
                f"The default K8s {name} overlaps a network the host is on, so using another "
                f"range; set {name} to choose one",
                default=str(default),
                route=str(route),
                **{name: candidate},
            )
        else:
            logger.info(
                f"The default K8s {name} overlaps the {other_name}, so using another range; "
                f"set {name} to choose one",
                default=str(default),
                **{other_name: str(_first_overlap(default, other)), name: candidate},
            )
        return candidate

    logger.warning(
        f"The default K8s {name} overlaps a network the host is on or the {other_name}, and so "
        f"do all the alternatives concierge tries; set {name} to choose a free range",
        default=str(default),
    )
    return ""


def _warn_if_overlaps_routes(name: str, value: str, routes: list[Network]) -> None:
    """Warn if a configured CIDR overlaps one of the host's routes. It is still used."""
    for network in _parse_cidr_list(value):
        if route := _first_overlap(network, routes):
            logger.warning(
                f"The configured K8s {name} overlaps a network the host is on, so pods may not "
                "be able to reach it",
                route=str(route),
                **{name: str(network)},
            )


def _parse_network(value: str) -> Network:
    # Host bits may be set, as `k8s bootstrap` accepts them.
    return ipaddress.ip_network(value, strict=False)


def _parse_cidr_list(value: str) -> list[Network]:
    """Parse a comma-separated list of CIDRs, skipping any that the validators rejected."""
    networks: list[Network] = []
    for item in value.split(",") if value else []:
        try:
            networks.append(_parse_network(item))
        except ValueError:
            continue
    return networks


def _overlaps(a: Network, b: Network) -> bool:
    # Networks of different IP versions never overlap, but ipaddress raises for them.
    return a.version == b.version and a.overlaps(b)


def _first_overlap(network: Network, others: list[Network]) -> Network | None:
    return next((other for other in others if _overlaps(network, other)), None)


def _is_global_unicast(address: Address) -> bool:
    if address.is_unspecified or address.is_loopback or address.is_multicast:
        return False
    if address.is_link_local:
        return False
    return not (isinstance(address, ipaddress.IPv4Address) and address == _IPV4_BROADCAST)


_IPV4_BROADCAST = ipaddress.IPv4Address("255.255.255.255")
