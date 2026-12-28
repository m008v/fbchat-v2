# Testing and release verification

Use an isolated environment at the root of a [v{{version}} checkout](#install-source). These commands require no Facebook session. CI exercises Python 3.10 through 3.14 on Linux, Python 3.11 on Windows and native bridge RPC on Linux, Windows and macOS.

## Run local checks {#quality-local}

<!-- tab:test-python | Python -->
Install the `dev` extra. The `-W error` flag turns warnings into failures to catch leaked resources and deprecated APIs.

```bash
python -m pip install -e ".[dev]"
python scripts/sync_canonical_package.py --check
ruff check src tests scripts examples package_templates hatch_build.py
black --check src tests scripts examples package_templates hatch_build.py
mypy
python -m pytest tests/ -v --tb=short -W error
```

For a bug fix, run the reproducer first, then repeat the full suite. For packaging changes, check the generated namespace as well.

```bash
MYPYPATH=build mypy --explicit-package-bases build/fbchat_v2
MYPYPATH=build:src:examples mypy --explicit-package-bases examples
```
<!-- tab:test-go | Go bridge -->
Install Go {{go_version}} or later, Git and a C compiler for the race detector. Start at the repository root.

```bash
git submodule update --init --recursive bridge-e2ee/meta
go -C bridge-e2ee test -count=1 ./...
go -C bridge-e2ee vet ./...
go -C bridge-e2ee run golang.org/x/vuln/cmd/govulncheck@v1.8.0 ./...
CGO_ENABLED=1 go -C bridge-e2ee test -race -count=1 ./...
```

Use the [local RPC check](#e2ee-setup-method-2-compile-from-source) to verify the new binary’s handshake. The bridge module runs its Go tests separately from Python tests.
<!-- tab:test-release | Wheel and sdist -->
Use Python 3.11 and a fresh output directory. The `validate` command checks that the tag name matches the version. The remaining steps build distributions and check their metadata locally.

```bash
python -m pip install "build==1.5.0" "hatchling==1.32.0" "twine==7.0.0"
python scripts/release_artifacts.py validate --release-tag v{{version}}
python -m build --no-isolation --outdir dist/local-check
python -m twine check --strict dist/local-check/*
```

Install each distribution in its own clean environment and run [verify_distribution.py]({{source}}/scripts/verify_distribution.py) with the corresponding file path. A normal checkout build works for import checks. The release process also embeds trusted bridge checksums. The [`pypi` branch]({{repo}}/blob/pypi/PACKAGING.md) mirrors `src/fbchat_v2` from the verified sdist and keeps a separate packaging configuration. Compare PyPI against the original GitHub Release wheel and sdist.
<!-- /tabs -->

## Verify a release {#quality-release-checklist}

1. Compare the tag, `pyproject.toml`, `fbchat_v2.__version__` and `bridgeVersion`. Check the [changelog](#changelog) for behavior relevant to your application.
2. Open the [CI results]({{repo}}/actions/workflows/ci.yml) for the exact commit. Review the test suite, Docker, RPC and Python package checks.
3. In the [GitHub Release]({{repo}}/releases/tag/v{{version}}), compare all five binaries with `SHA256SUMS` and the wheel and sdist with `SHA256SUMS-python`. Check the package names and digests on [PyPI]({{pypi}}).
4. Create a fresh environment, [verify imports](#install-check-import-capability) and test the bot with a consenting participant. Record offline results separately from live connectivity checks.
