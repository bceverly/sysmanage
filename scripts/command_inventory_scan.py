#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""The code reading behind ``scripts/command_inventory.py`` (ROADMAP 28.1).

Everything here is derived from the source with ``ast``; nothing is imported
from the repositories it reads.  Two halves:

* the agent: what it accepts (the command table, the ``generic_command``
  wrapper, the express lane, every inbound message type) and the handler each
  one reaches, followed through thin delegators to the code that does the work;
* the senders: every place in the server (and, when given, the Pro+ engines,
  read through their line-for-line Python form) that builds a command or one
  of those message types, with its route or background caller and the roles
  checked there.

Handlers are found by the names in the dispatch tables, never by line, so a
private helper renamed by a refactor does not break the scan.
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable-next=wrong-import-position
from check_cognitive_complexity import decythonize  # noqa: E402

SKIP_PARTS = {
    "tests",
    "test",
    "__pycache__",
    ".venv",
    ".venv-semgrep",
    "venv",
    "node_modules",
    "build",
    "dist",
    "alembic",
    "htmlcov",
}
AGENT_UTILS = "src/sysmanage_agent/core/agent_utils.py"
MESSAGE_HANDLER = "src/sysmanage_agent/communication/message_handler.py"
HANDLER_QUEUE = "src/sysmanage_agent/communication/message_handler_queue.py"
SIGNED_COMMAND = "src/security/signed_command.py"
SERVER_MESSAGES = "backend/websocket/messages.py"
AGENT_CLASS = "SysManageAgent"
WRAPPER = "generic_command"
MAX_HOPS = 6
TRACE_DEPTH = 4
AMBIGUOUS_DEFS = 5
MAX_CONTEXTS = 8
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "api_route", "websocket"}
# Callee names that build or queue a command; a command name passed to one
# of these positionally is a sender.
SEND_CALLEES = {
    "create_command_message",
    "CommandMessage",
    "enqueue_message",
    "enqueue_apply_plan",
    "queue_apply",
    "queue_command",
    "send_to_agent",
    "send_command",
}
GUARD_RE = re.compile(
    r"(?:^|_)(?:requires?(?:_|$)|guard(?:_|$)|has_role|check_role|check_perm|"
    r"ensure_role|authoriz)"
)
AUTH_NAMES = {
    "JWTBearer",
    "require_authenticated_user",
    "get_current_user",
    "require_user",
}
STOP_NAMES = {"__init__", "main", "run", "get", "process", "handle", "dispatch"}


# -- parsed source -------------------------------------------------------------


@dataclass
class Module:
    """One parsed file."""

    rel: str
    dotted: str
    namespace: str
    tree: ast.Module
    imports: dict = field(default_factory=dict)


@dataclass
class Index:
    """Parsed files of one or more repositories, looked up by name."""

    modules: dict = field(default_factory=dict)
    classes: dict = field(default_factory=dict)
    constants: dict = field(default_factory=dict)
    attr_map: dict = field(default_factory=dict)
    enums: dict = field(default_factory=dict)

    def add(self, module: Module) -> None:
        """Index one module's classes, constants and imports."""
        self.modules[module.dotted] = module
        module.imports = _imports(module.tree)
        consts = self.constants.setdefault(module.namespace, {})
        for name, value in _module_constants(module.tree).items():
            consts.setdefault(name, value)
        for node in ast.walk(module.tree):
            if isinstance(node, ast.ClassDef):
                self.classes.setdefault(node.name, []).append((module, node))

    def module_for(self, dotted: str):
        """The module with this dotted name, or None."""
        return self.modules.get(dotted)


def is_skipped(path: Path, root: Path) -> bool:
    """Test code and build output, which no inventory counts."""
    parts = set(path.relative_to(root).parts)
    name = path.name
    return bool(parts & SKIP_PARTS) or name.startswith("test_") or name == "conftest.py"


def parse_file(path: Path) -> ast.Module | None:
    """A file's syntax tree (Cython through its Python form), or None."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix in (".pyx", ".pxi"):
        text = decythonize(text)
    try:
        return ast.parse(text)
    except SyntaxError:
        return None


def build_index(root: Path, subdirs, label: str, index: Index | None = None) -> Index:
    """Index every .py / .pyx / .pxi under ``root``'s ``subdirs``."""
    index = index or Index()
    for sub in subdirs:
        base = root / sub
        paths = [base] if base.is_file() else sorted(base.rglob("*"))
        for path in paths:
            _index_one(index, root, path, label)
    _fill_attr_map(index)
    return index


def _index_one(index: Index, root: Path, path: Path, label: str) -> None:
    if path.suffix not in (".py", ".pyx", ".pxi") or not path.is_file():
        return
    if is_skipped(path, root):
        return
    tree = parse_file(path)
    if tree is None:
        return
    rel = path.relative_to(root).as_posix()
    dotted = rel.rsplit(".", 1)[0].replace("/", ".")
    namespace = dotted
    if path.suffix in (".pyx", ".pxi"):
        namespace = path.parent.relative_to(root).as_posix()
    index.add(Module(f"{label}/{rel}", dotted, namespace, tree))


def _imports(tree: ast.Module) -> dict:
    """``local name -> (module, imported name or None)`` for every import."""
    found = {}
    for node in ast.walk(tree):
        for local, value in _import_names(node):
            found.setdefault(local, value)
    return found


def _import_names(node: ast.AST) -> list:
    if isinstance(node, ast.Import):
        return [
            (
                alias.asname or alias.name.split(".")[0],
                (alias.name if alias.asname else alias.name.split(".")[0], None),
            )
            for alias in node.names
        ]
    if isinstance(node, ast.ImportFrom) and node.module and not node.level:
        return [
            (alias.asname or alias.name, (node.module, alias.name))
            for alias in node.names
        ]
    return []


def _literal_strings(node: ast.AST):
    """A str constant, or a tuple of them from a set / list / frozenset(...)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Call) and len(node.args) == 1:
        if isinstance(node.func, ast.Name) and node.func.id in (
            "frozenset",
            "set",
            "tuple",
        ):
            node = node.args[0]
    if isinstance(node, (ast.Set, ast.List, ast.Tuple)):
        values = [_literal_strings(elt) for elt in node.elts]
        if values and all(isinstance(value, str) for value in values):
            return tuple(sorted(values))
    return None


def _module_constants(tree: ast.Module) -> dict:
    found = {}
    for node in tree.body:
        target, value = _single_assign(node)
        if target is None:
            continue
        literal = _literal_strings(value)
        if literal is not None:
            found[target] = literal
    return found


def _single_assign(node: ast.AST):
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
        if isinstance(target, ast.Name):
            return target.id, node.value
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        if node.value is not None:
            return node.target.id, node.value
    return None, None


def callee_name(call: ast.Call) -> str | None:
    """The last name of what a call calls: ``a.b.c()`` is ``c``."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _fill_attr_map(index: Index) -> None:
    """``self.<attr> = SomeClass(...)`` anywhere: attr -> class name."""
    for dotted in sorted(index.modules):
        for node in ast.walk(index.modules[dotted].tree):
            for attr, name in _self_assignment(index, node):
                index.attr_map.setdefault(attr, name)


def _self_assignment(index: Index, node: ast.AST) -> list:
    """``[(attr, class name)]`` for ``self.<attr> = SomeClass(...)``."""
    if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
        return []
    name = callee_name(node.value)
    if name not in index.classes:
        return []
    return [(t.attr, name) for t in node.targets if _is_self_attr(t)]


def _is_self_attr(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    )


def body_without_docstring(func) -> list:
    """A function's statements, its docstring left out."""
    body = list(func.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
    ):
        body = body[1:]
    return body


# -- the agent: following a handler to the code that does the work -------------


@dataclass(frozen=True)
class Target:
    """A resolved function: where it is and, for a method, the class ``self`` is."""

    module: Module
    func: ast.AST
    qualname: str
    self_class: str | None

    @property
    def label(self) -> str:
        """``file:Class.method`` as the inventory shows it."""
        return f"{self.module.rel}:{self.qualname}"


def find_method(index: Index, class_name: str, method: str, seen=None):
    """``(module, class, function)`` for a method, searching base classes too."""
    seen = seen or set()
    if class_name in seen:
        return None
    seen.add(class_name)
    for module, cls in index.classes.get(class_name, []):
        own = _own_method(cls, method)
        if own is not None:
            return module, cls, own
        for name in _base_names(cls):
            found = find_method(index, name, method, seen)
            if found:
                return found
    return None


def _own_method(cls: ast.ClassDef, method: str):
    for item in cls.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if item.name == method:
                return item
    return None


def _base_names(cls: ast.ClassDef) -> list:
    names = [
        base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
        for base in cls.bases
    ]
    return [name for name in names if name]


def method_target(index: Index, class_name: str, method: str) -> Target | None:
    """The method as a :class:`Target`, ``self`` being ``class_name``."""
    found = find_method(index, class_name, method)
    if not found:
        return None
    module, cls, func = found
    return Target(module, func, f"{cls.name}.{func.name}", class_name)


def module_function(index: Index, dotted: str, name: str) -> Target | None:
    """A top-level function of a module, by dotted module name."""
    module = index.module_for(dotted)
    if module is None:
        return None
    for node in module.tree.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == name
        ):
            return Target(module, node, name, None)
    return None


def flatten(expr: ast.AST):
    """``self.a.b()`` as ``[("name", "self"), ("call", "b") ...]``, or None."""
    parts = []
    while True:
        if isinstance(expr, ast.Attribute):
            parts.append(("attr", expr.attr))
            expr = expr.value
        elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
            parts.append(("call", expr.func.attr))
            expr = expr.func.value
        elif isinstance(expr, ast.Name):
            parts.append(("name", expr.id))
            return parts[::-1]
        else:
            return None


def _returned_class(index: Index, target: Target) -> str | None:
    """The class a ``self.make_ops()`` style method builds and returns."""
    for node in ast.walk(target.func):
        if isinstance(node, ast.Call) and callee_name(node) in index.classes:
            return callee_name(node)
    return None


def _step_class(index: Index, current: str, kind: str, name: str) -> str | None:
    if name == "agent":
        return AGENT_CLASS
    if kind == "attr":
        return index.attr_map.get(name)
    called = method_target(index, current, name)
    return _returned_class(index, called) if called else None


def resolve_chain(index: Index, parts, self_class: str, module: Module):
    """What an attribute chain names, seen from a method of ``self_class``."""
    if not parts or parts[0][0] != "name":
        return None
    head = parts[0][1]
    if head != "self":
        return _resolve_imported(index, module, head, parts[1:])
    current = self_class
    for kind, name in parts[1:-1]:
        current = _step_class(index, current, kind, name)
        if current is None:
            return None
    if len(parts) < 2:
        return None
    return method_target(index, current, parts[-1][1])


def _resolve_imported(index: Index, module: Module, head: str, rest):
    imported = module.imports.get(head)
    if not imported:
        return None
    dotted, attr = imported
    if attr is None and len(rest) == 1:
        return module_function(index, dotted, rest[0][1])
    if attr is not None and not rest:
        return module_function(index, dotted, attr)
    if attr is not None and len(rest) == 1:
        return module_function(index, f"{dotted}.{attr}", rest[0][1])
    return None


def _delegated_call(func) -> ast.Call | None:
    """The call a thin delegator returns, or None for a function doing work."""
    body = body_without_docstring(func)
    if not body or len(body) > 4 or not isinstance(body[-1], (ast.Return, ast.Expr)):
        return None
    value = body[-1].value
    if isinstance(value, ast.Await):
        value = value.value
    if not isinstance(value, ast.Call):
        return None
    if callee_name(value) in ("to_thread", "run_in_executor") and value.args:
        inner = (
            value.args[-1] if callee_name(value) == "run_in_executor" else value.args[0]
        )
        return ast.Call(func=inner, args=[], keywords=[])
    return value


def follow(index: Index, target: Target | None) -> list:
    """The handler and each delegator hop after it, ending where work is done."""
    chain = []
    while target is not None and len(chain) < MAX_HOPS:
        if target.label in [hop.label for hop in chain]:
            break
        chain.append(target)
        call = _delegated_call(target.func)
        parts = flatten(call.func) if call is not None else None
        if parts is None:
            break
        target = resolve_chain(index, parts, target.self_class, target.module)
    return chain


def handler_expr_parts(value: ast.AST):
    """A dispatch-table value (``self.x``, ``lambda p: self.y()``) as parts."""
    if isinstance(value, ast.Lambda):
        body = value.body.value if isinstance(value.body, ast.Await) else value.body
        if isinstance(body, ast.Call):
            return flatten(body.func)
        return None
    return flatten(value)


@dataclass
class Accepted:
    """One thing the agent accepts and the code it reaches."""

    name: str
    chain: list
    expression: str
    express: bool = False
    signed: bool = False
    subtypes: tuple = ()

    @property
    def handler(self) -> str:
        """Where the work is done, or what could not be followed."""
        return self.chain[-1].label if self.chain else f"unresolved: {self.expression}"


def _find_function(module: Module, name: str):
    for node in ast.walk(module.tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == name
        ):
            return node
    return None


def _enclosing_class(module: Module, func) -> str | None:
    for node in ast.walk(module.tree):
        if isinstance(node, ast.ClassDef) and func in node.body:
            return node.name
    return None


def _table_entries(index: Index, module: Module, cls: str, func):
    """``(key node, value node)`` of the dict a table method returns, ``**``
    merges of other table methods of the same class included."""
    for stmt in body_without_docstring(func):
        if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Dict):
            yield from _dict_entries(index, module, cls, stmt.value)


def _dict_entries(index: Index, module: Module, cls: str, node: ast.Dict):
    for key, value in zip(node.keys, node.values):
        if key is not None:
            yield key, value
            continue
        parts = flatten(value.func) if isinstance(value, ast.Call) else None
        merged = resolve_chain(index, parts, cls, module) if parts else None
        if merged is not None:
            yield from _table_entries(index, merged.module, cls, merged.func)


def _key_string(index: Index, module: Module, key: ast.AST) -> str | None:
    value = resolve_str(index, module, key)
    return value if isinstance(value, str) else None


def command_table(index: Index) -> dict:
    """Every command name in the agent's table -> :class:`Accepted`."""
    module = index.module_for(AGENT_UTILS[:-3].replace("/", "."))
    func = _find_function(module, "_get_command_handlers") if module else None
    if func is None:
        return {}
    cls = _enclosing_class(module, func)
    found = {}
    for key, value in _table_entries(index, module, cls, func):
        name = _key_string(index, module, key)
        if name is None:
            continue
        parts = handler_expr_parts(value)
        target = resolve_chain(index, parts, cls, module) if parts else None
        found[name] = Accepted(name, follow(index, target), ast.unparse(value))
    _add_wrapper(index, module, cls, found)
    express = index.constants.get(_dotted(HANDLER_QUEUE), {}).get(
        "EXPRESS_COMMANDS", ()
    )
    for name in express:
        if name in found:
            found[name].express = True
    return found


def _dotted(rel: str) -> str:
    return rel[:-3].replace("/", ".")


def _add_wrapper(index: Index, module: Module, cls: str, found: dict) -> None:
    """``generic_command``: unwrapped by the dispatcher that compares for it."""
    for node in ast.walk(module.tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if WRAPPER in compared_constants(node):
            target = method_target(index, cls, node.name)
            found[WRAPPER] = Accepted(WRAPPER, [target] if target else [], node.name)
            return


def compared_constants(func, skip=("message_type", "command_type")) -> set:
    """String constants a function compares a variable against."""
    found = set()
    for node in ast.walk(func):
        if not isinstance(node, ast.Compare) or not isinstance(node.left, ast.Name):
            continue
        if node.left.id in skip and WRAPPER not in ast.unparse(node):
            continue
        for comparator in node.comparators:
            literal = _literal_strings(comparator)
            if isinstance(literal, str):
                found.add(literal)
            elif isinstance(literal, tuple):
                found.update(literal)
    return found


def _subtypes(index: Index, target: Target) -> tuple:
    """Values a handler branches on (broadcast actions, error codes)."""
    found = compared_constants(target.func)
    for node in ast.walk(target.func):
        parts = flatten(node.func) if isinstance(node, ast.Call) else None
        if parts and len(parts) == 2 and parts[0] == ("name", "self"):
            called = method_target(index, target.self_class, parts[1][1])
            if called is not None:
                found |= compared_constants(called.func)
    return tuple(sorted(found))


def _first_self_call(index: Index, module: Module, cls: str, body) -> Target | None:
    for stmt in body:
        for node in ast.walk(stmt):
            parts = flatten(node.func) if isinstance(node, ast.Call) else None
            target = resolve_chain(index, parts, cls, module) if parts else None
            if target is not None:
                return target
    return None


def _table_from_call(index: Index, module: Module, cls: str, call: ast.Call) -> list:
    parts = flatten(call.func)
    table = resolve_chain(index, parts, cls, module) if parts else None
    if table is None:
        return []
    return list(_table_entries(index, table.module, cls, table.func))


def message_table(index: Index) -> dict:
    """Every inbound message type the agent acts on -> :class:`Accepted`."""
    module = index.module_for(_dotted(MESSAGE_HANDLER))
    func = _find_function(module, "_dispatch_received_message") if module else None
    if func is None:
        return {}
    cls = _enclosing_class(module, func)
    found = {}
    _messages_from_lookup(index, module, cls, func, found)
    _messages_from_branches(index, module, cls, func, found)
    signed = index.constants.get(_dotted(SIGNED_COMMAND), {}).get("SIGNED_TYPES", ())
    for name, accepted in found.items():
        accepted.signed = name in signed
        if accepted.chain and name != "command":
            accepted.subtypes = _subtypes(index, accepted.chain[0])
    return found


def _messages_from_lookup(index, module, cls, func, found) -> None:
    """``self.<table>().get(message_type)``: the table's entries."""
    for owner in _lookup_tables(func):
        for key, value in _table_from_call(index, module, cls, owner):
            name = _key_string(index, module, key)
            parts = flatten(value)
            target = resolve_chain(index, parts, cls, module) if parts else None
            if name:
                found[name] = Accepted(name, follow(index, target), ast.unparse(value))


def _lookup_tables(func) -> list:
    """The ``self.<table>()`` calls a function does ``.get(...)`` on."""
    tables = []
    for node in ast.walk(func):
        if isinstance(node, ast.Call) and callee_name(node) == "get":
            owner = node.func.value if isinstance(node.func, ast.Attribute) else None
            if isinstance(owner, ast.Call):
                tables.append(owner)
    return tables


def _messages_from_branches(index, module, cls, func, found) -> None:
    """``if message_type == "x":`` and ``if message_type in self.<table>():``."""
    for node in ast.walk(func):
        if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
            continue
        test = node.test
        if not isinstance(test.left, ast.Name) or test.left.id != "message_type":
            continue
        handler = _first_self_call(index, module, cls, node.body)
        for name in _branch_names(index, module, cls, test):
            if name not in found:
                found[name] = Accepted(name, follow(index, handler), ast.unparse(test))


def _branch_names(index, module, cls, test: ast.Compare) -> list:
    comparator = test.comparators[0]
    if isinstance(test.ops[0], ast.Eq):
        name = _literal_strings(comparator)
        return [name] if isinstance(name, str) else []
    if isinstance(test.ops[0], ast.In) and isinstance(comparator, ast.Call):
        entries = _table_from_call(index, module, cls, comparator)
        return [n for n in (_key_string(index, module, k) for k, _ in entries) if n]
    return []


# -- constants and enums ---------------------------------------------------------


def enum_values(index: Index, enum: str) -> dict:
    """``MEMBER -> value`` for a str enum in the server's messages module."""
    if enum not in index.enums:
        index.enums[enum] = _enum_values(index, enum)
    return index.enums[enum]


def _enum_values(index: Index, enum: str) -> dict:
    module = index.module_for(_dotted(SERVER_MESSAGES))
    if module is None:
        return {}
    for node in module.tree.body:
        if isinstance(node, ast.ClassDef) and node.name == enum:
            return _class_strings(node)
    return {}


def _class_strings(node: ast.ClassDef) -> dict:
    found = {}
    for item in node.body:
        name, value = _single_assign(item)
        literal = _literal_strings(value) if name else None
        if isinstance(literal, str):
            found[name] = literal
    return found


def resolve_str(index: Index, module: Module, expr: ast.AST):
    """The string an expression always has, or None when it varies."""
    literal = _literal_strings(expr)
    if isinstance(literal, str):
        return literal
    if isinstance(expr, ast.Attribute):
        return _resolve_attribute(index, module, expr)
    if isinstance(expr, ast.Name):
        return _resolve_name(index, module, expr.id)
    return None


def _resolve_attribute(index: Index, module: Module, expr: ast.Attribute):
    if expr.attr == "value":
        return resolve_str(index, module, expr.value)
    owner = expr.value
    owner_name = (
        owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", None)
    )
    if owner_name in ("CommandType", "MessageType"):
        return enum_values(index, owner_name).get(expr.attr)
    if isinstance(owner, ast.Name) and owner.id in module.imports:
        dotted, attr = module.imports[owner.id]
        return _constant_in(index, f"{dotted}.{attr}" if attr else dotted, expr.attr)
    return None


def _resolve_name(index: Index, module: Module, name: str):
    value = index.constants.get(module.namespace, {}).get(name)
    if isinstance(value, str):
        return value
    imported = module.imports.get(name)
    if imported and imported[1]:
        return _constant_in(index, imported[0], imported[1])
    return None


def _constant_in(index: Index, dotted: str, name: str):
    module = index.module_for(dotted)
    if module is None:
        return None
    value = index.constants.get(module.namespace, {}).get(name)
    return value if isinstance(value, str) else None
