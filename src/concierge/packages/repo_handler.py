"""Handler for adding and removing third-party apt repositories."""

import dataclasses
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from concierge.core.logging import get_logger
from concierge.packages.deb_handler import apt_command
from concierge.system.command import Command, CommandError
from concierge.system.helpers import run_exclusive

if TYPE_CHECKING:
    from concierge.config.models import RepositoryConfig
    from concierge.system.worker import Worker

logger = get_logger(__name__)

SOURCES_DIR = Path("/etc/apt/sources.list.d")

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
            # Only Concierge's own file is removed, so a PPA set up before prepare stays.
            try:
                await self.system.remove_path(sources_path(name))
            except Exception as e:
                raise RuntimeError(f"failed to remove apt repository '{name}': {e}") from e
            logger.info("Removed apt repository", repository=name)

    async def _add_repo(self, name: str, repo: RepositoryConfig) -> None:
        if repo.ppa:
            user, _, ppa = repo.ppa.partition("/")
            repo = dataclasses.replace(
                repo,
                url=f"https://ppa.launchpadcontent.net/{repo.ppa}/ubuntu",
                # The signing key is only exposed on the devel API.
                key=(
                    f"https://api.launchpad.net/devel/~{user}/+archive/ubuntu/{ppa}"
                    "?ws.op=getSigningKeyData"
                ),
                components=["main"],
            )

        path = sources_path(name)
        suite = repo.suite or await self._release_codename()

        # Read-only so that dry-run still fetches and validates the key. --proto also
        # applies to redirects, so the key can't be served over plain HTTP. Each attempt
        # is limited because by default curl waits minutes for an unreachable host. curl
        # retries only transient errors, such as DNS not being up yet on a fresh boot, so a
        # missing key or PPA fails on the first attempt. -S is left out because it would
        # print each failed attempt's error in front of the key.
        cmd = Command(
            executable="curl",
            args=[
                "-fsL",
                "--proto",
                "=https",
                "--max-time",
                "30",
                "--retry",
                "10",
                "--retry-connrefused",
                "--retry-max-time",
                "60",
                repo.key,
            ],
            read_only=True,
        )
        try:
            key = await self.system.run(cmd)
        except CommandError as e:
            hint = "check that the PPA exists" if repo.ppa else "check its key url"
            raise RuntimeError(
                f"failed to download signing key from '{repo.key}', {hint}: {e}"
            ) from e
        if repo.ppa:
            # Launchpad returns the armored key as a JSON string.
            try:
                armored = json.loads(key)
            except ValueError as e:
                raise RuntimeError(f"unexpected signing key response from Launchpad: {e}") from e
            if not isinstance(armored, str):
                raise RuntimeError("unexpected signing key response from Launchpad: not a string")
            key = armored.encode()
        key = key.strip()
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
            hint = (
                f"check that the PPA has packages for {suite}"
                if repo.ppa
                else "check its url, suite and key"
            )
            raise RuntimeError(f"apt cannot use the repository, {hint}: {e}") from e

        # The update above can't see a clash with the host's sources, such as the same url
        # with another Signed-By. --print-uris parses them all without downloading anything.
        cmd = apt_command("update", "--print-uris")
        try:
            await run_exclusive(self.system, cmd)
        except CommandError as e:
            await self.system.remove_path(path)
            raise RuntimeError(
                "apt cannot read the host's sources with this repository added, check for a "
                f"conflicting entry such as the same url with another Signed-By: {e}"
            ) from e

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
