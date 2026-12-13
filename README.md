<p align="center">
  <img width="250px" src=".github/concierge-py.png" alt="concierge-py logo">
</p>

<h1 align="center">concierge-py</h1>
<p align="center">
  <!--
  <a href="https://snapcraft.io/concierge"><img src="https://snapcraft.io/concierge/badge.svg" alt="Snap Status"></a>
  -->
  <a href="https://github.com/tonyandrewmeyer/concierge-py/actions/workflows/release.yaml"><img src="https://github.com/tonyandrewmeyer/concierge-py/actions/workflows/publish.yaml/badge.svg"></a>
</p>

[`concierge`](https://github.com/canonical/concierge) is an opinionated utility for provisioning charm development and testing machines. `concierge-py` is a reimplementation (vibespiled) in Python.

Its role is to ensure that a given machine has the relevant "craft" tools and providers installed,
then bootstrap a Juju controller onto each of the providers. Additionally, it can install selected
tools from the [snap store](https://snapcraft.io) or the Ubuntu archive.

`concierge` also provides the facility to "restore" a machine, performing the opposite to "prepare"
meaning that, for example, any snaps that would have been installed by `concierge`, would then be
removed.

> [!IMPORTANT]
> Take care with `concierge restore`. If the machine already had a given snap or configuration
> prior to running `concierge prepare`, this will not be taken into account during `restore`.
> Running `concierge restore` is the literal opposite of `concierge prepare`, so any packages,
> files or configuration that would normally be created during `prepare` will be removed.

## Installation

The package is published to PyPI as `charm-concierge`. The easiest way to use it is with [`uvx`](https://docs.astral.sh/uv/):

```shell
sudo uvx charm-concierge prepare
```

For repeated use, install it permanently with `uv tool install`:

```shell
uv tool install charm-concierge
sudo concierge prepare
```

Note: The PyPI package name is `charm-concierge`, but the command is `concierge` (both `concierge` and `charm-concierge` commands are available).

Alternatively, you can clone and run from source:

```shell
git clone https://github.com/tonyandrewmeyer/concierge-py
cd concierge-py
sudo uv run concierge -h
```

## Usage

The output of `concierge --help` can be seen below.

```
 Usage: concierge [OPTIONS] COMMAND [ARGS]...                                                                                                                                                                                 
                                                                                                                                                                                                                              
 Provision and manage charm development environments                                                                                                                                                                          
                                                                                                                                                                                                                              
╭─ Options ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────╮
│ --verbose             -v        Enable debug logging                                                                                                                                                                       │
│ --install-completion            Install completion for the current shell.                                                                                                                                                  │
│ --show-completion               Show completion for the current shell, to copy it or customize the installation.                                                                                                           │
│ --help                          Show this message and exit.                                                                                                                                                                │
╰────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────╮
│ prepare   Provision a charm development environment.                                                                                                                                                                       │
│ restore   Restore the system to its pre-Concierge state.                                                                                                                                                                   │
│ status    Show the status of the Concierge environment.                                                                                                                                                                    │
╰────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────╯
```

Some flags can be set by environment variable, and if specified by flag and environment variable,
the environment variable version will always take precedent. The equivalents are:

|            Flag            |              Env Var               |
| :------------------------: | :--------------------------------: |
|      `--disable-juju`      |      `CONCIERGE_DISABLE_JUJU`      |
|      `--juju-channel`      |      `CONCIERGE_JUJU_CHANNEL`      |
|     `--juju-revision`      |     `CONCIERGE_JUJU_REVISION`      |
|      `--k8s-channel`       |      `CONCIERGE_K8S_CHANNEL`       |
|    `--microk8s-channel`    |    `CONCIERGE_MICROK8S_CHANNEL`    |
|    `--metallb-ip-range`    |    `CONCIERGE_METALLB_IP_RANGE`    |
|      `--lxd-channel`       |      `CONCIERGE_LXD_CHANNEL`       |
|   `--charmcraft-channel`   |   `CONCIERGE_CHARMCRAFT_CHANNEL`   |
|   `--snapcraft-channel`    |   `CONCIERGE_SNAPCRAFT_CHANNEL`    |
|   `--rockcraft-channel`    |   `CONCIERGE_ROCKCRAFT_CHANNEL`    |
| `--google-credential-file` | `CONCIERGE_GOOGLE_CREDENTIAL_FILE` |
|      `--extra-snaps`       |      `CONCIERGE_EXTRA_SNAPS`       |
|       `--extra-debs`       |       `CONCIERGE_EXTRA_DEBS`       |
|   `--skip-snap-refresh`    |   `CONCIERGE_SKIP_SNAP_REFRESH`    |

### Command Examples

The best source of examples for how to invoke `concierge` can be found in the
[tests](./tests/) directory, but otherwise:

1. Run `concierge` using the `dev` preset, adding one additional snap, using CLI flags:

```bash
sudo concierge prepare -p dev --extra-snaps node/22/stable
```

2. Run `concierge` using the `dev` preset, overriding the Juju channel:

```bash
export CONCIERGE_JUJU_CHANNEL=3.6/beta
sudo concierge prepare -p dev
```

## Configuration

### Presets

`concierge` comes with a number of presets that are likely to serve most charm development needs:

| Preset Name | Included                                                                           |
| :---------: | :--------------------------------------------------------------------------------- |
|  `crafts`   | `lxd`, `snapcraft`, `charmcraft`, `rockcraft`                                      |
|    `dev`    | `juju`, `k8s`, `lxd`, `snapcraft`, `charmcraft`, `rockcraft`, `jhack`, `astral-uv` |
|    `k8s`    | `juju`, `k8s`, `lxd`, `rockcraft`, `charmcraft`                                    |
| `microk8s`  | `juju`, `microk8s`, `lxd`, `rockcraft`, `charmcraft`                               |
|  `machine`  | `juju`, `lxd`, `snapcraft`, `charmcraft`                                           |

Note that in the `microk8s`/`k8s` presets, while `lxd` is installed, it is not bootstrapped. It is
installed and initialised with enough config such that `charmcraft` can use it as a build backend.

### Config File

If the presets do not meet your needs, you can create your own config file to instruct `concierge`
how to provision your machine.

`concierge` takes configuration in the form of a YAML file named `concierge.yaml` in the current
working directory.

#### Schema

```yaml
# (Optional): Target Juju configuration.
juju:
  # (Optional): Disable installation of Juju (and therefore all bootstrapping).
  disable: true | false
  # (Optional): Channel from which to install Juju.
  channel: <channel>
  # (Optional): Snap revision from which to install Juju (e.g. "31429"). When
  # combined with `channel`, snap installs the specified revision and the
  # channel is only used for tracking after install.
  revision: <revision>
  # (Optional): Juju agent version to use when bootstrapping (e.g. "3.6.11").
  agent-version: <version>
  # (Optional): A map of model-defaults to set when bootstrapping *all* Juju controllers.
  model-defaults:
    <model-default>: <value>
  # (Optional): A map of bootstrap-constraints to set when bootstrapping *all* Juju controllers.
  bootstrap-constraints:
    <bootstrap-constraint>: <value>
  # (Optional): A string of extra arguments to append to the `juju bootstrap` command.
  # The string will be parsed using shell-style splitting rules.
  extra-bootstrap-args: <args>

# (Required): Define the providers to be installed and bootstrapped.
providers:
  # (Optional) MicroK8s provider configuration.
  microk8s:
    # (Optional) Enable or disable MicroK8s.
    enable: true | false
    # (Optional) Whether or not to bootstrap a controller onto MicroK8s.
    bootstrap: true | false
    # (Optional) Name of the Juju controller to bootstrap. Defaults to concierge-<provider>.
    # Must match ^[a-z0-9]+[a-z0-9-]*$ and be unique across bootstrapped providers.
    controller-name: <name>
    # (Optional): A map of model-defaults to set when bootstrapping the Juju controller.
    model-defaults:
      <model-default>: <value>
    # (Optional): A map of bootstrap-constraints to set when bootstrapping the Juju controller.
    bootstrap-constraints:
      <bootstrap-constraint>: <value>
    # (Optional): Channel from which to install MicroK8s. If omitted, a fresh install uses
    # the latest strict stable channel, and an existing install stays on the channel it is
    # tracking.
    channel: <channel>
    # (Optional): MicroK8s addons to enable.
    addons:
      - <addon>[:<params>]
    # (Optional): IP range for a bare "metallb" addon entry: "<start>-<end>", a CIDR, or a
    # comma-separated list of either. Defaults to 10.64.140.43-10.64.140.49. The
    # --metallb-ip-range flag also replaces a range given as "metallb:<range>".
    metallb-ip-range: <range>
    # (Optional): Image registry mirror for Docker Hub. Values support ${VAR} interpolation.
    image-registry:
      url: <url>
      username: <username>
      password: <password>
    # (Optional): Mirrors and pull credentials for one or more registries.
    # See "Image Registries" below. Values support ${VAR} interpolation.
    image-registries:
      - registry: <hostname>
        mirror: <url>
        username: <username>
        password: <password>

  # (Optional) K8s provider configuration.
  k8s:
    # (Optional) Enable or disable K8s.
    enable: true | false
    # (Optional) Whether or not to bootstrap a controller onto K8s.
    bootstrap: true | false
    # (Optional) Name of the Juju controller to bootstrap. Defaults to concierge-<provider>.
    # Must match ^[a-z0-9]+[a-z0-9-]*$ and be unique across bootstrapped providers.
    controller-name: <name>
    # (Optional): Channel from which to install K8s. If omitted, a fresh install uses
    # `1.32-classic/stable` (the Canonical Kubernetes LTS), and an existing install stays
    # on the channel it is tracking.
    channel: <channel>
    # (Optional): A map of model-defaults to set when bootstrapping the Juju controller.
    model-defaults:
      <model-default>: <value>
    # (Optional): A map of bootstrap-constraints to set when bootstrapping the Juju controller.
    bootstrap-constraints:
      <bootstrap-constraint>: <value>
    # (Optional): K8s features to configure.
    features:
      <feature>:
        <key>: <value>
    # (Optional) Address ranges for pods and services, applied only when
    # Concierge bootstraps the cluster. If omitted, Canonical Kubernetes'
    # defaults are used, unless they overlap the machine's networks. See
    # "Pod and service CIDRs".
    pod-cidr: <cidr>
    service-cidr: <cidr>
    # (Optional): Image registry mirror for Docker Hub. Values support ${VAR} interpolation.
    image-registry:
      url: <url>
      username: <username>
      password: <password>
    # (Optional): Mirrors and pull credentials for one or more registries.
    # See "Image Registries" below. Values support ${VAR} interpolation.
    image-registries:
      - registry: <hostname>
        mirror: <url>
        username: <username>
        password: <password>

  # (Optional) LXD provider configuration.
  lxd:
    # (Optional) Enable or disable LXD.
    enable: true | false
    # (Optional) Whether or not to bootstrap a controller onto LXD.
    bootstrap: true | false
    # (Optional) Name of the Juju controller to bootstrap. Defaults to concierge-<provider>.
    # Must match ^[a-z0-9]+[a-z0-9-]*$ and be unique across bootstrapped providers.
    controller-name: <name>
    # (Optional): Channel from which to install LXD.
    channel: <channel>
    # (Optional): A map of model-defaults to set when bootstrapping the Juju controller.
    model-defaults:
      <model-default>: <value>
    # (Optional): A map of bootstrap-constraints to set when bootstrapping the Juju controller.
    bootstrap-constraints:
      <bootstrap-constraint>: <value>

  # (Optional) Google provider configuration.
  google:
    # (Optional) Enable or disable the Google provider.
    enable: true | false
    # (Optional) Whether or not to bootstrap a controller onto Google Cloud.
    bootstrap: true | false
    # (Optional) Name of the Juju controller to bootstrap. Defaults to concierge-<provider>.
    # Must match ^[a-z0-9]+[a-z0-9-]*$ and be unique across bootstrapped providers.
    controller-name: <name>
    # (Optional): File containing credentials for Google cloud.
    # See below note on the credentials file format.
    credentials-file: <path>
    # (Optional): A map of model-defaults to set when bootstrapping the Juju controller.
    model-defaults:
      <model-default>: <value>
    # (Optional): A map of bootstrap-constraints to set when bootstrapping the Juju controller.
    bootstrap-constraints:
      <bootstrap-constraint>: <value>

# (Optional) Additional host configuration.
host:
  # (Optional) Third-party apt repositories to add before installing packages,
  # keyed by name. Each is removed again on restore.
  repositories:
    # A Launchpad PPA, added with add-apt-repository. Restore removes the PPA
    # even if it was already configured before prepare.
    <name>:
      # Can't be combined with url, key, suite or components.
      ppa: <user>/<ppa-name>
    # A repository written to /etc/apt/sources.list.d/concierge-<name>.sources.
    <name>:
      # Base URL of the repository.
      url: <url>
      # HTTPS URL of the ASCII-armored signing key.
      key: <key-url>
      # (Optional) Suite; if omitted, the host's release codename is used.
      suite: <suite>
      components:
        - <component>
  # (Optional) List of apt packages to install on the host.
  packages:
    - <package name>
  # (Optional) Map of snap packages to install on the host.
  snaps:
    <snap name>:
      # (Required) Channel from which to install the snap.
      channel: <channel>
      # (Optional) List of snap connections to form.
      connections:
        - <snap>:<plug-interface>
        - <snap>:<plug-interface> <snap>:<plug-interface>
```

#### Providing Credentials Files

Juju has some "built-in" clouds for which it can obtain credentials automatically, such as LXD and MicroK8s. Other clouds require credentials for the bootstrap process.

Concierge handles this with the `credentials-file` option for supported providers.

Juju's credentials are specified in `~/.local/share/juju/credentials.yaml`, in the following format:

```yaml
credentials:
  <cloud-name>:
    <credential-name>:
      key: value
      key: value
```

For example, a pre-configured `credentials.yaml` might look like so where Google Cloud had already been configured:

```yaml
credentials:
  google:
    mycred:
      auth-type: oauth2
      client-email: juju-gce-1-sa@myname.iam.gserviceaccount.com
      client-id: "1234567891234"
      private-key: |
        -----BEGIN PRIVATE KEY-----
        deadbeef
        -----END PRIVATE KEY-----
      project-id: foobar
```

When providing the path to a `credentials-file` for `concierge`, it should contain _only_ the details for a specific credential, so the example above would require a file like so:

```yaml
auth-type: oauth2
client-email: juju-gce-1-sa@myname.iam.gserviceaccount.com
client-id: "1234567891234"
private-key: |
  -----BEGIN PRIVATE KEY-----
  deadbeef
  -----END PRIVATE KEY-----
project-id: foobar
```

If you already have a `credentials.yaml` pre-populated with credentials, you can use `yq` to build the file for you, for example:

```bash
cat ~/.local/share/juju/credentials.yaml | yq -r '.credentials.google.mycred' > google-creds.yaml
```

In the above example `google-creds.yaml` would be valid for the `credentials-file` option.

#### Image Registries

The `k8s` and `microk8s` providers accept an `image-registries` list. Each entry configures how containerd pulls images from one registry.

| Key | Required | Description |
| :-- | :------- | :---------- |
| `registry` | Yes | The host name that image references use for the registry, such as `docker.io` or `ghcr.io`. A port is allowed, such as `registry.example.com:5000`. |
| `mirror` | No | A URL to pull the registry's images through. If the mirror can't serve an image, containerd pulls it from the registry instead. |
| `username`, `password` | No | Pull credentials. They're used for the mirror if `mirror` is set, and for the registry otherwise. Set both or neither. |

If an entry sets both `mirror` and credentials, containerd sends the credentials only to the mirror, so if the mirror can't serve an image, containerd pulls it from the registry without them.

Each entry needs a `mirror`, credentials, or both. Each registry can appear only once. If you also set `image-registry`, it configures `docker.io`, so don't add a `docker.io` entry to `image-registries`.

For example, to pull Docker Hub images through a mirror and private images from GitHub Container Registry:

```yaml
providers:
  k8s:
    enable: true
    bootstrap: true
    image-registries:
      - registry: docker.io
        mirror: https://dockerhub-mirror.example.com
      - registry: ghcr.io
        username: ${GITHUB_ACTOR}
        password: ${GITHUB_TOKEN}
```

Concierge writes a containerd `hosts.toml` file for each mirror. It adds credentials to containerd's registry configuration:

- For Canonical Kubernetes, Concierge passes the credentials to `k8s bootstrap` in `/var/snap/k8s/common/concierge-bootstrap.yaml` (mode 0600), and removes that file once bootstrap has run. Canonical Kubernetes only reads them at bootstrap. If the cluster is already bootstrapped, Concierge logs a warning and doesn't change the credentials.
- For MicroK8s, Concierge adds the credentials to `/var/snap/microk8s/current/args/containerd-template.toml` and restarts containerd.

The credentials are stored in plain text in containerd's configuration. `concierge restore` removes the mirror files and the credentials.

`image-registry` is the older form, which configures a Docker Hub mirror. It sends the credentials as a fixed HTTP `Authorization` header, which doesn't work for registries such as `ghcr.io` that issue tokens. Use `image-registries` for those.

#### Pod and service CIDRs

The `k8s` provider accepts `pod-cidr` and `service-cidr`, which set the address ranges that Canonical Kubernetes assigns to pods and to services. If they're not set, Canonical Kubernetes uses `10.1.0.0/16` for pods and `10.152.183.0/24` for services.

A range shouldn't overlap a network the machine is on. Pods given addresses in an overlapping range can't reach that network, which can show up as cluster DNS or other pods failing at random. For example, GitHub-hosted runners are on a network inside `10.1.0.0/16`, the default pod range.

When Concierge bootstraps the cluster, it checks each default range against the machine's IPv4 routes. If a default range overlaps one, and you haven't set that range, Concierge uses the first of these alternatives that overlaps neither the machine's routes nor the other range, and logs which it chose:

| Setting | Default | Alternatives, in order |
| :------ | :------ | :--------------------- |
| `pod-cidr` | `10.1.0.0/16` | `10.100.0.0/16`, `10.200.0.0/16`, `172.30.0.0/16` |
| `service-cidr` | `10.152.183.0/24` | `10.152.184.0/24`, `10.202.0.0/24`, `172.31.0.0/24` |

Concierge also moves a default range that overlaps the range you've set for the other. If all the alternatives overlap too, Concierge logs a warning and uses the default. Routes that cover very large ranges, such as the default route, are ignored.

Set `pod-cidr` or `service-cidr` to choose the range yourself. Concierge uses a range you set even if it overlaps one of the machine's routes, and logs a warning.

Each value is a CIDR, or an IPv4 CIDR and an IPv6 CIDR separated by a comma for a dual-stack cluster. The pod and service ranges can't overlap. Concierge checks the values before installing anything. The first (or only) `service-cidr` must be the same IP version as the machine's address, so on an IPv4 machine, put the IPv4 CIDR first.

Canonical Kubernetes only reads these ranges at bootstrap. If the cluster is already bootstrapped, Concierge logs a warning and the cluster keeps the ranges it has. To change them, run `concierge restore` and then `concierge prepare` again.

#### Example Config

An example config file can be seen below:

```yaml
juju:
  channel: 3.6/stable
  agent-version: "3.6.8"
  model-defaults:
    test-mode: "true"
    automatically-retry-hooks: "false"
  bootstrap-constraints:
    arch: amd64
  extra-bootstrap-args: --config idle-connection-timeout=90s

providers:
  microk8s:
    enable: true
    bootstrap: true
    channel: 1.31-strict/stable
    addons:
      - hostpath-storage
      - dns
      - rbac
      - metallb:10.64.140.43-10.64.140.49

  k8s:
    enable: true
    bootstrap: true
    channel: 1.32-classic/stable
    features:
      local-storage:
      load-balancer:
        l2-mode: true
        cidrs: 10.64.140.43/32
    bootstrap-constraints:
      root-disk: 2G

  lxd:
    enable: true
    bootstrap: false
    channel: latest/stable

  google:
    enable: true
    bootstrap: false
    credentials-file: /home/ubuntu/google-credentials.yaml

host:
  packages:
    - python3-pip
    - python3-venv
  snaps:
    astral-uv:
      channel: latest/stable
    charmcraft:
      channel: latest/stable
    jhack:
      channel: latest/edge
      connections:
        - jhack:dot-local-share-juju
```

## Development / HACKING

This project uses [goreleaser](https://goreleaser.com/) to build and release, and `spread` for
integration testing,

You can get started by just using `uv`:

```shell
# Clone the repository
git clone https://github.com/tonyandrewmeyer/cconcierge-py
cd concierge-py

# Build/run with Go
uv run concierge

# Run the unit tests
uv run pytest

# Build a snapshot release with goreleaser (output in ./dist)
uv build
```

### Testing

Most of the code within tries to call a shell command, or manipulate the system in some way, which
makes unit testing much more awkward. As a result, the majority of the testing is done with
[`spread`](https://github.com/canonical/spread).

Currently, there are two supported backends - tests can either be run in LXD virtual machines, or
on a pre-provisioned server (such as a Github Actions runner or development VM).

To show the available integration tests, you can:

```bash
$ spread -list lxd:
lxd:ubuntu-24.04:tests/extra-debs
lxd:ubuntu-24.04:tests/extra-packages-config-file
lxd:ubuntu-24.04:tests/extra-snaps
# ...
```

From there, you can either run all of the tests, or a selection:

```bash
# Run all of the tests
$ spread -v lxd:
# Run a particular test
$ spread -v lxd:ubuntu-24.04:tests/juju-model-defaults
```

To run any of the tests on a locally provisioned machine, use the `github-ci` backend, e.g.

```bash
# List available tests
$ spread --list github-ci:
# Run all of the tests
$ spread -v github-ci:
# Run a particular test
$ spread -v github-ci:ubuntu-24.04:tests/juju-model-defaults
```
