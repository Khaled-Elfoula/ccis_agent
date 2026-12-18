"""Start the CCIS Support Agent on Telegram with long polling or a webhook.

MODE=polling (the default) keeps the health server, the self-ping and run_polling.
MODE=webhook serves Render's health check and Telegram's updates on one port.
"""

import asyncio
import hmac
import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

from telegram import Update

import config
from bot.telegram import build_application

MODE_POLLING = "polling"
MODE_WEBHOOK = "webhook"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
TURN_TIMEOUT = 80.0
SEEN_UPDATES = 500
MAX_UPDATE_BYTES = 1 << 20

_last_inbound = time.time()


class _Health(BaseHTTPRequestHandler):
    """Answers 'ok' so Render sees an open port, and records when we were last called."""

    def do_GET(self):
        global _last_inbound
        _last_inbound = time.time()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


def start_self_ping(idle_seconds: int = 600) -> None:
    """If no web request arrived for idle_seconds, request our own public URL.

    Only runs on Render, where RENDER_EXTERNAL_URL is set.
    """
    url = os.environ.get("RENDER_EXTERNAL_URL")
    if not url:
        return

    def loop() -> None:
        while True:
            time.sleep(60)
            if time.time() - _last_inbound >= idle_seconds:
                try:
                    logging.info("self-ping: no web traffic for %s s, requesting %s", idle_seconds, url)
                    urllib.request.urlopen(url, timeout=30).read()
                except Exception:
                    pass

    threading.Thread(target=loop, daemon=True).start()


def start_health_server() -> None:
    """Open the PORT Render expects. Does nothing when PORT is not set (local runs)."""
    port = int(os.environ.get("PORT", "0"))
    if port:
        server = HTTPServer(("0.0.0.0", port), _Health)
        threading.Thread(target=server.serve_forever, daemon=True).start()


def mode() -> str:
    """MODE from the environment: 'webhook' when set to it, 'polling' otherwise."""
    value = (os.environ.get("MODE") or MODE_POLLING).strip().lower()
    if value != MODE_WEBHOOK:
        if value != MODE_POLLING:
            logging.warning("unknown MODE %r, using polling", value)
        return MODE_POLLING
    return MODE_WEBHOOK


def webhook_base_url() -> str:
    """The public origin Telegram posts to: WEBHOOK_BASE_URL, else RENDER_EXTERNAL_URL."""
    return (
        os.environ.get("WEBHOOK_BASE_URL")
        or os.environ.get("RENDER_EXTERNAL_URL")
        or ""
    ).strip()


def origin(url: str) -> str:
    """A URL's scheme and host without its path, so a log line never shows the secret path."""
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.netloc else url


class WebhookDispatcher:
    """Hand webhook updates to the application once each, one turn per chat at a time.

    Telegram is answered before the turn starts, so a slow model never makes it resend
    the same update; the turn itself is capped at timeout seconds.
    """

    def __init__(
        self,
        application,
        loop: asyncio.AbstractEventLoop,
        timeout: float = TURN_TIMEOUT,
        seen: int = SEEN_UPDATES,
    ) -> None:
        self.application = application
        self.loop = loop
        self.timeout = timeout
        self.seen = seen
        self._ids: OrderedDict[int, None] = OrderedDict()
        self._ids_lock = threading.Lock()
        self._locks: dict[int, asyncio.Lock] = {}

    def submit(self, update: Update) -> bool:
        """Queue the update on the loop; False when its id was already handled."""
        if not self._remember(update.update_id):
            return False
        asyncio.run_coroutine_threadsafe(self._turn(update), self.loop)
        return True

    def _remember(self, update_id: int) -> bool:
        with self._ids_lock:
            if update_id in self._ids:
                return False
            self._ids[update_id] = None
            while len(self._ids) > self.seen:
                self._ids.popitem(last=False)
            return True

    async def _turn(self, update: Update) -> None:
        chat_id = update.effective_chat.id if update.effective_chat else 0
        lock = self._locks.setdefault(chat_id, asyncio.Lock())
        try:
            async with lock:
                await asyncio.wait_for(self.application.process_update(update), self.timeout)
        except asyncio.TimeoutError:
            logging.warning("webhook: chat=%s turn timed out after %s s", chat_id, self.timeout)
        except Exception as exc:
            logging.error("webhook: chat=%s turn failed: %s", chat_id, type(exc).__name__)


def webhook_handler(dispatcher: WebhookDispatcher, path: str, secret: str):
    """Build the request handler for Render's health check and Telegram's updates."""
    application = dispatcher.application
    wanted = path.strip("/")

    class _Webhook(BaseHTTPRequestHandler):
        def do_GET(self):
            self._health(body=True)

        def do_HEAD(self):
            self._health(body=False)

        def do_POST(self):
            if not secret or not hmac.compare_digest(
                self.headers.get(SECRET_HEADER) or "", secret
            ):
                self._reply(403)
                return
            if self.path.split("?")[0].strip("/") != wanted:
                self._reply(404)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._reply(400)
                return
            if not 0 < length <= MAX_UPDATE_BYTES:
                self._reply(400)
                return
            try:
                update = Update.de_json(json.loads(self.rfile.read(length)), application.bot)
            except (ValueError, TypeError, KeyError):
                self._reply(400)
                return
            if update is None:
                self._reply(400)
                return
            dispatcher.submit(update)
            self._reply(200)

        def _health(self, body: bool) -> None:
            global _last_inbound
            if self.path.split("?")[0] != "/":
                self._reply(404)
                return
            _last_inbound = time.time()
            self._reply(200, b"ok" if body else b"")

        def _reply(self, status: int, body: bytes = b"") -> None:
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    return _Webhook


async def register_webhook(
    application, base_url: str, path: str, secret: str
) -> bool:
    """Tell Telegram where to post updates, and log only whether it worked."""
    url = base_url.rstrip("/") + "/" + path.strip("/")
    try:
        await application.bot.set_webhook(
            url=url,
            secret_token=secret,
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=False,
        )
    except Exception as exc:
        logging.error("webhook: set_webhook failed: %s", type(exc).__name__)
        return False
    logging.info("webhook: set_webhook ok for %s", origin(base_url))
    return True


async def start_webhook(
    port: int, path: str, secret: str, base_url: str
) -> tuple:
    """Start the application and the one server on PORT, and register the webhook."""
    application = build_application(with_updater=False)
    await application.initialize()
    await application.start()
    server = ThreadingHTTPServer(
        ("0.0.0.0", port),
        webhook_handler(WebhookDispatcher(application, asyncio.get_running_loop()), path, secret),
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logging.info("webhook: listening on port %s", server.server_address[1])
    await register_webhook(application, base_url, path, secret)
    return application, server


async def stop_application(application) -> None:
    """Stop the application, leaving the webhook registered at Telegram."""
    try:
        await application.stop()
        await application.shutdown()
    except Exception as exc:
        logging.warning("webhook: shutdown failed: %s", type(exc).__name__)


def run_webhook() -> None:
    """Check the webhook settings and serve on PORT until the process is stopped."""
    try:
        port = int((os.environ.get("PORT") or "").strip() or 0)
    except ValueError:
        raise SystemExit("PORT must be the port number Render assigns")
    path = (os.environ.get("WEBHOOK_PATH") or "").strip().strip("/")
    secret = (os.environ.get("WEBHOOK_SECRET") or "").strip()
    base_url = webhook_base_url()
    missing = [
        name
        for name, value in (
            ("PORT", port),
            ("WEBHOOK_PATH", path),
            ("WEBHOOK_SECRET", secret),
            ("WEBHOOK_BASE_URL or RENDER_EXTERNAL_URL", base_url),
        )
        if not value
    ]
    if missing:
        raise SystemExit(f"missing in .env: {', '.join(missing)}")
    if config.TELEGRAM_BOT_TOKEN and path in config.TELEGRAM_BOT_TOKEN:
        raise SystemExit("WEBHOOK_PATH must not be part of the bot token")

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    application = server = None
    try:
        application, server = loop.run_until_complete(
            start_webhook(port, path, secret, base_url)
        )
        loop.run_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if server is not None:
            server.shutdown()
        if application is not None:
            loop.run_until_complete(stop_application(application))
        loop.close()


def require_config() -> None:
    """Stop with the list of the settings the bot cannot run without."""
    missing = [
        name
        for name, value in (
            ("TELEGRAM_BOT_TOKEN", config.TELEGRAM_BOT_TOKEN),
            ("GEMINI_API_KEY", config.GEMINI_API_KEY),
            ("MODEL", config.MODEL),
        )
        if not value
    ]
    if missing:
        raise SystemExit(f"missing in .env: {', '.join(missing)}")


def main() -> None:
    """Check the configuration and run the bot."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # These libraries print full request URLs, which contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    if mode() == MODE_WEBHOOK:
        require_config()
        run_webhook()
        return

    start_health_server()
    start_self_ping()

    require_config()
    application = build_application()
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
