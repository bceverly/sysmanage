# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Selenium-based test configuration for OpenBSD
Fallback when Playwright is not available

This file provides the same fixtures as conftest.py but using Selenium instead of Playwright

Cross-browser testing requirements:
- Chrome/Chromium: Requires chromedriver (usually: doas pkg_add chromedriver)
- Firefox: Requires geckodriver (usually: doas pkg_add firefox-geckodriver)

A driver not installed locally is fetched by Selenium Manager to match
the browser; a missing Firefox binary skips the Firefox leg.
"""

import contextlib
import gc
import os
import shutil
import subprocess
import warnings

import pytest
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.firefox.options import Options as FirefoxOptions
from selenium.webdriver.firefox.service import Service as FirefoxService
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.ui.ui_stack import UIStack


@pytest.fixture(scope="session")
def ui_config():
    """The isolated stack under test (tests/ui/ui_stack.py): its own
    PostgreSQL, single-tenant server and Vite, never the developer's real
    server or databases.  Exposes base_url, api_url and timeout."""
    stack = UIStack()
    try:
        stack.start()
    except Exception as exc:  # noqa: BLE001 - tear down whatever came up
        stack.stop()
        pytest.fail(f"Could not start the isolated UI stack: {exc}", pytrace=False)
    print(f"[INFO] UI stack: API {stack.api_url}, WebUI {stack.base_url}")
    yield stack
    stack.stop()


@pytest.fixture(scope="session")
def start_server(ui_config):
    """Kept for the tests' signatures: the stack is started by ui_config."""
    return ui_config is not None


@pytest.fixture(scope="function")
def test_user(ui_config):
    """The e2e test user (scripts/e2e_test_user.py), provisioned in the
    stack's throwaway database when the stack started.  Its userid is an
    email: the login endpoint validates it as one."""
    username, password = ui_config.credentials
    return {"username": username, "password": password}


def _get_browser_params():
    """Get browser parameters based on platform"""
    import platform

    system = platform.system()

    # NetBSD: Both Chromium and Firefox crash in headless mode (GPU/graphics issues).
    # If you need to run UI tests on NetBSD, fix the upstream browser issue first.
    if system == "NetBSD":
        pytest.fail(
            "UI tests on NetBSD are not runnable: both Chromium and Firefox "
            "crash in headless mode. Fix the upstream browser issue or run "
            "the suite on a different OS.",
            pytrace=False,
        )
    if system == "OpenBSD":
        return ["chrome"]
    return ["chrome", "firefox"]


@pytest.fixture(scope="session", params=_get_browser_params())
def browser_driver(request):
    """WebDriver instance for Selenium tests - supports Chrome and Firefox (Chrome only on NetBSD)"""
    browser_name = request.param

    # The generators quit their driver when resumed after the yield.
    if browser_name == "chrome":
        yield from _create_chrome_driver()
    elif browser_name == "firefox":
        yield from _create_firefox_driver()
    else:
        raise ValueError(f"Unsupported browser: {browser_name}")


def _find_driver(paths, name):
    """A driver from the platform's usual paths, then PATH (snap installs
    geckodriver as /snap/bin/geckodriver), else None: Selenium Manager then
    fetches the build matching the installed browser."""
    for path in paths:
        if os.path.exists(path):
            return path
    return shutil.which(name)


def _is_script(path):
    """True when ``path`` is an interpreter script (``#!``), not a binary."""
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"#!"
    except OSError:
        return False


def _create_chrome_driver():
    """Create Chrome WebDriver instance"""
    options = ChromeOptions()
    options.add_argument("--headless")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-background-timer-throttling")
    options.add_argument("--disable-backgrounding-occluded-windows")
    options.add_argument("--disable-renderer-backgrounding")

    # Enable browser logging to capture console errors
    options.set_capability("goog:loggingPrefs", {"browser": "ALL"})

    # Set Chrome binary location based on platform
    import platform

    system = platform.system()

    chrome_binary_paths = []
    if system == "NetBSD":
        chrome_binary_paths = [
            "/usr/pkg/bin/chromium",  # NetBSD (pkgin)
            "/usr/pkg/bin/chrome",  # NetBSD alternative
        ]
    else:
        # OpenBSD, FreeBSD, Linux, etc.
        chrome_binary_paths = [
            "/usr/local/bin/chrome",  # OpenBSD/FreeBSD
            "/usr/local/bin/chromium",  # OpenBSD/FreeBSD
            "/usr/bin/google-chrome",  # Linux
            "/usr/bin/chromium-browser",  # Linux
        ]

    chrome_binary = None
    for chrome_path in chrome_binary_paths:
        if os.path.exists(chrome_path):
            chrome_binary = chrome_path
            options.binary_location = chrome_path
            break

    if not chrome_binary:
        pytest.fail(
            "Chrome/Chromium binary not found in any of the standard "
            "locations. Install chromium / google-chrome before running "
            "the UI tests.",
            pytrace=False,
        )

    # Set ChromeDriver path based on platform
    chromedriver_paths = []
    if system == "NetBSD":
        chromedriver_paths = [
            "/usr/pkg/bin/chromedriver",  # NetBSD (pkgin)
        ]
    else:
        # OpenBSD, FreeBSD, Linux, etc.
        chromedriver_paths = [
            "/usr/local/bin/chromedriver",  # OpenBSD/FreeBSD
            "/usr/bin/chromedriver",  # Linux
            "/opt/chromedriver",  # Manual install
        ]

    chromedriver_path = _find_driver(chromedriver_paths, "chromedriver")
    # No local driver: Selenium Manager downloads the matching one.
    service = (
        ChromeService(executable_path=chromedriver_path)
        if chromedriver_path
        else ChromeService()
    )

    try:
        print(f"Using Chrome binary: {chrome_binary}")
        print(f"Using ChromeDriver: {chromedriver_path}")
        driver = webdriver.Chrome(service=service, options=options)
        yield driver
    finally:
        if "driver" in locals():
            driver.quit()


def _create_firefox_driver():
    """Create Firefox WebDriver instance"""
    options = FirefoxOptions()
    options.add_argument("--headless")
    options.add_argument("--width=1920")
    options.add_argument("--height=1080")

    # Set Firefox binary location based on platform
    import platform

    system = platform.system()

    firefox_binary_paths = []
    if system == "NetBSD":
        firefox_binary_paths = [
            "/usr/pkg/bin/firefox",  # NetBSD (pkgin)
        ]
    else:
        # OpenBSD, FreeBSD, Linux, etc.
        firefox_binary_paths = [
            "/usr/local/bin/firefox",  # OpenBSD/FreeBSD
            "/usr/local/lib/firefox/firefox",  # FreeBSD/OpenBSD real binary
            "/usr/bin/firefox",  # Linux
            "/usr/lib/firefox/firefox",  # Linux distro package real binary
            "/snap/firefox/current/usr/lib/firefox/firefox",  # Ubuntu snap
            "/opt/firefox/firefox",  # Manual install
        ]

    # A launcher script (Ubuntu's /usr/bin/firefox only starts the snap) is
    # not a binary geckodriver can drive: "binary is not a Firefox
    # executable".  Skip scripts and take the real binary further down.
    firefox_binary = None
    for firefox_path in firefox_binary_paths:
        if os.path.isfile(firefox_path) and not _is_script(firefox_path):
            firefox_binary = firefox_path
            options.binary_location = firefox_path
            break

    if not firefox_binary:
        # Skip for the same reason as the missing-geckodriver case below: an
        # uninstalled optional browser is "this host cannot run the Firefox
        # leg", not a defect in the product.
        pytest.skip(
            "Firefox binary not found; skipping the Firefox leg. Install "
            "firefox to run it."
        )

    # Set GeckoDriver path based on platform
    geckodriver_paths = []
    if system == "NetBSD":
        geckodriver_paths = [
            "/usr/pkg/bin/geckodriver",  # NetBSD (pkgin)
        ]
    else:
        # OpenBSD, FreeBSD, Linux, etc.
        geckodriver_paths = [
            "/usr/local/bin/geckodriver",  # OpenBSD/FreeBSD
            "/usr/bin/geckodriver",  # Linux
            "/opt/geckodriver",  # Manual install
        ]

    # No local driver: Selenium Manager downloads the matching one.
    geckodriver_path = _find_driver(geckodriver_paths, "geckodriver")
    service = FirefoxService(
        executable_path=geckodriver_path,
        service_args=["--marionette-port", "2828"],  # Explicit marionette port
        log_output=subprocess.DEVNULL,  # Suppress geckodriver logs
    )

    try:
        print(f"Using Firefox binary: {firefox_binary}")
        print(f"Using GeckoDriver: {geckodriver_path}")
        # Note: WebDriver.DEFAULT_TIMEOUT was removed in newer Selenium versions
        # Firefox startup timeout is now handled by service timeout
        driver = webdriver.Firefox(service=service, options=options)
        yield driver
    except Exception as e:
        # Known issue on some OpenBSD systems with Firefox/geckodriver compatibility.
        # Surface as a hard failure so the integration is fixed rather than masked.
        pytest.fail(
            f"Firefox/geckodriver failed to initialize: {e}",
            pytrace=False,
        )
    finally:
        if "driver" in locals():
            _quit_firefox(driver)


def _quit_firefox(driver):
    """Quit Firefox without Selenium's leaked HTTPError failing the run.

    Selenium stops geckodriver with GET /shutdown, which geckodriver answers
    405; Selenium swallows the HTTPError without closing its response, and
    the "Implicitly cleaning up <HTTPError 405>" ResourceWarning then fails
    the last test's teardown under pytest.ini's warnings-as-errors.  That is
    Selenium's leak, not ours: collect it here with only that warning
    silenced."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ResourceWarning)
        with contextlib.suppress(Exception):
            driver.quit()
        gc.collect()


@pytest.fixture
def selenium_page(browser_driver, ui_config):
    """Selenium page wrapper with common functionality"""

    class SeleniumPage:
        def __init__(self, driver, config):
            self.driver = driver
            self.config = config
            self.wait = WebDriverWait(driver, config.timeout)
            self.browser_name = driver.capabilities.get("browserName", "unknown")

        def goto(self, path):
            url = f"{self.config.base_url}{path}"
            self.driver.get(url)

        def find_element(self, by, value):
            return self.wait.until(EC.presence_of_element_located((by, value)))

        def find_elements(self, by, value):
            return self.driver.find_elements(by, value)

        def wait_for_element_visible(self, by, value, timeout=None):
            if timeout:
                wait = WebDriverWait(self.driver, timeout)
            else:
                wait = self.wait
            return wait.until(EC.visibility_of_element_located((by, value)))

        def wait_for_react_ready(self, timeout=30):
            """Wait for React to finish rendering - useful for NetBSD where rendering is slower"""
            import time

            end_time = time.time() + timeout
            while time.time() < end_time:
                try:
                    # Check if React has finished rendering by verifying DOM is stable
                    ready = self.driver.execute_script("""
                        // Check if document is ready
                        if (document.readyState !== 'complete') return false;

                        // Check if there are any pending React updates
                        // by checking if MUI input elements are present
                        const inputs = document.querySelectorAll('input[id="userid"]');
                        if (inputs.length === 0) return false;

                        // Check if the input is actually visible and not just in DOM
                        const input = inputs[0];
                        const style = window.getComputedStyle(input);
                        if (style.display === 'none' || style.visibility === 'hidden') return false;

                        return true;
                        """)
                    if ready:
                        return True
                except Exception:
                    _ = None  # empty-except: failure here is non-fatal; see code above
                time.sleep(0.5)
            return False

        def get_page_diagnostics(self):
            """Get diagnostic information about the current page state"""
            try:
                diagnostics = self.driver.execute_script("""
                    return {
                        url: window.location.href,
                        readyState: document.readyState,
                        title: document.title,
                        bodyText: document.body ? document.body.innerText.substring(0, 500) : 'NO BODY',
                        hasReactRoot: !!document.getElementById('root'),
                        rootContent: document.getElementById('root') ? document.getElementById('root').innerHTML.substring(0, 500) : 'NO ROOT',
                        inputCount: document.querySelectorAll('input').length,
                        formCount: document.querySelectorAll('form').length,
                        errors: window.console ? 'see logs' : 'no console'
                    };
                    """)
                return diagnostics
            except Exception as e:
                return {"error": str(e)}

        def get_console_logs(self):
            """Get browser console logs"""
            try:
                logs = self.driver.get_log("browser")
                return logs
            except Exception as e:
                return [{"level": "ERROR", "message": f"Could not get logs: {str(e)}"}]

        def wait_for_element_clickable(self, by, value, timeout=None):
            if timeout:
                wait = WebDriverWait(self.driver, timeout)
            else:
                wait = self.wait
            return wait.until(EC.element_to_be_clickable((by, value)))

        def get_current_url(self):
            return self.driver.current_url

        def get_title(self):
            return self.driver.title

        def screenshot(self, filename):
            self.driver.save_screenshot(filename)

    # Clear browser state before each test to prevent interference from previous tests
    # This is critical because browser_driver is session-scoped (reused across tests)
    # but test_user is function-scoped (new user per test)
    try:
        # Navigate to the base URL first to establish a domain for cookies/localStorage
        browser_driver.get(ui_config.base_url)

        # Clear all cookies
        browser_driver.delete_all_cookies()

        # Clear localStorage and sessionStorage
        browser_driver.execute_script("window.localStorage.clear();")
        browser_driver.execute_script("window.sessionStorage.clear();")

        print("[INFO] Cleared browser state (cookies, localStorage, sessionStorage)")
    except Exception as e:
        print(f"[WARNING] Failed to clear browser state: {e}")

    return SeleniumPage(browser_driver, ui_config)
