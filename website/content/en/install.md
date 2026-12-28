# Install fbchat-v2

The [PyPI distribution]({{pypi}}) is called `fbchat-v2`. In Python, use `import fbchat_v2`. To receive an encrypted message right away, follow [Your first bot](#first-bot).

## Choose an environment {#install-system-requirements}

- Use Python {{python}} or later. Create a [virtual environment](#first-bot-environment) before installing.
- HTTP and regular MQTT only require the Python package. For E2EE, choose a [v{{version}} bridge](#e2ee-setup) for your OS and architecture.
- You only need Go {{go_version}} or later and the `bridge-e2ee/meta` submodule when compiling the bridge yourself.

## Install from PyPI or source {#install-installation-namespace-selection}

<!-- tab:install-pypi | PyPI -->
```bash
python -m pip install "fbchat-v2=={{version}}"
```

This installs the base package. To use `fbchat login`, add `encrypted-storage` in the same environment.

```bash
python -m pip install "fbchat-v2[encrypted-storage]=={{version}}"
```
<!-- tab:install-source | Source -->
```bash
git clone --branch v{{version}} --recurse-submodules {{repo}}.git
cd fbchat-v2
python -m pip install -e ".[dev]"
```

Use an editable install for development and testing. After editing a module in `src/` or `package_templates/`, run `python scripts/sync_canonical_package.py` or reinstall to refresh the generated `build/fbchat_v2` copy before importing it. For E2EE in a checkout, [compile the bridge](#e2ee-setup-method-2-compile-from-source).
<!-- /tabs -->

## Choose optional dependencies {#install-extras}

| Extra | Use it for |
| --- | --- |
| `encrypted-storage` | Interactive CLI login or a Fernet-encrypted file |
| `redis-storage` | Shared encrypted sessions or a Redis webhook relay |
| `webhook` | Sending signed events and accepting replies over HTTP |
| `socks` | Connecting HTTPX through SOCKS5 |
| `e2ee` | Compatibility with older install commands. The bridge is still a separate download |
| `dev` | Tests, formatting and type checks in a source checkout |

For a bot with webhooks and Redis sessions, install both extras in one command.

```bash
python -m pip install "fbchat-v2[webhook,redis-storage]=={{version}}"
```

## Verify the imported package {#install-check-import-capability}

Save this as `check_install.py` and run `python check_install.py`. This check works offline without a Facebook session.

```python
from fbchat_v2 import BotRouter, __version__

router = BotRouter()
print(f"fbchat-v2 {__version__} · {type(router).__name__}")
```

Expect `fbchat-v2 {{version}} · BotRouter`. If `fbchat --version` disagrees, compare `python -m pip show fbchat-v2` with the path from `command -v fbchat` on macOS/Linux or `Get-Command fbchat` in PowerShell. Avoid naming your script `fbchat_v2.py`.
