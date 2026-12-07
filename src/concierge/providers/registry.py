"""Shared image registry configuration for containerd-based providers."""

import base64
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from concierge.core.logging import get_logger

if TYPE_CHECKING:
    from pathlib import Path

    from concierge.config.models import ImageRegistryConfig, RegistryConfig
    from concierge.system.worker import Worker

logger = get_logger(__name__)

# The registry name is used as a directory name under containerd's hosts
# directory, so anything other than a hostname with an optional port is rejected.
_REGISTRY_HOST_PATTERN = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]+)?")


def build_hosts_toml(registry: ImageRegistryConfig) -> str:
    """Build containerd hosts.toml configuration for a registry mirror."""
    lines = [
        f'server = "{registry.url}"',
        "",
        f'[host."{registry.url}"]',
        '  capabilities = ["pull", "resolve"]',
    ]
    if registry.username:
        lines.append(f'  [host."{registry.url}".header]')
        credentials = base64.b64encode(
            f"{registry.username}:{registry.password}".encode()
        ).decode()
        lines.append(f'    Authorization = ["Basic {credentials}"]')
    return "\n".join(lines) + "\n"


def is_valid_registry_host(registry: str) -> bool:
    """Check that a registry name is a hostname with an optional port."""
    return _REGISTRY_HOST_PATTERN.fullmatch(registry) is not None


def validate_registries(registries: list[RegistryConfig], legacy: ImageRegistryConfig) -> None:
    """Check the image-registries entries for a provider.

    Args:
        registries: The provider's image-registries entries.
        legacy: The provider's image-registry config, which configures docker.io and so
            can't be combined with a docker.io entry.

    Raises:
        ValueError: If an entry is invalid.
    """
    seen: set[str] = {"docker.io"} if legacy.url else set()
    auth_hosts: dict[str, str] = {}
    for r in registries:
        if not is_valid_registry_host(r.registry):
            raise ValueError(
                f"image-registries entry has an invalid registry {r.registry!r}: "
                "expected a hostname such as ghcr.io"
            )
        if r.registry in seen:
            raise ValueError(
                f"image-registries has more than one entry for registry {r.registry!r} "
                "(image-registry, if set, configures docker.io)"
            )
        seen.add(r.registry)

        if bool(r.username) != bool(r.password):
            raise ValueError(
                f"image-registries entry for {r.registry!r} must set both username and "
                "password, or neither"
            )
        if not r.mirror and not r.username:
            raise ValueError(
                f"image-registries entry for {r.registry!r} must set a mirror, credentials, "
                "or both"
            )
        if r.mirror:
            parts = urlsplit(r.mirror)
            if not parts.scheme or not parts.netloc:
                raise ValueError(
                    f"image-registries entry for {r.registry!r} has an invalid mirror "
                    f"{r.mirror!r}: expected a URL such as https://mirror.example.com"
                )
        if r.username:
            # containerd keys credentials by host, so two entries can't set
            # credentials for the same one.
            host = registry_auth_host(r)
            if host in auth_hosts:
                raise ValueError(
                    f"image-registries entries for {auth_hosts[host]!r} and {r.registry!r} "
                    f"both set credentials for {host!r}"
                )
            auth_hosts[host] = r.registry


def has_registry_auth(registries: list[RegistryConfig]) -> bool:
    """Check whether any image-registries entry has credentials."""
    return any(r.username for r in registries)


def registry_auth_host(registry: RegistryConfig) -> str:
    """Return the endpoint host that containerd looks the entry's credentials up by.

    containerd authenticates to the endpoint it pulls from, so this is the mirror's
    host if there is a mirror, and registry-1.docker.io for Docker Hub.
    """
    if registry.mirror:
        # The host keeps any port but not any userinfo, as containerd's endpoint does.
        host = urlsplit(registry.mirror).netloc.rpartition("@")[2]
        if host:
            return host
    if registry.registry == "docker.io":
        return "registry-1.docker.io"
    return registry.registry


async def write_registry_mirrors(
    system: Worker, hosts_base: Path, registries: list[RegistryConfig]
) -> None:
    """Write a containerd hosts.toml under hosts_base for each entry with a mirror."""
    for r in registries:
        if not r.mirror:
            continue

        logger.info("Configuring image registry mirror", registry=r.registry, mirror=r.mirror)

        hosts_dir = hosts_base / r.registry
        await system.mkdir_all(hosts_dir)
        contents = build_mirror_hosts_toml(r.mirror).encode()
        await system.write_file(hosts_dir / "hosts.toml", contents)


async def remove_registry_mirrors(
    system: Worker, hosts_base: Path, registries: list[RegistryConfig]
) -> None:
    """Remove the directories that write_registry_mirrors wrote.

    Failures are logged as warnings rather than failing restore.
    """
    for r in registries:
        # Restore doesn't validate the cached config, so a name that isn't a
        # hostname must not be joined into a path to remove.
        if not r.mirror or not is_valid_registry_host(r.registry):
            continue
        hosts_dir = hosts_base / r.registry
        logger.debug("Removing image registry configuration", path=str(hosts_dir))
        try:
            await system.remove_path(hosts_dir)
        except Exception as e:
            logger.warning(
                "Failed to remove image registry configuration",
                path=str(hosts_dir),
                error=str(e),
            )


def build_mirror_hosts_toml(mirror: str) -> str:
    """Build a containerd hosts.toml that pulls through the given mirror.

    There is no `server` line, so containerd falls back to the registry itself if the
    mirror can't serve an image.
    """
    return f'[host.{toml_string(mirror)}]\ncapabilities = ["pull", "resolve"]\n'


def build_registry_auth_toml(registries: list[RegistryConfig]) -> str:
    """Build containerd CRI `registry.configs` auth tables for entries with credentials."""
    lines: list[str] = []
    for r in registries:
        if not r.username:
            continue
        host = toml_string(registry_auth_host(r))
        lines.append(f'[plugins."io.containerd.grpc.v1.cri".registry.configs.{host}.auth]')
        lines.append(f"  username = {toml_string(r.username)}")
        lines.append(f"  password = {toml_string(r.password)}")
    return "".join(f"{line}\n" for line in lines)


def registry_auth_configs(registries: list[RegistryConfig]) -> dict[str, Any]:
    """Return the containerd `registry.configs` map for entries with credentials."""
    return {
        registry_auth_host(r): {"auth": {"username": r.username, "password": r.password}}
        for r in registries
        if r.username
    }


def toml_string(s: str) -> str:
    """Quote a string as a TOML basic string."""
    out = ['"']
    for c in s:
        if c == '"':
            out.append('\\"')
        elif c == "\\":
            out.append("\\\\")
        elif ord(c) < 0x20 or ord(c) == 0x7F:
            out.append(f"\\u{ord(c):04X}")
        else:
            out.append(c)
    out.append('"')
    return "".join(out)
