"""Kubernetes (k8s) provider implementation."""

import asyncio
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from concierge.core.logging import get_logger
from concierge.packages.deb_handler import DebHandler
from concierge.packages.snap_handler import SnapHandler
from concierge.providers.base import default_controller_name
from concierge.providers.k8s_cidrs import (
    check_service_cidr_family,
    cluster_cidrs,
    host_address,
    host_ipv4_routes,
)
from concierge.providers.registry import (
    build_hosts_toml,
    has_registry_auth,
    registry_auth_configs,
    remove_registry_mirrors,
    validate_registries,
    write_registry_mirrors,
)
from concierge.system.command import Command, CommandError
from concierge.system.helpers import run_with_retries, write_home_file
from concierge.system.models import Snap

if TYPE_CHECKING:
    from concierge.config.models import ConciergeConfig, RegistryConfig
    from concierge.system.worker import Worker

logger = get_logger(__name__)

# The default channel from which K8s is installed, if it is not already installed.
# This is the latest Canonical Kubernetes LTS release.
DEFAULT_K8S_CHANNEL = "1.32-classic/stable"

# Written when there are registry credentials, or pod or service CIDRs to set
# (configured, or picked to avoid the host's networks). This is under the snap's
# common directory so that a strictly confined k8s can read it too. It is removed
# once bootstrap has run, and again on restore in case a run was interrupted,
# because it can hold the registry credentials.
K8S_BOOTSTRAP_CONFIG_PATH = Path("/var/snap/k8s/common/concierge-bootstrap.yaml")

K8S_HOSTS_DIR = Path("/etc/containerd/hosts.d")

_COMMAND_NOT_FOUND = 127


# Matches the output of `k8s bootstrap` when the snap's pre-init checks fail,
# which is a permanent failure rather than a transient one.
PRE_INIT_FAILURE_PATTERN = "pre-init checks failed"

# The name captured is the K8s service that wants the port, never the process
# that currently holds it: the snap has no idea what that is, and neither do we.
_PORT_IN_USE = re.compile(r"port (\d+) \(needed by: ([^)]+)\) is already in use")

# A separately installed etcd is the conflict people actually hit.
_ETCD_PORTS = frozenset({"2379", "2380"})


class K8sBootstrapError(CommandError):
    """A `k8s bootstrap` failure that concierge can explain."""

    def __init__(self, cause: CommandError, message: str) -> None:
        """Wrap a failed `k8s bootstrap` with an actionable explanation."""
        super().__init__(cause.command, cause.returncode, cause.output)
        self.message = message

    def __str__(self) -> str:
        """Put the explanation ahead of the underlying command failure."""
        return f"{self.message}: {super().__str__()}"


def bootstrap_error(err: CommandError) -> CommandError:
    """Explain a `k8s bootstrap` failure where possible, returning `err` otherwise."""
    matches = _PORT_IN_USE.findall(err.output)
    if not matches:
        return err

    # "needed by" rather than a bare parenthetical, because `6443 (kube-apiserver)`
    # in a sentence about other processes reads as a claim that a kube-apiserver
    # is holding the port, and sends the reader looking for one that isn't there.
    ports = ", ".join(f"{port} (needed by {service})" for port, service in matches)
    etcd = any(port in _ETCD_PORTS for port, _ in matches)
    hint = " (a separately installed etcd is a common cause)" if etcd else ""
    return K8sBootstrapError(
        err,
        f"K8s cannot be bootstrapped because ports it needs are already in use: {ports}. "
        "Identify the processes holding them with `sudo ss -lntp`, then stop or remove "
        f"them and run concierge again{hint}",
    )


class K8s:
    """Kubernetes provider for Juju.

    This provider installs and configures Canonical Kubernetes for use in
    testing environments, including feature configuration and kubectl setup.
    """

    def __init__(self, system: Worker, config: ConciergeConfig) -> None:
        """Initialize the K8s provider.

        Args:
            system: System worker for executing commands
            config: Concierge configuration
        """
        self.system = system
        self._bootstrap = config.providers.k8s.bootstrap
        self._controller_name = config.providers.k8s.controller_name
        self._model_defaults = config.providers.k8s.model_defaults
        self._bootstrap_constraints = config.providers.k8s.bootstrap_constraints
        self.features = config.providers.k8s.features
        # Only applied when concierge bootstraps the cluster; empty means k8s's default.
        self.pod_cidr = config.providers.k8s.pod_cidr
        self.service_cidr = config.providers.k8s.service_cidr
        self._image_registry = config.providers.k8s.image_registry
        self._image_registries = config.providers.k8s.image_registries
        self._skip_snap_refresh = config.overrides.skip_snap_refresh

        # The requested channel, with precedence: override > config. Without
        # one, a fresh install uses the default and an existing install stays on
        # the channel it is tracking, whatever `self.channel` says.
        requested = config.overrides.k8s_channel or config.providers.k8s.channel
        self.channel = requested or DEFAULT_K8S_CHANNEL

        self.debs = ["iptables"]
        self.snaps = [
            Snap(
                name="k8s",
                channel=requested,
                default_channel="" if requested else DEFAULT_K8S_CHANNEL,
            ),
            Snap(name="kubectl", channel="stable"),
        ]

    async def prepare(self) -> None:
        """Prepare the K8s provider.

        Raises:
            Exception: If preparation fails
        """
        await self._check_service_cidr_family()
        await self._install()
        await self._deconflict_firewall()
        await self._configure_image_registry()
        await self._configure_image_registries()
        await self._init()
        await self._configure_features()
        await self._setup_kubectl()

        logger.info("Prepared provider", provider=self.name())

    async def restore(self) -> None:
        """Restore the K8s provider by removing snaps.

        Raises:
            Exception: If restoration fails
        """
        snap_handler = SnapHandler(self.system, self.snaps)
        await snap_handler.restore()

        # Remove kubeconfig
        await self.system.remove_path(self.system.home_dir() / ".kube")

        await self._restore_image_registry()
        await self._restore_image_registries()

        # Bootstrap removes this itself, but an interrupted run can leave it behind.
        # Whether a run wrote it depends on the routes at the time, so always try.
        await self._remove_bootstrap_config()

        # Restore containerd if we stopped it during prepare
        await self._restore_containerd()

        logger.info("Removed provider", provider=self.name())

    def name(self) -> str:
        """Get the provider name."""
        return "k8s"

    def bootstrap(self) -> bool:
        """Check if bootstrap is enabled."""
        return self._bootstrap

    def controller_name(self) -> str:
        """Get the name of the Juju controller bootstrapped on this provider."""
        return self._controller_name or default_controller_name(self.name())

    def cloud_name(self) -> str:
        """Get the Juju cloud name."""
        return "k8s"

    def group_name(self) -> str:
        """Get the POSIX group name (none for k8s)."""
        return ""

    def credentials(self) -> dict[str, Any]:
        """Get Juju credentials (K8s doesn't need credentials)."""
        return {}

    def model_defaults(self) -> dict[str, str]:
        """Get Juju model defaults."""
        return self._model_defaults

    def bootstrap_constraints(self) -> dict[str, str]:
        """Get Juju bootstrap constraints."""
        return self._bootstrap_constraints

    async def _install(self) -> None:
        """Install K8s snap and dependencies.

        Installs iptables if needed and k8s/kubectl snaps concurrently.

        Raises:
            Exception: If installation fails
        """

        async def install_iptables() -> None:
            """Install iptables if not present."""
            try:
                cmd = Command(executable="which", args=["iptables"])
                await self.system.run(cmd)
            except CommandError:
                # iptables not found, install it
                deb_handler = DebHandler(self.system, self.debs)
                await deb_handler.prepare()

        async def install_snaps() -> None:
            """Install k8s and kubectl snaps."""
            snap_handler = SnapHandler(
                self.system, self.snaps, skip_refresh_if_current=self._skip_snap_refresh
            )
            await snap_handler.prepare()

        # Run installations concurrently
        await asyncio.gather(install_iptables(), install_snaps())

    async def _deconflict_firewall(self) -> None:
        """Ensure that K8s pods can reach the network through the host.

        Docker sets the iptables FORWARD chain's default policy to DROP, which
        blocks pod traffic (including DNS lookups from CoreDNS) leaving the
        host. Only the policy is changed: unlike the LXD provider, the chain is
        not flushed, so any rules K8s or Docker have added are kept.

        Raises:
            CommandError: If the iptables policy cannot be set
        """
        cmd = Command(executable="iptables", args=["-P", "FORWARD", "ACCEPT"])
        await self.system.run(cmd)

    async def _init(self) -> None:
        """Initialize K8s cluster.

        Bootstraps the cluster if needed and waits for ready state.

        Raises:
            Exception: If initialization fails
        """
        # Bootstrap if cluster not already created. Only touch pre-existing
        # containerd state when we actually need to bootstrap k8s ourselves:
        # if k8s is already bootstrapped, /run/containerd belongs to it and
        # must be left alone for concierge to be idempotent.
        if await self._needs_bootstrap():
            await self._handle_existing_containerd()
            await self._bootstrap_cluster()
        else:
            # k8s only takes extra containerd config and the cluster's CIDRs at
            # bootstrap (or join), so they can't be changed on a cluster that
            # already exists.
            if has_registry_auth(self._image_registries):
                logger.warning(
                    "K8s is already bootstrapped; image-registries credentials are only "
                    "applied at bootstrap, so any changes since then are not applied"
                )
            if self.pod_cidr or self.service_cidr:
                logger.warning(
                    "K8s is already bootstrapped; pod-cidr and service-cidr are only applied "
                    "at bootstrap, so the cluster keeps the ranges it has",
                    **{"pod-cidr": self.pod_cidr, "service-cidr": self.service_cidr},
                )

        # Wait for cluster to be ready
        cmd = Command(executable="k8s", args=["status", "--wait-ready", "--timeout", "270s"])
        await run_with_retries(self.system, cmd, 5 * 60 * 1000)  # 5 minutes in ms

    async def _bootstrap_cluster(self) -> None:
        """Run `k8s bootstrap`, passing credentials and CIDRs in a config file if needed.

        A config file replaces k8s's default bootstrap config, so it also enables the
        features that a plain bootstrap does. The CIDRs are the configured ones, or
        replacements for k8s's defaults if those overlap the host's networks.
        """
        pod_cidr, service_cidr = await self._cluster_cidrs()
        if not (has_registry_auth(self._image_registries) or pod_cidr or service_cidr):
            await self._run_bootstrap(["bootstrap"])
            return

        contents = build_k8s_bootstrap_config(self._image_registries, pod_cidr, service_cidr)
        await self.system.write_file(K8S_BOOTSTRAP_CONFIG_PATH, contents)
        try:
            await self._run_bootstrap(["bootstrap", "--file", str(K8S_BOOTSTRAP_CONFIG_PATH)])
        finally:
            await self._remove_bootstrap_config()

    async def _run_bootstrap(self, args: list[str]) -> None:
        """Run `k8s bootstrap`, giving up straight away if its pre-init checks fail."""
        # The k8s snap verifies its preconditions before it changes anything on
        # the machine. Those checks cannot start passing while concierge waits,
        # so retrying them just repeats the same output for five minutes. Port
        # availability is the one check that could in principle clear on its
        # own, but `concierge restore` only returns once snapd has removed the
        # k8s snap, so a restore followed by a prepare does not need a window.
        cmd = Command(executable="k8s", args=args, permanent_error=PRE_INIT_FAILURE_PATTERN)
        try:
            await run_with_retries(self.system, cmd, 5 * 60 * 1000)  # 5 minutes in ms
        except CommandError as e:
            explained = bootstrap_error(e)
            if explained is e:
                raise
            raise explained from e

    async def _cluster_cidrs(self) -> tuple[str, str]:
        """Get the pod and service CIDRs to bootstrap with, avoiding the host's networks."""
        try:
            routes = await host_ipv4_routes(self.system)
        except (CommandError, ValueError) as e:
            # Carry on without routes, so that an unset range still avoids the other one.
            logger.warning(
                "Failed to read the host's routes; not checking the K8s pod and service "
                "CIDRs against them",
                error=str(e),
            )
            routes = []
        return cluster_cidrs(self.pod_cidr, self.service_cidr, routes)

    async def _check_service_cidr_family(self) -> None:
        """Check that the service CIDR is the same IP version as the node's address.

        This depends on the host, so it isn't a plan validator: those also run on
        restore, which a change to the host's network shouldn't block.

        Raises:
            ValueError: If the IP versions differ
        """
        if not self.service_cidr or not await self._needs_bootstrap():
            return

        try:
            address = await host_address(self.system)
        except (CommandError, ValueError) as e:
            logger.warning(
                "Failed to read the host's address; not checking the K8s service-cidr against it",
                error=str(e),
            )
            return
        check_service_cidr_family(self.service_cidr, address)

    async def _remove_bootstrap_config(self) -> None:
        """Remove the bootstrap config file, which can hold registry credentials."""
        try:
            await self.system.remove_path(K8S_BOOTSTRAP_CONFIG_PATH)
        except Exception as e:
            logger.warning(
                "Failed to remove bootstrap config",
                path=str(K8S_BOOTSTRAP_CONFIG_PATH),
                error=str(e),
            )

    async def _needs_bootstrap(self) -> bool:
        """Check if the cluster needs to be bootstrapped.

        Returns:
            True if cluster is not initialized

        Raises:
            Exception: If status check fails unexpectedly
        """
        try:
            cmd = Command(executable="k8s", args=["status"])
            await self.system.run(cmd)
            return False
        except CommandError as e:
            # The shell exits 127 when k8s isn't installed yet, as it isn't when prepare
            # checks the service CIDR before installing anything.
            if e.returncode == _COMMAND_NOT_FOUND:
                return True
            if "The node is not part of a Kubernetes cluster" in e.output:
                return True
            # Other errors should be re-raised
            raise

    async def _configure_features(self) -> None:
        """Configure and enable K8s features.

        Raises:
            Exception: If feature configuration fails
        """
        for feature_name, conf in self.features.items():
            # Set feature configuration
            for key, value in conf.items():
                feature_config = f"{feature_name}.{key}={value}"
                cmd = Command(executable="k8s", args=["set", feature_config])
                await self.system.run(cmd)

            # Enable the feature
            cmd = Command(executable="k8s", args=["enable", feature_name])
            await run_with_retries(self.system, cmd, 5 * 60 * 1000)  # 5 minutes in ms

    async def _setup_kubectl(self) -> None:
        """Set up kubectl configuration for K8s.

        Raises:
            Exception: If kubectl setup fails
        """
        # Get K8s kubeconfig
        cmd = Command(executable="k8s", args=["kubectl", "config", "view", "--raw"])
        result = await self.system.run(cmd)

        # Write to .kube/config
        await write_home_file(self.system, Path(".kube/config"), result)

    async def _handle_existing_containerd(self) -> None:
        """Handle pre-existing containerd installations.

        Canonical K8s recommends installing on a clean machine. However, some
        environments (e.g., GitHub runners) have an existing containerd service.
        This stops the service and removes /run/containerd to allow k8s to
        bootstrap successfully.
        """
        # Check if containerd service is active
        try:
            cmd = Command(executable="systemctl", args=["is-active", "containerd.service"])
            output = await self.system.run(cmd)
            is_active = output.decode().strip() == "active"
        except CommandError:
            # Service doesn't exist or other error - nothing to do
            logger.debug("Containerd service is not active or does not exist")
            return

        if is_active:
            logger.debug("Containerd service is active, stopping it")
            try:
                cmd = Command(executable="systemctl", args=["stop", "containerd.service"])
                await self.system.run(cmd)
                logger.debug("Successfully stopped containerd service")
            except CommandError as e:
                logger.warning("Failed to stop containerd service", error=str(e))

        # Remove /run/containerd directory
        containerd_path = Path("/run/containerd")
        if containerd_path.exists():
            logger.debug("Removing /run/containerd directory")
            try:
                shutil.rmtree(containerd_path)
                logger.debug("Successfully removed /run/containerd directory")
            except OSError as e:
                logger.warning("Failed to remove /run/containerd directory", error=str(e))

    async def _configure_image_registry(self) -> None:
        """Configure an image registry mirror for K8s."""
        if not self._image_registry.url:
            return

        logger.info("Configuring image registry", url=self._image_registry.url)

        hosts_dir = "/etc/containerd/hosts.d/docker.io"
        cmd = Command(executable="mkdir", args=["-p", hosts_dir])
        await self.system.run(cmd)

        hosts_config = build_hosts_toml(self._image_registry)
        hosts_path = f"{hosts_dir}/hosts.toml"
        cmd = Command(
            executable="bash",
            args=["-c", f"cat > {hosts_path} << 'HOSTS_EOF'\n{hosts_config}HOSTS_EOF"],
        )
        await self.system.run(cmd)

    async def _restore_image_registry(self) -> None:
        """Remove the containerd hosts.d configuration written during prepare.

        The k8s snap uses host paths under `/etc/containerd/hosts.d/` that are
        not cleared when the snap is removed, so credentials embedded in
        `hosts.toml` would otherwise persist on disk after `concierge restore`.
        Failures are logged as warnings — restore has already done the heavy
        lifting and we should not fail it over a stray file.
        """
        if not self._image_registry.url:
            return

        hosts_dir = Path("/etc/containerd/hosts.d/docker.io")
        logger.debug("Removing image registry configuration", path=str(hosts_dir))
        try:
            await self.system.remove_path(hosts_dir)
        except Exception as e:
            logger.warning(
                "Failed to remove image registry configuration",
                path=str(hosts_dir),
                error=str(e),
            )

    async def _configure_image_registries(self) -> None:
        """Validate the image-registries entries and write a hosts.toml for each mirror.

        Credentials are applied at bootstrap, in `_bootstrap_cluster`.
        """
        if not self._image_registries:
            return

        validate_registries(self._image_registries, self._image_registry)
        await write_registry_mirrors(self.system, K8S_HOSTS_DIR, self._image_registries)

    async def _restore_image_registries(self) -> None:
        """Remove the image-registries mirror directories.

        The k8s snap's remove hook deletes the credentials that bootstrap copied into
        containerd's config.toml.
        """
        await remove_registry_mirrors(self.system, K8S_HOSTS_DIR, self._image_registries)

    async def _restore_containerd(self) -> None:
        """Restore containerd service if it was stopped during prepare."""
        # Check if containerd service exists
        try:
            cmd = Command(executable="systemctl", args=["cat", "containerd.service"])
            await self.system.run(cmd)
        except CommandError:
            # Service doesn't exist - nothing to restore
            return

        # Restart the service
        logger.debug("Restarting containerd service")
        try:
            cmd = Command(executable="systemctl", args=["start", "containerd.service"])
            await self.system.run(cmd)
            logger.debug("Successfully restarted containerd service")
        except CommandError as e:
            logger.warning("Failed to restart containerd service", error=str(e))


def build_k8s_bootstrap_config(
    registries: list[RegistryConfig], pod_cidr: str = "", service_cidr: str = ""
) -> bytes:
    """Build a `k8s bootstrap --file` config.

    The config enables the same features as a plain `k8s bootstrap`, because a config
    file replaces the defaults, adds any containerd registry credentials, and sets the
    pod and service CIDRs if given.
    """
    # Each feature gets its own mapping, because PyYAML writes a mapping that is
    # shared as an anchor and aliases, which k8s may not accept.
    features = ("network", "dns", "gateway", "local-storage")
    bootstrap_config: dict[str, Any] = {
        "cluster-config": {feature: {"enabled": True} for feature in features},
    }
    if has_registry_auth(registries):
        bootstrap_config["extra-node-containerd-config"] = {
            "plugins": {
                "io.containerd.grpc.v1.cri": {
                    "registry": {"configs": registry_auth_configs(registries)},
                },
            },
        }
    if pod_cidr:
        bootstrap_config["pod-cidr"] = pod_cidr
    if service_cidr:
        bootstrap_config["service-cidr"] = service_cidr
    return yaml.safe_dump(bootstrap_config, sort_keys=True).encode()
