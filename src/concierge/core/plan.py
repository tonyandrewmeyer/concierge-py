"""Plan for executing Concierge operations."""

import asyncio
import ipaddress
import re
from typing import TYPE_CHECKING

from concierge.core.logging import get_logger
from concierge.juju.handler import JujuHandler
from concierge.packages.deb_handler import DebHandler
from concierge.packages.repo_handler import RepoHandler, validate_repository
from concierge.packages.snap_handler import SnapHandler
from concierge.providers.factory import SUPPORTED_PROVIDERS, create_provider
from concierge.providers.k8s_cidrs import validate_k8s_cidrs
from concierge.system.models import Snap

if TYPE_CHECKING:
    from concierge.config.models import ConciergeConfig
    from concierge.core.executable import Executable
    from concierge.providers.base import Provider
    from concierge.system.worker import Worker

logger = get_logger(__name__)


async def do_action(executable: Executable, action: str) -> None:
    """Execute prepare or restore on an Executable.

    Args:
        executable: Component to execute action on
        action: Action to execute ("prepare" or "restore")

    Raises:
        ValueError: If action is unknown
        Exception: If execution fails
    """
    if action == "prepare":
        await executable.prepare()
    elif action == "restore":
        await executable.restore()
    else:
        raise ValueError(f"Unknown action: {action}")


def _get_snap_channel_override(config: ConciergeConfig, snap_name: str) -> str:
    """Get channel override for a snap if present.

    Args:
        config: Concierge configuration
        snap_name: Name of the snap

    Returns:
        Override channel or empty string
    """
    overrides = {
        "charmcraft": config.overrides.charmcraft_channel,
        "snapcraft": config.overrides.snapcraft_channel,
        "rockcraft": config.overrides.rockcraft_channel,
    }
    return overrides.get(snap_name, "")


# Matches the controller names that Juju accepts.
_VALID_CONTROLLER_NAME = re.compile(r"[a-z0-9]+[a-z0-9-]*")


def _validate_controller_names(plan: Plan) -> None:
    """Ensure each bootstrapped provider has a valid, unique controller name.

    Raises:
        ValueError: If a name is invalid or shared by two providers
    """
    # The providers are never bootstrapped when Juju is disabled, so an otherwise-unused
    # controller name must not fail the plan.
    if plan.config.juju.disable:
        return

    seen: dict[str, str] = {}
    for provider in plan.providers:
        if not provider.bootstrap():
            continue

        name = provider.controller_name()
        if not _VALID_CONTROLLER_NAME.fullmatch(name):
            raise ValueError(f"invalid controller name {name!r} for provider {provider.name()!r}")

        if name in seen:
            raise ValueError(
                f"providers {seen[name]!r} and {provider.name()!r} cannot share "
                f"the controller name {name!r}"
            )
        seen[name] = provider.name()


def _valid_metallb_ip_range_item(item: str) -> bool:
    """Report whether item is a CIDR, or two same-family addresses in ascending order."""
    _, slash, prefix_len = item.partition("/")
    if slash:
        # ipaddress also takes netmasks after the slash, which the addon doesn't.
        if not prefix_len.isdigit():
            return False
        try:
            ipaddress.ip_network(item, strict=False)
        except ValueError:
            return False
        return True

    start, dash, end = item.partition("-")
    if not dash:
        return False
    try:
        start_address = ipaddress.ip_address(start)
        end_address = ipaddress.ip_address(end)
    except ValueError:
        return False
    if start_address.version != end_address.version:
        return False
    return int(start_address) <= int(end_address)


def _validate_metallb_ip_range(plan: Plan) -> None:
    """Check the MetalLB range before anything is installed.

    The metallb addon rejects a bad range too, but only after the earlier addons
    are enabled, and concierge retries it for five minutes first.

    Raises:
        ValueError: If a range is not a comma-separated list of ranges and CIDRs
    """
    if not any(provider.name() == "microk8s" for provider in plan.providers):
        return

    override = plan.config.overrides.metallb_ip_range
    ip_ranges: list[str] = []
    if ip_range := override or plan.config.providers.microk8s.metallb_ip_range:
        ip_ranges.append(ip_range)
    # The override replaces a range in the addons list, so that is only used without one.
    if not override:
        ip_ranges.extend(
            addon.removeprefix("metallb:")
            for addon in plan.config.providers.microk8s.addons
            if addon.startswith("metallb:")
        )

    for ip_range in ip_ranges:
        for item in ip_range.split(","):
            if not _valid_metallb_ip_range_item(item):
                raise ValueError(
                    f"invalid MetalLB IP range {ip_range!r}: {item!r} is not a range "
                    "(<start>-<end>) or a CIDR"
                )


def _validate_k8s_cidrs(plan: Plan) -> None:
    """Check the k8s pod and service CIDRs before anything is installed.

    `k8s bootstrap` rejects bad values too, but only after the snap is installed, and
    concierge retries bootstrap for five minutes first.

    Raises:
        ValueError: If a CIDR is invalid, or the two overlap
    """
    if not any(provider.name() == "k8s" for provider in plan.providers):
        return

    k8s = plan.config.providers.k8s
    validate_k8s_cidrs(k8s.pod_cidr, k8s.service_cidr)


def _validate_repositories(plan: Plan) -> None:
    """Check the configured apt repositories before anything is installed.

    The repository handler runs alongside the snap handler, so a bad repository found
    only when it is added would leave the snaps half-prepared.

    Raises:
        ValueError: If a repository is invalid
    """
    for name in sorted(plan.config.host.repositories):
        validate_repository(name, plan.config.host.repositories[name])


async def _do_in_order(first: Executable, second: Executable, action: str) -> None:
    """Run an action on two executables, reversing their order on restore."""
    if action == "restore":
        first, second = second, first
    await do_action(first, action)
    await do_action(second, action)


class Plan:
    """Plan represents the set of operations to execute.

    A Plan consists of snaps, debs, providers, and Juju configuration
    that need to be prepared or restored.
    """

    def __init__(self, config: ConciergeConfig, system: Worker) -> None:
        """Initialize the Plan.

        Args:
            config: Concierge configuration
            system: System worker
        """
        self.config = config
        self.system = system
        self.snaps: list[Snap] = []
        self.debs: list[str] = []
        self.providers: list[Provider] = []

        # Build list of snaps from config
        for snap_name, snap_config in config.host.snaps.items():
            channel = snap_config.channel
            # Check for channel override
            channel_override = _get_snap_channel_override(config, snap_name)
            if channel_override:
                channel = channel_override

            snap = Snap(
                name=snap_name,
                channel=channel,
                connections=snap_config.connections,
            )
            self.snaps.append(snap)

        # Add extra snaps from overrides. `load_config` has usually merged these
        # into `config.host.snaps` already, so a snap is only listed once:
        # preparing it a second time would refresh it again, or skip it with
        # --skip-snap-refresh and log that it was already current.
        snaps_by_name = {snap.name: snap for snap in self.snaps}
        for snap_str in config.overrides.extra_snaps:
            snap = Snap.from_string(snap_str)
            # Check for channel override
            channel_override = _get_snap_channel_override(config, snap.name)
            if channel_override:
                snap.channel = channel_override
            existing = snaps_by_name.get(snap.name)
            if existing is None:
                self.snaps.append(snap)
                snaps_by_name[snap.name] = snap
            elif snap.channel:
                existing.channel = snap.channel

        # Build list of debs, without the duplicates that `load_config` merging
        # the extra debs into `config.host.packages` would otherwise add.
        self.debs = list(dict.fromkeys(config.host.packages + config.overrides.extra_debs))

        # Build list of providers
        for provider_name in SUPPORTED_PROVIDERS:
            provider = create_provider(provider_name, system, config)
            if provider:
                self.providers.append(provider)

                # Warn if provider wants bootstrap but Juju is disabled
                if config.overrides.disable_juju and provider.bootstrap():
                    logger.warning(
                        "Provider will not be bootstrapped because Juju is disabled",
                        provider=provider_name,
                    )

        # Apply Juju disable override
        if config.overrides.disable_juju:
            self.config.juju.disable = True

    async def execute(self, action: str) -> None:
        """Execute the plan (prepare or restore).

        Args:
            action: Action to execute ("prepare" or "restore")

        Raises:
            Exception: If execution fails
        """
        # Validate plan (could add validators here)
        await self._validate()

        # Prepare/restore packages concurrently
        snap_handler = SnapHandler(
            self.system,
            self.snaps,
            skip_refresh_if_current=self.config.overrides.skip_snap_refresh,
        )
        deb_handler = DebHandler(self.system, self.debs)
        repo_handler = RepoHandler(self.system, self.config.host.repositories)

        # Repositories are added before the debs that may come from them are
        # installed, and removed only after those debs are.
        await asyncio.gather(
            do_action(snap_handler, action),
            _do_in_order(repo_handler, deb_handler, action),
        )

        # Prepare/restore providers concurrently
        provider_tasks = [do_action(provider, action) for provider in self.providers]
        await asyncio.gather(*provider_tasks)

        # Skip Juju if disabled
        if self.config.juju.disable:
            return

        # Prepare/restore Juju
        juju_handler = JujuHandler(self.system, self.config, self.providers)
        await do_action(juju_handler, action)

    async def _validate(self) -> None:
        """Validate the plan.

        Raises:
            Exception: If validation fails
        """
        _validate_controller_names(self)
        _validate_metallb_ip_range(self)
        _validate_k8s_cidrs(self)
        _validate_repositories(self)
