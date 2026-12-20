# Upstream Sync Tracking

This file tracks synchronization status with [canonical/concierge](https://github.com/canonical/concierge) (the Go implementation).

**Last sync check:** 2026-12-20
**Baseline:** concierge-py created 2024-10-10, syncing changes after that date

## Pending Changes

All changes have been ported. See branches below for PRs.

### Open PRs

| PR | Branch | Go Commit | Description |
|----|--------|-----------|-------------|
| [#12](https://github.com/tonyandrewmeyer/concierge-py/pull/12) | `feat/presets-as-yaml` | `b28b069` | Store presets as YAML rather than Python/Pydantic |
| [#13](https://github.com/tonyandrewmeyer/concierge-py/pull/13) | `ci/avoid-unnecessary-k8s-microk8s` | `f33c1e8`, `976a441` | Avoid using K8s/MicroK8s as provider unless explicitly testing |
| [#14](https://github.com/tonyandrewmeyer/concierge-py/pull/14) | `feat/image-registry-config` | `d844183` | Add image registry configuration for K8s and MicroK8s |
| [#15](https://github.com/tonyandrewmeyer/concierge-py/pull/15) | `feat/dry-run` | `bebf251` | Add --dry-run flag to prepare and restore commands |
| [#16](https://github.com/tonyandrewmeyer/concierge-py/pull/16) | `refactor/simplify-system-interface` | `1ac1573` | Simplify system interface, replacing methods with helpers |
| [#17](https://github.com/tonyandrewmeyer/concierge-py/pull/17) | `fix/snap-channel-defaults` | `2145dd1`, `31f4330`, `0c6c5f9` | Snaps with no explicit channel default to latest/stable |
| [#18](https://github.com/tonyandrewmeyer/concierge-py/pull/18) | `feat/dev-preset-astral-uv` | `6d63fc2` | Add astral-uv to the dev preset |
| [#19](https://github.com/tonyandrewmeyer/concierge-py/pull/19) | `fix/containerd-pre-bootstrap-only` | `0ddf24c` | Only remove /run/containerd if we need to bootstrap k8s |
| [#20](https://github.com/tonyandrewmeyer/concierge-py/pull/20) | `fix/disabled-snap-handling` | `86b1b21` | Treat non-active installed snaps as installed |
| [#21](https://github.com/tonyandrewmeyer/concierge-py/pull/21) | `feat/juju-snap-revision` | `2f64cda` | Allow specifying a Juju snap revision |
| [#25](https://github.com/tonyandrewmeyer/concierge-py/pull/25) | `ci/conventional-pr-title-local-script` | `814f3a6` | Replace third-party PR-title action with a local Python script |
| [#26](https://github.com/tonyandrewmeyer/concierge-py/pull/26) | `ci/dependency-review-action` | `4fd2092` | Add dependency-review-action on PRs |
| [#28](https://github.com/tonyandrewmeyer/concierge-py/pull/28) | `ci/dependency-review-no-pr-comment` | `d8ca796` | Drop PR-comment summary from dependency-review workflow |
| [#30](https://github.com/tonyandrewmeyer/concierge-py/pull/30) | `fix/microk8s-image-registry-race` | `c1ed8cf` | Wait for MicroK8s to settle before configuring image registry |
| [#31](https://github.com/tonyandrewmeyer/concierge-py/pull/31) | `chore/rename-zizmor-yaml` | `049b39a` | Rename `.github/zizmor.yml` to `.github/zizmor.yaml` |
| [#33](https://github.com/tonyandrewmeyer/concierge-py/pull/33) | `fix/juju-bootstrap-timeout` | `1ece296` | Lift juju bootstrap retry budget and bootstrap-timeout default |
| [#34](https://github.com/tonyandrewmeyer/concierge-py/pull/34) | `fix/k8s-restore-image-registry-credentials` | `854e572` | K8s restore removes image-registry credentials from disk |
| [#35](https://github.com/tonyandrewmeyer/concierge-py/pull/35) | `fix/apt-non-interactive` | `a116b65` | Run apt operations non-interactively so prepare cannot hang on prompts |
| [#36](https://github.com/tonyandrewmeyer/concierge-py/pull/36) | `feat/security-event-logging` | `f958bd5` | Add SEC0045 OWASP security event logging |
| [#41](https://github.com/tonyandrewmeyer/concierge-py/pull/41) | `refactor/snapd-sentinel-errors` | `487700e` | Use sentinel errors instead of matching on error strings |
| [#55](https://github.com/tonyandrewmeyer/concierge-py/pull/55) | `feat/version-subcommand` | `8255a3b` | Add `version` subcommand aliased to the `--version` flag |
| [#57](https://github.com/tonyandrewmeyer/concierge-py/pull/57) | `fix/home-dir-file-permissions` | `ad8030d` | Write files in the user's home directory as 0600 |
| [#61](https://github.com/tonyandrewmeyer/concierge-py/pull/61) | `feat/juju-controller-name` | `7310397` | Allow the Juju controller name to be set per provider (draft: large) |
| [#66](https://github.com/tonyandrewmeyer/concierge-py/pull/66) | `fix/k8s-iptables-forward-accept` | `04549e6` | Set iptables FORWARD policy to ACCEPT when preparing k8s |
| [#67](https://github.com/tonyandrewmeyer/concierge-py/pull/67) | `feat/log-snap-revision-version` | `304bd6e` | Log snap revision and version (draft: large) |
| [#68](https://github.com/tonyandrewmeyer/concierge-py/pull/68) | `feat/skip-snap-refresh` | `a285abe` | Add `--skip-snap-refresh` (draft: large; stacked on #67) |
| [#69](https://github.com/tonyandrewmeyer/concierge-py/pull/69) | `fix/k8s-microk8s-default-channel-fresh-install` | `4564973` | Only apply the default k8s/microk8s channels to fresh installs (stacked on #68) |
| [#71](https://github.com/tonyandrewmeyer/concierge-py/pull/71) | `test/spread-uv-lock-before-charmcraft-pack` | `6ea98ec` | Run `uv lock` before packing the `charmcraft init` template in the spread test |
| [#72](https://github.com/tonyandrewmeyer/concierge-py/pull/72) | `feat/host-apt-repositories` | `dcf5463` | Support third-party apt repositories in the host block (draft: large) |
| [#73](https://github.com/tonyandrewmeyer/concierge-py/pull/73) | `feat/multiple-image-registries` | `30303cf` | Allow several image registries, each with a mirror or credentials (draft: large) |
| [#75](https://github.com/tonyandrewmeyer/concierge-py/pull/75) | `fix/microk8s-metallb-rbac` | `914a1bc` | Patch MetalLB RBAC on MicroK8s 1.36 and make its range configurable (large) |
| [#79](https://github.com/tonyandrewmeyer/concierge-py/pull/79) | `fix/juju-client-ssh-key-before-parallel-bootstrap` | `8e557f1` | Create the Juju client SSH key before bootstrapping in parallel |
| [#80](https://github.com/tonyandrewmeyer/concierge-py/pull/80) | `feat/log-apt-package-version` | `45a473b` | Log the version of installed apt packages |
| [#81](https://github.com/tonyandrewmeyer/concierge-py/pull/81) | `fix/microk8s-default-channel-current-kernels` | `3d81ad9` | Pin MicroK8s to a channel that starts on current kernels |
| [#82](https://github.com/tonyandrewmeyer/concierge-py/pull/82) | `feat/ppa-deb822-sources` | `bae81ab` | Write PPAs as deb822 sources files |
| [#83](https://github.com/tonyandrewmeyer/concierge-py/pull/83) | `feat/k8s-pod-service-cidrs` | `e65cce4` | Set the k8s pod and service CIDRs, avoiding the host's networks (draft: large) |
| [#85](https://github.com/tonyandrewmeyer/concierge-py/pull/85) | `fix/k8s-bootstrap-pre-init-permanent` | `9d01276` | Don't retry k8s bootstrap when its pre-init checks fail |

### Previously Merged

| Branch | Go Commit | Description |
|--------|-----------|-------------|
| `feat/add-gnome-keyring` | `5be986a` | Add gnome-keyring to default packages for craft tools |
| `feat/handle-existing-containerd` | `8c5fdea` | Transparently handle existing containerd services for k8s |
| `feat/auto-set-model-arch-constraint` | `6205598` | Auto-set model architecture constraint for initial models |
| `fix/symlink-chown` | `39a18ff` | Don't dereference symlinks in recursive ownership change |
| `feat/show-command-timing` | `6bd43c7` | Show time taken for each command in verbose mode |
| `fix/check-bootstrapped-error` | `63c74a3` | Look for more specific error in checkBootstrapped |
| `chore/update-upstream-sync-2026-10-11` | `04be524` | Use `1.32-classic/candidate` k8s channel in the `overrides-env` spread test |

### Already Implemented (No Action Needed)

| Go Commit | Description | Notes |
|-----------|-------------|-------|
| `1dca9d2` | Avoid LXD stop to speed up subsequent prepare calls | Already in `_workaround_refresh()` |
| `bce5101` | Avoid waiting indefinitely for providers | Already have `--timeout` flags |
| `00102fd` | Install iptables for k8s provider if not present | Already in k8s provider |
| `158c3a7` | Ensure LXD is started again after refresh | Already in `_install()` |
| `fea22ef` | Workaround LXD refresh issue | Already in `_workaround_refresh()` |
| `276edb8` | Use MicroK8s config for model defaults and bootstrap constraints | Python `MicroK8s.__init__` already reads from `config.providers.microk8s` (the upstream bug was a Go copy-paste from `config.Providers.Google`) |
| `6307920` | Merge provider credentials instead of overwriting | Python `build_credentials_yaml` already sets per-cloud keys on the inner map rather than replacing it |
| `5b915d8` | Fall back to getent for users not in /etc/passwd | Python's `pwd.getpwnam` calls libc and already consults NSS (SSSD/LDAP) on systems where it's configured |
| `f7b67a7` | Drop logs to trace if an error is expected | Python's runner only prints command output when `--trace` is set, so expected failures are already silenced by default |
| `6c8b60c` | Add Code of Conduct linking to Ubuntu CoC | concierge-py already ships a Contributor Covenant `CODE_OF_CONDUCT.md`; the upstream stylistic swap to the Ubuntu link is a Charm Tech alignment change and not a behavioural port |
| `09181e5` | Attest release artifacts via `actions/attest-build-provenance` | `.github/workflows/publish.yaml` already runs `actions/attest-build-provenance@v3` against the built PyPI distributions |
| `141335c` | Run CI on pull requests to `*-maintenance` branches | `.github/workflows/ci.yaml` has no branch filter on `pull_request`, so CI already runs for PRs to every branch |

## Previously Implemented

These features from the Go version were already implemented in concierge-py:

- `crafts` preset (`0738de0`)
- `juju.disable` option (`f7a839b`)
- `agent-version` for bootstrap (`723a397`)
- `extra-bootstrap-args` for bootstrap (`4d6726c`)
- Per-provider `model-defaults` and `bootstrap-constraints` (`864293b`)
- Snap `connections` (`da74f5a`)
- jhack in dev preset (`43a2ed7`, `d79dac7`)
- Google provider (`cdb2670`)
- Canonical K8s provider (`968ac9c`)
- `--trace` flag (`6ba7628`)
- Retryable commands (`e36799c`)

## Not Applicable

These changes don't apply to the Python implementation:

- `eb8b563` - Replace snapcore/snapd dependency (Python has its own implementation)
- `806de38` - Don't retry permanent `ErrNotInstalled` errors — depends on the `DryRunWorker` mechanism from #15, which is still an open PR; needs human review once that lands
- `e137417` - Minor Go linting cleanup
- `75e1947` - Zizmor workflow (concierge-py already has its own `zizmor.yaml`)
- `ea1a5ee` - Go static analysis workflow (golangci-lint, not applicable to Python)
- `e57ee40` - Spread integration test adjustment
- `00e4e48` - Dependabot cooldown tailored to Go's dependency stream
- `0b54dd0` - SECURITY.md PGP key update — concierge-py does not have a `SECURITY.md`
- `d6548eb` - Viper nil-value workaround (Viper is Go-specific; Python uses Pydantic)
- `89a3728` - Replace `cmdMu` + `map[string]*sync.Mutex` with `sync.Map.LoadOrStore` in `RunExclusive`, plus comments documenting Go pflag `Get*` error discards. The Go change is a Coverity-finding refactor with no behavioural change; Python's `run_exclusive` already uses an `asyncio.Lock` + dict pattern that is idiomatic and equivalent, and the pflag comments have no analogue in Typer-based code.
- `e904ac9`, `600fdca` - Release-time secscan / SBOM workflows for the Go binary
- `14aaea5`, `c3f5a01`, `25e26be`, `54cc160`, `0b0c130`, `785cf2a`, `01cc700`, `deb9ce0`, `0b0cf4d` - Go toolchain version bumps
- `3ef5241` - Add 386/armhf/riscv64 targets to `.goreleaser.yaml` (Python wheels don't use goreleaser)
- `606b004` - Charm Tech OP0xx dependabot conventions (rename `.yml`→`.yaml`, `gomod` groups) — needs human review: concierge-py's dependabot config already has its own pip/github-actions structure with cooldowns and grouping, and the Go-lane spec doesn't map cleanly to Python's pip lane
- `87eab71` - Hash-pin all third-party actions and drop `zizmor.yaml` — needs human review: concierge-py hash-pins some actions (`setup-uv`, `actions/checkout@v4.3.1` in `zizmor.yaml`) but not others, and dropping the local zizmor policy needs a repo-wide audit first
- `a83e010` - Drop `.github/copilot-instructions.md`, fold key rules into `AGENTS.md` — concierge-py has `CLAUDE.md` instead of `AGENTS.md`/`copilot-instructions.md`, so there is nothing to swap in
- `03414956` - Drop `cooldown.semver-major-days` from the `github-actions` dependabot block — concierge-py's `github-actions` block does not carry that field, so there is nothing to drop
- `c0a08551` - Replace `fatih/color` with stdlib ANSI (Go dependency reduction, no behavioural change)
- `1d576fa` - Pin `extra-packages` spread test snap channels to `latest/stable` (Go spread integration test only, no unit-test analogue)
- `5de3283` - Replace viper with Canonical's YAML loader (Python uses Pydantic/PyYAML, not viper)
- Various Go dependency bumps and GitHub Action version bumps (`43771aa`, `3ee502c`, `defca86`, `9c4a90b`, `cf9537c`, `c549727`, `aeda3bc`, `90530f3`, `ef54599`, `3d81a68`, `1978fec`, `47e975c`, `9997760`, `4ddfab5`, `e1db0f7`, `e1d3560`, `2415af7`, `81a3d92`, `059f929`, `c98a771`, `8dc236c`, `83c8491`, `e84a35e`, `ad72040`, `7827c97`, `79f49c0`, `c36130c`, `65b505d`, `a006ec8`)
- `91d233a` - Initial Sphinx/Diataxis docs site for the Go tool (`docs/` build, `canonical-sphinx` stack, Docs CI workflow) — concierge-py's docs live in the README, not a Sphinx site; no behavioural analogue
- `f311d29` - Enable Read the Docs publishing for the Go docs site — infrastructure for the Sphinx site added in `91d233a`, not applicable here
- `74d0c03` - Link to the newly-published Go docs site from README/CONTRIBUTING/SECURITY/goreleaser — links point at Go-specific published docs concierge-py doesn't have
- `90cb9ab` - Add a Workshop dev-environment config (`.workshop/dev.yaml`, Go SDK, `go build`/`test`/`vet` actions, Pi agent harness hook) — Go-toolchain-specific dev sandbox tooling with no uv/ruff/ty analogue
- `1ba9693` - Describe Concierge's security model in the Go docs site (`docs/explanation/security.md`) — documentation for the Sphinx site concierge-py doesn't have; the behaviour it describes (0600 files, SEC0045 events) is tracked in #57 and #36
- `d62a760` - Share format/lint and test jobs between push and release Go workflows via reusable `_checks.yaml`, plus an `All tests passed` aggregator — Go toolchain jobs (go fmt, staticcheck, govulncheck, spread matrix); concierge-py's `ci.yaml` has no equivalent split, so needs human review only if a required-check aggregator is wanted
- `01caaef` - Fix zizmor `ref-version-mismatch` comments and switch to `$/` self-repository reusable-workflow calls in the Go repo's own workflows (`_tests.yaml`, `release.yaml`, `tiobe.yaml`, etc.) — those workflows and pins don't exist in concierge-py
- `b80b1a0` - Drop the unavailable `rst2html` dependency from the Go repo's Sphinx `docs/requirements.txt` — concierge-py has no Sphinx docs site
- `a4165f1` - Add a topic index and "How this documentation is organized" section to the Go Sphinx docs homepage — concierge-py has no Sphinx docs site
- `1c7d483` - README note that PRs are restricted to collaborators during Canonical's end-of-year break — specific to the upstream team's schedule, not concierge-py
