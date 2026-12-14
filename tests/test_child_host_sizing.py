# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Child host sizing: vCPUs, memory and disk (ROADMAP 28.32).

The create endpoint never trusts the dialog: every value is parsed, ranged
against the distribution and refused when the hypervisor cannot honor it.
These tests pin the per-hypervisor rules, the unit normalization, the
free-space block, and the LXD hand-off to the container engine.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api import child_host_sizing as sizing
from backend.api.child_host_creation_dispatch import _try_lxd_plan_based_creation
from backend.api.child_host_models import CreateWslChildHostRequest

GIB = 1024**3


def _request(**overrides):
    payload = {
        "child_type": "kvm",
        "distribution": "ubuntu-24.04",
        "hostname": "guest",
        "username": "admin",
        "password": "hunter2",
        "vm_name": "vm1",
    }
    payload.update(overrides)
    return CreateWslChildHostRequest(**payload)


def _dist(name="Ubuntu", identifier="ubuntu-24.04"):
    return SimpleNamespace(
        distribution_name=name, install_identifier=identifier, display_name=name
    )


class _Query:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_a, **_k):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


class _Session:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def query(self, _model):
        return _Query(self._rows)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _device(mount, free_gib):
    return SimpleNamespace(mount_point=mount, available_size_bytes=free_gib * GIB)


def _detail(exc):
    return str(exc.value.detail)


class TestParsing:
    @pytest.mark.parametrize(
        "value,expected",
        [
            ("4G", 4096),
            ("4096M", 4096),
            ("4GiB", 4096),
            ("4gb", 4096),
            (" 1.5G ", 1536),
            (2048, 2048),
            ("2048", 2048),
            ("1T", 1024 * 1024),
        ],
    )
    def test_memory_is_normalized_to_mib(self, value, expected):
        assert sizing.parse_memory_mb(value) == expected

    @pytest.mark.parametrize("value", ["", "lots", "-2G", "0", "4X", "0.3M", True])
    def test_bad_memory_is_a_422(self, value):
        with pytest.raises(HTTPException) as exc:
            sizing.parse_memory_mb(value)
        assert exc.value.status_code == 422

    @pytest.mark.parametrize(
        "value,expected",
        [("20G", 20), ("20", 20), (20, 20), ("1T", 1024), ("4096M", 4), ("20GiB", 20)],
    )
    def test_disk_is_normalized_to_whole_gib(self, value, expected):
        assert sizing.parse_disk_gb(value) == expected

    @pytest.mark.parametrize("value", ["1500M", "1.5G", "big", "0G"])
    def test_disk_that_is_not_whole_gib_is_a_422(self, value):
        with pytest.raises(HTTPException) as exc:
            sizing.parse_disk_gb(value)
        assert exc.value.status_code == 422
        assert "GiB" in _detail(exc)


class TestLimits:
    def test_kvm_applies_the_distribution_defaults(self):
        limits = sizing.sizing_limits("kvm", _dist())
        assert limits["supported"] == {"cpus": True, "memory": True, "disk": True}
        assert limits["defaults"] == {"cpus": 2, "memory_mb": 2048, "disk_gb": 20}

    def test_windows_guests_need_more(self):
        limits = sizing.sizing_limits(
            "kvm", _dist("Windows Server", "windows-server-2022")
        )
        assert limits["defaults"]["memory_mb"] == 4096
        assert limits["defaults"]["disk_gb"] == 64
        assert limits["minimums"]["memory_mb"] == 2048
        assert limits["minimums"]["disk_gb"] == 32

    def test_vmm_has_no_vcpu_choice(self):
        limits = sizing.sizing_limits("vmm", _dist("OpenBSD", "openbsd-8.0"))
        assert limits["supported"]["cpus"] is False
        assert limits["defaults"]["cpus"] == 1

    def test_lxd_limits_are_optional(self):
        limits = sizing.sizing_limits("lxd", _dist())
        assert limits["optional"] is True
        assert limits["defaults"] == {"cpus": None, "memory_mb": None, "disk_gb": None}

    def test_wsl_supports_nothing(self):
        limits = sizing.sizing_limits("wsl", None, "Ubuntu-24.04")
        assert not any(limits["supported"].values())

    def test_an_unknown_distribution_gets_the_fallback(self):
        limits = sizing.sizing_limits("kvm", None, "mystery-os")
        assert limits["defaults"]["memory_mb"] == 2048


class TestResolve:
    def test_kvm_defaults_fill_an_empty_request(self):
        out = sizing.resolve_sizing(_request(), _dist())
        assert out == {"cpus": 2, "memory_mb": 2048, "disk_gb": 20}

    def test_kvm_values_are_normalized(self):
        out = sizing.resolve_sizing(
            _request(cpus=8, memory="8G", disk_size="100G"), _dist()
        )
        assert out == {"cpus": 8, "memory_mb": 8192, "disk_gb": 100}

    @pytest.mark.parametrize(
        "field,value,needle",
        [
            ("cpus", 0, "vCPUs"),
            ("cpus", 65, "vCPUs"),
            ("memory", "512M", "MiB"),
            ("disk_size", "4G", "GiB"),
            ("memory", "lots", "Memory"),
        ],
    )
    def test_out_of_range_or_malformed_is_a_422(self, field, value, needle):
        with pytest.raises(HTTPException) as exc:
            sizing.resolve_sizing(_request(**{field: value}), _dist())
        assert exc.value.status_code == 422
        assert needle in _detail(exc)

    def test_vmm_accepts_one_vcpu_and_refuses_more(self):
        req = _request(child_type="vmm", distribution="openbsd-8.0")
        out = sizing.resolve_sizing(req, _dist("OpenBSD", "openbsd-8.0"))
        assert out["cpus"] == 1
        assert out["memory_mb"] == 1024
        with pytest.raises(HTTPException) as exc:
            sizing.resolve_sizing(
                _request(child_type="vmm", distribution="openbsd-8.0", cpus=2),
                _dist("OpenBSD", "openbsd-8.0"),
            )
        assert exc.value.status_code == 422
        assert "one vCPU" in _detail(exc)

    def test_lxd_empty_means_no_limit(self):
        out = sizing.resolve_sizing(
            _request(child_type="lxd", container_name="c1"), _dist()
        )
        assert out == {"cpus": None, "memory_mb": None, "disk_gb": None}

    def test_lxd_limits_are_validated_when_set(self):
        out = sizing.resolve_sizing(
            _request(child_type="lxd", cpus=2, memory="512M", disk_size="10G"),
            _dist(),
        )
        assert out == {"cpus": 2, "memory_mb": 512, "disk_gb": 10}
        with pytest.raises(HTTPException):
            sizing.resolve_sizing(_request(child_type="lxd", memory="64M"), _dist())

    @pytest.mark.parametrize(
        "field,value", [("cpus", 2), ("memory", "4G"), ("disk_size", "40G")]
    )
    def test_wsl_refuses_every_field_rather_than_ignoring_it(self, field, value):
        req = _request(child_type="wsl", distribution="Ubuntu-24.04", **{field: value})
        with pytest.raises(HTTPException) as exc:
            sizing.resolve_sizing(req, None)
        assert exc.value.status_code == 422

    def test_wsl_without_sizing_resolves_to_nothing(self):
        req = _request(child_type="wsl", distribution="Ubuntu-24.04")
        assert sizing.resolve_sizing(req, None) == {
            "cpus": None,
            "memory_mb": None,
            "disk_gb": None,
        }

    def test_an_unknown_type_refuses_sizing(self):
        with pytest.raises(HTTPException) as exc:
            sizing.resolve_sizing(_request(child_type="hyperv", cpus=2), None)
        assert exc.value.status_code == 422


class TestDiskFree:
    def test_the_longest_covering_mount_point_wins(self):
        session = _Session(
            [_device("/", 500), _device("/var", 30), _device("/home", 900)]
        )
        free, path = sizing.disk_free(session, SimpleNamespace(id="h"), "kvm")
        assert (free, path) == (30, "/var/lib/libvirt/images")

    def test_a_disk_larger_than_reliable_free_space_is_refused(self):
        session = _Session([_device("/", 15)])
        with pytest.raises(HTTPException) as exc:
            sizing.resolve_sizing(
                _request(disk_size="40G"),
                _dist(),
                session=session,
                host=SimpleNamespace(id="h"),
            )
        assert exc.value.status_code == 422
        assert "15 GiB" in _detail(exc)

    def test_bhyve_and_lxd_free_space_is_never_reliable(self):
        session = _Session([_device("/", 1)])
        host = SimpleNamespace(id="h")
        assert sizing.disk_free(session, host, "bhyve") == (None, None)
        assert sizing.disk_free(session, host, "lxd") == (None, None)
        # ...so a big disk is not blocked there.
        out = sizing.resolve_sizing(
            _request(child_type="bhyve", disk_size="500G"),
            _dist("FreeBSD", "freebsd-14"),
            session=session,
            host=host,
        )
        assert out["disk_gb"] == 500

    def test_no_covering_mount_means_unknown(self):
        session = _Session([_device("/home", 5), SimpleNamespace(mount_point=None)])
        assert sizing.disk_free(session, SimpleNamespace(id="h"), "vmm") == (
            None,
            "/var/vmm",
        )

    def test_an_inventory_error_means_unknown_not_refused(self):
        class _Broken:
            def query(self, _m):
                raise RuntimeError("db down")

        assert sizing.disk_free(_Broken(), SimpleNamespace(id="h"), "kvm") == (
            None,
            "/var/lib/libvirt/images",
        )


class TestHostFigures:
    def test_threads_win_over_cores(self):
        assert sizing.host_cpus(SimpleNamespace(cpu_threads=16, cpu_cores=8)) == 16
        assert sizing.host_cpus(SimpleNamespace(cpu_threads=None, cpu_cores=8)) == 8
        assert sizing.host_cpus(SimpleNamespace()) is None

    def test_memory(self):
        assert sizing.host_memory_mb(SimpleNamespace(memory_total_mb=32768)) == 32768
        assert sizing.host_memory_mb(SimpleNamespace(memory_total_mb=0)) is None

    def test_configured_sizing_ignores_non_integers(self):
        child = SimpleNamespace(
            configured_cpus=4, configured_memory_mb="x", configured_disk_gb=None
        )
        assert sizing.configured_sizing(child) == {
            "configured_cpus": 4,
            "configured_memory_mb": None,
            "configured_disk_gb": None,
        }

    def test_engine_strings(self):
        assert sizing.engine_memory(4096) == "4096M"
        assert sizing.engine_disk(20) == "20G"
        assert sizing.engine_memory(None) is None
        assert sizing.engine_disk(None) is None


class TestSizingEndpoint:
    def _call(self, host, rows=(), dist=None, engine=object(), **query):
        session = _Session(rows)
        ref = _Session([dist] if dist else [])
        with patch.object(sizing.module_loader, "get_module", return_value=engine):
            with patch.object(sizing, "authorize_on_main"), patch.object(
                sizing, "request_sessionmaker", return_value=lambda: session
            ), patch.object(
                sizing, "sessionmaker", return_value=lambda: ref
            ), patch.object(
                sizing.db, "get_engine"
            ), patch.object(
                sizing, "get_host_or_404", return_value=host
            ):
                return sizing.get_child_host_sizing(
                    "h", current_user="admin@invalid", **query
                )

    def test_reports_limits_and_the_parent(self):
        host = SimpleNamespace(id="h", cpu_threads=8, memory_total_mb=16384)
        out = self._call(
            host,
            rows=[_device("/", 100)],
            dist=_dist(),
            child_type="kvm",
            distribution="ubuntu-24.04",
        )
        assert out["defaults"]["memory_mb"] == 2048
        assert out["host"] == {
            "cpus": 8,
            "memory_mb": 16384,
            "disk_free_gb": 100,
            "disk_free_reliable": True,
            "disk_path": "/var/lib/libvirt/images",
        }

    def test_unlicensed_is_402(self):
        with pytest.raises(HTTPException) as exc:
            self._call(SimpleNamespace(id="h"), engine=None, child_type="kvm")
        assert exc.value.status_code == 402


class _Req:
    def __init__(self, fields):
        self.model_fields = {name: object() for name in fields}

    def __call__(self, **kwargs):
        return SimpleNamespace(**kwargs)


def _lxd_engine(fields):
    return SimpleNamespace(
        LxdCreateRequest=_Req(fields),
        build_lxd_create_plan=lambda req: {"commands": [], "req": req},
    )


class TestLxdDispatch:
    PARAMS = {"container_name": "c1", "cpus": 2, "memory_mb": 1024, "disk_gb": 10}

    def test_limits_reach_the_engine(self):
        captured = []
        engine = _lxd_engine(("cpus", "memory_mb", "disk_gb"))
        with patch(
            "backend.api.child_host_creation_dispatch.module_loader.get_module",
            return_value=engine,
        ), patch(
            "backend.api.child_host_creation_dispatch._enqueue_create_plan",
            side_effect=lambda h, plan, p, t: captured.append(plan["req"]),
        ), patch(
            "backend.api.child_host_creation_dispatch._build_agent_config_yaml",
            return_value="yaml",
        ):
            assert _try_lxd_plan_based_creation(dict(self.PARAMS), "h") is True
        req = captured[0]
        assert (req.cpus, req.memory_mb, req.disk_gb) == (2, 1024, 10)

    def test_an_engine_that_cannot_apply_them_declines(self):
        with patch(
            "backend.api.child_host_creation_dispatch.module_loader.get_module",
            return_value=_lxd_engine(()),
        ):
            assert _try_lxd_plan_based_creation(dict(self.PARAMS), "h") is False

    def test_no_limits_works_with_an_old_engine(self):
        with patch(
            "backend.api.child_host_creation_dispatch.module_loader.get_module",
            return_value=_lxd_engine(()),
        ), patch(
            "backend.api.child_host_creation_dispatch._enqueue_create_plan"
        ), patch(
            "backend.api.child_host_creation_dispatch._build_agent_config_yaml",
            return_value="yaml",
        ):
            assert _try_lxd_plan_based_creation({"container_name": "c1"}, "h") is True
