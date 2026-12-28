"""Offline checks for published examples. Run from an isolated wheel installation."""

from __future__ import annotations

import ast
import asyncio
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from types import ModuleType
import unittest
from unittest.mock import AsyncMock, patch

from bs4 import BeautifulSoup
from cryptography.fernet import Fernet
import httpx

import fbchat_v2
from fbchat_v2 import BotEvent, MessengerBot, listeningE2EEEvent, webhook
from fbchat_v2._messaging import _send

from build_docs import OUTPUT, project_info, render_body, required_tag
from check_docs import check_install_commands, check_links, check_page, check_parity


class ValidationTests(unittest.TestCase):
    def test_landing_page_and_explicit_language_links(self):
        # Exercise the built bootstrap without a browser or real storage.
        runner = """
const { runInNewContext } = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const [pathname, lang, preference] = process.argv.slice(1);
const location = {
  pathname, search: '?src=docs', hash: '#errors-ping',
  replace(url) { process.stdout.write(url); },
};
const localStorage = {
  getItem(key) {
    if (preference === 'blocked') throw new Error('Storage disabled');
    return key === 'fbchat-docs-lang' ? preference || null : null;
  },
};
const document = {documentElement: {lang, dataset: {}}};
runInNewContext(source, {document, location, localStorage});
"""
        for name, lang in (("index.html", "en"), ("vi.html", "vi"), ("en.html", "en")):
            doc = BeautifulSoup((OUTPUT / name).read_text("utf-8"), "html.parser")
            self.assertEqual(required_tag(doc, "html")["lang"], lang)
            script = required_tag(doc, "head script:not([src])").get_text()
            paths = (
                ("/fbchat/", "/fbchat/index.html")
                if name == "index.html"
                else ("/fbchat/" + name,)
            )
            for path in paths:
                for saved in ("", "vi", "en", "unknown", "blocked"):
                    with self.subTest(path=path, saved=saved):
                        result = subprocess.run(
                            ["node", "-e", runner, path, lang, saved],
                            input=script,
                            text=True,
                            capture_output=True,
                            check=True,
                            timeout=5,
                        )
                        redirect = name == "index.html" and saved == "vi"
                        self.assertEqual(
                            result.stdout,
                            "vi.html?src=docs#errors-ping" if redirect else "",
                        )

    def test_broken_destinations(self):
        for html in (
            '<a href="#missing">help</a>',
            '<div id="same"></div><div id="same"></div>',
            '<button aria-controls="missing"></button>',
            '<a href="old.html">old version</a>',
        ):
            with self.subTest(html=html), self.assertRaises(ValueError):
                check_links(BeautifulSoup(html, "html.parser"), OUTPUT, project_info())

    def test_unclosed_tab_group(self):
        with self.assertRaisesRegex(ValueError, "Missing end of tabs"):
            render_body("<!-- tab:demo | Demo -->\nExample", {})

    def test_old_release_links_only_in_changelog(self):
        info = project_info()
        for link in (
            info["repo"] + "/releases/tag/v0.0.1",
            "https://pypi.org/project/fbchat-v2/0.0.1/",
        ):
            element = f'<a href="{link}">v0.0.1</a>'
            with self.subTest(link=link), self.assertRaisesRegex(ValueError, "Stale"):
                check_links(BeautifulSoup(element, "html.parser"), OUTPUT, info)
            history = f'<section id="changelog">{element}</section>'
            check_links(BeautifulSoup(history, "html.parser"), OUTPUT, info)

    def test_stale_loader_despite_current_badge(self):
        page = BeautifulSoup((OUTPUT / "vi.html").read_text("utf-8"), "html.parser")
        pin = required_tag(page, ".package-loader__command strong")
        pin.string = "fbchat-v2==0.0.1"
        with self.assertRaisesRegex(ValueError, "Stale install command"):
            check_page(page, "vi", OUTPUT, project_info())

    def test_installation_drift(self):
        for command in (
            "pip install fbchat-v2",
            "pip install fbchat-v2==0.0.1",
            "pip install fbchat-v2[missing]==1.0.0",
            "git clone --branch v0.0.1 repo",
        ):
            with self.subTest(command=command), self.assertRaises(ValueError):
                check_install_commands(command, "1.0.0", set())

    def test_changed_example_in_one_translation(self):
        def page(value):
            return BeautifulSoup(
                f'<section class="doc-section" id="sample"><pre data-lang="python">{value}</pre></section>',
                "html.parser",
            )

        with self.assertRaisesRegex(ValueError, "code differs"):
            check_parity(page("x = 1"), page("x = 2"))


class WheelExamples(unittest.TestCase):
    page: BeautifulSoup
    version: str

    @classmethod
    def setUpClass(cls) -> None:
        # check_docs.py verifies the same code appears in both translations.
        cls.page = BeautifulSoup((OUTPUT / "en.html").read_text("utf-8"), "html.parser")
        cls.version = project_info()["version"]

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "FB_SESSION_FILE": str(self.work / "test.enc"),
                    "FB_SESSION_KEY": Fernet.generate_key().decode("ascii"),
                    "FB_WEBHOOK_SECRET": secrets.token_hex(32),
                    "FB_CHAT_JID": "101@msgr",
                    "FB_ADMIN_ID": "202",
                },
                clear=True,
            )
        )
        self.enterContext(
            patch.object(
                socket.socket,
                "connect",
                side_effect=AssertionError("Network is disabled"),
            )
        )
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.scope = {"__name__": "docs_example"}

    def sample(self, anchor: str) -> str:
        node = required_tag(self.page, "#" + anchor)
        container = node.parent if node.name == "h3" else node
        if container is None:
            self.fail(f"Missing topic for {anchor}")
        return required_tag(container, 'pre[data-lang="python"]').get_text()

    def load(self, *anchors: str) -> None:
        for anchor in anchors:
            exec(compile(self.sample(anchor), anchor, "exec"), self.scope)

    def test_imports_and_public_reference(self):
        self.assertEqual(self.version, fbchat_v2.__version__)
        self.load("install-check-import-capability")
        self.assertIn(f"fbchat-v2 {self.version} · BotRouter", self.out.getvalue())
        reference = self.page.find(id="api-reference").get_text()
        for name in fbchat_v2.__all__ + webhook.__all__:
            self.assertIn(name, reference)
        # One notebook example imports the file created in the preceding step.
        module = ModuleType("check_session")
        exec(self.sample("async-model-cli-application-entry-point"), vars(module))
        with patch.dict(sys.modules, {"check_session": module}):
            for block in self.page.select('pre[data-lang="python"]'):
                code = block.get_text()
                for statement in ast.walk(ast.parse(code)):
                    if isinstance(statement, (ast.Import, ast.ImportFrom)):
                        exec(ast.get_source_segment(code, statement), {})

    def test_cli_creates_pinned_starter(self):
        cli = [sys.executable, "-I", "-m", "fbchat_v2.cli"]
        result = subprocess.run(
            cli + ["--version"], capture_output=True, text=True, check=True, timeout=15
        )
        self.assertEqual(result.stdout.strip(), f"fbchat {self.version}")
        subprocess.run(
            cli + ["init", "demo"],
            cwd=self.work,
            capture_output=True,
            check=True,
            timeout=15,
        )
        folder = self.work / "demo"
        pin = (folder / "requirements.txt").read_text("utf-8").strip()
        self.assertIn(f'"{pin}"', self.page.find(id="first-bot").get_text())
        compile((folder / "bot.py").read_text("utf-8"), "bot.py", "exec")

    def test_lookup_prints_only_the_encrypted_chat(self):
        self.load("first-bot-chat")
        bot = self.scope["bot"]
        for text, encrypted in (
            ("/ping", True),
            ("/findchat", False),
            ("/findchat", True),
        ):
            event = BotEvent(
                "lookup",
                "message",
                target="101@msgr" if encrypted else 99,
                text=text,
                sender_id="202",
                e2ee=encrypted,
            )
            asyncio.run(bot.router.dispatch(event, bot))
        self.assertEqual(self.out.getvalue().splitlines(), ["101@msgr"])

    def test_framework_filters_sender_and_chat(self):
        with patch.object(MessengerBot, "run", autospec=True):
            self.load("bot-commands", "bot-routing", "bot-receipts")
        bot = self.scope["bot"]
        with patch.object(
            bot, "send_text", return_value={"deliveryStatus": "acknowledged"}
        ) as send:
            for sender, target in (
                ("303", "101@msgr"),
                ("202", "404@msgr"),
                ("202", "101@msgr"),
            ):
                event = BotEvent(
                    "support",
                    "message",
                    target=target,
                    text="/P",
                    sender_id=sender,
                    e2ee=True,
                    message_id="msg",
                    sender_jid="202@msgr",
                )
                asyncio.run(bot.router.dispatch(event, bot))
            send.assert_awaited_once_with(
                "101@msgr", "pong", reply_to_id="msg", reply_to_sender_jid="202@msgr"
            )

    def test_http_recipient_examples(self):
        self.load("send-recipient")
        self.scope["data_fb"] = {
            "FacebookID": "99",
            "clientRevision": "1",
            "fb_dtsg": "fixture",
            "jazoest": "1",
            "cookieFacebook": "fixture=1",
        }
        response = httpx.Response(
            200,
            request=httpx.Request("POST", "https://example.invalid/"),
            json={"payload": {"actions": [{"message_id": "mid.ok"}]}},
        )
        with patch.object(
            _send, "send_request_async", return_value=response
        ) as request:
            for tab in ("send-user", "send-group", "send-many", "send-reply"):
                code = compile(
                    self.sample(tab), tab, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
                )
                asyncio.run(eval(code, self.scope))
                self.load("send-handling-responses")
                self.assertEqual(self.scope["message_id"], "mid.ok")
            forms = [call.args[0]["data"] for call in request.await_args_list]
            self.assertEqual(len(forms), 4)
            self.assertIn("other_user_fbid", forms[0])
            self.assertIn("thread_fbid", forms[1])
            self.assertIn("specific_to_list[2]", forms[2])
            self.assertIn("replied_to_message_id", forms[3])

    def test_unknown_delivery_is_never_replayed(self):
        self.load("e2ee-listener-sending-replying-e2ee-messages")
        data = json.loads(
            self.page.select_one("#e2ee-listener pre[data-lang=json]").get_text()
        )["data"]
        listener = AsyncMock(spec=listeningE2EEEvent)
        listener.send_e2ee_message.return_value = {
            "messageId": "local-id",
            "deliveryStatus": "unknown",
        }
        asyncio.run(self.scope["reply_ping"](listener, data))
        listener.send_e2ee_message.assert_awaited_once_with(
            data["chatJid"],
            "pong",
            reply_to_id=data["id"],
            reply_to_sender_jid=data["senderJid"],
        )
        self.assertIn("unconfirmed", self.out.getvalue())

    def test_webhook_bytes_and_reply_size(self):
        self.load("webhooks-signatures", "webhooks-reply")
        key = self.scope["secret"]
        stamp = int(time.time())
        token = secrets.token_urlsafe(24)
        event = {
            "type": "message",
            "account": "support",
            "text": "Xin chào",
            "e2ee": True,
            "reply_token": token,
        }
        raw = json.dumps(event, ensure_ascii=False).encode()
        headers = {
            webhook.TIMESTAMP_HEADER: str(stamp),
            webhook.SIGNATURE_HEADER: webhook.sign_webhook(key, stamp, "event", raw),
        }
        self.assertEqual(self.scope["verify_event"](headers, raw), event)
        with self.assertRaises(PermissionError):
            self.scope["verify_event"](headers, raw + b" ")

        def receive(request):
            sent = request.content
            self.assertLess(len(sent), 32 * 1024)
            self.assertEqual(
                json.loads(sent), {"reply_token": token, "text": "💬" * 4096}
            )
            ts = int(request.headers[webhook.TIMESTAMP_HEADER])
            self.assertEqual(
                request.headers[webhook.SIGNATURE_HEADER],
                webhook.sign_webhook(key, ts, "reply", sent),
            )
            return httpx.Response(200)

        async def run():
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(receive)
            ) as client:
                response = await self.scope["reply"](client, token, "💬" * 4096)
                self.assertEqual(response.status_code, 200)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
