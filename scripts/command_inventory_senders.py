#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""Who sends each command, for ``scripts/command_inventory.py`` (ROADMAP 28.1).

A sender is code that builds a command or one of the agent's inbound message
types: ``command_type=...`` in a call, a ``{"command_type": ...}`` dict, a
command name passed to a function that queues or builds commands
(``create_command_message``, ``CommandMessage``, ``queue_command`` ...), or a
command name used as data inside a function that queues one (an action map).
The value is resolved through string literals, module constants and the
server's ``CommandType`` / ``MessageType`` enums.  A comparison
(``command_type == "x"``) is reading a result, not sending, and is left out.

For each sender the enclosing route is reported (method and path, with the
router's prefix when it is in the same file), or, when the sender is a
helper, the routes and background entry points that reach it, found by name
up to ``TRACE_DEPTH`` callers away.  Roles are every ``SecurityRoles.X``
named in the route, its router's dependencies, the guard functions it calls
(``_require_*``, ``has_role`` ...) and the functions on the way to the sender.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from command_inventory_scan import (
    AMBIGUOUS_DEFS,
    AUTH_NAMES,
    GUARD_RE,
    HTTP_METHODS,
    MAX_CONTEXTS,
    SEND_CALLEES,
    STOP_NAMES,
    TRACE_DEPTH,
    WRAPPER,
    Index,
    Module,
    callee_name,
    enum_values,
    resolve_str,
)

BUILDERS = ("CommandMessage", "create_command_message")
# Guards that check a license or feature flag, not who the caller is.
NOT_ROLE_GUARD = re.compile(r"licen[cs]e|feature|tier")


@dataclass(eq=False)
class FuncRec:
    """A function (or a module's top level) in the scanned code."""

    module: Module
    node: ast.AST | None
    qualname: str
    parent: "FuncRec | None" = None
    route: str | None = None
    router_roles: tuple = ()
    in_class: bool = False

    @property
    def where(self) -> str:
        """``file:qualname``."""
        return f"{self.module.rel}:{self.qualname}"

    @property
    def name(self) -> str:
        """The function's own name."""
        return self.qualname.rsplit(".", 1)[-1]

    def outermost(self) -> "FuncRec":
        """The top-level function or method this one is nested in."""
        rec = self
        while rec.parent is not None:
            rec = rec.parent
        return rec

    def route_rec(self) -> "FuncRec | None":
        """The nearest enclosing function that is a route."""
        rec = self
        while rec is not None and rec.route is None:
            rec = rec.parent
        return rec


@dataclass(frozen=True)
class Context:
    """How a sender is reached: a route, or a background entry point."""

    label: str
    where: str
    roles: tuple
    guards: tuple
    login: bool
    is_route: bool

    def describe(self) -> str:
        """One line: what reaches the sender and what it checks."""
        if not self.where:
            return self.label
        return f"{self.label} [{self.checks()}]"

    def checks(self) -> str:
        """The roles and guards found, or "none found"."""
        parts = list(self.roles) + [f"guard {name}" for name in self.guards]
        if parts:
            return ", ".join(parts)
        return "none found; login only" if self.login else "none found"


@dataclass(frozen=True)
class Site:
    """One place that sends one command or message type."""

    name: str
    where: str
    kind: str
    wrapped: bool
    contexts: tuple
    expression: str = ""


@dataclass
class Senders:
    """Everything the sender scan found."""

    sites: dict = field(default_factory=dict)
    dynamic: list = field(default_factory=list)
    message_sites: dict = field(default_factory=dict)


# -- roles ------------------------------------------------------------------------


def roles_in(node: ast.AST | None) -> set:
    """Every ``SecurityRoles.X`` named inside a node."""
    found = set()
    for sub in ast.walk(node) if node is not None else ():
        if isinstance(sub, ast.Attribute):
            owner = sub.value
            name = (
                owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
            )
            if name == "SecurityRoles":
                found.add(sub.attr)
    return found


def guard_calls(node: ast.AST | None) -> set:
    """Names of guard-looking functions a node calls."""
    found = set()
    for sub in ast.walk(node) if node is not None else ():
        if isinstance(sub, ast.Call):
            name = callee_name(sub)
            if name and name not in AUTH_NAMES and GUARD_RE.search(name):
                if not NOT_ROLE_GUARD.search(name):
                    found.add(name)
    return found


def needs_login(node: ast.AST | None) -> bool:
    """Whether a node names a login dependency."""
    for sub in ast.walk(node) if node is not None else ():
        if isinstance(sub, ast.Name) and sub.id in AUTH_NAMES:
            return True
        if isinstance(sub, ast.Attribute) and sub.attr in AUTH_NAMES:
            return True
    return False


# -- one module -------------------------------------------------------------------


class _ModuleScan(ast.NodeVisitor):
    """Functions, references and raw sender sites of one module."""

    def __init__(self, scan: "SenderScan", module: Module):
        self.scan = scan
        self.module = module
        self.top = FuncRec(module, None, "<module>")
        self.stack = [self.top]
        self.classes = []
        self.consumed = set()
        self.wrapped = set()
        self.in_compare = _compare_descendants(module.tree)
        self.routers = _routers(module.tree)
        self.sending = {}

    @property
    def current(self) -> FuncRec:
        """The innermost function being visited."""
        return self.stack[-1]

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        """Methods are named ``Class.method``."""
        self.classes.append(node.name)
        self.generic_visit(node)
        self.classes.pop()

    def visit_FunctionDef(self, node) -> None:  # noqa: N802
        """Record the function, then its body."""
        parent = self.current if self.current is not self.top else None
        prefix = parent.qualname if parent else ".".join(self.classes)
        qualname = f"{prefix}.{node.name}" if prefix else node.name
        route, router_roles = _route_of(node, self.routers)
        rec = FuncRec(self.module, node, qualname, parent, route, router_roles)
        rec.in_class = parent is None and bool(self.classes)
        self.scan.defs.setdefault(node.name, []).append(rec)
        self.stack.append(rec)
        self.generic_visit(node)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Name(self, node: ast.Name) -> None:  # noqa: N802
        """A reference, for tracing callers by name; a module constant naming
        a command, used in a function that queues one, is a sender."""
        self.scan.reference(node.id, self.current, None)
        value = self.scan.index.constants.get(self.module.namespace, {}).get(node.id)
        if value in self.scan.accepted and id(node) not in self.consumed:
            if self._sends(self.current.node):
                self.scan.add(self.current, value, f"constant {node.id}", False)

    def visit_Attribute(self, node: ast.Attribute) -> None:  # noqa: N802
        """A reference by attribute, and ``MessageType.X`` as a sender."""
        owner = node.value
        self.scan.reference(
            node.attr, self.current, owner.id if isinstance(owner, ast.Name) else ""
        )
        if isinstance(owner, ast.Name) and owner.id == "MessageType":
            self._message_site(node, "MessageType")
        if isinstance(owner, ast.Name) and owner.id == "CommandType":
            self._enum_site(node)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802
        """``command_type=`` / ``message_type=`` keywords and positional names."""
        for keyword in node.keywords:
            if keyword.arg == "command_type":
                self._command_value(node, keyword.value, "command_type=")
            elif keyword.arg == "message_type":
                self._message_site(keyword.value, "message_type=")
        self._positional(node)
        self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> None:  # noqa: N802
        """``{"command_type": ...}`` and ``{"message_type": ...}``."""
        for key, value in zip(node.keys, node.values):
            label = key.value if isinstance(key, ast.Constant) else None
            if label == "command_type":
                self._command_dict(node, value)
            elif label == "message_type":
                self._message_site(value, "message_type key")
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:  # noqa: N802
        """A command name used as data inside a function that sends one."""
        value = node.value
        if not isinstance(value, str) or value not in self.scan.accepted:
            return
        if id(node) in self.consumed or id(node) in self.in_compare:
            return
        if self._sends(self.current.node):
            self.scan.add(self.current, value, "name in sending function", False)

    def _consume(self, expr: ast.AST) -> None:
        self.consumed.update(id(sub) for sub in ast.walk(expr))

    def _enum_site(self, node: ast.Attribute) -> None:
        """``CommandType.X`` named outside a comparison: built somewhere."""
        if id(node) in self.consumed or id(node) in self.in_compare:
            return
        value = resolve_str(self.scan.index, self.module, node)
        if value is not None:
            self.scan.add(self.current, value, "CommandType member", False)

    def _command_value(self, call: ast.Call, expr: ast.AST, kind: str) -> None:
        value = resolve_str(self.scan.index, self.module, expr)
        self._consume(expr)
        if value is None:
            if callee_name(call) in BUILDERS:
                self.scan.add_dynamic(self.current, expr)
            return
        if value == WRAPPER:
            for sub in ast.walk(call):
                if isinstance(sub, ast.Dict):
                    self.wrapped.add(id(sub))
        self.scan.add(self.current, value, kind, False)

    def _command_dict(self, node: ast.Dict, expr: ast.AST) -> None:
        value = resolve_str(self.scan.index, self.module, expr)
        self._consume(expr)
        if value is not None:
            self.scan.add(
                self.current, value, "command_type key", id(node) in self.wrapped
            )

    def _positional(self, call: ast.Call) -> None:
        name = callee_name(call) or ""
        if "command" not in name.lower() and name not in SEND_CALLEES:
            return
        for position, arg in enumerate(call.args):
            value = resolve_str(self.scan.index, self.module, arg)
            if value in self.scan.known:
                self._consume(arg)
                self.scan.add(self.current, value, f"argument of {name}()", False)
            elif value is None and position == 0 and name in BUILDERS:
                self.scan.add_dynamic(self.current, arg)

    def _message_site(self, expr: ast.AST, kind: str) -> None:
        if id(expr) in self.in_compare:
            return
        value = resolve_str(self.scan.index, self.module, expr)
        if value in self.scan.message_types and value != "command":
            self.scan.add_message(self.current, value, kind)

    def _sends(self, node) -> bool:
        if node is None:
            return False
        if id(node) not in self.sending:
            self.sending[id(node)] = any(
                isinstance(sub, ast.Call)
                and (
                    callee_name(sub) in SEND_CALLEES
                    or "enqueue" in (callee_name(sub) or "")
                    or any(k.arg == "command_type" for k in sub.keywords)
                )
                for sub in ast.walk(node)
            )
        return self.sending[id(node)]


def _compare_descendants(tree: ast.Module) -> set:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            found.update(id(sub) for sub in ast.walk(node))
    return found


def _routers(tree: ast.Module) -> dict:
    """``router variable -> (prefix, roles in its dependencies)``."""
    found = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
        if callee_name(node.value) != "APIRouter":
            continue
        prefix = _keyword_constant(node.value, "prefix") or ""
        roles = tuple(sorted(roles_in(node.value)))
        for target in node.targets:
            if isinstance(target, ast.Name):
                found[target.id] = (str(prefix), roles)
    return found


def _keyword_constant(call: ast.Call, name: str):
    for keyword in call.keywords:
        if keyword.arg == name and isinstance(keyword.value, ast.Constant):
            return keyword.value.value
    return None


def _route_of(func, routers: dict):
    """``("POST /path", router roles)`` when a decorator makes it a route."""
    for decorator in func.decorator_list:
        if _is_route_decorator(decorator):
            return _describe_route(decorator, routers)
    return None, ()


def _is_route_decorator(decorator: ast.AST) -> bool:
    if not isinstance(decorator, ast.Call):
        return False
    method = decorator.func
    return isinstance(method, ast.Attribute) and method.attr in HTTP_METHODS


def _describe_route(decorator: ast.Call, routers: dict):
    method = decorator.func
    path = decorator.args[0] if decorator.args else None
    path_text = path.value if isinstance(path, ast.Constant) else None
    if path_text is None:
        path_text = _keyword_constant(decorator, "path") or "?"
    owner = method.value.id if isinstance(method.value, ast.Name) else ""
    prefix, roles = routers.get(owner, ("", ()))
    verb = "ROUTE" if method.attr == "api_route" else method.attr.upper()
    return f"{verb} {prefix}{path_text}", roles


# -- the whole scan ---------------------------------------------------------------


class SenderScan:
    """Scan every module of an index for senders."""

    def __init__(self, index: Index, accepted: set, message_types: set):
        self.index = index
        self.accepted = set(accepted)
        self.message_types = set(message_types)
        self.known = self.accepted | set(enum_values(index, "CommandType").values())
        self.model_fields = _command_type_fields(index)
        self.defs = {}
        self.referrers = {}
        self.raw = []
        self.raw_dynamic = []
        self.raw_messages = []

    def add(self, rec: FuncRec, name: str, kind: str, wrapped: bool) -> None:
        """A sender of a command."""
        self.raw.append((rec, name, kind, wrapped))

    def reference(self, name: str, rec: FuncRec, owner) -> None:
        """``name`` is used in ``rec``: bare (owner None) or as ``owner.name``."""
        self.referrers.setdefault(name, []).append((rec, owner))

    def add_dynamic(self, rec: FuncRec, expr: ast.AST) -> None:
        """A sender whose command is chosen at run time."""
        self.raw_dynamic.append((rec, expr))

    def add_message(self, rec: FuncRec, name: str, kind: str) -> None:
        """A sender of a non-command message type."""
        self.raw_messages.append((rec, name, kind))

    def run(self) -> Senders:
        """Scan, then place every site in its routes and jobs."""
        for dotted in sorted(self.index.modules):
            _ModuleScan(self, self.index.modules[dotted]).visit(
                self.index.modules[dotted].tree
            )
        result = Senders()
        for rec, name, kind, wrapped in self.raw:
            site = Site(name, rec.where, kind, wrapped, self.contexts(rec))
            _add_unique(result.sites.setdefault(name, []), site)
        named = {id(rec) for rec, _name, _kind, _wrapped in self.raw}
        for rec, expr in self.raw_dynamic:
            any_type = self._any_command(rec, expr)
            if not any_type and (id(rec) in named or _is_parameter(rec, expr)):
                continue
            name = "any CommandType" if any_type else "chosen at run time"
            site = Site(
                name, rec.where, "built", False, self.contexts(rec), ast.unparse(expr)
            )
            _add_unique(result.dynamic, site)
        for rec, name, kind in self.raw_messages:
            site = Site(name, rec.where, kind, False, self.contexts(rec))
            _add_unique(result.message_sites.setdefault(name, []), site)
        return result

    def _any_command(self, rec: FuncRec, expr: ast.AST) -> bool:
        """Whether a run-time value is typed as any ``CommandType`` member."""
        annotations = _arg_annotations(rec)
        if isinstance(expr, ast.Name):
            return annotations.get(expr.id) == "CommandType"
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            model = annotations.get(expr.value.id)
            return expr.attr in self.model_fields.get(model, ())
        return False

    # -- how a site is reached ------------------------------------------------

    def contexts(self, rec: FuncRec) -> tuple:
        """The routes and background entry points that reach a site."""
        route = rec.route_rec()
        if route is not None:
            return (self._route_context(route, self._roles_on_path([rec])),)
        found = set()
        frontier = [(rec.outermost(), self._roles_of(rec))]
        seen = {id(rec.outermost())}
        for _ in range(TRACE_DEPTH):
            frontier = self._trace_step(frontier, seen, found)
        for leftover, roles in frontier:
            found.add(
                self._job_context(leftover, roles, "callers not followed further")
            )
        ordered = sorted(found, key=lambda c: (not c.is_route, c.label, c.where))
        if len(ordered) <= MAX_CONTEXTS:
            return tuple(ordered)
        more = len(ordered) - MAX_CONTEXTS
        return tuple(ordered[:MAX_CONTEXTS]) + (
            Context(f"and {more} more not shown", "", (), (), False, False),
        )

    def _trace_step(self, frontier, seen, found) -> list:
        following = []
        for current, roles in frontier:
            route = current.route_rec()
            if route is not None:
                found.add(self._route_context(route, roles))
                continue
            callers = self._callers(current)
            if callers is None:
                found.add(
                    self._job_context(current, roles, "name too common to follow")
                )
            elif not callers:
                found.add(self._job_context(current, roles, "no caller found"))
            for caller in callers or ():
                if id(caller) not in seen:
                    seen.add(id(caller))
                    following.append((caller, roles | self._roles_of(caller)))
        return following

    def _callers(self, rec: FuncRec):
        if rec.node is None:
            return []
        name = rec.name
        common = name in STOP_NAMES or len(self.defs.get(name, ())) > AMBIGUOUS_DEFS
        callers = {
            id(caller): caller
            for caller, owner in self.referrers.get(name, ())
            if caller is not rec
            and (_names_module(caller.module, owner, rec) if common
                 else _refers_to(caller.module, owner, rec))
        }  # fmt: skip
        if common and not callers:
            return None
        return sorted(callers.values(), key=lambda caller: caller.where)

    def _roles_on_path(self, recs) -> set:
        found = set()
        for rec in recs:
            found |= self._roles_of(rec)
        return found

    def _roles_of(self, rec: FuncRec) -> set:
        """Roles a function on the way checks: named in it, or in a guard
        helper it calls (``_run_job`` -> ``_require``, 2026-12-17: a check one
        helper down read as none)."""
        return roles_in(rec.node) | self._guard_roles(rec.module, guard_calls(rec.node))

    def _guard_roles(self, module: Module, guards: set) -> set:
        found = set()
        for name in guards:
            for rec in self.defs.get(name, ()):
                if rec.module.namespace == module.namespace:
                    found |= roles_in(rec.node)
        return found

    def _route_context(self, route: FuncRec, path_roles: set) -> Context:
        guards = guard_calls(route.node)
        roles = (
            path_roles
            | roles_in(route.node)
            | set(route.router_roles)
            | self._guard_roles(route.module, guards)
        )
        return Context(
            route.route,
            route.where,
            tuple(sorted(roles)),
            tuple(sorted(guards)),
            needs_login(route.node),
            True,
        )

    def _job_context(self, rec: FuncRec, roles: set, why: str) -> Context:
        guards = guard_calls(rec.node)
        roles = set(roles) | self._guard_roles(rec.module, guards)
        label = f"no route found ({why}): {rec.where}"
        if rec.node is None:
            label = f"module-level table in {rec.module.rel}"
        return Context(
            label,
            rec.where,
            tuple(sorted(roles)),
            tuple(sorted(guards)),
            needs_login(rec.node),
            False,
        )


def _imported_modules(module: Module) -> set:
    found = set()
    for dotted, attr in module.imports.values():
        found.add(dotted)
        if attr:
            found.add(f"{dotted}.{attr}")
    return found


def _names_module(module: Module, owner, target: FuncRec) -> bool:
    """A call that cannot mean anything else: ``module.name(...)`` through an
    import of the target's own module, or a bare ``name(...)`` inside it.  A common name (``start``, ``tick``)
    is still followed this way, so a route behind ``backup_equip.start`` is
    found instead of read as "name too common to follow" (2026-12-17)."""
    if target.in_class:
        return False
    if not owner:
        # A bare call in the defining module itself: a module-level
        # function there is the only thing the name can mean.
        return module is target.module
    imported = module.imports.get(owner)
    return bool(imported) and target.module.dotted in (
        imported[0],
        f"{imported[0]}.{imported[1]}",
    )


def _refers_to(module: Module, owner, target: FuncRec) -> bool:
    """Whether a use of the target's name in ``module`` can mean the target:
    the same module (or engine), an import of it, or, for a method, a module
    that imports the method's module."""
    defined = target.module
    if module.namespace == defined.namespace:
        return True
    if owner is None:
        return module.imports.get(target.name) == (defined.dotted, target.name)
    imported = module.imports.get(owner) if owner else None
    if imported and defined.dotted in (imported[0], f"{imported[0]}.{imported[1]}"):
        return True
    return target.in_class and defined.dotted in _imported_modules(module)


def _add_unique(sites: list, site: Site) -> None:
    key = (site.name, site.where, site.kind, site.wrapped, site.expression)
    if all((s.name, s.where, s.kind, s.wrapped, s.expression) != key for s in sites):
        sites.append(site)


def _is_parameter(rec: FuncRec, expr: ast.AST) -> bool:
    """A value passed straight through from the caller, who chose it."""
    if not isinstance(expr, ast.Name) or rec.node is None:
        return False
    args = rec.node.args
    return expr.id in [arg.arg for arg in args.args + args.kwonlyargs]


def _arg_annotations(rec: FuncRec) -> dict:
    found = {}
    while rec is not None and rec.node is not None:
        for arg in rec.node.args.args + rec.node.args.kwonlyargs:
            annotation = arg.annotation
            if isinstance(annotation, ast.Name):
                found.setdefault(arg.arg, annotation.id)
        rec = rec.parent
    return found


def _command_type_fields(index: Index) -> dict:
    """``model class -> fields annotated CommandType`` (request bodies)."""
    found = {}
    for name, entries in index.classes.items():
        for _module, cls in entries:
            for item in cls.body:
                if (
                    isinstance(item, ast.AnnAssign)
                    and isinstance(item.annotation, ast.Name)
                    and item.annotation.id == "CommandType"
                    and isinstance(item.target, ast.Name)
                ):
                    found.setdefault(name, set()).add(item.target.id)
    return found


def scan_senders(index: Index, accepted: set, message_types: set) -> Senders:
    """Every sender of every command and inbound message type."""
    return SenderScan(index, accepted, message_types).run()
