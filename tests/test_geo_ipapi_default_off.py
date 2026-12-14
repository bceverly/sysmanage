# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Geolocation sends no host address to a third party by default
(2026-12-14): the ipapi.co fallback is off unless an admin turned it on, and
an explicit choice -- in sysmanage.yaml or the Settings table -- still wins."""

from unittest.mock import patch

from backend.config import config as config_module
from backend.config.config_defaults import DEFAULTS


def _no_db_setting():
    return patch(
        "backend.config.settings_service._get_cached_settings_bag", return_value={}
    )


def test_the_shipped_default_is_off():
    assert DEFAULTS["geo_lookup"]["ipapi_fallback_enabled"] is False


def test_unset_means_off():
    with _no_db_setting(), patch.dict(config_module.config, {"geo_lookup": {}}):
        assert config_module.is_geo_lookup_ipapi_fallback_enabled() is False


def test_an_explicit_yaml_choice_is_kept():
    with _no_db_setting(), patch.dict(
        config_module.config, {"geo_lookup": {"ipapi_fallback_enabled": True}}
    ):
        assert config_module.is_geo_lookup_ipapi_fallback_enabled() is True


def test_a_database_setting_wins():
    with patch(
        "backend.config.settings_service._get_cached_settings_bag",
        return_value={"geo_lookup_ipapi_fallback_enabled": True},
    ):
        assert config_module.is_geo_lookup_ipapi_fallback_enabled() is True
