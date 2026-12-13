"""Debian package handler for installing and managing apt packages."""

import logging
from typing import TYPE_CHECKING

from concierge.core.logging import get_logger
from concierge.system.command import Command, CommandError
from concierge.system.dryrun import is_dry_run
from concierge.system.helpers import run_exclusive

if TYPE_CHECKING:
    from concierge.system.worker import Worker

logger = get_logger(__name__)

# Environment variables that prevent apt/dpkg (and tools hooked into them,
# such as needrestart) from blocking on interactive prompts during unattended
# package operations. Without these, `apt-get install` can hang forever on a
# needrestart "which services should be restarted?" dialog, a debconf question,
# or a dpkg conffile conflict prompt.
_APT_ENV = [
    "DEBIAN_FRONTEND=noninteractive",
    "NEEDRESTART_MODE=a",
]


def apt_command(*args: str) -> Command:
    """Build an apt-get command that runs non-interactively."""
    return Command(executable="apt-get", args=["-y", *args], env=list(_APT_ENV))


class DebHandler:
    """Handler for managing Debian packages via apt.

    This handler can install and remove packages from the Ubuntu/Debian
    package archives using apt-get.
    """

    def __init__(self, system: Worker, packages: list[str]) -> None:
        """Initialize the DebHandler.

        Args:
            system: System worker for executing commands
            packages: List of package names to manage
        """
        self.packages = packages
        self.system = system

    async def prepare(self) -> None:
        """Install all configured packages.

        Raises:
            Exception: If package installation fails
        """
        if not self.packages:
            return

        # Update package cache first
        await self._update_apt_cache()

        # Install each package
        for package in self.packages:
            await self._install_package(package)

    async def restore(self) -> None:
        """Remove all configured packages.

        Raises:
            Exception: If package removal fails
        """
        # Remove each package
        for package in self.packages:
            await self._remove_package(package)

        # Clean up unused dependencies
        cmd = apt_command("autoremove")
        await run_exclusive(self.system, cmd)

    async def _update_apt_cache(self) -> None:
        """Update the apt package cache.

        Raises:
            Exception: If apt update fails
        """
        cmd = apt_command("update")
        await run_exclusive(self.system, cmd)

    async def _install_package(self, package: str) -> None:
        """Install a single package.

        Args:
            package: Package name to install

        Raises:
            Exception: If installation fails
        """
        # Force dpkg to keep the existing conffile on conflict (--force-confold)
        # unless there's a newer default (--force-confdef), so conffile conflicts
        # never prompt.
        cmd = apt_command(
            "install",
            "-o",
            "Dpkg::Options::=--force-confdef",
            "-o",
            "Dpkg::Options::=--force-confold",
            package,
        )
        await run_exclusive(self.system, cmd)

        await self._log_installed(package)

    async def _log_installed(self, package: str) -> None:
        """Log that a package was installed, including its version when it can be found.

        Args:
            package: Package name that was installed
        """
        # Skip the lookup when the log line wouldn't be shown.
        if not logger.isEnabledFor(logging.INFO):
            return

        # In a dry run nothing was installed, so there is no version to report.
        if is_dry_run(self.system):
            logger.info("Installed apt package", package=package)
            return

        try:
            version = await self._installed_version(package)
        except (CommandError, ValueError) as e:
            logger.debug("Could not look up apt package version", package=package, error=str(e))
            logger.info("Installed apt package", package=package)
            return

        logger.info("Installed apt package", package=package, version=version)

    async def _installed_version(self, package: str) -> str:
        """Get the version of a package that dpkg has installed.

        Args:
            package: Package name to look up

        Returns:
            The installed version

        Raises:
            CommandError: If dpkg-query fails
            ValueError: If the output is not a single version
        """
        # The lookup is best effort: apt accepts specs that dpkg-query doesn't, such as
        # "pkg=version" or a path to a .deb, so a failure here is expected.
        cmd = Command(
            executable="dpkg-query",
            args=["--show", "--showformat=${Version}\\n", package],
            read_only=True,
        )
        output = await self.system.run(cmd)

        # Each matching package gets its own line, so a name that matches more than one (a
        # glob, or a package installed for two architectures) can't glue its versions
        # together. Stderr is mixed into the output, so only trust exactly one line holding a
        # single token: Debian versions never contain whitespace.
        version = output.decode(errors="replace").strip()
        if not version or any(c.isspace() for c in version):
            raise ValueError(
                f"unexpected dpkg-query output for apt package '{package}': {output!r}"
            )

        return version

    async def _remove_package(self, package: str) -> None:
        """Remove a single package.

        Args:
            package: Package name to remove

        Raises:
            Exception: If removal fails
        """
        cmd = apt_command("remove", package)
        await run_exclusive(self.system, cmd)

        logger.info("Removed apt package", package=package)
