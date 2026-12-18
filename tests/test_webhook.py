"""Tests for the webhook mode in main.py, with Telegram mocked."""

import asyncio
import json
import logging
import threading
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram import Update, User
from telegram.ext import ExtBot

import config
import main
from bot.telegram import build_application

SECRET = "s3cret-value"
PATH = "hook-8f3a1c"
BODY = {
    "update_id": 41,
    "message": {
        "message_id": 1,
        "date": 1700000000,
        "chat": {"id": 7, "type": "private"},
        "from": {"id": 7, "is_bot": False, "first_name": "Sara"},
        "text": "when is the add and drop deadline?",
    },
}
HEADER = "X-Telegram-Bot-Api-Secret-Token"


class FakeApplication:
    """Stands in for the PTB Application and records the updates it is given."""

    bot = None

    def __init__(self, delay: float = 0.0) -> None:
        self.updates: list[Update] = []
        self.delay = delay
        self.active = 0
        self.peak = 0

    async def process_update(self, update: Update) -> None:
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            self.updates.append(update)
        finally:
            self.active -= 1


class FakeAgent:
    def __init__(self) -> None:
        self.calls: list[tuple[int, str]] = []
        self.last_tools: dict[int, list[str]] = {}

    def reply(self, chat_id: int, text: str) -> str:
        self.calls.append((chat_id, text))
        return "answer"


def post(port: int, path: str, body: bytes, secret: str | None) -> tuple[int, bytes]:
    """POST a body to the local webhook server and return status and reply body."""
    headers = {HEADER: secret} if secret is not None else {}
    return _request(port, "POST", path, body, headers)


def _request(
    port: int, method: str, path: str, body: bytes | None = None, headers=None
) -> tuple[int, bytes]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=body, headers=headers or {}, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


@asynccontextmanager
async def served(application, path: str = PATH, secret: str = SECRET):
    """Run the webhook request handler on a free port and yield its port."""
    loop = asyncio.get_running_loop()
    dispatcher = main.WebhookDispatcher(application, loop)
    server = ThreadingHTTPServer(("127.0.0.1", 0), main.webhook_handler(dispatcher, path, secret))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def test_a_wrong_secret_is_refused_with_403():
    async def run():
        application = FakeApplication()
        async with served(application) as port:
            status, _ = await asyncio.to_thread(
                post, port, "/" + PATH, json.dumps(BODY).encode(), "not-the-secret"
            )
            await asyncio.sleep(0.05)
        return status, application.updates

    status, updates = asyncio.run(run())
    assert status == 403
    assert updates == []


def test_an_empty_secret_never_accepts_an_update():
    async def run():
        application = FakeApplication()
        async with served(application, secret="") as port:
            status, _ = await asyncio.to_thread(
                post, port, "/" + PATH, json.dumps(BODY).encode(), ""
            )
            await asyncio.sleep(0.05)
        return status, application.updates

    status, updates = asyncio.run(run())
    assert status == 403
    assert updates == []


def test_get_on_the_root_answers_ok():
    async def run():
        async with served(FakeApplication()) as port:
            return await asyncio.to_thread(_request, port, "GET", "/")

    assert asyncio.run(run()) == (200, b"ok")


def test_head_on_the_root_answers_ok():
    async def run():
        async with served(FakeApplication()) as port:
            return await asyncio.to_thread(_request, port, "HEAD", "/")

    assert asyncio.run(run())[0] == 200


def test_the_same_update_id_is_processed_once():
    async def run():
        application = FakeApplication()
        async with served(application) as port:
            body = json.dumps(BODY).encode()
            first = await asyncio.to_thread(post, port, "/" + PATH, body, SECRET)
            second = await asyncio.to_thread(post, port, "/" + PATH, body, SECRET)
            await asyncio.sleep(0.05)
        return first[0], second[0], application.updates

    first, second, updates = asyncio.run(run())
    assert (first, second) == (200, 200)
    assert [update.update_id for update in updates] == [41]


def test_a_valid_update_reaches_the_handler(monkeypatch):
    async def initialize(bot):
        bot._bot_user = User(id=1, first_name="bot", is_bot=True)

    monkeypatch.setattr(ExtBot, "initialize", initialize)
    monkeypatch.setattr(ExtBot, "send_message", AsyncMock())
    monkeypatch.setattr(ExtBot, "send_chat_action", AsyncMock())
    agent = FakeAgent()

    async def run():
        application = build_application(agent, with_updater=False)
        await application.initialize()
        await application.start()
        try:
            async with served(application) as port:
                status, _ = await asyncio.to_thread(
                    post, port, "/" + PATH, json.dumps(BODY).encode(), SECRET
                )
                for _ in range(100):
                    if agent.calls:
                        break
                    await asyncio.sleep(0.02)
        finally:
            await application.stop()
            await application.shutdown()
        return status

    assert asyncio.run(run()) == 200
    assert agent.calls == [(7, BODY["message"]["text"])]


def test_turns_for_one_chat_do_not_overlap():
    async def run():
        application = FakeApplication(delay=0.05)
        loop = asyncio.get_running_loop()
        dispatcher = main.WebhookDispatcher(application, loop)
        for update_id in (1, 2):
            payload = {**BODY, "update_id": update_id}
            dispatcher.submit(Update.de_json(payload, None))
        await asyncio.sleep(0.3)
        return application.peak, [update.update_id for update in application.updates]

    peak, processed = asyncio.run(run())
    assert peak == 1
    assert processed == [1, 2]


def test_a_slow_turn_is_cut_off_at_the_timeout(caplog):
    async def run():
        application = FakeApplication(delay=5)
        loop = asyncio.get_running_loop()
        dispatcher = main.WebhookDispatcher(application, loop, timeout=0.05)
        dispatcher.submit(Update.de_json(BODY, None))
        await asyncio.sleep(0.2)
        return application.updates

    with caplog.at_level(logging.WARNING, logger="main"):
        updates = asyncio.run(run())
    assert updates == []
    assert "timed out" in caplog.text


def test_the_webhook_is_registered_without_logging_the_secret(caplog):
    async def run():
        bot = SimpleNamespace(set_webhook=AsyncMock())
        application = SimpleNamespace(bot=bot)
        with caplog.at_level(logging.INFO, logger="main"):
            worked = await main.register_webhook(
                application, "https://ccis-bot.example/", PATH, SECRET
            )
        return worked, bot.set_webhook.call_args.kwargs

    worked, arguments = asyncio.run(run())
    assert worked is True
    assert arguments["url"] == "https://ccis-bot.example/" + PATH
    assert arguments["secret_token"] == SECRET
    assert arguments["allowed_updates"] == Update.ALL_TYPES
    assert arguments["drop_pending_updates"] is False
    assert SECRET not in caplog.text
    assert PATH not in caplog.text


def test_a_failed_registration_is_logged_and_reported(caplog):
    async def run():
        bot = SimpleNamespace(set_webhook=AsyncMock(side_effect=RuntimeError("nope")))
        with caplog.at_level(logging.ERROR, logger="main"):
            return await main.register_webhook(
                SimpleNamespace(bot=bot), "https://ccis-bot.example", PATH, SECRET
            )

    assert asyncio.run(run()) is False
    assert "set_webhook failed" in caplog.text
    assert SECRET not in caplog.text


def test_mode_defaults_to_polling(monkeypatch):
    monkeypatch.delenv("MODE", raising=False)
    assert main.mode() == "polling"
    monkeypatch.setenv("MODE", "webhook")
    assert main.mode() == "webhook"
    monkeypatch.setenv("MODE", "something else")
    assert main.mode() == "polling"


def test_webhook_base_url_prefers_the_setting_over_render(monkeypatch):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://onrender.example")
    monkeypatch.delenv("WEBHOOK_BASE_URL", raising=False)
    assert main.webhook_base_url() == "https://onrender.example"
    monkeypatch.setenv("WEBHOOK_BASE_URL", "https://bot.example")
    assert main.webhook_base_url() == "https://bot.example"


def test_polling_mode_starts_the_health_server_self_ping_and_long_polling(monkeypatch):
    calls: list[object] = []

    class Polling:
        def run_polling(self, allowed_updates=None):
            calls.append(allowed_updates)

    monkeypatch.delenv("MODE", raising=False)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(main, "start_health_server", lambda: calls.append("health"))
    monkeypatch.setattr(main, "start_self_ping", lambda: calls.append("ping"))
    monkeypatch.setattr(main, "build_application", lambda: Polling())
    monkeypatch.setattr(main, "run_webhook", lambda: calls.append("webhook"))

    main.main()

    assert calls == ["health", "ping", Update.ALL_TYPES]


def test_webhook_mode_skips_the_self_ping(monkeypatch):
    calls: list[str] = []

    monkeypatch.setenv("MODE", "webhook")
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(main, "start_health_server", lambda: calls.append("health"))
    monkeypatch.setattr(main, "start_self_ping", lambda: calls.append("ping"))
    monkeypatch.setattr(main, "run_webhook", lambda: calls.append("webhook"))

    main.main()

    assert calls == ["webhook"]


def test_webhook_mode_refuses_to_start_without_its_settings(monkeypatch):
    for name in (
        "PORT",
        "WEBHOOK_PATH",
        "WEBHOOK_SECRET",
        "WEBHOOK_BASE_URL",
        "RENDER_EXTERNAL_URL",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(SystemExit) as stop:
        main.run_webhook()
    assert "WEBHOOK_SECRET" in str(stop.value)


def test_the_webhook_path_is_never_the_bot_token(monkeypatch):
    monkeypatch.setenv("PORT", "8080")
    monkeypatch.setenv("WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("WEBHOOK_PATH", "123:abc")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://ccis-bot.example")
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123:abc")

    with pytest.raises(SystemExit) as stop:
        main.run_webhook()
    assert "bot token" in str(stop.value)


def test_a_post_on_another_path_is_not_found():
    async def run():
        application = FakeApplication()
        async with served(application) as port:
            status, _ = await asyncio.to_thread(
                post, port, "/other-path", json.dumps(BODY).encode(), SECRET
            )
            await asyncio.sleep(0.05)
        return status, application.updates

    status, updates = asyncio.run(run())
    assert status == 404
    assert updates == []


def test_webhook_mode_serves_the_health_check_on_the_port(monkeypatch):
    async def initialize(bot):
        bot._bot_user = User(id=1, first_name="bot", is_bot=True)

    monkeypatch.setattr(ExtBot, "initialize", initialize)
    monkeypatch.setattr("bot.telegram.Agent", FakeAgent)
    registered = AsyncMock(return_value=True)
    monkeypatch.setattr(main, "register_webhook", registered)

    async def run():
        application, server = await main.start_webhook(
            0, PATH, SECRET, "https://ccis-bot.example"
        )
        try:
            answer = await asyncio.to_thread(_request, server.server_address[1], "GET", "/")
            updater = application.updater
        finally:
            server.shutdown()
            server.server_close()
            await main.stop_application(application)
        return answer, updater

    answer, updater = asyncio.run(run())
    assert answer == (200, b"ok")
    assert updater is None
    assert registered.await_count == 1
