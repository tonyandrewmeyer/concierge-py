"""Unit tests for the RepoHandler."""

import json
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from concierge.config.models import ConciergeConfig, HostConfig, JujuConfig, RepositoryConfig
from concierge.core.plan import Plan
from concierge.packages.repo_handler import RepoHandler, validate_repository
from concierge.system.command import CommandError

if TYPE_CHECKING:
    from collections.abc import Callable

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
DEADSNAKES_SOURCES = Path("/etc/apt/sources.list.d/concierge-deadsnakes.sources")
LAUNCHPAD_KEY_URL = (
    "https://api.launchpad.net/devel/~deadsnakes/+archive/ubuntu/ppa?ws.op=getSigningKeyData"
)
CURL = [
    "curl",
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
]
PRINT_URIS = ["apt-get", "-y", "update", "--print-uris"]
SIGNED_BY = (
    "Signed-By:\n"
    " -----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    " .\n"
    " mQINBGO9\n"
    " -----END PGP PUBLIC KEY BLOCK-----\n"
)


def _update(path: Path) -> list[str]:
    return [
        "-y",
        "update",
        "--error-on=any",
        "-o",
        f"Dir::Etc::sourcelist={path}",
        "-o",
        "Dir::Etc::sourceparts=-",
        "-o",
        "APT::Get::List-Cleanup=0",
    ]


HASHICORP_UPDATE = _update(HASHICORP_SOURCES)


def _make_worker(
    key: bytes = TEST_KEY,
    update_error: Exception | None = None,
    fail: Callable[[Command], Exception | None] = lambda _: None,
) -> tuple[MagicMock, list[Command]]:
    commands: list[Command] = []

    async def run(cmd: Command) -> bytes:
        commands.append(cmd)
        if (error := fail(cmd)) is not None:
            raise error
        if cmd.executable == "curl":
            # Launchpad returns the armored key as a JSON string.
            if cmd.args[-1] == LAUNCHPAD_KEY_URL:
                return json.dumps(key.decode()).encode()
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
            [*CURL, LAUNCHPAD_KEY_URL],
            ["apt-get", *_update(DEADSNAKES_SOURCES)],
            PRINT_URIS,
            [*CURL, "https://apt.releases.hashicorp.com/gpg"],
            ["apt-get", *HASHICORP_UPDATE],
            PRINT_URIS,
        ]
        assert commands[0].read_only
        assert commands[3].read_only
        assert commands[4].env == ["DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_MODE=a"]

        written = {
            call.args[0]: call.args[1].decode() for call in worker.write_file.await_args_list
        }
        assert all(call.kwargs == {"mode": 0o644} for call in worker.write_file.await_args_list)
        assert written == {
            HASHICORP_SOURCES: (
                "Types: deb\n"
                "URIs: https://apt.releases.hashicorp.com\n"
                "Suites: noble\n"
                "Components: main\n" + SIGNED_BY
            ),
            DEADSNAKES_SOURCES: (
                "Types: deb\n"
                "URIs: https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu\n"
                "Suites: noble\n"
                "Components: main\n" + SIGNED_BY
            ),
        }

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
    async def test_conflicting_source_is_removed(self) -> None:
        # apt exits 100 when two sources set different Signed-By values for the same url.
        worker, _ = _make_worker(
            fail=lambda cmd: (
                CommandError("apt-get update --print-uris", 100, "")
                if "--print-uris" in cmd.args
                else None
            )
        )

        with pytest.raises(RuntimeError, match="check for a conflicting entry"):
            await RepoHandler(worker, {"deadsnakes": DEADSNAKES}).prepare()

        worker.remove_path.assert_awaited_once_with(DEADSNAKES_SOURCES)

    @pytest.mark.asyncio
    async def test_ppa_without_release_is_removed(self) -> None:
        worker, _ = _make_worker(update_error=CommandError("apt-get update", 100, ""))

        with pytest.raises(RuntimeError, match="check that the PPA has packages for noble"):
            await RepoHandler(worker, {"deadsnakes": DEADSNAKES}).prepare()

        worker.remove_path.assert_awaited_once_with(DEADSNAKES_SOURCES)

    @pytest.mark.asyncio
    async def test_missing_ppa(self) -> None:
        # curl retries transient errors itself; a 404 from Launchpad exits 22 at once.
        worker, commands = _make_worker(
            fail=lambda cmd: CommandError("curl", 22, "") if cmd.executable == "curl" else None
        )

        with pytest.raises(RuntimeError, match="check that the PPA exists"):
            await RepoHandler(worker, {"deadsnakes": DEADSNAKES}).prepare()

        assert _argv(commands) == [[*CURL, LAUNCHPAD_KEY_URL]]
        worker.write_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_key(self) -> None:
        worker, _ = _make_worker(
            fail=lambda cmd: CommandError("curl", 22, "") if cmd.executable == "curl" else None
        )

        with pytest.raises(RuntimeError, match="check its key url"):
            await RepoHandler(worker, {"hashicorp": HASHICORP}).prepare()

        worker.write_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unexpected_launchpad_response(self) -> None:
        worker, _ = _make_worker()

        async def run(cmd: Command) -> bytes:
            return b"<html>" if cmd.executable == "curl" else b""

        worker.run = AsyncMock(side_effect=run)

        with pytest.raises(RuntimeError, match="unexpected signing key response from Launchpad"):
            await RepoHandler(worker, {"deadsnakes": DEADSNAKES}).prepare()

        worker.write_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_key_that_is_not_armored_is_rejected(self) -> None:
        worker, _ = _make_worker(key=b"\x99\x02\x0d")

        with pytest.raises(RuntimeError, match="not an ASCII-armored PGP public key"):
            await RepoHandler(worker, {"hashicorp": HASHICORP}).prepare()

        worker.write_file.assert_not_awaited()


class TestRepoHandlerRestore:
    """Tests for removing repositories."""

    @pytest.mark.asyncio
    async def test_restore_removes_only_concierge_sources_files(self) -> None:
        worker, commands = _make_worker()

        await RepoHandler(worker, {"hashicorp": HASHICORP, "deadsnakes": DEADSNAKES}).restore()

        # Only Concierge's own files are removed, so a PPA added before prepare stays.
        assert commands == []
        assert [call.args[0] for call in worker.remove_path.await_args_list] == [
            DEADSNAKES_SOURCES,
            HASHICORP_SOURCES,
        ]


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
                    [*CURL, LAUNCHPAD_KEY_URL],
                    ["apt-get", *_update(DEADSNAKES_SOURCES)],
                    PRINT_URIS,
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
