# Install the E2EE bridge

Python starts `fbchat-bridge-e2ee` as a local Go process and exchanges JSON-RPC over stdin and stdout. Use `v{{version}}` of both the Python package and the bridge so that the handshake agrees on version and capabilities.

## Install with the CLI or choose a release binary {#e2ee-setup-method-1-auto-install-cli-or-pre-built-binaries}

In your [active Python environment](#install), install the package from PyPI and check the CLI version. The `encrypted-storage` extra supports encrypted login session storage.

```bash
python -m pip install "fbchat-v2[encrypted-storage]=={{version}}"
fbchat --version
fbchat bridge install
```

With `FBCHAT_E2EE_BIN` unset, the CLI reuses a cached file if its SHA-256 matches. On a fresh download, it checks both `SHA256SUMS` and the executable against a trusted digest. See the files in [GitHub Release v{{version}}]({{repo}}/releases/tag/v{{version}}).

| Platform | Release file |
| --- | --- |
| Windows x64 | `fbchat-bridge-e2ee-windows-amd64.exe` |
| Linux x64 | `fbchat-bridge-e2ee-linux-amd64` |
| Linux ARM64 | `fbchat-bridge-e2ee-linux-arm64` |
| macOS Intel | `fbchat-bridge-e2ee-darwin-amd64` |
| macOS Apple Silicon | `fbchat-bridge-e2ee-darwin-arm64` |

For a manual download, verify SHA-256 against an independent trusted source, grant execute permission on Linux or macOS and set `FBCHAT_E2EE_BIN` to the absolute path. Build from source for Windows ARM64.

## Build from source {#e2ee-setup-method-2-compile-from-source}

Start at the root of a trusted checkout of tag `v{{version}}`. You need Git, Python and Go `{{go_version}}` or newer as specified in [go.mod]({{source}}/bridge-e2ee/go.mod). The RPC smoke test below runs locally without cookies.

<!-- tab:build-win | Windows PowerShell -->

```powershell
git submodule update --init --recursive bridge-e2ee/meta
if ($LASTEXITCODE -ne 0) { throw "Submodule setup failed" }
New-Item -ItemType Directory -Force build | Out-Null
go -C bridge-e2ee build -trimpath -o ../build/fbchat-bridge-e2ee.exe .
if ($LASTEXITCODE -ne 0) { throw "Bridge build failed" }
$binary = (Resolve-Path build/fbchat-bridge-e2ee.exe).Path
python scripts/smoke_bridge_rpc.py $binary --expected-version "{{version}}"
if ($LASTEXITCODE -ne 0) { throw "Bridge RPC check failed" }
$env:FBCHAT_E2EE_BIN = $binary
$env:FBCHAT_E2EE_SHA256 = (Get-FileHash $binary -Algorithm SHA256).Hash.ToLowerInvariant()
```

<!-- tab:build-unix | Linux / macOS -->

```bash
git submodule update --init --recursive bridge-e2ee/meta &&
mkdir -p build &&
go -C bridge-e2ee build -trimpath -o ../build/fbchat-bridge-e2ee . &&
binary="$PWD/build/fbchat-bridge-e2ee" &&
python scripts/smoke_bridge_rpc.py "$binary" --expected-version "{{version}}" &&
digest=$(python -c '
import hashlib, pathlib, sys
print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())
' "$binary") &&
export FBCHAT_E2EE_BIN="$binary" FBCHAT_E2EE_SHA256="$digest"
```

<!-- /tabs -->

The final commands pin the path and SHA-256 of **your own build** in the current terminal session. Computing a hash from an unverified download does not establish where the file came from.

## Binary resolution order {#e2ee-setup-binary-resolution-order}

1. `binary_path=` selects a file for the instance being created.
2. `FBCHAT_E2EE_BIN` applies to the process when no instance path is supplied.
3. In a source checkout, the library looks for `build/fbchat-bridge-e2ee` or its `.exe` equivalent. Rebuild if the source is newer than the executable.
4. The library checks the cache for this version. Cached files and automatic downloads require a trusted digest from the release package or `FBCHAT_E2EE_SHA256`.

An explicit path to a missing file raises `FileNotFoundError`. With `FBCHAT_E2EE_SHA256` set, the library verifies the file before every launch, including watchdog restarts. If the digest mismatches, stop and check the file’s source and version.

## Check readiness before connecting {#e2ee-setup-doctor}

After [signing in](#session), run `fbchat doctor` to check Python, the bridge, HTTPS connectivity and the saved session. The bridge requires all four cookies, `c_user`, `xs`, `datr` and `fr`. Keep their values private.

> [!NOTE]
> `fbchat doctor` checks startup requirements. To confirm that the encrypted channel is ready, wait for the [E2EE listener](#e2ee-listener) with `require_e2ee=True`.
