# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Selenium-based Hosts UI Tests for BSD/cross-platform compatibility
Tests the Hosts page grid/table rendering and functionality

IMPORTANT: Keep this file in sync with any Playwright version if created
When adding/modifying tests, ensure feature parity across platforms.
"""

import time

import pytest
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By

from tests.ui.ui_stack import SEED_HOST_FQDN

# MUI DataGrid: data rows carry data-id; the header row is also a
# "MuiDataGrid-row--..." element, so a bare class match counts it as data.
DATA_ROW = ".MuiDataGrid-row[data-id]"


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


def _screenshot(selenium_page, name):
    path = f"tests/ui/test-results/selenium_hosts_{name}_failure_{int(time.time())}.png"
    selenium_page.screenshot(path)
    print(f"  [ERROR] Screenshot saved: {path}")


def _open_hosts(selenium_page, test_user):
    login_helper(selenium_page, test_user)
    selenium_page.goto("/hosts")
    return selenium_page.wait_for_element_visible(
        By.CSS_SELECTOR, '[role="grid"]', timeout=20
    )


def _seed_row(selenium_page):
    """The grid row of the host the UI stack seeded."""
    return selenium_page.wait_for_element_visible(
        By.XPATH,
        f'//div[contains(@class, "MuiDataGrid-row") and @data-id]'
        f'[.//*[contains(text(), "{SEED_HOST_FQDN}")]]',
        timeout=20,
    )


def test_hosts_page_loads(selenium_page, test_user, ui_config, start_server):
    """The Hosts page loads and renders its grid."""
    browser_name = selenium_page.browser_name
    print(f"\n=== Testing Hosts page load with Selenium ({browser_name}) ===")
    try:
        grid = _open_hosts(selenium_page, test_user)
        current_url = selenium_page.get_current_url()
        assert "/hosts" in current_url, f"Expected /hosts in URL, got: {current_url}"
        assert grid.is_displayed(), "Hosts grid is not visible"
        print(f"  [OK] Hosts page loaded with its grid ({browser_name})")
    except Exception:
        _screenshot(selenium_page, "load")
        raise


def test_hosts_data_displays(selenium_page, test_user, ui_config, start_server):
    """The seeded host shows as a data row in the grid."""
    browser_name = selenium_page.browser_name
    print(f"\n=== Testing Hosts data display with Selenium ({browser_name}) ===")
    try:
        _open_hosts(selenium_page, test_user)
        row = _seed_row(selenium_page)
        assert SEED_HOST_FQDN in row.text, f"Row text: {row.text!r}"
        rows = selenium_page.find_elements(By.CSS_SELECTOR, DATA_ROW)
        print(f"  [OK] {len(rows)} data row(s); seeded host shown ({browser_name})")
    except Exception:
        _screenshot(selenium_page, "data")
        raise


def test_hosts_grid_interactive(selenium_page, test_user, ui_config, start_server):
    """Sorting by a column header and selecting a row both work."""
    browser_name = selenium_page.browser_name
    print(f"\n=== Testing Hosts grid interactivity with Selenium ({browser_name}) ===")
    try:
        _open_hosts(selenium_page, test_user)
        _seed_row(selenium_page)

        header = selenium_page.wait_for_element_clickable(
            By.XPATH,
            '//div[@role="columnheader"][.//*[normalize-space(text())="FQDN"]]',
        )
        before = header.get_attribute("aria-sort")
        header.click()
        selenium_page.wait.until(
            lambda _driver: header.get_attribute("aria-sort") != before
        )
        print(f"  [OK] FQDN sort: {before} -> {header.get_attribute('aria-sort')}")

        # Sorting re-renders the rows: look the row up again.
        checkbox = _seed_row(selenium_page).find_element(
            By.CSS_SELECTOR, 'input[type="checkbox"]'
        )
        selenium_page.driver.execute_script("arguments[0].click();", checkbox)
        selenium_page.wait.until(
            lambda _driver: _seed_row(selenium_page).get_attribute("aria-selected")
            == "true"
        )
        print(f"  [OK] Row selection works ({browser_name})")
    except Exception:
        _screenshot(selenium_page, "interactive")
        raise


if __name__ == "__main__":
    # For debugging individual tests
    pytest.main([__file__, "-v", "-s"])
