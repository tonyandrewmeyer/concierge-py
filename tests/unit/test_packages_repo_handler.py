"""Unit tests for the RepoHandler."""

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from concierge.config.models import ConciergeConfig, HostConfig, JujuConfig, RepositoryConfig
from concierge.core.plan import Plan
from concierge.packages.repo_handler import RepoHandler, validate_repository
from concierge.system.command import CommandError

if TYPE_CHECKING:
    from concierge.system.command import Command

TEST_KEY = (
    b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n\nmQINBGO9\n-----END PGP PUBLIC KEY BLOCK-----\n"
)

HASHICORP = RepositoryConfig(
    url="https://apt.releases.hashicorp.com",
    key="https://apt.releases.hashicorp.com/gpg",
    components=["main"],
)
DEADSNAKES = RepositoryConfig(ppa="deadsnakes/ppa")
HASHICORP_SOURCES = Path("/etc/apt/sources.list.d/concierge-hashicorp.sources")
HASHICORP_UPDATE = [
    "-y",
    "update",
    "--error-on=any",
    "-o",
    f"Dir::Etc::sourcelist={HASHICORP_SOURCES}",
    "-o",
    "Dir::Etc::sourceparts=-",
    "-o",
    "APT::Get::List-Cleanup=0",
]


def _make_worker(
    key: bytes = TEST_KEY, update_error: Exception | None = None
) -> tuple[MagicMock, list[Command]]:
    commands: list[Command] = []

    async def run(cmd: Command) -> bytes:
        commands.append(cmd)
        if cmd.executable == "curl":
            return key
        if cmd.executable == "apt-get" and update_error is not None:
            raise update_error
        return b""

    worker = MagicMock()
    worker.run = AsyncMock(side_effect=run)
    worker.read_file = AsyncMock(return_value=b'NAME="Ubuntu"\nVERSION_CODENAME=noble\n')
    worker.write_file = AsyncMock()
    worker.remove_path = AsyncMock()
    return worker, commands


def _argv(commands: list[Command]) -> list[list[str]]:
    return [[c.executable, *c.args] for c in commands]


class TestRepoHandlerPrepare:
    """Tests for adding repositories."""

    @pytest.mark.asyncio
    async def test_prepare_adds_ppa_and_url_repository(self) -> None:
        worker, commands = _make_worker()

        await RepoHandler(worker, {"hashicorp": HASHICORP, "deadsnakes": DEADSNAKES}).prepare()

        assert _argv(commands) == [
            ["timeout", "180", "add-apt-repository", "-y", "-n", "ppa:deadsnakes/ppa"],
            [
                "curl",
                "-fsSL",
                "--proto",
                "=https",
                "--max-time",
                "30",
                "https://apt.releases.hashicorp.com/gpg",
            ],
            ["apt-get", *HASHICORP_UPDATE],
        ]
        assert commands[1].read_only
        assert commands[2].env == ["DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_MODE=a"]

        worker.write_file.assert_awaited_once()
        path, contents = worker.write_file.await_args.args
        assert path == HASHICORP_SOURCES
        assert worker.write_file.await_args.kwargs == {"mode": 0o644}
        assert contents.decode() == (
            "Types: deb\n"
            "URIs: https://apt.releases.hashicorp.com\n"
            "Suites: noble\n"
            "Components: main\n"
            "Signed-By:\n"
            " -----BEGIN PGP PUBLIC KEY BLOCK-----\n"
            " .\n"
            " mQINBGO9\n"
            " -----END PGP PUBLIC KEY BLOCK-----\n"
        )

    @pytest.mark.asyncio
    async def test_explicit_suite_skips_os_release(self) -> None:
        worker, _ = _make_worker()
        repo = RepositoryConfig(
            url="https://example.com/apt",
            key="https://example.com/key.asc",
            suite="stable",
            components=["main", "extra"],
        )

        await RepoHandler(worker, {"example": repo}).prepare()

        worker.read_file.assert_not_awaited()
        contents = worker.write_file.await_args.args[1].decode()
        assert "Suites: stable\nComponents: main extra\n" in contents

    @pytest.mark.asyncio
    async def test_quoted_codename(self) -> None:
        worker, _ = _make_worker()
        worker.read_file = AsyncMock(return_value=b'VERSION_CODENAME="jammy"\n')

        await RepoHandler(worker, {"hashicorp": HASHICORP}).prepare()

        assert "Suites: jammy\n" in worker.write_file.await_args.args[1].decode()

    @pytest.mark.asyncio
    async def test_missing_codename(self) -> None:
        worker, _ = _make_worker()
        worker.read_file = AsyncMock(return_value=b'NAME="Ubuntu"\n')

        with pytest.raises(RuntimeError, match="no VERSION_CODENAME"):
            await RepoHandler(worker, {"hashicorp": HASHICORP}).prepare()

    @pytest.mark.asyncio
    async def test_bad_repository_is_removed(self) -> None:
        worker, _ = _make_worker(update_error=CommandError("apt-get update", 100, ""))

        with pytest.raises(RuntimeError, match="apt cannot use the repository"):
            await RepoHandler(worker, {"hashicorp": HASHICORP}).prepare()

        worker.remove_path.assert_awaited_once_with(HASHICORP_SOURCES)

    @pytest.mark.asyncio
    async def test_key_that_is_not_armored_is_rejected(self) -> None:
        worker, _ = _make_worker(key=b"\x99\x02\x0d")

        with pytest.raises(RuntimeError, match="not an ASCII-armored PGP public key"):
            await RepoHandler(worker, {"hashicorp": HASHICORP}).prepare()

        worker.write_file.assert_not_awaited()


class TestRepoHandlerRestore:
    """Tests for removing repositories."""

    @pytest.mark.asyncio
    async def test_restore_removes_ppa_and_sources_file(self) -> None:
        worker, commands = _make_worker()

        await RepoHandler(worker, {"hashicorp": HASHICORP, "deadsnakes": DEADSNAKES}).restore()

        assert _argv(commands) == [
            ["timeout", "180", "add-apt-repository", "-y", "-n", "-r", "ppa:deadsnakes/ppa"],
        ]
        worker.remove_path.assert_awaited_once_with(HASHICORP_SOURCES)


_VALID = RepositoryConfig(
    url="https://example.com/apt",
    key="https://example.com/key.asc",
    suite="stable",
    components=["main"],
)


class TestValidateRepository:
    """Tests for repository validation."""

    def test_valid_repositories(self) -> None:
        validate_repository("example", _VALID)
        validate_repository("deadsnakes", DEADSNAKES)

    @pytest.mark.parametrize(
        ("name", "repo", "message"),
        [
            ("../evil", _VALID, "invalid repository name"),
            (
                "r",
                RepositoryConfig(url="example.com", key=_VALID.key, components=["main"]),
                "url must start with",
            ),
            (
                "r",
                RepositoryConfig(
                    url=_VALID.url, key="http://example.com/key.asc", components=["main"]
                ),
                "key must be an https:// URL",
            ),
            (
                "r",
                RepositoryConfig(url=_VALID.url, key=_VALID.key, suite="stable"),
                "at least one component",
            ),
            ("r", RepositoryConfig(), "either ppa or url must be set"),
            (
                "r",
                RepositoryConfig(ppa="deadsnakes/ppa", url=_VALID.url),
                "ppa cannot be combined",
            ),
            (
                "r",
                RepositoryConfig(ppa="deadsnakes/ppa --foo"),
                "ppa must be in the form user/name",
            ),
            (
                "r",
                RepositoryConfig(
                    url=_VALID.url,
                    key=_VALID.key,
                    suite="stable\nTrusted: yes",
                    components=["main"],
                ),
                "cannot contain whitespace",
            ),
            (
                "r",
                RepositoryConfig(url=_VALID.url, key=_VALID.key, components=["main contrib"]),
                "cannot contain whitespace",
            ),
        ],
    )
    def test_invalid_repositories(self, name: str, repo: RepositoryConfig, message: str) -> None:
        with pytest.raises(ValueError, match=message):
            validate_repository(name, repo)


class TestHostRepositoriesConfig:
    """Tests for parsing host.repositories."""

    def test_from_dict(self) -> None:
        host = HostConfig.from_dict(
            {
                "repositories": {
                    "hashicorp": {
                        "url": "https://apt.releases.hashicorp.com",
                        "key": "https://apt.releases.hashicorp.com/gpg",
                        "components": ["main"],
                    },
                    "deadsnakes": {"ppa": "deadsnakes/ppa"},
                },
                "packages": ["terraform"],
            }
        )

        assert host.repositories == {"hashicorp": HASHICORP, "deadsnakes": DEADSNAKES}
        assert host.packages == ["terraform"]


class TestPlanRepositories:
    """Tests that the plan wraps the debs with the repositories."""

    @staticmethod
    def _config() -> ConciergeConfig:
        return ConciergeConfig(
            juju=JujuConfig(disable=True),
            host=HostConfig(packages=["terraform"], repositories={"deadsnakes": DEADSNAKES}),
        )

    @pytest.mark.parametrize(
        ("action", "expected"),
        [
            (
                "prepare",
                [
                    ["timeout", "180", "add-apt-repository", "-y", "-n", "ppa:deadsnakes/ppa"],
                    ["apt-get", "-y", "update"],
                    [
                        "apt-get",
                        "-y",
                        "install",
                        "-o",
                        "Dpkg::Options::=--force-confdef",
                        "-o",
                        "Dpkg::Options::=--force-confold",
                        "terraform",
                    ],
                    ["dpkg-query", "--show", "--showformat=${Version}\\n", "terraform"],
                ],
            ),
            (
                "restore",
                [
                    ["apt-get", "-y", "remove", "terraform"],
                    ["apt-get", "-y", "autoremove"],
                    [
                        "timeout",
                        "180",
                        "add-apt-repository",
                        "-y",
                        "-n",
                        "-r",
                        "ppa:deadsnakes/ppa",
                    ],
                ],
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_repositories_wrap_debs(self, action: str, expected: list[list[str]]) -> None:
        worker, commands = _make_worker()

        with patch("concierge.core.plan.create_provider", return_value=None):
            plan = Plan(self._config(), worker)
            await plan.execute(action)

        assert _argv(commands) == expected

    @pytest.mark.asyncio
    async def test_invalid_repository_fails_validation(self) -> None:
        worker, commands = _make_worker()
        config = self._config()
        config.host.repositories = {"bad": RepositoryConfig()}

        with patch("concierge.core.plan.create_provider", return_value=None):
            plan = Plan(config, worker)
            with pytest.raises(ValueError, match="either ppa or url must be set"):
                await plan.execute("prepare")

        assert commands == []
