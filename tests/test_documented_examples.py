"""Check the examples against real signatures and constructors without network I/O."""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path
import re
import runpy
import secrets
from textwrap import dedent
from unittest.mock import Mock

from aiohttp import web
from cryptography.fernet import Fernet
from fakeredis.aioredis import FakeRedis
import pytest
from redis.asyncio import Redis

from _features._facebook import _createPost, _get_user_info, _marketplace, _search
from fbchat_v2 import MessengerBot, webhook
from fbchat_v2._core._session_config import open_session_storage

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
FEATURES = ROOT / "src" / "_features"
FUNCTIONS = {
    "_createPost.func": _createPost.func,
    "_get_user_info.func": _get_user_info.func,
    "_search.func": _search.func,
    "_marketplace.createItem": _marketplace.createItem,
}


def test_post_audience_matches_documentation(mock_dataFB):
    form = _createPost._build_form(mock_dataFB, "Test", None)
    privacy = json.loads(form["variables"])["input"]["audience"]["privacy"]
    assert privacy["base_state"] == "EVERYONE"
    assert privacy["allow"] == privacy["deny"] == []
    guide = (ROOT / "docs/features/facebook-actions.md").read_text(encoding="utf-8")
    assert "base_state=EVERYONE" in guide and "công khai" in guide


@pytest.mark.parametrize("folder", [FEATURES, FEATURES / "_facebook"])
@pytest.mark.parametrize(
    "readme, public", [("README.md", "công khai"), ("README_EN.md", "public")]
)
def test_facebook_snippets_bind_to_real_functions(folder, readme, public):
    page = folder / readme
    text = page.read_text(encoding="utf-8")
    checked = set()
    for block in re.findall(r"```python\n(.*?)```", text, re.DOTALL):
        code = dedent(block)
        for call in ast.walk(ast.parse(code, filename=str(page))):
            if not isinstance(call, ast.Call):
                continue
            name = ast.unparse(call.func)
            if name not in FUNCTIONS:
                continue
            # Bind syntax nodes directly so no example can submit a mutation.
            kwargs = {kw.arg: kw.value for kw in call.keywords}
            bound = inspect.signature(FUNCTIONS[name]).bind(*call.args, **kwargs)
            if name == "_marketplace.createItem":
                category = ast.literal_eval(bound.arguments["typeItem"])
                assert category in _marketplace._CATEGORY_IDS
            if name == "_createPost.func":
                warning = "\n".join(code.splitlines()[: call.lineno - 1])
                assert "base_state=EVERYONE" in warning and public in warning
            checked.add(name)
    assert {"_createPost.func", "_get_user_info.func", "_search.func"} <= checked
    if folder == FEATURES:
        assert "_marketplace.createItem" in checked


@pytest.fixture
def cli_session(tmp_path, monkeypatch, mock_dataFB):
    monkeypatch.chdir(tmp_path)
    for name in ("FB_SESSION_FILE", "FB_HTTP_PROXY", "FB_REDIS_URL", "FB_COOKIES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FB_SESSION_KEY", Fernet.generate_key().decode("ascii"))
    open_session_storage().save_session(mock_dataFB)
    return mock_dataFB["cookieFacebook"]


def _startup_commands(filename: str, extras: str) -> str:
    guide = (EXAMPLES / "README.md").read_text(encoding="utf-8")
    scripts = re.findall(r"```powershell\n(.*?)```", guide, re.DOTALL)
    start = f"python examples/{filename}"
    (script,) = [block for block in scripts if start in block]
    install = f'python -m pip install -e ".[{extras}]"'
    assert script.index(install) < script.index("fbchat login") < script.index(start)
    return script


@pytest.mark.parametrize("use_redis", [False, True])
def test_webhook_example_initializes_offline(cli_session, monkeypatch, use_redis):
    filename = "04_webhook_bot.py"
    commands = _startup_commands(filename, "webhook,encrypted-storage")
    assert (
        '$env:FB_WEBHOOK_SECRET = python -c "import secrets; print(secrets.token_hex(32))"'
        in commands
    )
    monkeypatch.setenv("FB_WEBHOOK_SECRET", secrets.token_hex(32))
    monkeypatch.setenv("FB_WEBHOOK_URL", "https://webhook.example.invalid/receive")
    from_url = Mock(return_value=FakeRedis())
    monkeypatch.setattr(Redis, "from_url", from_url)
    if use_redis:
        guide = (EXAMPLES / "README.md").read_text(encoding="utf-8")
        assert ".[webhook,encrypted-storage,redis-storage]" in guide
        monkeypatch.setenv("FB_REDIS_URL", "redis://localhost:6379/0")
    run_app = Mock()
    monkeypatch.setattr(web, "run_app", run_app)
    runpy.run_path(str(EXAMPLES / filename), run_name="__main__")
    run_app.assert_called_once()
    app = run_app.call_args.args[0]
    adapter = app[webhook._WEBHOOK_APP_KEY]
    assert adapter._bots["support"]._storage.load() == cli_session
    assert (adapter._redis_store is not None) == use_redis
    assert from_url.called == use_redis
    assert "/reply" in {route.resource.canonical for route in app.router.routes()}


def test_framework_example_initializes_offline(cli_session, monkeypatch):
    filename = "05_framework_bot.py"
    _startup_commands(filename, "encrypted-storage")
    monkeypatch.setenv("FB_ADMIN_IDS", "101, 202")
    sample = runpy.run_path(str(EXAMPLES / filename))
    bot = sample["build_bot"]()
    assert isinstance(bot, MessengerBot)
    assert bot.router.has_handlers
    assert bot._storage.load() == cli_session
