# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The routes that queue a command to an agent, and a valid request for each.

Support for tests/test_command_route_authorization.py (ROADMAP 28.5).  The
list of routes comes from the command inventory's sender scan
(scripts/command_inventory_senders.py), the same scan the login-only gate
(scripts/check_login_only_routes.py) uses, so a new command-sending route is
covered without anyone adding it to a list.

FastAPI validates the path, query and body before the handler runs, so a
request missing its body is answered 422 before any role check.  The
request for each route is therefore built from the application's own OpenAPI
schema: every required field gets a value of its type, and a field that
names a host (host_id, host_ids, hostname, fqdn) gets the seeded host.
"""

from __future__ import annotations

import re
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import yaml

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
INVENTORY = REPO / "security" / "command-inventory.yaml"
LOGIN_ONLY = REPO / "security" / "login-only-routes.yaml"
SERVER_PREFIX = "sysmanage/"

# Names that say "this is the host the request is about".
HOST_ID_NAMES = {"host_id", "hostid", "target_host_id", "parent_host_id"}
HOST_LIST_NAMES = {"host_ids", "hosts", "target_host_ids"}
HOSTNAME_NAMES = {"hostname", "fqdn", "host_name"}
# Plain strings a pattern-checked field is tried with, in order.
PATTERN_TRIES = (
    "a",
    "abc",
    "vim",
    "example",
    "example.com",
    "1",
    "1.0",
    "a-1",
    "Linux",
    "ubuntu",
    "x86_64",
    "0 0 * * *",
    "00:00",
    "/tmp/a",
    "a@example.com",
)
# Fields whose handler accepts only certain words, by the field's name.
NAMED_VALUES = {"action": "restart", "os_name": "Ubuntu", "package_manager": "flatpak"}
FORMAT_VALUES = {
    "date-time": "2026-01-01T00:00:00Z",
    "date": "2026-01-01",
    "time": "00:00:00",
    "email": "someone@example.com",
    "ipv4": "192.0.2.10",
    "ipv6": "2001:db8::10",
    "hostname": "host.example.com",
    "uri": "https://example.com/",
    "binary": "a",
}


@dataclass(frozen=True)
class CommandRoute:
    """One route the scan found to reach an agent command."""

    label: str
    where: str
    roles: tuple
    login_only: bool

    @property
    def module(self) -> str:
        """``backend.api.x`` from ``sysmanage/backend/api/x.py:func``."""
        path = self.where[len(SERVER_PREFIX) :].split(":", 1)[0]
        return path[: -len(".py")].replace("/", ".")

    @property
    def function(self) -> str:
        """The handler's own name."""
        return self.where.rsplit(":", 1)[1].rsplit(".", 1)[-1]

    @property
    def method(self) -> str:
        """The HTTP method of the label."""
        return self.label.split(" ", 1)[0]


def _login_only_keys() -> set:
    data = yaml.safe_load(LOGIN_ONLY.read_text(encoding="utf-8")) or {}
    return {
        (str(entry.get("route", "")), str(entry.get("where", "")))
        for entry in data.get("routes") or []
        if isinstance(entry, dict)
    }


def _route_contexts(senders) -> dict:
    """``{(label, where): roles}`` for every route context of every sender."""
    found: dict = {}
    every = list(senders.sites.values()) + [[site] for site in senders.dynamic]
    for sites in every:
        for site in sites:
            for context in site.contexts:
                if context.is_route and context.where.startswith(SERVER_PREFIX):
                    roles = found.setdefault((context.label, context.where), set())
                    roles.update(context.roles)
    return found


def command_routes() -> list:
    """Every server route that queues an agent command, from the static scan
    of backend/ (Pro+ engine routes are not part of this repository)."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    # pylint: disable=import-outside-toplevel,import-error
    from command_inventory_scan import Index, build_index
    from command_inventory_senders import scan_senders

    # pylint: enable=import-outside-toplevel,import-error
    data = yaml.safe_load(INVENTORY.read_text(encoding="utf-8")) or {}
    index = build_index(REPO, ["backend"], "sysmanage", Index())
    senders = scan_senders(
        index, set(data.get("commands") or {}), set(data.get("message_types") or {})
    )
    login_only = _login_only_keys()
    return [
        CommandRoute(label, where, tuple(sorted(roles)), (label, where) in login_only)
        for (label, where), roles in sorted(_route_contexts(senders).items())
    ]


def app_routes_for(app, route: CommandRoute) -> list:
    """The application's routes served by ``route``'s handler and method, the
    versioned /api/v1 mount first."""
    found = [
        candidate
        for candidate in app.routes
        if getattr(candidate, "endpoint", None) is not None
        and candidate.endpoint.__module__ == route.module
        and candidate.endpoint.__name__ == route.function
        and route.method in (getattr(candidate, "methods", None) or ())
    ]
    return sorted(found, key=lambda r: (not r.path.startswith("/api/v1/"), r.path))


# -- building a request -----------------------------------------------------


@dataclass
class HostRef:
    """The host a built request names, and whether it named it."""

    host_id: str
    fqdn: str
    named_in: set = field(default_factory=set)


class RequestBuilder:
    """A minimal valid request for an OpenAPI operation."""

    def __init__(self, openapi: dict, host: HostRef):
        self.openapi = openapi
        self.host = host

    def build(self, app_route) -> tuple:
        """``(method, url, query, body)`` for ``app_route``."""
        method = sorted(app_route.methods)[0]
        operation = self.openapi["paths"][app_route.path_format][method.lower()]
        url = app_route.path_format
        query = {}
        for param in operation.get("parameters") or []:
            value = self._parameter(param)
            if param.get("in") == "path":
                url = url.replace("{" + param["name"] + "}", quote(str(value), ""))
            elif param.get("in") == "query" and param.get("required"):
                query[param["name"]] = value
        body = None
        content = (operation.get("requestBody") or {}).get("content") or {}
        if "application/json" in content:
            body = self.instance(content["application/json"].get("schema") or {}, "")
        return method, url, query, body

    def _parameter(self, param: dict):
        name = param["name"]
        where = param.get("in", "")
        if name in HOST_ID_NAMES:
            self.host.named_in.add(where)
            return self.host.host_id
        if name in HOSTNAME_NAMES:
            self.host.named_in.add(where)
            return self.host.fqdn
        return self.instance(param.get("schema") or {}, name)

    # -- JSON schema to a value ------------------------------------------------

    def _resolve(self, schema: dict) -> dict:
        while "$ref" in schema:
            name = schema["$ref"].rsplit("/", 1)[-1]
            schema = self.openapi["components"]["schemas"][name]
        return schema

    def instance(self, schema: dict, name: str):
        """A value valid for ``schema``; ``name`` is the field's own name."""
        schema = self._resolve(schema)
        named = self._named_host(schema, name)
        if named is not None:
            return named
        if name in NAMED_VALUES and schema.get("type") in (None, "string"):
            return NAMED_VALUES[name]
        if _says_yes(name) and schema.get("type") == "boolean":
            return True
        for key in ("const", "default"):
            if key in schema and schema[key] is not None:
                return schema[key]
        if schema.get("enum"):
            return schema["enum"][0]
        for key in ("anyOf", "oneOf", "allOf"):
            if schema.get(key):
                return self.instance(self._first_option(schema[key]), name)
        maker = {
            "object": self._object,
            "array": self._array,
            "string": self._string,
            "integer": self._number,
            "number": self._number,
            "boolean": lambda _s, _n: False,
        }.get(schema.get("type"), self._untyped)
        return maker(schema, name)

    @staticmethod
    def _first_option(options: list) -> dict:
        for option in options:
            if option.get("type") != "null":
                return option
        return options[0]

    def _named_host(self, schema: dict, name: str):
        """The seeded host for a field whose name says it is the host."""
        kind = schema.get("type")
        if name in HOST_ID_NAMES and kind in (None, "string"):
            self.host.named_in.add("body")
            return self.host.host_id
        if name in HOSTNAME_NAMES and kind in (None, "string"):
            self.host.named_in.add("body")
            return self.host.fqdn
        if name in HOST_LIST_NAMES and kind == "array":
            self.host.named_in.add("body")
            item = self._resolve(schema.get("items") or {})
            if item.get("type") == "object":
                return [self._object(item, "")]
            return [self.host.host_id]
        return None

    def _untyped(self, schema: dict, name: str):
        if "properties" in schema:
            return self._object(schema, name)
        return "a"

    def _object(self, schema: dict, _name: str) -> dict:
        properties = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        return {
            key: self.instance(value, key)
            for key, value in properties.items()
            if key in required or _says_yes(key)
        }

    def _array(self, schema: dict, name: str) -> list:
        count = max(1, int(schema.get("minItems") or 1))
        item = schema.get("items") or {}
        return [self.instance(item, name) for _ in range(count)]

    @staticmethod
    def _number(schema: dict, _name: str):
        value = 1
        for key in ("minimum", "exclusiveMinimum"):
            if schema.get(key) is not None:
                value = int(schema[key]) + (1 if key == "exclusiveMinimum" else 0)
        if schema.get("type") == "number":
            return float(value)
        return value

    def _string(self, schema: dict, name: str) -> str:
        fmt = schema.get("format")
        if fmt == "uuid" or name == "id" or name.endswith(("_id", "ids")):
            return _sized(str(uuid.uuid4()), schema)
        if fmt in FORMAT_VALUES:
            return FORMAT_VALUES[fmt]
        pattern = schema.get("pattern")
        if pattern:
            return _matching(pattern, schema)
        return _sized("a", schema)


def _says_yes(name: str) -> bool:
    """A flag the caller sets to confirm what it asks for (acknowledge_overwrite,
    confirm): set, so the request is not refused for the missing word."""
    return name.startswith(("acknowledge", "confirm"))


def _sized(text: str, schema: dict) -> str:
    """``text`` padded to the schema's minLength and cut to its maxLength."""
    low = int(schema.get("minLength") or 0)
    high = schema.get("maxLength")
    if len(text) < low:
        text = text + "a" * (low - len(text))
    if high is not None:
        text = text[: int(high)]
    return text


def _matching(pattern: str, schema: dict) -> str:
    """A plain string the pattern accepts, or "a" when none of the tries do."""
    for candidate in PATTERN_TRIES:
        sized = _sized(candidate, schema)
        if re.search(pattern, sized):
            return sized
    return _sized("a", schema)
