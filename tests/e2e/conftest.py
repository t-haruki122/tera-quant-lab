"""Run Chromium against an isolated app and retain diagnostics on failure."""

import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

import pytest
from playwright.sync_api import Error, expect

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EXTERNAL_ASSETS = re.compile(
    r'<link\b[^>]*\bhref="https://fonts\.(?:googleapis|gstatic)\.com[^"]*"[^>]*>\s*'
    r'|<script\b[^>]*\bsrc="https://cdn\.jsdelivr\.net/npm/chart\.js@[^"]*"[^>]*></script>\s*'
)
FAILURE = pytest.StashKey[bool]()


@dataclass(frozen=True)
class AppServer:
    origin: str
    root: Path


@contextmanager
def run_server(root, registration_mode):
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "PYTHONIOENCODING": "utf-8",
        "DATABASE_URL": f"sqlite+aiosqlite:///{(root / 'app.db').as_posix()}",
        "SECRET_KEY": token_urlsafe(48),
        "APP_ENV": "development",
        "HOST": "127.0.0.1",
        "REGISTRATION_MODE": registration_mode,
        "RATE_LIMIT_ENABLED": "false",
        "SYMBOL_DIRECTORY_ENABLED": "false",
        "JQUANTS_ENABLED": "false",
        "JQUANTS_API_KEY": "",
        "EDINET_ENABLED": "false",
        "EDINET_API_KEY": "",
        "CACHE_WARM_ENABLED": "false",
        "PORTFOLIO_SNAPSHOTS_ENABLED": "true",
        "YFINANCE_CACHE_DIR": "",
        "MCP_HTTP_ENABLED": "true",
        "MCP_ALLOWED_HOSTS": "",
        "CORS_ORIGINS": "",
        "CONTENT_SECURITY_POLICY": "",
        "CACHE_TTL_CURRENT_PRICE": "3600",
    }
    log_path = root / "uvicorn.log"
    port_path = root / "port"
    network_log = root / "external-network.txt"
    with log_path.open("wb") as log, subprocess.Popen(
        [sys.executable, "-u", str(HERE / "server.py"), str(root)],
        cwd=root, env=env, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
    ) as process:
        try:
            opener = build_opener(ProxyHandler({}))
            deadline = time.monotonic() + 25
            while process.poll() is None and time.monotonic() < deadline:
                if port_path.exists() and (port := port_path.read_text(encoding="ascii")):
                    origin = f"http://127.0.0.1:{port}"
                    try:
                        with opener.open(f"{origin}/health", timeout=1) as response:
                            if json.load(response)["migration"]:
                                break
                    except (URLError, TimeoutError):
                        pass
                time.sleep(0.05)
            else:
                pytest.fail(f"Uvicorn did not start:\n{log_path.read_text(encoding='utf-8', errors='replace')}")
            yield AppServer(origin, root)
        finally:
            assert process.stdin is not None
            with suppress(OSError):
                process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        assert not network_log.exists(), network_log.read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def app_server(tmp_path_factory):
    with run_server(tmp_path_factory.mktemp("app-open"), "open") as server:
        yield server


@pytest.fixture(scope="session")
def first_user_server(tmp_path_factory):
    with run_server(tmp_path_factory.mktemp("app-first-user"), "first_user") as server:
        yield server


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    return {
        **browser_context_args,
        "locale": "ja-JP",
        "viewport": {"width": 1280, "height": 800},
        "service_workers": "block",
    }


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.failed:
        item.stash[FAILURE] = True
    return report


@pytest.fixture
def browser_page(page, request):
    context = page.context
    errors = []
    def log_console_error(message):
        if message.type == "error":
            errors.append(f"{message.location['url']} {message.text}".strip())

    page.on("console", log_console_error)
    page.on("pageerror", lambda error: errors.append(error.stack or str(error)))
    context.tracing.start(screenshots=True, snapshots=True, sources=True)
    try:
        yield page
    finally:
        if errors or request.node.stash.get(FAILURE, False):
            path = HERE / "artifacts" / re.sub(r"[^\w.-]+", "-", request.node.name)
            path.mkdir(parents=True, exist_ok=True)
            with suppress(Error):
                page.screenshot(path=path / "failure.png", timeout=5_000)
            context.tracing.stop(path=path / "trace.zip")
        else:
            context.tracing.stop()
        assert not errors, "Browser errors:\n" + "\n".join(errors)


@pytest.fixture
def open_page(browser_page):
    def open_app(server, user=None):
        page = browser_page

        def route_request(route):
            url = route.request.url
            if url == f"{server.origin}/" and route.request.resource_type == "document":
                response = route.fetch(max_redirects=0)
                route.fulfill(response=response, body=EXTERNAL_ASSETS.sub("", response.text()))
            elif url.startswith(f"{server.origin}/"):
                route.continue_()
            else:
                route.abort()

        page.context.route("**/*", route_request)
        page.add_init_script(path=HERE / "offline-chart.js")
        if user is not None:
            page.add_init_script(f"localStorage.setItem('stockAnalyzerUser', {json.dumps(json.dumps(user))});")
        page.goto(server.origin)
        return page

    return open_app


@pytest.fixture
def password():
    return "e2e-password-123"


@pytest.fixture
def registered_user(browser_page, app_server, password):
    response = browser_page.request.post(f"{app_server.origin}/user/register", data={
        "username": f"e2e-{uuid4().hex[:12]}", "password": password,
    })
    expect(response).to_be_ok()
    return response.json()


@pytest.fixture
def dashboard(open_page, app_server, registered_user):
    page = open_page(app_server, registered_user)
    expect(page.get_by_role("combobox", name="ウォッチリスト")).to_be_visible()
    return page
