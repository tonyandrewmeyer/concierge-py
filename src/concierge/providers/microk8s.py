"""MicroK8s provider implementation."""

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from concierge.core.logging import get_logger
from concierge.packages.snap_handler import SnapHandler
from concierge.providers.base import default_controller_name, installed_channel
from concierge.providers.registry import (
    build_hosts_toml,
    build_registry_auth_toml,
    has_registry_auth,
    remove_registry_mirrors,
    validate_registries,
    write_registry_mirrors,
)
from concierge.system.command import Command, CommandError
from concierge.system.dryrun import is_dry_run
from concierge.system.helpers import run_with_retries, write_home_file
from concierge.system.models import Snap

if TYPE_CHECKING:
    from concierge.config.models import ConciergeConfig
    from concierge.system.worker import Worker

logger = get_logger(__name__)

MICROK8S_CERTS_DIR = Path("/var/snap/microk8s/current/args/certs.d")

# MicroK8s renders containerd's config from this template each time containerd starts.
MICROK8S_CONTAINERD_TEMPLATE = Path("/var/snap/microk8s/current/args/containerd-template.toml")

# The markers let re-running prepare replace the block rather than add another,
# and let restore remove it.
MICROK8S_REGISTRIES_BEGIN = (
    "# BEGIN concierge image-registries (managed by concierge, do not edit)"
)
MICROK8S_REGISTRIES_END = "# END concierge image-registries"

# The fallback for when the latest strict channel cannot be determined:
# compute_default_channel asks snapd first, and only uses this when there is no
# snapd, the store can't be reached, or no strict stable channel is listed. What
# matters here is the floor, not the exact version.
#
# Do not move it below 1.34. The containerd AppArmor profile in older strict
# channels has no network rules. On a kernel that mediates networking, such as
# the GitHub runners' 6.17 kernel, containers are denied from opening sockets
# (canonical/microk8s#5394). On a kernel with network_v9 mediation, such as
# 26.04's 7.0 kernel, the profile doesn't load at all, so containerd never
# starts. On 26.04, 1.31, 1.32 and 1.33 fail, and 1.34 and 1.36 pass.
DEFAULT_MICROK8S_CHANNEL = "1.36-strict/stable"

# The example range from MicroK8s' own metallb addon prompt. Clients on the
# same machine (and pods) reach a LoadBalancer address in it without it
# existing on any real network, which is all CI needs. Reaching one from
# another machine needs a free range on that machine's LAN instead.
FALLBACK_METALLB_IP_RANGE = "10.64.140.43-10.64.140.49"

# The throwaway LoadBalancer Service created to check that MetalLB hands out
# addresses.
METALLB_CHECK_SERVICE = "concierge-metallb-check"

# Module-level so that tests don't have to wait.
METALLB_CHECK_TIMEOUT = 3 * 60.0
METALLB_CHECK_INTERVAL = 5.0

# The rules the upstream MetalLB v0.15.3 metallb-native.yaml has for
# ConfigurationStates, which the MicroK8s 1.36 addon's ClusterRoles lack.
_METALLB_CONTROLLER_PATCH = (
    "["
    '{"op":"add","path":"/rules/-","value":{"apiGroups":["metallb.io"],'
    '"resources":["configurationstates"],'
    '"verbs":["create","delete","get","list","patch","update","watch"]}},'
    '{"op":"add","path":"/rules/-","value":{"apiGroups":["metallb.io"],'
    '"resources":["configurationstates/status"],"verbs":["get","patch","update"]}}'
    "]"
)
_METALLB_SPEAKER_PATCH = (
    "["
    '{"op":"add","path":"/rules/-","value":{"apiGroups":["metallb.io"],'
    '"resources":["configurationstates","configurationstates/status"],"verbs":["*"]}}'
    "]"
)


def _kubectl(*args: str, read_only: bool = False) -> Command:
    """Build a kubectl command against MicroK8s.

    This uses "microk8s kubectl" because the user's kubeconfig isn't written
    until after the addons are enabled.
    """
    return Command(executable="microk8s", args=["kubectl", *args], read_only=read_only)


async def compute_default_channel(system: Worker) -> str:
    """Compute the default MicroK8s channel.

    Prefers strict variants: takes the first strict stable channel from the list, which
    snap_channels sorts newest first. If there is no such channel, or the list cannot be
    retrieved, falls back to DEFAULT_MICROK8S_CHANNEL.

    Args:
        system: System worker

    Returns:
        Channel name
    """
    try:
        channels = await system.snap_channels("microk8s")
        for channel in channels:
            if "strict" in channel and "stable" in channel:
                return channel
    except Exception as e:
        logger.warning("Failed to get MicroK8s channels", error=str(e))

    return DEFAULT_MICROK8S_CHANNEL


class MicroK8s:
    """MicroK8s provider for Juju.

    This provider installs and configures MicroK8s for use in testing
    environments, including addon management and kubectl setup.
    """

    def __init__(self, system: Worker, config: ConciergeConfig) -> None:
        """Initialize the MicroK8s provider.

        Args:
            system: System worker for executing commands
            config: Concierge configuration
        """
        self.system = system
        self._bootstrap = config.providers.microk8s.bootstrap
        self._controller_name = config.providers.microk8s.controller_name
        self._model_defaults = config.providers.microk8s.model_defaults
        self._bootstrap_constraints = config.providers.microk8s.bootstrap_constraints
        self.addons = config.providers.microk8s.addons
        self._image_registry = config.providers.microk8s.image_registry
        self.metallb_ip_range = (
            config.overrides.metallb_ip_range or config.providers.microk8s.metallb_ip_range
        )
        # The override also replaces a range given in the addons list
        # ("metallb:<range>"), the way the channel overrides replace a configured channel.
        self._metallb_ip_range_forced = bool(config.overrides.metallb_ip_range)
        self._image_registries = config.providers.microk8s.image_registries
        self._skip_snap_refresh = config.overrides.skip_snap_refresh

        # The channel MicroK8s is installed from: the one requested in the
        # config or overrides, otherwise the channel an existing install is
        # tracking, otherwise the latest strict stable channel. The last two are
        # found asynchronously in prepare.
        self.channel = config.overrides.microk8s_channel or config.providers.microk8s.channel

        self.snaps = [
            Snap(name="microk8s", channel=self.channel),
            Snap(name="kubectl", channel="stable"),
        ]

    async def prepare(self) -> None:
        """Prepare the MicroK8s provider.

        Raises:
            Exception: If preparation fails
        """
        if not self.channel:
            self.snaps[0].default_channel = await compute_default_channel(self.system)
            self.channel = self.snaps[0].default_channel

        await self._install()
        await self._init()
        await self._configure_image_registry()
        await self._configure_image_registries()
        await self._enable_addons()
        await self._enable_non_root_user_control()
        await self._setup_kubectl()

        logger.info("Prepared provider", provider=self.name())

    async def restore(self) -> None:
        """Restore the MicroK8s provider by removing snaps.

        Raises:
            Exception: If restoration fails
        """
        # Removing the snap with --purge also removes these files, but they are
        # undone first so that credentials don't outlive a failed snap removal.
        await self._restore_image_registries()

        snap_handler = SnapHandler(self.system, self.snaps)
        await snap_handler.restore()

        # Remove kubeconfig
        await self.system.remove_path(self.system.home_dir() / ".kube")

        logger.info("Removed provider", provider=self.name())

    def name(self) -> str:
        """Get the provider name."""
        return "microk8s"

    def bootstrap(self) -> bool:
        """Check if bootstrap is enabled."""
        return self._bootstrap

    def controller_name(self) -> str:
        """Get the name of the Juju controller bootstrapped on this provider."""
        return self._controller_name or default_controller_name(self.name())

    def cloud_name(self) -> str:
        """Get the Juju cloud name."""
        return "microk8s"

    def group_name(self) -> str:
        """Get the POSIX group name."""
        if "strict" in self.channel:
            return "snap_microk8s"
        return "microk8s"

    def credentials(self) -> dict[str, Any]:
        """Get Juju credentials (MicroK8s doesn't need credentials)."""
        return {}

    def model_defaults(self) -> dict[str, str]:
        """Get Juju model defaults."""
        return self._model_defaults

    def bootstrap_constraints(self) -> dict[str, str]:
        """Get Juju bootstrap constraints."""
        return self._bootstrap_constraints

    async def _install(self) -> None:
        """Install MicroK8s and kubectl snaps.

        Raises:
            Exception: If installation fails
        """
        # The group name depends on the channel, so it must reflect an existing install.
        channel = await installed_channel(self.system, self.snaps[0])
        if channel:
            self.channel = channel

        snap_handler = SnapHandler(
            self.system, self.snaps, skip_refresh_if_current=self._skip_snap_refresh
        )
        await snap_handler.prepare()

    async def _configure_image_registry(self) -> None:
        """Configure an image registry mirror for MicroK8s."""
        if not self._image_registry.url:
            return

        logger.info("Configuring image registry", url=self._image_registry.url)

        certs_dir = "/var/snap/microk8s/current/args/certs.d/docker.io"
        cmd = Command(executable="mkdir", args=["-p", certs_dir])
        await self.system.run(cmd)

        hosts_config = build_hosts_toml(self._image_registry)
        hosts_path = f"{certs_dir}/hosts.toml"
        cmd = Command(
            executable="bash",
            args=["-c", f"cat > {hosts_path} << 'HOSTS_EOF'\n{hosts_config}HOSTS_EOF"],
        )
        await self.system.run(cmd)

        # Restart MicroK8s to apply the registry configuration
        cmd = Command(executable="microk8s", args=["stop"])
        await self.system.run(cmd)
        cmd = Command(executable="microk8s", args=["start"])
        await self.system.run(cmd)

        # Wait for services to come back up before downstream commands run.
        await self._init()

    async def _configure_image_registries(self) -> None:
        """Write a hosts.toml for each image-registries mirror and add the credentials.

        The credentials go in the containerd template, and containerd is restarted if
        the template changed, because containerd only reads it at startup.
        """
        if not self._image_registries:
            return

        validate_registries(self._image_registries, self._image_registry)
        await write_registry_mirrors(self.system, MICROK8S_CERTS_DIR, self._image_registries)

        if not has_registry_auth(self._image_registries):
            return

        logger.info("Configuring image registry credentials")

        template = (await self.system.read_file(MICROK8S_CONTAINERD_TEMPLATE)).decode()
        base = strip_microk8s_registries(template)
        updated = append_microk8s_registries(
            base, build_registry_auth_toml(self._image_registries)
        )
        if updated == template:
            logger.debug("Containerd template already has the image registry credentials")
            return

        await self.system.write_file(MICROK8S_CONTAINERD_TEMPLATE, updated.encode())

        cmd = Command(
            executable="systemctl", args=["restart", "snap.microk8s.daemon-containerd.service"]
        )
        await self.system.run(cmd)

        await self._init()

    async def _restore_image_registries(self) -> None:
        """Remove the image-registries mirror directories and the template credentials.

        Failures are logged as warnings rather than failing restore.
        """
        if not self._image_registries:
            return

        await remove_registry_mirrors(self.system, MICROK8S_CERTS_DIR, self._image_registries)

        try:
            template = (await self.system.read_file(MICROK8S_CONTAINERD_TEMPLATE)).decode()
        except FileNotFoundError:
            return
        except Exception as e:
            logger.warning(
                "Failed to read containerd template",
                path=str(MICROK8S_CONTAINERD_TEMPLATE),
                error=str(e),
            )
            return

        try:
            stripped = strip_microk8s_registries(template)
        except ValueError as e:
            logger.warning(
                "Failed to remove image registry credentials from containerd template",
                error=str(e),
            )
            return
        if stripped == template:
            return

        logger.debug("Removing image registry credentials", path=str(MICROK8S_CONTAINERD_TEMPLATE))
        try:
            await self.system.write_file(MICROK8S_CONTAINERD_TEMPLATE, stripped.encode())
        except Exception as e:
            logger.warning(
                "Failed to remove image registry credentials from containerd template",
                error=str(e),
            )

    async def _init(self) -> None:
        """Wait for MicroK8s to be ready.

        May be called more than once, to re-synchronise after stop/start.

        Raises:
            Exception: If initialization fails
        """
        cmd = Command(executable="microk8s", args=["status", "--wait-ready", "--timeout", "270"])
        await run_with_retries(self.system, cmd, 5 * 60 * 1000)  # 5 minutes in ms

    async def _enable_addons(self) -> None:
        """Enable configured MicroK8s addons.

        Raises:
            Exception: If addon enabling fails
        """
        metallb = False
        for addon in self.addons:
            enable_arg = addon

            # MetalLB needs a range to hand out.
            is_metallb = addon == "metallb" or addon.startswith("metallb:")
            if addon == "metallb" or (is_metallb and self._metallb_ip_range_forced):
                enable_arg = f"metallb:{self.metallb_ip_range or FALLBACK_METALLB_IP_RANGE}"
            metallb = metallb or is_metallb

            cmd = Command(executable="microk8s", args=["enable", enable_arg])
            await run_with_retries(self.system, cmd, 5 * 60 * 1000)  # 5 minutes in ms

        if not metallb:
            return

        try:
            await self._patch_metallb_rbac()
        except Exception as e:
            raise RuntimeError(f"failed to work around the MetalLB RBAC bug: {e}") from e

        await self._check_metallb()

    async def _patch_metallb_rbac(self) -> None:
        """Add the ConfigurationState permissions missing from the MicroK8s 1.36 metallb addon.

        Without them, once the rbac addon is on, MetalLB never assigns an address.
        Nothing is done if the CRD doesn't exist or the controller already has the
        permissions.

        Remove once https://github.com/canonical/microk8s-core-addons/issues/405
        is fixed in every MicroK8s channel concierge installs.
        """
        # There is no cluster to patch in a dry run, and the patch would only print.
        if is_dry_run(self.system):
            return

        crd = _kubectl(
            "get",
            "crd",
            "configurationstates.metallb.io",
            "--ignore-not-found",
            "-o",
            "name",
            read_only=True,
        )
        try:
            output = await self.system.run(crd)
        except CommandError as e:
            raise RuntimeError(f"failed to look up the MetalLB ConfigurationState CRD: {e}") from e
        if not output.strip():
            # An older addon without the CRD has nothing to patch.
            return

        # Ask as the controller rather than reading its ClusterRole, because the
        # answer is also "yes" when the rbac addon is off and nothing is enforced.
        can_i = _kubectl(
            "auth",
            "can-i",
            "list",
            "configurationstates.metallb.io",
            "--as=system:serviceaccount:metallb-system:controller",
            "-n",
            "metallb-system",
            read_only=True,
        )
        error: CommandError | None = None
        try:
            answer = (await self.system.run(can_i)).decode(errors="replace").strip()
        except CommandError as e:
            # kubectl exits non-zero when the answer is "no".
            answer = e.output.strip()
            error = e
        if answer == "yes":
            return
        if answer != "no":
            raise RuntimeError(f"failed to check the MetalLB controller's permissions: {error}")

        logger.info("Patching the MetalLB ClusterRoles for microk8s-core-addons#405")

        for cmd in (
            _kubectl(
                "patch",
                "clusterrole",
                "metallb-system:controller",
                "--type=json",
                "-p",
                _METALLB_CONTROLLER_PATCH,
            ),
            _kubectl(
                "patch",
                "clusterrole",
                "metallb-system:speaker",
                "--type=json",
                "-p",
                _METALLB_SPEAKER_PATCH,
            ),
            _kubectl("-n", "metallb-system", "rollout", "restart", "deployment/controller"),
            _kubectl("-n", "metallb-system", "rollout", "restart", "daemonset/speaker"),
            _kubectl(
                "-n",
                "metallb-system",
                "rollout",
                "status",
                "deployment/controller",
                "--timeout=180s",
            ),
            _kubectl(
                "-n", "metallb-system", "rollout", "status", "daemonset/speaker", "--timeout=180s"
            ),
        ):
            await self.system.run(cmd)

    async def _check_metallb(self) -> None:
        """Create a throwaway LoadBalancer Service and wait for MetalLB to give it an address.

        Checking that the address pool exists isn't enough: the addon already
        retries until it does, and a controller that can't run leaves the pool in
        place but never assigns from it.
        """
        delete = _kubectl(
            "-n", "default", "delete", "service", METALLB_CHECK_SERVICE, "--ignore-not-found"
        )
        # Delete first as well, in case an interrupted run left the Service behind.
        try:
            await self.system.run(delete)
        except CommandError as e:
            raise RuntimeError(f"failed to delete an old MetalLB check Service: {e}") from e

        create = _kubectl(
            "-n",
            "default",
            "create",
            "service",
            "loadbalancer",
            METALLB_CHECK_SERVICE,
            "--tcp=80:80",
        )
        try:
            await self.system.run(create)
        except CommandError as e:
            raise RuntimeError(
                f"failed to create a LoadBalancer Service to check MetalLB: {e}"
            ) from e

        try:
            await self._wait_for_metallb_address()
        except BaseException:
            # The original failure matters more than one deleting the Service.
            try:
                await self.system.run(delete)
            except CommandError as e:
                logger.warning("Failed to delete the MetalLB check Service", error=str(e))
            raise

        try:
            await self.system.run(delete)
        except CommandError as e:
            raise RuntimeError(f"failed to delete the MetalLB check Service: {e}") from e

    async def _wait_for_metallb_address(self) -> None:
        """Wait for MetalLB to give the check Service an address."""
        # Nothing was created in a dry run, so there is no address to wait for.
        if is_dry_run(self.system):
            return

        get = _kubectl(
            "-n",
            "default",
            "get",
            "service",
            METALLB_CHECK_SERVICE,
            "-o",
            "jsonpath={.status.loadBalancer.ingress[0].ip}",
            read_only=True,
        )

        loop = asyncio.get_running_loop()
        deadline = loop.time() + METALLB_CHECK_TIMEOUT
        while True:
            try:
                address = (await self.system.run(get)).decode(errors="replace").strip()
            except CommandError:
                address = ""
            if address:
                logger.info("MetalLB assigned a LoadBalancer address", address=address)
                return
            if loop.time() >= deadline:
                break
            await asyncio.sleep(METALLB_CHECK_INTERVAL)

        logs = _kubectl(
            "-n", "metallb-system", "logs", "deployment/controller", "--tail=20", read_only=True
        )
        try:
            log_output = (await self.system.run(logs)).decode(errors="replace").strip()
        except CommandError as e:
            log_output = e.output.strip()

        raise RuntimeError(
            "MetalLB did not assign an address to a LoadBalancer Service within "
            f"{METALLB_CHECK_TIMEOUT:g}s; controller log:\n{log_output}"
        )

    async def _enable_non_root_user_control(self) -> None:
        """Enable non-root user to control MicroK8s.

        Raises:
            Exception: If configuration fails
        """
        username = self.system.username()

        cmd = Command(executable="usermod", args=["-a", "-G", self.group_name(), username])
        await self.system.run(cmd)

    async def _setup_kubectl(self) -> None:
        """Set up kubectl configuration for MicroK8s.

        Raises:
            Exception: If kubectl setup fails
        """
        # Get MicroK8s config
        cmd = Command(executable="microk8s", args=["config"])
        result = await self.system.run(cmd)

        # Write to .kube/config
        await write_home_file(self.system, Path(".kube/config"), result)


def append_microk8s_registries(template: str, auth: str) -> str:
    """Append a marked block holding the registry credentials to the containerd template."""
    if template:
        if not template.endswith("\n"):
            template += "\n"
        template += "\n"
    return f"{template}{MICROK8S_REGISTRIES_BEGIN}\n{auth}{MICROK8S_REGISTRIES_END}\n"


def strip_microk8s_registries(template: str) -> str:
    """Remove the block that append_microk8s_registries added, if there is one.

    Raises:
        ValueError: If the template has a begin marker but no end marker after it.
    """
    begin = template.find(MICROK8S_REGISTRIES_BEGIN)
    if begin < 0:
        return template
    length = template[begin:].find(MICROK8S_REGISTRIES_END)
    if length < 0:
        raise ValueError(
            f"containerd template {MICROK8S_CONTAINERD_TEMPLATE} has a "
            f"{MICROK8S_REGISTRIES_BEGIN!r} line with no matching {MICROK8S_REGISTRIES_END!r} line"
        )
    end = begin + length + len(MICROK8S_REGISTRIES_END)
    if template[end:].startswith("\n"):
        end += 1
    # The blank line that append_microk8s_registries added before the block goes too.
    if template[:begin].endswith("\n\n"):
        begin -= 1
    return template[:begin] + template[end:]
