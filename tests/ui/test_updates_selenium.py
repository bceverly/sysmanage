# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Selenium-based Package Updates UI Tests for BSD/cross-platform compatibility
Tests the Package Updates page grid/table rendering and functionality

IMPORTANT: Keep this file in sync with any Playwright version if created
When adding/modifying tests, ensure feature parity across platforms.
"""

import time

import pytest
from selenium.common.exceptions import NoSuchElementException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select

from tests.ui.ui_stack import SEED_HOST_FQDN, SEED_PACKAGE


def login_helper(selenium_page, test_user):
    """Helper function to log in before running tests.

    Waits for actual login success indicators rather than fixed timeouts.
    Raises AssertionError if login fails.
    """
    selenium_page.goto("/login")

    # Wait for page to load and React to render
    try:
        selenium_page.wait_for_element_visible(By.CSS_SELECTOR, "form", timeout=10)
    except TimeoutException:
        pass  # Continue anyway

    time.sleep(3)  # Extra wait for MUI components to render

    # Wait for React to finish rendering the input fields
    if not selenium_page.wait_for_react_ready(timeout=30):
        print("  [WARNING] React may not be fully ready, continuing anyway")

    # Find and fill login form (MUI TextField selectors)
    # Try multiple selectors for username field
    username_selectors = [
        (By.CSS_SELECTOR, 'input[id="userid"]'),
        (By.CSS_SELECTOR, 'input[name="userid"]'),
        (By.CSS_SELECTOR, 'input[type="text"]'),
        (By.CSS_SELECTOR, 'input[autocomplete="email"]'),
    ]

    username_input = None
    for by, selector in username_selectors:
        try:
            username_input = selenium_page.wait_for_element_visible(
                by, selector, timeout=5
            )
            break
        except TimeoutException:
            continue

    if username_input is None:
        raise Exception("Could not find username input field in login form")

    # Two-step login (2026-10-07): the email first; Next shows the password.
    username_input.clear()
    username_input.send_keys(test_user["username"])
    selenium_page.wait_for_element_clickable(
        By.CSS_SELECTOR, 'button[type="submit"]'
    ).click()

    # Try multiple selectors for password field
    password_selectors = [
        (By.CSS_SELECTOR, 'input[id="password"]'),
        (By.CSS_SELECTOR, 'input[name="password"]'),
        (By.CSS_SELECTOR, 'input[type="password"]'),
    ]

    password_input = None
    for by, selector in password_selectors:
        try:
            password_input = selenium_page.wait_for_element_visible(
                by, selector, timeout=5
            )
            break
        except TimeoutException:
            continue

    if password_input is None:
        raise Exception("Could not find password input field in login form")

    password_input.clear()
    password_input.send_keys(test_user["password"])

    login_button = selenium_page.wait_for_element_clickable(
        By.CSS_SELECTOR, 'button[type="submit"]'
    )
    login_button.click()

    # Wait for login success - verify by checking for navigation menu visibility
    # The nav menu (#nav-menu) only becomes visible after successful authentication
    max_wait_seconds = 15
    login_succeeded = False

    for attempt in range(max_wait_seconds):
        time.sleep(1)

        # Check if we're no longer on login page
        current_url = selenium_page.driver.current_url
        if "/login" not in current_url:
            login_succeeded = True
            print(f"  [LOGIN] Redirected to {current_url} after {attempt + 1}s")
            break

        # Also check if nav menu became visible (backup check)
        try:
            nav_menu = selenium_page.driver.find_element(By.CSS_SELECTOR, "#nav-menu")
            visibility = selenium_page.driver.execute_script(
                "return getComputedStyle(arguments[0]).visibility", nav_menu
            )
            if visibility == "visible":
                login_succeeded = True
                print(f"  [LOGIN] Nav menu visible after {attempt + 1}s")
                break
        except Exception:
            pass  # Nav menu not found yet

    if not login_succeeded:
        # Capture error state for debugging
        error_msg = f"Login failed after {max_wait_seconds}s. URL: {selenium_page.driver.current_url}"
        try:
            error_elements = selenium_page.driver.find_elements(
                By.CSS_SELECTOR, '[class*="error"], [class*="alert"]'
            )
            if error_elements:
                errors = [el.text for el in error_elements if el.text]
                if errors:
                    error_msg += f" Errors on page: {errors}"
        except Exception:
            _ = None  # empty-except: failure here is non-fatal
        raise AssertionError(error_msg)

    # Brief wait for page to stabilize after login
    time.sleep(1)


def test_updates_page_loads(selenium_page, test_user, ui_config, start_server):
    """Test that the Package Updates page loads successfully"""
    browser_name = selenium_page.browser_name
    print(f"\n=== Testing Package Updates page load with Selenium ({browser_name}) ===")

    try:
        # Login first
        login_helper(selenium_page, test_user)

        # Navigate to Updates page
        selenium_page.goto("/updates")
        time.sleep(3)  # Wait for page load

        # Verify we're on the updates page
        current_url = selenium_page.get_current_url()
        assert (
            "/updates" in current_url
        ), f"Expected /updates in URL, got: {current_url}"

        # Verify page title or header
        page_header_selectors = [
            (By.XPATH, '//h1[contains(text(), "Update")]'),
            (By.XPATH, '//h2[contains(text(), "Update")]'),
            (By.XPATH, '//*[@class="page-title"][contains(text(), "Update")]'),
            (By.XPATH, '//h1[contains(text(), "Package")]'),
            (By.XPATH, '//h2[contains(text(), "Package")]'),
        ]

        header_found = False
        for by, selector in page_header_selectors:
            try:
                selenium_page.driver.find_element(by, selector)
                header_found = True
                print("  [OK] Found Updates page header")
                break
            except NoSuchElementException:
                continue

        if not header_found:
            print("  - Page header not found (may use different structure)")

        print(f"  [OK] Package Updates page loaded successfully ({browser_name})")

    except Exception:
        screenshot_path = f"tests/ui/test-results/selenium_updates_load_failure_{int(time.time())}.png"
        selenium_page.screenshot(screenshot_path)
        print(f"  [ERROR] Updates page load test failed ({browser_name})")
        print(f"  [ERROR] Screenshot saved: {screenshot_path}")
        raise


def test_updates_grid_renders(selenium_page, test_user, ui_config, start_server):
    """Test that the package updates page content renders correctly - CRITICAL TEST

    Verifies that the updates content container renders, which contains either:
    - .updates__list (when updates are available)
    - .updates__empty (when no updates are available)
    Both states are valid and indicate the page is working correctly.
    """
    browser_name = selenium_page.browser_name
    print(
        f"\n=== Testing Package Updates content rendering with Selenium ({browser_name}) ==="
    )

    try:
        # Login first
        login_helper(selenium_page, test_user)

        # Navigate to Updates page
        selenium_page.goto("/updates")
        time.sleep(5)  # Increased wait time for page to fully load

        # Look for updates page content container (uses custom card layout, not a traditional grid/table)
        # First check if the main content area is loaded
        content_selectors = [
            (By.CSS_SELECTOR, ".updates__content"),  # Main content container
            (By.CSS_SELECTOR, ".updates"),  # Page wrapper
        ]

        content_found = False
        for by, selector in content_selectors:
            try:
                selenium_page.wait_for_element_visible(by, selector, timeout=15)
                content_found = True
                print(f"  [OK] Found updates page content container: {selector}")
                break
            except TimeoutException:
                continue

        assert (
            content_found
        ), "CRITICAL: Updates page content not found! Page may not have loaded."

        # Now look for either the updates list OR the "no updates" message
        # (Both are valid - page is working either way)
        list_or_empty_selectors = [
            (By.CSS_SELECTOR, ".updates__list"),  # Updates list container
            (By.CSS_SELECTOR, ".updates__empty"),  # "No updates" message
        ]

        grid_found = False
        grid_element = None
        for by, selector in list_or_empty_selectors:
            try:
                grid_element = selenium_page.wait_for_element_visible(
                    by, selector, timeout=5
                )
                grid_found = True
                print(f"  [OK] Found updates component with selector: {selector}")
                break
            except TimeoutException:
                continue

        assert (
            grid_found
        ), "CRITICAL: Neither updates list nor 'no updates' message found! This indicates the page is broken."

        # Verify the grid is visible (has non-zero dimensions)
        assert grid_element.is_displayed(), "Grid element exists but is not visible"
        size = grid_element.size
        assert (
            size["width"] > 0 and size["height"] > 0
        ), f"Grid has zero dimensions: {size}"

        print(
            f"  [OK] Updates component is visible with dimensions: {size['width']}x{size['height']}"
        )

        # Since Updates uses a card layout (not a table), look for update items or stats instead of columns
        # Check for statistics cards (always present)
        stats_selectors = [
            (By.CSS_SELECTOR, ".updates__stats"),  # Stats container
            (By.CSS_SELECTOR, ".updates__stat-card"),  # Individual stat cards
        ]

        stats_found = False
        for by, selector in stats_selectors:
            try:
                stats_elements = selenium_page.driver.find_elements(by, selector)
                if stats_elements:
                    stats_found = True
                    print(f"  [OK] Found {len(stats_elements)} statistics element(s)")
                    break
            except NoSuchElementException:
                continue

        # Check for update items (if any exist)
        update_items = []
        try:
            update_items = selenium_page.driver.find_elements(
                By.CSS_SELECTOR, ".updates__item"
            )
            if update_items:
                print(f"  [OK] Found {len(update_items)} update item(s) in the list")
        except NoSuchElementException:
            print("  [INFO] No update items found - may indicate no updates available")

        # Page is valid if we found either stats or the empty message
        element_class = grid_element.get_attribute("class") or ""
        assert (
            stats_found or "updates__empty" in element_class
        ), "Expected to find either update statistics or 'no updates' message"

        print(f"  [OK] Package Updates page rendered successfully ({browser_name})")

    except Exception:
        screenshot_path = f"tests/ui/test-results/selenium_updates_grid_failure_{int(time.time())}.png"
        selenium_page.screenshot(screenshot_path)
        print(f"  [ERROR] Package Updates grid rendering test failed ({browser_name})")
        print(f"  [ERROR] Screenshot saved: {screenshot_path}")
        raise


def _screenshot(selenium_page, name):
    path = (
        f"tests/ui/test-results/selenium_updates_{name}_failure_{int(time.time())}.png"
    )
    selenium_page.screenshot(path)
    print(f"  [ERROR] Screenshot saved: {path}")


def _open_updates(selenium_page, test_user):
    login_helper(selenium_page, test_user)
    selenium_page.goto("/updates")
    selenium_page.wait_for_element_visible(By.CSS_SELECTOR, ".updates__content", 20)


def _seed_item(selenium_page):
    """The list item of the update the UI stack seeded."""
    return selenium_page.wait_for_element_visible(
        By.XPATH,
        '//div[contains(concat(" ", @class, " "), " updates__item ")]'
        f'[.//span[@class="updates__item-package" and text()="{SEED_PACKAGE}"]]',
        timeout=20,
    )


def test_updates_data_displays(selenium_page, test_user, ui_config, start_server):
    """The seeded update shows in the list with its host and versions."""
    browser_name = selenium_page.browser_name
    print(f"\n=== Testing Package Updates data display ({browser_name}) ===")
    try:
        _open_updates(selenium_page, test_user)
        item = _seed_item(selenium_page)
        for expected in (SEED_HOST_FQDN, "apt", "1.0-1", "1.0-2"):
            assert expected in item.text, f"{expected!r} not in {item.text!r}"
        print(f"  [OK] Seeded update shown: {item.text[:60]!r} ({browser_name})")
    except Exception:
        _screenshot(selenium_page, "data")
        raise


def test_updates_host_selector(selenium_page, test_user, ui_config, start_server):
    """The host filter lists the seeded host and filters the list by it."""
    browser_name = selenium_page.browser_name
    print(f"\n=== Testing Package Updates host selector ({browser_name}) ===")
    try:
        _open_updates(selenium_page, test_user)
        _seed_item(selenium_page)
        option_xpath = (
            '//div[@class="updates__filter"]/select'
            f'/option[contains(text(), "{SEED_HOST_FQDN}")]'
        )
        option = selenium_page.find_element(By.XPATH, option_xpath)
        select = Select(option.find_element(By.XPATH, ".."))
        select.select_by_value(option.get_attribute("value"))
        # Filtered by host, an item no longer repeats its host name.
        selenium_page.wait.until(
            lambda _driver: not _seed_item(selenium_page).find_elements(
                By.CSS_SELECTOR, ".updates__item-host"
            )
        )
        print(f"  [OK] Host filter selects {SEED_HOST_FQDN} ({browser_name})")
    except Exception:
        _screenshot(selenium_page, "selector")
        raise


def test_updates_selection_and_actions(
    selenium_page, test_user, ui_config, start_server
):
    """Selecting an update marks it and offers Execute Selected Updates."""
    browser_name = selenium_page.browser_name
    print(f"\n=== Testing Package Updates selection and actions ({browser_name}) ===")
    try:
        _open_updates(selenium_page, test_user)
        item = _seed_item(selenium_page)
        item.find_element(By.CSS_SELECTOR, ".updates__item-select svg").click()
        selenium_page.wait.until(
            lambda _driver: "selected"
            in (_seed_item(selenium_page).get_attribute("class") or "").split()
        )
        button = selenium_page.wait_for_element_visible(
            By.CSS_SELECTOR, "button.updates__execute", timeout=10
        )
        assert "(1)" in button.text, f"Execute button reads {button.text!r}"
        print(f"  [OK] Selected; action offered: {button.text!r} ({browser_name})")
    except Exception:
        _screenshot(selenium_page, "actions")
        raise


if __name__ == "__main__":
    # For debugging individual tests
    pytest.main([__file__, "-v", "-s"])
