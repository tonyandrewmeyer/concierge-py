"""Handler for adding and removing third-party apt repositories."""

import re
from pathlib import Path
from typing import TYPE_CHECKING

from concierge.core.logging import get_logger
from concierge.packages.deb_handler import apt_command
from concierge.system.command import Command, CommandError
from concierge.system.helpers import run_exclusive, run_with_retries

if TYPE_CHECKING:
    from concierge.config.models import RepositoryConfig
    from concierge.system.worker import Worker

logger = get_logger(__name__)

SOURCES_DIR = Path("/etc/apt/sources.list.d")

# Commands that use the network are retried, because they can fail on a freshly
# booted machine before DNS is up. Launchpad often takes tens of seconds to answer
# add-apt-repository, so PPAs get a longer retry window than key downloads.
_KEY_RETRY_MS = 60 * 1000
_PPA_RETRY_MS = 5 * 60 * 1000

# Repository names end up in a file name, so they must not be able to escape SOURCES_DIR.
_VALID_REPO_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

_VALID_PPA = re.compile(r"[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*")

_PGP_KEY_HEADER = b"-----BEGIN PGP PUBLIC KEY BLOCK-----"


def validate_repository(name: str, repo: RepositoryConfig) -> None:
    """Check a repository's configuration without touching the host.

    Raises:
        ValueError: If the name or configuration is invalid
    """
    if not _VALID_REPO_NAME.fullmatch(name):
        raise ValueError(f"invalid repository name '{name}'")

    if repo.ppa:
        if repo.url or repo.key or repo.suite or repo.components:
            raise ValueError(
                f"repository '{name}': ppa cannot be combined with url, key, suite or components"
            )
        if not _VALID_PPA.fullmatch(repo.ppa):
            raise ValueError(
                f"repository '{name}': ppa must be in the form user/name, got '{repo.ppa}'"
            )
        return

    if not repo.url:
        raise ValueError(f"repository '{name}': either ppa or url must be set")
    if not repo.url.startswith(("https://", "http://")):
        raise ValueError(
            f"repository '{name}': url must start with https:// or http://, got '{repo.url}'"
        )
    if not repo.key.startswith("https://"):
        raise ValueError(f"repository '{name}': key must be an https:// URL, got '{repo.key}'")
    if not repo.components:
        raise ValueError(f"repository '{name}': at least one component is required")

    # These values go into the sources file, where a space would add another
    # value and a newline another field, such as "Trusted: yes".
    for value in [repo.url, repo.suite, *repo.components]:
        if any(c.isspace() for c in value):
            raise ValueError(
                f"repository '{name}': url, suite and components cannot contain whitespace, "
                f"got {value!r}"
            )


def sources_path(name: str) -> Path:
    """Return the path of the deb822 sources file that Concierge owns for a repository."""
    return SOURCES_DIR / f"concierge-{name}.sources"


def sources_file(url: str, suite: str, components: list[str], key: str) -> str:
    """Render a deb822 sources file with the signing key embedded in Signed-By."""
    lines = [
        "Types: deb",
        f"URIs: {url}",
        f"Suites: {suite}",
        f"Components: {' '.join(components)}",
        "Signed-By:",
    ]
    # deb822 continuation lines are indented, and empty lines are written as " .".
    lines.extend(f" {line or '.'}" for line in key.splitlines())
    return "\n".join(lines) + "\n"


class RepoHandler:
    """Handler that adds or removes a set of third-party apt repositories."""

    def __init__(self, system: Worker, repos: dict[str, RepositoryConfig]) -> None:
        """Initialize the RepoHandler.

        Args:
            system: System worker for executing commands
            repos: Repositories to manage, keyed by name
        """
        self.repos = repos
        self.system = system

    async def prepare(self) -> None:
        """Add the configured repositories to the host's apt sources.

        Raises:
            RuntimeError: If a repository cannot be added
        """
        for name in sorted(self.repos):
            try:
                await self._add_repo(name, self.repos[name])
            except Exception as e:
                raise RuntimeError(f"failed to add apt repository '{name}': {e}") from e
            logger.info("Added apt repository", repository=name)

    async def restore(self) -> None:
        """Remove the configured repositories from the host's apt sources.

        Raises:
            RuntimeError: If a repository cannot be removed
        """
        for name in sorted(self.repos):
            try:
                await self._remove_repo(name, self.repos[name])
            except Exception as e:
                raise RuntimeError(f"failed to remove apt repository '{name}': {e}") from e
            logger.info("Removed apt repository", repository=name)

    async def _add_repo(self, name: str, repo: RepositoryConfig) -> None:
        if repo.ppa:
            await self._run_add_apt_repository(f"ppa:{repo.ppa}")
            return

        path = sources_path(name)
        suite = repo.suite or await self._release_codename()

        # Read-only so that dry-run still fetches and validates the key. --proto also
        # applies to redirects, so the key can't be served over plain HTTP. Each attempt
        # is limited because by default curl waits minutes for an unreachable host.
        cmd = Command(
            executable="curl",
            args=["-fsSL", "--proto", "=https", "--max-time", "30", repo.key],
            read_only=True,
        )
        try:
            key = (await run_with_retries(self.system, cmd, _KEY_RETRY_MS)).strip()
        except CommandError as e:
            raise RuntimeError(f"failed to download signing key: {e}") from e
        if not key.startswith(_PGP_KEY_HEADER):
            raise RuntimeError(
                f"signing key at '{repo.key}' is not an ASCII-armored PGP public key"
            )

        contents = sources_file(repo.url, suite, repo.components, key.decode())
        # Sources files are world-readable so that apt works for unprivileged users too.
        await self.system.write_file(path, contents.encode(), mode=0o644)

        # Update this repository on its own, so a wrong url, suite or key fails here
        # and is removed again, rather than breaking every apt-get update on the host.
        cmd = apt_command(
            "update",
            "--error-on=any",
            "-o",
            f"Dir::Etc::sourcelist={path}",
            "-o",
            "Dir::Etc::sourceparts=-",
            "-o",
            "APT::Get::List-Cleanup=0",
        )
        try:
            await run_exclusive(self.system, cmd)
        except CommandError as e:
            await self.system.remove_path(path)
            raise RuntimeError(
                f"apt cannot use the repository, check its url, suite and key: {e}"
            ) from e

    async def _remove_repo(self, name: str, repo: RepositoryConfig) -> None:
        if repo.ppa:
            await self._run_add_apt_repository("-r", f"ppa:{repo.ppa}")
            return
        await self.system.remove_path(sources_path(name))

    async def _run_add_apt_repository(self, *args: str) -> None:
        # The apt cache is not updated here (-n) because the deb handler does that before
        # installing. The command runs under timeout because launchpadlib has no network
        # timeout and hangs forever on a stalled connection.
        cmd = Command(executable="timeout", args=["180", "add-apt-repository", "-y", "-n", *args])
        await run_with_retries(self.system, cmd, _PPA_RETRY_MS)

    async def _release_codename(self) -> str:
        """Return the host's release codename, for example "noble"."""
        try:
            os_release = (await self.system.read_file(Path("/etc/os-release"))).decode()
        except OSError as e:
            raise RuntimeError(f"failed to read release codename: {e}") from e
        for line in os_release.splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key == "VERSION_CODENAME" and value:
                return value.strip('"')
        raise RuntimeError("no VERSION_CODENAME in /etc/os-release")
