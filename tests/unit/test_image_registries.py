"""Unit tests for the image-registries configuration of the k8s and MicroK8s providers."""

import logging
from pathlib import Path
from typing import ClassVar
from unittest.mock import AsyncMock

import pytest
import yaml

from concierge.config.loader import load_config
from concierge.config.models import (
    ConciergeConfig,
    ConfigOverrides,
    ImageRegistryConfig,
    K8sConfig,
    MicroK8sConfig,
    ProviderConfig,
    RegistryConfig,
)
from concierge.providers import k8s as k8s_module
from concierge.providers.k8s import K8S_BOOTSTRAP_CONFIG_PATH, K8s
from concierge.providers.microk8s import (
    MICROK8S_CONTAINERD_TEMPLATE,
    MICROK8S_REGISTRIES_BEGIN,
    MicroK8s,
    append_microk8s_registries,
    strip_microk8s_registries,
)
from concierge.providers.registry import (
    build_registry_auth_toml,
    registry_auth_host,
    toml_string,
    validate_registries,
)
from concierge.system.command import Command, CommandError

# A Docker Hub mirror plus ghcr.io pull credentials: the case from
# https://github.com/canonical/concierge/issues/181.
DOCKER_MIRROR = RegistryConfig(registry="docker.io", mirror="https://mirror.example.com")
GHCR_AUTH = RegistryConfig(registry="ghcr.io", username="ghcr-user", password="ghcr-token")
REQUESTER_REGISTRIES = [DOCKER_MIRROR, GHCR_AUTH]

MIRROR_HOSTS_TOML = '[host."https://mirror.example.com"]\ncapabilities = ["pull", "resolve"]\n'

K8S_REQUESTER_BOOTSTRAP_CONFIG = {
    "cluster-config": {
        "dns": {"enabled": True},
        "gateway": {"enabled": True},
        "local-storage": {"enabled": True},
        "network": {"enabled": True},
    },
    "extra-node-containerd-config": {
        "plugins": {
            "io.containerd.grpc.v1.cri": {
                "registry": {
                    "configs": {
                        "ghcr.io": {"auth": {"username": "ghcr-user", "password": "ghcr-token"}}
                    }
                }
            }
        }
    },
}

MICROK8S_BASE_TEMPLATE = """version = 2

[plugins."io.containerd.grpc.v1.cri".registry]
  config_path = "${SNAP_DATA}/args/certs.d"
"""

MICROK8S_REQUESTER_TEMPLATE = (
    MICROK8S_BASE_TEMPLATE
    + """
# BEGIN concierge image-registries (managed by concierge, do not edit)
[plugins."io.containerd.grpc.v1.cri".registry.configs."ghcr.io".auth]
  username = "ghcr-user"
  password = "ghcr-token"
# END concierge image-registries
"""
)

RESTART_CONTAINERD = "systemctl restart snap.microk8s.daemon-containerd.service"
HOME = Path("/home/test-user")


class FakeWorker:
    """An in-memory worker that records the files and commands a provider touches."""

    def __init__(self, *, bootstrapped: bool = True) -> None:
        self.bootstrapped = bootstrapped
        self.files: dict[Path, bytes] = {}
        self.written: dict[Path, bytes] = {}
        self.created_dirs: list[Path] = []
        self.removed: list[Path] = []
        self.commands: list[str] = []

    async def run(self, cmd: Command) -> bytes:
        command = " ".join([cmd.executable, *cmd.args])
        self.commands.append(command)
        if command == "k8s status" and not self.bootstrapped:
            raise CommandError(command, 1, "Error: The node is not part of a Kubernetes cluster.")
        return b""

    async def read_file(self, filepath: Path) -> bytes:
        if filepath not in self.files:
            raise FileNotFoundError(f"File '{filepath}' does not exist")
        return self.files[filepath]

    async def write_file(self, filepath: Path, contents: bytes) -> None:
        self.files[filepath] = contents
        self.written[filepath] = contents

    async def mkdir_all(self, dirpath: Path) -> None:
        self.created_dirs.append(dirpath)

    async def remove_path(self, filepath: Path) -> None:
        self.removed.append(filepath)
        self.files.pop(filepath, None)

    async def chown_all(self, path: Path) -> None:
        pass

    def username(self) -> str:
        return "test-user"

    def home_dir(self) -> Path:
        return HOME


def _config(
    *,
    k8s_registries: list[RegistryConfig] | None = None,
    microk8s_registries: list[RegistryConfig] | None = None,
    legacy_url: str = "",
) -> ConciergeConfig:
    legacy = ImageRegistryConfig(url=legacy_url)
    return ConciergeConfig(
        providers=ProviderConfig(
            k8s=K8sConfig(
                enable=True, image_registry=legacy, image_registries=k8s_registries or []
            ),
            microk8s=MicroK8sConfig(
                enable=True,
                channel="1.31-strict/stable",
                image_registry=legacy,
                image_registries=microk8s_registries or [],
            ),
        ),
        overrides=ConfigOverrides(),
    )


def _k8s(
    registries: list[RegistryConfig], *, bootstrapped: bool = False
) -> tuple[K8s, FakeWorker]:
    worker = FakeWorker(bootstrapped=bootstrapped)
    provider = K8s(worker, _config(k8s_registries=registries))  # type: ignore[arg-type]
    # Installing snaps and debs goes through snapd, which isn't what these tests are about.
    provider._install = AsyncMock()  # type: ignore[method-assign]
    provider._handle_existing_containerd = AsyncMock()  # type: ignore[method-assign]
    return provider, worker


def _microk8s(
    registries: list[RegistryConfig], *, template: str | None = None
) -> tuple[MicroK8s, FakeWorker]:
    worker = FakeWorker()
    if template is not None:
        worker.files[MICROK8S_CONTAINERD_TEMPLATE] = template.encode()
    provider = MicroK8s(worker, _config(microk8s_registries=registries))  # type: ignore[arg-type]
    provider._install = AsyncMock()  # type: ignore[method-assign]
    return provider, worker


class TestImageRegistriesConfig:
    """Tests for loading the image-registries list from a config file."""

    def _load(self, tmp_path: Path, contents: str) -> ConciergeConfig:
        path = tmp_path / "concierge.yaml"
        path.write_text(contents)
        return load_config(config_file=str(path))

    def test_from_yaml(self, tmp_path: Path) -> None:
        config = self._load(
            tmp_path,
            """
providers:
  k8s:
    enable: true
    image-registries:
      - registry: docker.io
        mirror: https://mirror.example.com
      - registry: ghcr.io
        username: ghcruser
        password: ghcrtoken
  microk8s:
    enable: true
    image-registries:
      - registry: ghcr.io
        username: mkuser
        password: mktoken
""",
        )

        assert config.providers.k8s.image_registries == [
            RegistryConfig(registry="docker.io", mirror="https://mirror.example.com"),
            RegistryConfig(registry="ghcr.io", username="ghcruser", password="ghcrtoken"),
        ]
        assert config.providers.microk8s.image_registries == [
            RegistryConfig(registry="ghcr.io", username="mkuser", password="mktoken"),
        ]
        # The single-map form is untouched when only the list is used.
        assert config.providers.k8s.image_registry == ImageRegistryConfig()

    def test_image_registry_and_image_registries_together(self, tmp_path: Path) -> None:
        config = self._load(
            tmp_path,
            """
providers:
  k8s:
    enable: true
    image-registry:
      url: https://mirror.example.com
    image-registries:
      - registry: ghcr.io
        username: u
        password: p
""",
        )

        assert config.providers.k8s.image_registry.url == "https://mirror.example.com"
        assert [r.registry for r in config.providers.k8s.image_registries] == ["ghcr.io"]

    def test_env_var_expansion(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("DOCKERHUB_MIRROR", "https://dockerhub-mirror.example.com")
        monkeypatch.setenv("GHCR_HOST", "ghcr.io")
        monkeypatch.setenv("GHCR_USER", "envuser")
        monkeypatch.setenv("GHCR_TOKEN", "envtoken")

        config = self._load(
            tmp_path,
            """
providers:
  k8s:
    enable: true
    image-registries:
      - registry: docker.io
        mirror: $DOCKERHUB_MIRROR
      - registry: ${GHCR_HOST}
        username: $GHCR_USER
        password: ${GHCR_TOKEN}
  microk8s:
    enable: true
    image-registries:
      - registry: $GHCR_HOST
        mirror: ${DOCKERHUB_MIRROR}
        username: ${GHCR_USER}
        password: $GHCR_TOKEN
""",
        )

        assert config.providers.k8s.image_registries == [
            RegistryConfig(registry="docker.io", mirror="https://dockerhub-mirror.example.com"),
            RegistryConfig(registry="ghcr.io", username="envuser", password="envtoken"),
        ]
        assert config.providers.microk8s.image_registries == [
            RegistryConfig(
                registry="ghcr.io",
                mirror="https://dockerhub-mirror.example.com",
                username="envuser",
                password="envtoken",
            ),
        ]

    def test_round_trip(self) -> None:
        # Restore reads back the config that prepare cached, so the list has to
        # survive being written out and read back in.
        config = _config(microk8s_registries=REQUESTER_REGISTRIES)

        data = yaml.safe_load(yaml.safe_dump(config.to_dict()))
        assert data["providers"]["microk8s"]["image-registries"][1]["registry"] == "ghcr.io"

        restored = ConciergeConfig.from_dict(data)
        assert restored.providers.microk8s.image_registries == REQUESTER_REGISTRIES


class TestValidateRegistries:
    """Tests for validate_registries."""

    @pytest.mark.parametrize(
        ("registries", "legacy_url"),
        [
            pytest.param(REQUESTER_REGISTRIES, "", id="requester"),
            pytest.param(
                [
                    RegistryConfig(
                        registry="registry.example.com:5000",
                        mirror="http://localhost:5000",
                        username="u",
                        password="p",
                    )
                ],
                "",
                id="mirror and auth",
            ),
            pytest.param([GHCR_AUTH], "https://mirror.example.com", id="legacy plus ghcr.io"),
        ],
    )
    def test_valid(self, registries: list[RegistryConfig], legacy_url: str) -> None:
        validate_registries(registries, ImageRegistryConfig(url=legacy_url))

    @pytest.mark.parametrize(
        ("registries", "legacy_url", "error"),
        [
            pytest.param(
                [RegistryConfig(mirror="https://mirror.example.com")],
                "",
                "invalid registry",
                id="no registry",
            ),
            pytest.param(
                [RegistryConfig(registry="../etc", mirror="https://mirror.example.com")],
                "",
                "invalid registry",
                id="path in registry",
            ),
            pytest.param(
                [RegistryConfig(registry="ghcr.io\n", username="u", password="p")],
                "",
                "invalid registry",
                id="trailing newline in registry",
            ),
            pytest.param(
                [RegistryConfig(registry="https://ghcr.io", username="u", password="p")],
                "",
                "invalid registry",
                id="scheme in registry",
            ),
            pytest.param([GHCR_AUTH, GHCR_AUTH], "", "more than one entry", id="duplicate"),
            pytest.param(
                [DOCKER_MIRROR],
                "https://mirror.example.com",
                "more than one entry",
                id="legacy plus docker.io",
            ),
            pytest.param(
                [RegistryConfig(registry="ghcr.io", username="u")],
                "",
                "both username and password",
                id="username only",
            ),
            pytest.param(
                [RegistryConfig(registry="ghcr.io", password="p")],
                "",
                "both username and password",
                id="password only",
            ),
            pytest.param(
                [RegistryConfig(registry="ghcr.io")], "", "must set a mirror", id="nothing to do"
            ),
            pytest.param(
                [
                    RegistryConfig(
                        registry="docker.io",
                        mirror="http://localhost:5000",
                        username="u",
                        password="p",
                    ),
                    RegistryConfig(
                        registry="quay.io",
                        mirror="http://localhost:5000/quay",
                        username="u",
                        password="p",
                    ),
                ],
                "",
                "both set credentials",
                id="same credentials host",
            ),
            pytest.param(
                [RegistryConfig(registry="docker.io", mirror="mirror.example.com")],
                "",
                "invalid mirror",
                id="mirror without scheme",
            ),
        ],
    )
    def test_invalid(self, registries: list[RegistryConfig], legacy_url: str, error: str) -> None:
        with pytest.raises(ValueError, match=error):
            validate_registries(registries, ImageRegistryConfig(url=legacy_url))


@pytest.mark.parametrize(
    ("registry", "expected"),
    [
        (RegistryConfig(registry="ghcr.io"), "ghcr.io"),
        (RegistryConfig(registry="docker.io"), "registry-1.docker.io"),
        (
            RegistryConfig(registry="docker.io", mirror="https://mirror.example.com"),
            "mirror.example.com",
        ),
        (RegistryConfig(registry="ghcr.io", mirror="http://localhost:5000/v2"), "localhost:5000"),
    ],
)
def test_registry_auth_host(registry: RegistryConfig, expected: str) -> None:
    assert registry_auth_host(registry) == expected


def test_toml_string() -> None:
    assert toml_string('a"b\\c\nd\x01é') == '"a\\"b\\\\c\\u000Ad\\u0001é"'


class TestK8sImageRegistries:
    """Tests for image-registries on Canonical Kubernetes."""

    async def test_prepare(self) -> None:
        k8s, worker = _k8s(REQUESTER_REGISTRIES)

        await k8s.prepare()

        assert worker.created_dirs == [Path("/etc/containerd/hosts.d/docker.io"), HOME / ".kube"]
        assert set(worker.written) == {
            Path("/etc/containerd/hosts.d/docker.io/hosts.toml"),
            K8S_BOOTSTRAP_CONFIG_PATH,
            HOME / ".kube/config",
        }
        hosts = worker.written[Path("/etc/containerd/hosts.d/docker.io/hosts.toml")]
        assert hosts.decode() == MIRROR_HOSTS_TOML
        bootstrap_config = yaml.safe_load(worker.written[K8S_BOOTSTRAP_CONFIG_PATH])
        assert bootstrap_config == K8S_REQUESTER_BOOTSTRAP_CONFIG

        assert f"k8s bootstrap --file {K8S_BOOTSTRAP_CONFIG_PATH}" in worker.commands
        # The bootstrap config holds the credentials, so it is removed afterwards.
        assert worker.removed == [K8S_BOOTSTRAP_CONFIG_PATH]

    async def test_bootstrap_config_has_no_yaml_aliases(self) -> None:
        contents = k8s_module.build_k8s_bootstrap_config(REQUESTER_REGISTRIES).decode()
        assert "&" not in contents
        assert "*" not in contents

    async def test_bootstrap_config_removed_when_bootstrap_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        k8s, worker = _k8s(REQUESTER_REGISTRIES)
        monkeypatch.setattr(
            k8s_module, "run_with_retries", AsyncMock(side_effect=CommandError("k8s", 1, ""))
        )

        with pytest.raises(CommandError):
            await k8s._bootstrap_cluster()

        assert worker.removed == [K8S_BOOTSTRAP_CONFIG_PATH]

    async def test_prepare_mirror_only(self) -> None:
        k8s, worker = _k8s([DOCKER_MIRROR])

        await k8s.prepare()

        # Without credentials, bootstrap is the same as before.
        assert "k8s bootstrap" in worker.commands
        assert K8S_BOOTSTRAP_CONFIG_PATH not in worker.written
        hosts = worker.written[Path("/etc/containerd/hosts.d/docker.io/hosts.toml")]
        assert hosts.decode() == MIRROR_HOSTS_TOML

    async def test_prepare_already_bootstrapped(self, caplog: pytest.LogCaptureFixture) -> None:
        k8s, worker = _k8s(REQUESTER_REGISTRIES, bootstrapped=True)

        with caplog.at_level(logging.WARNING):
            await k8s.prepare()

        assert "credentials are only applied at bootstrap" in caplog.text
        # Re-running prepare on a bootstrapped cluster rewrites the same mirror
        # file and doesn't bootstrap again or write the bootstrap config.
        assert not [c for c in worker.commands if c.startswith("k8s bootstrap")]
        assert K8S_BOOTSTRAP_CONFIG_PATH not in worker.written
        hosts = worker.written[Path("/etc/containerd/hosts.d/docker.io/hosts.toml")]
        assert hosts.decode() == MIRROR_HOSTS_TOML

    async def test_prepare_invalid(self) -> None:
        k8s, worker = _k8s([RegistryConfig(registry="ghcr.io", username="u")])

        with pytest.raises(ValueError, match="both username and password"):
            await k8s.prepare()

        assert worker.written == {}

    async def test_prepare_with_image_registry_conflict(self) -> None:
        worker = FakeWorker()
        config = _config(k8s_registries=[DOCKER_MIRROR], legacy_url="https://other.example.com")
        k8s = K8s(worker, config)  # type: ignore[arg-type]
        k8s._install = AsyncMock()  # type: ignore[method-assign]

        with pytest.raises(ValueError, match="more than one entry"):
            await k8s.prepare()

    async def test_restore(self) -> None:
        # Restore is safe to run more than once.
        for _ in range(2):
            k8s, worker = _k8s(REQUESTER_REGISTRIES)

            await k8s.restore()

            assert worker.removed == [
                HOME / ".kube",
                Path("/etc/containerd/hosts.d/docker.io"),
                K8S_BOOTSTRAP_CONFIG_PATH,
            ]

    async def test_restore_with_image_registry_and_image_registries(self) -> None:
        worker = FakeWorker()
        config = _config(k8s_registries=[GHCR_AUTH], legacy_url="https://mirror.example.com")
        k8s = K8s(worker, config)  # type: ignore[arg-type]

        await k8s.restore()

        assert worker.removed == [
            HOME / ".kube",
            Path("/etc/containerd/hosts.d/docker.io"),
            K8S_BOOTSTRAP_CONFIG_PATH,
        ]


class TestMicroK8sImageRegistries:
    """Tests for image-registries on MicroK8s."""

    async def test_prepare(self) -> None:
        microk8s, worker = _microk8s(REQUESTER_REGISTRIES, template=MICROK8S_BASE_TEMPLATE)

        await microk8s.prepare()

        wait_ready = "microk8s status --wait-ready --timeout 270"
        assert worker.commands == [
            wait_ready,
            RESTART_CONTAINERD,
            wait_ready,
            "usermod -a -G snap_microk8s test-user",
            "microk8s config",
        ]
        assert worker.created_dirs == [
            Path("/var/snap/microk8s/current/args/certs.d/docker.io"),
            HOME / ".kube",
        ]
        assert worker.written == {
            HOME / ".kube/config": b"",
            Path(
                "/var/snap/microk8s/current/args/certs.d/docker.io/hosts.toml"
            ): MIRROR_HOSTS_TOML.encode(),
            MICROK8S_CONTAINERD_TEMPLATE: MICROK8S_REQUESTER_TEMPLATE.encode(),
        }

    async def test_prepare_is_idempotent(self) -> None:
        # A second prepare finds the template as the first one left it, so it
        # neither rewrites the template nor restarts containerd.
        microk8s, worker = _microk8s(REQUESTER_REGISTRIES, template=MICROK8S_REQUESTER_TEMPLATE)

        await microk8s.prepare()

        assert MICROK8S_CONTAINERD_TEMPLATE not in worker.written
        assert RESTART_CONTAINERD not in worker.commands

    async def test_prepare_with_changed_credentials(self) -> None:
        # Changed credentials replace the block rather than adding a second one.
        registries = [RegistryConfig(registry="ghcr.io", username="ghcr-user", password="new")]
        microk8s, worker = _microk8s(registries, template=MICROK8S_REQUESTER_TEMPLATE)

        await microk8s.prepare()

        expected = MICROK8S_REQUESTER_TEMPLATE.replace("ghcr-token", "new")
        assert worker.written[MICROK8S_CONTAINERD_TEMPLATE].decode() == expected
        assert RESTART_CONTAINERD in worker.commands

    async def test_prepare_mirror_only(self) -> None:
        # No template exists: without credentials it isn't read.
        microk8s, worker = _microk8s([DOCKER_MIRROR])

        await microk8s.prepare()

        assert RESTART_CONTAINERD not in worker.commands
        hosts = worker.written[
            Path("/var/snap/microk8s/current/args/certs.d/docker.io/hosts.toml")
        ]
        assert hosts.decode() == MIRROR_HOSTS_TOML

    async def test_prepare_with_broken_template_markers(self) -> None:
        template = MICROK8S_BASE_TEMPLATE + MICROK8S_REGISTRIES_BEGIN + "\n"
        microk8s, worker = _microk8s([GHCR_AUTH], template=template)

        with pytest.raises(ValueError, match="no matching"):
            await microk8s.prepare()

        assert MICROK8S_CONTAINERD_TEMPLATE not in worker.written

    async def test_restore(self) -> None:
        microk8s, worker = _microk8s(REQUESTER_REGISTRIES, template=MICROK8S_REQUESTER_TEMPLATE)

        await microk8s.restore()

        # The template is back to exactly what MicroK8s shipped.
        assert worker.written[MICROK8S_CONTAINERD_TEMPLATE].decode() == MICROK8S_BASE_TEMPLATE
        assert worker.removed == [
            Path("/var/snap/microk8s/current/args/certs.d/docker.io"),
            HOME / ".kube",
        ]
        assert worker.commands == [
            "snap remove microk8s --purge",
            "snap remove kubectl --purge",
        ]

    @pytest.mark.parametrize(
        "template",
        [
            pytest.param(MICROK8S_BASE_TEMPLATE, id="block already removed"),
            pytest.param(None, id="snap already removed"),
        ],
    )
    async def test_restore_is_idempotent(self, template: str | None) -> None:
        microk8s, worker = _microk8s(REQUESTER_REGISTRIES, template=template)

        await microk8s.restore()

        assert MICROK8S_CONTAINERD_TEMPLATE not in worker.written

    @pytest.mark.parametrize(
        "base", [MICROK8S_BASE_TEMPLATE, MICROK8S_BASE_TEMPLATE + "\n", "", "no newline"]
    )
    def test_template_round_trip(self, base: str) -> None:
        added = append_microk8s_registries(base, build_registry_auth_toml(REQUESTER_REGISTRIES))
        assert added.count(MICROK8S_REGISTRIES_BEGIN) == 1

        stripped = strip_microk8s_registries(added)
        if base == "no newline":
            # The newline added to end the last line is kept.
            assert stripped == base + "\n"
        else:
            assert stripped == base

        # Stripping again is a no-op.
        assert strip_microk8s_registries(stripped) == stripped


class TestRestoreSkipsInvalidRegistryNames:
    """Restore reads the cached config without validating it.

    So a registry name that isn't a hostname must not be joined into a path and removed.
    """

    REGISTRIES: ClassVar[list[RegistryConfig]] = [
        RegistryConfig(registry="../../../../etc", mirror="https://mirror.example.com")
    ]

    async def test_k8s(self) -> None:
        k8s, worker = _k8s(self.REGISTRIES)

        await k8s.restore()

        assert worker.removed == [HOME / ".kube", K8S_BOOTSTRAP_CONFIG_PATH]

    async def test_microk8s(self) -> None:
        microk8s, worker = _microk8s(self.REGISTRIES)

        await microk8s.restore()

        assert worker.removed == [HOME / ".kube"]
