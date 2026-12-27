# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The live engine swap (engine_swap): a newer installed build replaces the
running one in this worker -- routes, tasks and state follow through hooks --
or the old build stays and the reason is recorded.  Bryan, 2026-12-19:
"bounce the server twice ... is untenable"."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.licensing import engine_restart, engine_settings, engine_swap
from backend.licensing.engine_swap import SwapAborted


@pytest.fixture(autouse=True)
def _fresh():
    engine_swap.reset()
    engine_swap._state.hooks = []  # pylint: disable=protected-access
    engine_restart.reset()
    yield
    engine_swap.reset()
    engine_swap._state.hooks = []  # pylint: disable=protected-access
    engine_restart.reset()
    sys.modules.pop("sw_engine", None)


def _module(version):
    return SimpleNamespace(__version__=version)


class _Loader:
    """The bits of ModuleLoader a swap uses."""

    def __init__(self, module):
        self._loaded_modules = {"sw_engine": module}
        self.translated = []
        self.verified = True

    def get_module(self, code):
        return self._loaded_modules.get(code)

    def _inject_module_translator(self, code, module, path):
        self.translated.append((code, module, path))

    def verify_engine_file(self, _code, _path):
        return self.verified

    def engine_refusal(self, _code, _path):
        if self.verified is True:
            return None
        return self.verified or engine_swap.REASON_SIGNATURE

    def note_engine_loaded(self, code, path):
        self.noted = (code, path)

    def _exec_engine(self, _code, _path):
        return _module("2.0")


def _entry():
    return engine_restart.LoadedEngine(
        path="/m/.runtime/sw_engine/1.0-aaa/sw_engine.so",
        version="1.0",
        live_dir="/m/sw_engine_3.x",
        fingerprint="aaa",
    )


def _swap(loader, prepared=None, prepare_error=None):
    def prepare(_loader, _code, _entry):
        if prepare_error is not None:
            raise prepare_error
        return prepared

    with patch.object(engine_swap, "_loader", return_value=loader), patch.object(
        engine_swap, "_prepare", side_effect=prepare
    ), patch.object(engine_swap.engine_restart, "note_loaded"), patch.object(
        engine_swap.engine_compat, "installed_version", return_value="2.0"
    ):
        return asyncio.run(engine_swap.swap_engine("sw_engine", _entry(), "bbb", "st"))


class TestSwap:
    def test_success_installs_the_new_module_and_runs_hooks(self):
        old, new = _module("1.0"), _module("2.0")
        loader = _Loader(old)
        seen = []
        engine_swap.register_hook(lambda code, o, n: seen.append((code, o, n)))
        with patch.object(engine_swap, "drain_seconds", return_value=3600):
            assert _swap(loader, prepared=(new, "/m/new/sw_engine.so", 2048)) is True
        assert loader.get_module("sw_engine") is new
        assert sys.modules["sw_engine"] is new
        assert seen == [("sw_engine", old, new)]
        record = engine_swap.swap_records()[0]
        assert (record.from_version, record.to_version, record.state) == (
            "1.0",
            "2.0",
            "swapped",
        )
        retired = engine_swap.retired_builds()
        assert [(r.code, r.version, r.rss_kb) for r in retired] == [
            ("sw_engine", "1.0", 2048)
        ]

    def test_async_hooks_are_awaited(self):
        loader = _Loader(_module("1.0"))
        seen = []

        async def hook(code, _old, _new):
            seen.append(code)

        engine_swap.register_hook(hook)
        with patch.object(engine_swap, "drain_seconds", return_value=3600):
            _swap(loader, prepared=(_module("2.0"), "/m/new/sw_engine.so", 1))
        assert seen == ["sw_engine"]

    def test_refused_build_keeps_the_old_one_with_a_reason(self):
        old = _module("1.0")
        loader = _Loader(old)
        error = SwapAborted(engine_swap.REASON_MIGRATION_PENDING, "waits for x")
        assert _swap(loader, prepare_error=error) is False
        assert loader.get_module("sw_engine") is old
        record = engine_swap.swap_records()[0]
        assert (record.state, record.reason) == ("refused", "migration_pending")
        assert engine_swap.retired_builds() == []
        # a migration wait needs no restart: nothing asks for one
        assert engine_restart.blocked_reason("sw_engine", "bbb") is None

    def test_copy_failure_asks_for_a_restart(self):
        loader = _Loader(_module("1.0"))
        error = SwapAborted(engine_swap.REASON_COPY_FAILED, "disk full")
        _swap(loader, prepare_error=error)
        assert engine_restart.blocked_reason("sw_engine", "bbb") == "copy_failed"

    def test_a_failing_hook_puts_the_old_build_back(self):
        old, new = _module("1.0"), _module("2.0")
        loader = _Loader(old)
        calls = []

        def routes(code, o, n):
            calls.append(n)
            if n is new:
                raise SwapAborted(engine_swap.REASON_ROUTES_FAILED, "no routes")

        engine_swap.register_hook(routes)
        assert _swap(loader, prepared=(new, "/m/new/sw_engine.so", 1)) is False
        assert loader.get_module("sw_engine") is old
        assert sys.modules["sw_engine"] is old
        assert calls == [new, old]  # moved over, then moved back
        assert engine_swap.swap_records()[0].reason == "routes_failed"

    def test_an_unexpected_hook_error_does_not_undo_the_swap(self):
        new = _module("2.0")
        loader = _Loader(_module("1.0"))

        def broken(*_args):
            raise RuntimeError("cache hook bug")

        engine_swap.register_hook(broken)
        with patch.object(engine_swap, "drain_seconds", return_value=3600):
            assert _swap(loader, prepared=(new, "/m/new/sw_engine.so", 1)) is True
        assert loader.get_module("sw_engine") is new

    def test_engine_not_loaded_is_not_swapped(self):
        loader = _Loader(None)
        loader._loaded_modules = {}  # pylint: disable=protected-access
        assert _swap(loader, prepared=(_module("2.0"), "/x", 1)) is False


class TestCheckNow:
    def test_refused_build_is_not_retried_until_the_install_changes(self):
        entry = _entry()
        calls = []

        async def fake_swap(code, _entry, digest, stamp):
            calls.append(stamp)
            engine_swap._refused(  # pylint: disable=protected-access
                code, _entry, (digest, stamp), SwapAborted("signature", "bad")
            )
            return False

        stamps = iter(["s1", "s1", "s2"])
        with patch.object(
            engine_swap,
            "_changed_with_stamps",
            side_effect=lambda: [("sw_engine", entry, "d", next(stamps))],
        ), patch.object(
            engine_swap, "swap_engine", side_effect=fake_swap
        ), patch.object(
            engine_swap, "_cleanup_copies"
        ), patch.object(
            engine_swap.engine_compat, "installed_version", return_value="2.0"
        ):
            for _ in range(3):
                asyncio.run(engine_swap.check_now())
        # s1 refused once and skipped; a changed install (s2) is tried again
        assert calls == ["s1", "s2"]


class TestPrepare:
    def _prepare(self, loader, **patches):
        defaults = {
            "compiled_module_in": "/m/sw_engine_3.x/sw_engine.so",
            "prepare_copy": "/m/.runtime/sw_engine/2.0-bbb/sw_engine.so",
        }
        defaults.update(patches)
        with patch.object(
            engine_swap.engine_compat,
            "compiled_module_in",
            return_value=defaults["compiled_module_in"],
        ), patch.object(
            engine_swap.engine_runtime,
            "prepare_copy",
            side_effect=(
                defaults["prepare_copy"]
                if isinstance(defaults["prepare_copy"], Exception)
                else None
            ),
            return_value=defaults["prepare_copy"],
        ), patch.object(
            engine_swap, "_check_schema"
        ), patch.object(
            engine_swap.engine_runtime, "mapped_rss_kb", return_value=1500
        ):
            return engine_swap._prepare(  # pylint: disable=protected-access
                loader, "sw_engine", _entry()
            )

    def test_returns_the_new_module_and_the_old_builds_cost(self):
        module, path, rss = self._prepare(_Loader(_module("1.0")))
        assert module.__version__ == "2.0"
        assert path.endswith("2.0-bbb/sw_engine.so")
        assert rss == 1500

    def test_nothing_installed(self):
        with pytest.raises(SwapAborted) as exc:
            self._prepare(_Loader(_module("1.0")), compiled_module_in=None)
        assert exc.value.reason == "not_installed"

    def test_copy_failure(self):
        with pytest.raises(SwapAborted) as exc:
            self._prepare(_Loader(_module("1.0")), prepare_copy=OSError("full"))
        assert exc.value.reason == "copy_failed"

    def test_bad_signature(self):
        loader = _Loader(_module("1.0"))
        loader.verified = False
        with pytest.raises(SwapAborted) as exc:
            self._prepare(loader)
        assert exc.value.reason == "signature"

    def test_an_older_build_is_a_downgrade_not_a_bad_signature(self):
        """A validly signed but older build installed on disk is refused with
        its own reason, so the banner says what happened (engine_floor)."""
        loader = _Loader(_module("1.0"))
        loader.verified = engine_swap.REASON_DOWNGRADE
        with pytest.raises(SwapAborted) as exc:
            self._prepare(loader)
        assert exc.value.reason == "downgrade"

    def test_import_failure(self):
        loader = _Loader(_module("1.0"))
        loader._exec_engine = MagicMock(side_effect=ImportError("boom"))
        with pytest.raises(SwapAborted) as exc:
            self._prepare(loader)
        assert exc.value.reason == "import_failed"


class TestCheckSchema:
    def _check(self, required, known=True, at_or_above=True):
        loader = MagicMock()
        with patch.object(
            engine_swap.engine_compat, "probe_required_revision", return_value=required
        ), patch(
            "backend.licensing.migration_compat.is_known_revision", return_value=known
        ), patch(
            "backend.licensing.migration_compat.get_current_oss_revision",
            return_value="cur",
        ), patch(
            "backend.licensing.migration_compat.is_at_or_above",
            return_value=at_or_above,
        ), patch(
            "backend.persistence.db.get_engine"
        ), patch.object(
            engine_swap, "sessionmaker"
        ):
            engine_swap._check_schema(
                loader, "sw_engine", "/x.so"
            )  # pylint: disable=protected-access

    def test_no_requirement(self):
        self._check(None)

    def test_satisfied(self):
        self._check("rev1")

    def test_server_too_old(self):
        with pytest.raises(SwapAborted) as exc:
            self._check("rev1", known=False)
        assert exc.value.reason == "server_too_old"

    def test_migration_pending(self):
        with pytest.raises(SwapAborted) as exc:
            self._check("rev1", at_or_above=False)
        assert exc.value.reason == "migration_pending"


class TestRelease:
    def test_on_unload_is_called(self):
        old = MagicMock()
        engine_swap.release_module("sw_engine", old)
        old.on_unload.assert_called_once_with()

    def test_multitenancy_falls_back_to_the_bridge(self):
        old = SimpleNamespace()
        with patch("backend.multitenancy.bridge.release_module_engines") as release:
            engine_swap.release_module("multitenancy_engine", old)
        release.assert_called_once_with(old)

    def test_never_raises(self):
        old = MagicMock()
        old.on_unload.side_effect = RuntimeError("x")
        engine_swap.release_module("sw_engine", old)

    def test_unload_waits_for_the_drain(self):
        old = MagicMock()
        with patch.object(engine_swap, "drain_seconds", return_value=0):
            asyncio.run(
                engine_swap._unload_later("sw_engine", old)
            )  # pylint: disable=protected-access
        old.on_unload.assert_called_once_with()


class TestSettings:
    @staticmethod
    def _yaml(config):
        """sysmanage.yaml only: nothing saved in the Settings database."""
        return patch.multiple(
            engine_settings,
            get_config=lambda: config,
        ), patch.object(
            engine_settings.settings_service,
            "_get_cached_settings_bag",
            return_value=None,
        )

    def test_interval_default_and_floor(self):
        first, second = self._yaml({})
        with first, second:
            assert engine_swap.check_interval_seconds() == 180
        first, second = self._yaml({"license": {"engine_swap_check_minutes": 0.01}})
        with first, second:
            assert engine_swap.check_interval_seconds() == engine_swap.MIN_CHECK_SECONDS

    def test_database_value_wins_over_the_yaml(self):
        with patch.object(
            engine_settings,
            "get_config",
            return_value={"license": {"engine_swap_check_minutes": 10}},
        ), patch.object(
            engine_settings.settings_service,
            "_get_cached_settings_bag",
            return_value={"engine_swap_check_minutes": 5},
        ):
            assert engine_swap.check_interval_seconds() == 300

    def test_bad_values_fall_back(self):
        bad = {
            "license": {
                "engine_swap_check_minutes": "x",
                "engine_swap_drain_seconds": "y",
            }
        }
        first, second = self._yaml(bad)
        with first, second:
            assert engine_swap.check_interval_seconds() == 180
            assert engine_swap.drain_seconds() == engine_swap.DEFAULT_DRAIN_SECONDS

    def test_request_check_wakes_the_watcher(self):
        async def run():
            engine_swap._state.wake = (
                asyncio.Event()
            )  # pylint: disable=protected-access
            engine_swap.request_check()
            return engine_swap._state.wake.is_set()  # pylint: disable=protected-access

        assert asyncio.run(run()) is True

    def test_watch_turns_live_swap_on_and_off(self):
        async def run():
            with patch.object(engine_swap, "check_now") as check:
                task = asyncio.create_task(engine_swap.watch())
                await asyncio.sleep(0)
                assert (
                    engine_restart._registry.live_swap
                )  # pylint: disable=protected-access
                engine_swap.request_check()
                await asyncio.sleep(0.05)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return check.await_count

        assert asyncio.run(run()) >= 1
        assert (
            not engine_restart._registry.live_swap
        )  # pylint: disable=protected-access
