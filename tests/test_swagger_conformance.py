"""The requests in the source of the operations, compared with Atlassian's OpenAPI documents.

Jira ignores a query param or a body field that it does not know and still answers 200, so a
misspelled name would go unnoticed. Compared are the method, the path, the names of the query params
and of the top-level fields of a body, and the values of a Literal that is sent as a query param, if
the documents have an enum for it. Not compared:

- the names inside `fields` of an issue: only Jira itself lists them, at /rest/api/3/field;
- a body that the caller hands over whole;
- the values of any other query param, such as a text or a flag;
- whether the endpoint is the right one for the operation.

The documents are copies, so that the check needs no network. To update one, run
`curl -sSL <url> | gzip -9 > <file>`:

    https://developer.atlassian.com/cloud/jira/platform/swagger-v3.v3.json
        -> tests/specs/jira-platform-v3.json.gz
    https://developer.atlassian.com/cloud/jira/software/swagger.v3.json
        -> tests/specs/jira-software-v3.json.gz
"""

from __future__ import annotations

import ast
import functools
import gzip
import inspect
import json
import re
import textwrap
import typing
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeGuard

import pytest
from mcp_plinth import UNSET

from jira_mcp import tools
from jira_mcp.tools import server

# Operations whose code the extractor cannot read, never those with a name that does not match.
UNANALYZABLE_OK: dict[str, str] = {
    "jira_version": "client.check() makes the request, the same as GetMyself",
}

# Operations that only call others, which are checked themselves.
NO_WIRE_CALL_OK: frozenset[str] = frozenset()

# Operations whose endpoint the documents leave out: its method, its path and the reason.
SPEC_GAPS: dict[str, tuple[str, str, str]] = {}

# Schemas of the same name differ between the two, so each document is read with its own.
_SPEC_FILES = (
    Path(__file__).parent / "specs" / "jira-platform-v3.json.gz",
    Path(__file__).parent / "specs" / "jira-software-v3.json.gz",
)

# JiraClient method -> HTTP method.
_CLIENT_VERBS = {
    "get": "GET",
    "get_list": "GET",
    "stream": "GET",
    "fetch": "POST",
    "post": "POST",
    "post_object": "POST",
    "upload": "POST",
    "put": "PUT",
    "put_object": "PUT",
    "delete": "DELETE",
}
# Client kwarg carrying a named body -> the media kind it lands in.
_BODY_KWARGS = {"json": "json", "files": "form"}
_NO_PAYLOAD_KWARGS = frozenset({"look"})

# The marker below is in its source too, but the extractor knows it.
_PLUMBING = frozenset({"get_client"})
# Of httpx2 only the types of answers and errors are no way to make a request.
_WIRE_MARKER = re.compile(r"get_client\(|httpx2\.(?!Response\b|\w*Error\b)")

# A helper that makes a request is read like an operation.
_HELPERS = (tools._with_descriptions, tools._newest_comments)
OPERATIONS = {fn.__name__: fn for fn in (*(op.run for op in server.operations), *_HELPERS)}

# Statically unknown payload: an object the caller hands over whole.
_OPAQUE: None = None


@functools.cache
def _hits_wire(target: Callable[..., Any]) -> bool:
    # That getsource fails here is wanted: a helper that cannot be read may make requests.
    return bool(_WIRE_MARKER.search(inspect.getsource(target)))


@dataclass(frozen=True)
class _WireCall:
    """One outbound HTTP call, as read off the source of an op."""

    method: str
    path: str
    query: frozenset[str]
    # Body names per media kind; None where the payload is opaque.
    json_body: frozenset[str] | None
    form_body: frozenset[str] | None
    # The param that each top-level field of the JSON body comes from.
    json_sources: dict[str, str | object]


# For a call that the extractor gave up on; nobody sees it, since the operation is blocked.
_UNREADABLE = _WireCall("", "", frozenset(), frozenset(), frozenset(), {})


def _is_named(node: ast.expr | None, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def _is_call_to(node: ast.AST | None, name: str) -> TypeGuard[ast.Call]:
    return isinstance(node, ast.Call) and _is_named(node.func, name)


def _freeze(names: set[str] | None) -> frozenset[str] | None:
    return None if names is None else frozenset(names)


class _OpExtractor:
    """Reads the wire calls an op makes straight off its source.

    Every shape outside the grammar records a reason in `blocked` and the op is
    reported as unanalyzable rather than half-checked.
    """

    def __init__(self, fn: Callable[..., Any]) -> None:
        self.params = list(inspect.signature(fn).parameters)
        definition = ast.parse(textwrap.dedent(inspect.getsource(fn))).body[0]
        assert isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef))
        self.stmts: list[ast.stmt] = definition.body
        self.blocked: str | None = None
        self.clients = self._bound_clients()

    def calls(self) -> list[_WireCall]:
        found = []
        called: set[int] = set()
        attributes: list[ast.Attribute] = []
        reached: set[int] = set()
        for node in self._walk():
            if isinstance(node, ast.Attribute) and self._is_client(node.value):
                attributes.append(node)
                reached.add(id(node.value))
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if isinstance(fn, ast.Attribute) and self._is_client(fn.value):
                called.add(id(fn))
                found.append(self._from_client(node, fn.attr))
            elif isinstance(fn, ast.Name):
                self._check_helper(fn.id)
        for attribute in attributes:
            if id(attribute) not in called:
                self._block(f"client method {attribute.attr!r} is passed around, not called here")
        self._check_bound_clients(reached)
        return [] if self.blocked else found

    def _bound_clients(self) -> set[str]:
        """Names bound to a client, as in `client = get_client()`."""
        names: set[str] = set()
        for node in self._walk():
            if isinstance(node, ast.Assign):
                targets, value = list(node.targets), node.value
            elif isinstance(node, ast.AnnAssign):
                targets, value = [node.target], node.value
            else:
                continue
            if _is_call_to(value, "get_client"):
                names |= {t.id for t in targets if isinstance(t, ast.Name)}
        return names

    def _is_client(self, node: ast.expr | None) -> bool:
        if _is_call_to(node, "get_client"):
            return True
        return isinstance(node, ast.Name) and node.id in self.clients

    def _is_client_call(self, node: ast.Call) -> bool:
        return isinstance(node.func, ast.Attribute) and self._is_client(node.func.value)

    def _check_bound_clients(self, reached: set[int]) -> None:
        """Block a client that is handed on: the extractor cannot see what is called there."""
        for node in self._walk():
            if not isinstance(node, ast.Name) or node.id not in self.clients:
                continue
            if isinstance(node.ctx, ast.Store) or id(node) in reached:
                continue
            self._block(f"client {node.id!r} is passed around, not called here")

    def _check_helper(self, name: str) -> None:
        """Block ops whose helpers hit the wire where this test cannot see."""
        if name in _PLUMBING:
            return
        target = getattr(tools, name, None)
        # An operation that another one calls is checked itself.
        if not inspect.isfunction(target) or name in OPERATIONS:
            return
        if _hits_wire(target):
            self._block(f"calls {name}(), which makes HTTP calls this extractor cannot read")

    def _walk(self) -> Iterator[ast.AST]:
        for stmt in self.stmts:
            yield from ast.walk(stmt)

    def _block(self, reason: str) -> None:
        if self.blocked is None:
            self.blocked = reason

    def _const_str(self, node: ast.expr | None) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        self._block(f"expected a string literal, found {type(node).__name__}")
        return ""

    def _dict_keys(self, node: ast.Dict) -> set[str]:
        if any(k is None for k in node.keys):
            self._block("dict literal uses ** unpacking")
            return set()
        return {self._const_str(k) for k in node.keys}

    def _payload(self, value: ast.expr | None) -> set[str] | None:
        if value is None or (isinstance(value, ast.Constant) and value.value is None):
            return set()
        if isinstance(value, ast.Dict):
            return self._dict_keys(value)
        if isinstance(value, ast.Name):
            return self._resolve_var(value.id)
        self._block(f"payload is a {type(value).__name__}, not a readable dict")
        return set()

    def _resolve_var(self, name: str) -> set[str] | None:
        """Union of the keys a local dict variable can end up carrying."""
        keys: set[str] = set()
        assigned = False
        for node in self._walk():
            targets: list[ast.expr] = []
            value: ast.expr | None = None
            if isinstance(node, ast.Assign):
                targets, value = list(node.targets), node.value
            elif isinstance(node, ast.AnnAssign):
                targets, value = [node.target], node.value
            elif isinstance(node, ast.AugAssign) and _is_named(node.target, name):
                self._block(f"augmented assignment to {name!r}")
            elif isinstance(node, ast.Call):
                self._check_escape(name, node)
            for target in targets:
                if _is_named(target, name):
                    initial = self._payload(value)
                    if initial is None:
                        return _OPAQUE
                    keys |= initial
                    assigned = True
                elif isinstance(target, ast.Subscript) and _is_named(target.value, name):
                    keys.add(self._const_str(target.slice))
        if assigned:
            return keys
        if name in self.params:
            return _OPAQUE  # the caller supplies the object; its keys are its own
        self._block(f"no assignment to {name!r} found in the op")
        return set()

    def _check_escape(self, name: str, node: ast.Call) -> None:
        """A tracked payload a helper can reach may gain keys off-screen."""
        if isinstance(node.func, ast.Attribute) and _is_named(node.func.value, name):
            self._block(f"{name}.{node.func.attr}() mutates the payload")
            return
        # Anything but the request itself could add a name.
        if self._is_client_call(node):
            return
        arguments = [*node.args, *(kw.value for kw in node.keywords)]
        if any(_is_named(argument, name) for argument in arguments):
            self._block(f"{name!r} is handed to another call, which could add keys")

    def _from_client(self, node: ast.Call, verb: str) -> _WireCall:
        if verb not in _CLIENT_VERBS:
            self._block(f"unknown client method {verb!r}")
            return _UNREADABLE
        args = list(node.args)
        if not args:
            self._block(f"{verb}() called without a path")
            return _UNREADABLE
        if args[1:]:
            self._block(f"{verb}() passes a payload positionally")
            return _UNREADABLE
        path = self._path(args[0])
        query: set[str] = set()
        bodies: dict[str, set[str] | None] = {}
        json_sources: dict[str, str | object] = {}
        for kw in node.keywords:
            kind = _BODY_KWARGS.get(kw.arg or "")
            if kw.arg == "params":
                names = self._payload(kw.value)
                if names is None:
                    # The caller never names a query param, so here a name of ours is hidden.
                    self._block(f"{verb}() is handed an opaque param dict")
                else:
                    query |= names
            elif kind is not None:
                bodies[kind] = self._payload(kw.value)
                if kind == "json":
                    json_sources = _body_field_sources(
                        self.stmts, set(self.params), kw.value
                    )
            elif kw.arg not in _NO_PAYLOAD_KWARGS:
                self._block(f"{verb}() carries a payload in {kw.arg!r}")
        return _WireCall(
            _CLIENT_VERBS[verb],
            path,
            frozenset(query),
            _freeze(bodies.get("json", set())),
            _freeze(bodies.get("form", set())),
            json_sources,
        )

    def _path(self, node: ast.expr) -> str:
        if isinstance(node, ast.Constant):
            return self._const_str(node)
        if not isinstance(node, ast.JoinedStr):
            self._block(f"path is a {type(node).__name__}, not a literal")
            return ""
        parts = []
        for piece in node.values:
            if isinstance(piece, ast.Constant):
                parts.append(str(piece.value))
            elif isinstance(piece, ast.FormattedValue) and isinstance(piece.value, ast.Name):
                parts.append("{" + piece.value.id + "}")
            else:
                self._block("path f-string interpolates an expression")
                return ""
        return "".join(parts)


@dataclass(frozen=True)
class _Ops:
    analyzed: dict[str, list[_WireCall]]
    unanalyzable: dict[str, str]
    no_wire_call: list[str]


@functools.lru_cache(maxsize=1)
def extract_ops() -> _Ops:
    analyzed: dict[str, list[_WireCall]] = {}
    unanalyzable: dict[str, str] = {}
    no_wire_call: list[str] = []
    for name, fn in sorted(OPERATIONS.items()):
        extractor = _OpExtractor(fn)
        calls = extractor.calls()
        if extractor.blocked:
            unanalyzable[name] = extractor.blocked
        elif calls:
            analyzed[name] = calls
        else:
            no_wire_call.append(name)
    return _Ops(analyzed, unanalyzable, no_wire_call)


_PLACEHOLDER_SEGMENT = re.compile(r"^\{\w+\}$")
_MAX_SCHEMA_DEPTH = 8


def _segments(path: str) -> list[str | None]:
    """Split into /-segments; placeholder segments become None."""
    return [
        None if _PLACEHOLDER_SEGMENT.match(seg) else seg
        for seg in path.strip("/").split("/")
    ]


def _media_kind(media_type: str) -> str | None:
    """Which of the client's body kwargs lands in this media type."""
    name = media_type.split(";")[0].strip().lower()
    if name == "application/json" or name.endswith("+json"):
        return "json"
    if name in ("multipart/form-data", "application/x-www-form-urlencoded"):
        return "form"
    return None


class _Spec:
    """Query/body name sets per (path template, method), matched structurally."""

    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self.endpoints: dict[tuple[str, str], frozenset[str]] = {}
        self.query_enums: dict[tuple[str, str], dict[str, frozenset[str]]] = {}
        # Per media kind, without an entry for one that is not taken; None is a body without names.
        self.bodies: dict[tuple[str, str], dict[str, frozenset[str] | None]] = {}
        self.required_bodies: dict[
            tuple[str, str], dict[str, frozenset[str] | None]
        ] = {}
        self._templates: dict[str, list[str | None]] = {}
        for doc in docs:
            schemas = (doc.get("components") or {}).get("schemas") or {}
            for path, item in doc["paths"].items():
                if path in self._templates:
                    raise ValueError(
                        f"path {path!r} is defined in two spec documents; their "
                        "component schemas are document-local and cannot be mixed"
                    )
                self._templates[path] = _segments(path)
                for method, operation in item.items():
                    if isinstance(operation, dict):
                        self._read_operation(path, method, operation, schemas)

    def _read_operation(
        self, path: str, method: str, operation: dict[str, Any], schemas: dict[str, Any]
    ) -> None:
        query: set[str] = set()
        enums: dict[str, frozenset[str]] = {}
        for param in operation.get("parameters") or []:
            if param.get("in") != "query":
                continue
            query.add(param["name"])
            # Values that only the description names cannot be compared.
            schema = param.get("schema") or {}
            values = schema.get("enum") or (schema.get("items") or {}).get("enum")
            if values:
                enums[param["name"]] = frozenset(values)
        key = (path, method.upper())
        self.endpoints[key] = frozenset(query)
        self.query_enums[key] = enums
        # A name may be sent if one media type of the kind takes it, but is needed only if all do.
        body = operation.get("requestBody")
        self.bodies[key] = self._by_kind(body, schemas, self._properties, set.union)
        self.required_bodies[key] = self._by_kind(
            body, schemas, self._required_properties, set.intersection
        )

    def _by_kind(
        self,
        request_body: Any,
        schemas: dict[str, Any],
        names_of: Callable[[Any, dict[str, Any]], set[str] | None],
        combine: Callable[[set[str], set[str]], set[str]],
    ) -> dict[str, frozenset[str] | None]:
        """Names per payload kind; None once any media type of the kind is unnamed."""
        kinds: dict[str, set[str] | None] = {}
        if isinstance(request_body, dict):
            for media_type, media in (request_body.get("content") or {}).items():
                kind = _media_kind(media_type)
                if kind is None:
                    continue
                names = names_of((media or {}).get("schema"), schemas)
                known = kinds.get(kind, names)
                kinds[kind] = None if names is None or known is None else combine(known, names)
        return {kind: _freeze(names) for kind, names in kinds.items()}

    def _required_properties(
        self, schema: Any, schemas: dict[str, Any], depth: int = 0
    ) -> set[str] | None:
        """Top-level writable properties required by every valid schema branch."""
        if depth > _MAX_SCHEMA_DEPTH:
            raise ValueError(f"schema nesting deeper than {_MAX_SCHEMA_DEPTH} refs")
        if not isinstance(schema, dict):
            return None
        ref = schema.get("$ref")
        if ref:
            return self._required_properties(self._resolve(ref, schemas), schemas, depth + 1)
        declared = schema.get("properties") or {}
        required = set(schema.get("required") or ()) - {
            name
            for name, prop in declared.items()
            if self._read_only(prop, schemas)
        }
        for member in schema.get("allOf") or ():
            member_required = self._required_properties(member, schemas, depth + 1)
            if member_required is None:
                return None
            required |= member_required
        alternatives = [*(schema.get("anyOf") or ()), *(schema.get("oneOf") or ())]
        if alternatives:
            branches = [
                self._required_properties(member, schemas, depth + 1) for member in alternatives
            ]
            if any(branch is None for branch in branches):
                return None
            required |= set.intersection(*[branch for branch in branches if branch is not None])
        return required

    def _properties(
        self, schema: Any, schemas: dict[str, Any], depth: int = 0
    ) -> set[str] | None:
        """The writable names of a body; None for a scalar, a binary or a free-form object."""
        if depth > _MAX_SCHEMA_DEPTH:
            raise ValueError(f"schema nesting deeper than {_MAX_SCHEMA_DEPTH} refs")
        if not isinstance(schema, dict):
            return None
        ref = schema.get("$ref")
        if ref:
            return self._properties(self._resolve(ref, schemas), schemas, depth + 1)
        declared = schema.get("properties") or {}
        names = {
            name
            for name, prop in declared.items()
            if not self._read_only(prop, schemas)
        }
        composed = False
        for keyword in ("allOf", "anyOf", "oneOf"):
            for member in schema.get(keyword) or []:
                composed = True
                members = self._properties(member, schemas, depth + 1)
                if members is None:
                    return None  # a free-form branch accepts any name
                names |= members
        if declared or composed:
            return names
        # Nothing declared: free-form unless the schema forbids extra keys.
        return set() if schema.get("additionalProperties") is False else None

    def _read_only(self, prop: Any, schemas: dict[str, Any]) -> bool:
        """readOnly properties are response-only; sending one is a no-op."""
        if not isinstance(prop, dict):
            return False
        if prop.get("readOnly"):
            return True
        ref = prop.get("$ref")
        if not ref:
            return False
        target = self._resolve(ref, schemas)
        return isinstance(target, dict) and bool(target.get("readOnly"))

    def _resolve(self, ref: str, schemas: dict[str, Any]) -> Any:
        """Fails if there is no such schema: else the body would go unchecked without a word."""
        name = ref.rsplit("/", 1)[-1]
        if name not in schemas:
            raise ValueError(f"spec reference {ref!r} does not resolve to a schema")
        return schemas[name]

    def _pool(self, path: str) -> list[str]:
        # Some templates differ only in the names of their placeholders.
        if path in self._templates:
            return [path]
        ours = _segments(path)
        return [p for p, template in self._templates.items() if ours == template]

    def candidates(self, path: str, method: str) -> list[str]:
        return [p for p in self._pool(path) if (p, method) in self.endpoints]

    def describe_pool(self, path: str) -> str:
        known = sorted(
            f"{m} {p}" for p in self._pool(path) for (p2, m) in self.endpoints if p2 == p
        )
        return ", ".join(known) if known else "nothing with this path shape"


@pytest.fixture(scope="session")
def spec() -> _Spec:
    docs = []
    for path in _SPEC_FILES:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            docs.append(json.load(handle))
    return _Spec(docs)


def test_a_misspelled_part_of_a_path_does_not_pass_for_an_id(spec: _Spec) -> None:
    assert spec.candidates("/rest/api/3/issue/{issue_key}", "GET") == ["/rest/api/3/issue/{issueIdOrKey}"]
    assert spec.candidates("/rest/api/3/issue/creatmeta", "GET") == []


def _is_spec_gap(op: str, call: _WireCall) -> bool:
    gap = SPEC_GAPS.get(op)
    return gap is not None and (call.method, call.path) == (gap[0], gap[1])


def test_every_unanalyzable_op_is_allowlisted() -> None:
    unknown = {
        name: reason
        for name, reason in extract_ops().unanalyzable.items()
        if name not in UNANALYZABLE_OK
    }
    assert not unknown, (
        "Ops whose calls this test cannot read are missing from UNANALYZABLE_OK. "
        "Reshape the op into a readable form, teach the extractor the shape, or "
        "allowlist it - code shapes only, NEVER a name mismatch:\n"
        + "\n".join(f"  {name}: {reason}" for name, reason in sorted(unknown.items()))
    )


def test_allowlist_has_no_stale_entries() -> None:
    ops = extract_ops()
    stale = sorted(set(UNANALYZABLE_OK) - set(ops.unanalyzable))
    assert not stale, (
        "These ops are analyzable now - drop them from UNANALYZABLE_OK so the "
        f"allowlist can only shrink: {stale}"
    )
    orphaned = sorted(
        f"{op}: {method} {path}"
        for op, (method, path, _) in SPEC_GAPS.items()
        if not any(_is_spec_gap(op, call) for call in ops.analyzed.get(op, ()))
    )
    assert not orphaned, (
        "SPEC_GAPS entries name a call their op no longer makes, so the gap "
        f"covers nothing and the real call goes unchecked: {orphaned}"
    )


def test_no_wire_call_ops_are_expected() -> None:
    ops = extract_ops()
    unexpected = sorted(set(ops.no_wire_call) - NO_WIRE_CALL_OK)
    assert not unexpected, (
        "Ops with no readable wire call of their own. If they truly only "
        f"drive other registered ops, add them to NO_WIRE_CALL_OK: {unexpected}"
    )
    stale = sorted(NO_WIRE_CALL_OK - set(ops.no_wire_call))
    assert not stale, f"NO_WIRE_CALL_OK entries no longer match reality: {stale}"


def _arg_wire_names(fn: Callable[..., Any]) -> dict[str, str]:
    """The names that params are sent under, from `{"key": param}` and `params["key"] = param`.

    A param whose value is changed before is left out, so its values are not compared.
    """
    mapping: dict[str, str] = {}
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(fn)))):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Subscript)
            and isinstance(node.targets[0].slice, ast.Constant)
            and isinstance(node.value, ast.Name)
        ):
            mapping[node.value.id] = node.targets[0].slice.value
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and isinstance(value, ast.Name):
                    mapping[value.id] = key.value
    return mapping


_CONCRETE = object()
_NULL = object()
_UNKNOWN = object()


def _body_value_source(value: ast.expr, params: set[str]) -> str | object:
    """The one parameter controlling a field, or a value this check cannot prove."""
    sources = {node.id for node in ast.walk(value) if isinstance(node, ast.Name) and node.id in params}
    if len(sources) == 1:
        return sources.pop()
    if sources:
        return _UNKNOWN
    if isinstance(value, ast.Constant):
        return _NULL if value.value is None else _CONCRETE
    if isinstance(value, (ast.Dict, ast.List, ast.Tuple, ast.Set)):
        return _CONCRETE
    return _UNKNOWN


def _body_field_sources(
    stmts: list[ast.stmt], params: set[str], body: ast.expr
) -> dict[str, str | object]:
    """Unconditionally serialized fields of this call's top-level JSON object."""
    parents = {
        child: node
        for stmt in stmts
        for node in ast.walk(stmt)
        for child in ast.iter_child_nodes(node)
    }
    sources: dict[str, set[str | object]] = {}

    def is_unconditional(owner: ast.AST) -> bool:
        ancestor = parents.get(owner)
        while ancestor is not None:
            if isinstance(ancestor, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try)):
                return False
            ancestor = parents.get(ancestor)
        return True

    def add(key: ast.expr | None, value: ast.expr, owner: ast.AST) -> None:
        if (
            not is_unconditional(owner)
            or not isinstance(key, ast.Constant)
            or not isinstance(key.value, str)
        ):
            return
        sources.setdefault(key.value, set()).add(_body_value_source(value, params))

    def add_dict_fields(value: ast.Dict) -> None:
        for key, field_value in zip(value.keys, value.values):
            if key is not None:
                add(key, field_value, value)

    if isinstance(body, ast.Dict):
        add_dict_fields(body)
    elif isinstance(body, ast.Name):
        for node in (node for stmt in stmts for node in ast.walk(stmt)):
            if not is_unconditional(node):
                continue
            if isinstance(node, ast.Assign):
                targets = node.targets
                value = node.value
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
                value = node.value
            else:
                continue
            for target in targets:
                if _is_named(target, body.id) and isinstance(value, ast.Dict):
                    add_dict_fields(value)
                elif (
                    isinstance(target, ast.Subscript)
                    and _is_named(target.value, body.id)
                    and value is not None
                ):
                    add(target.slice, value, node)

    return {
        field: next(iter(field_sources)) if len(field_sources) == 1 else _UNKNOWN
        for field, field_sources in sources.items()
    }


def test_body_field_sources_ignore_nested_json_keys() -> None:
    """Only the JSON envelope may supply a required top-level body property."""
    extractor = _OpExtractor(tools.create_issue_link)
    calls = extractor.calls()
    assert extractor.blocked is None
    assert [call.json_sources for call in calls] == [
        {
            "type": "type",
            "inwardIssue": "inward_issue",
            "outwardIssue": "outward_issue",
        }
    ]


def _omitting_default(default: Any) -> bool:
    return default is None or default is UNSET


def _literal_values(annotation: Any) -> frozenset[str]:
    """String values of every Literal reachable inside the annotation."""
    values: set[str] = set()
    stack = [annotation]
    while stack:
        ann = stack.pop()
        if typing.get_origin(ann) is Literal:
            values |= {a for a in typing.get_args(ann) if isinstance(a, str)}
        else:
            stack.extend(typing.get_args(ann))
    return frozenset(values)


def test_query_enum_values_match_the_spec(spec: _Spec) -> None:
    """Only for a Literal that is sent as it is, and if the documents have an enum for the param."""
    findings: list[str] = []
    for op, calls in sorted(extract_ops().analyzed.items()):
        fn = OPERATIONS[op]
        hints = typing.get_type_hints(fn, include_extras=True)
        wire_of = _arg_wire_names(fn)
        for call in calls:
            matches = spec.candidates(call.path, call.method)
            if _is_spec_gap(op, call) or len(matches) != 1:
                continue
            enums = spec.query_enums.get((matches[0], call.method), {})
            for arg, annotation in hints.items():
                values = _literal_values(annotation)
                wire = wire_of.get(arg, arg)
                if not values or wire not in call.query:
                    continue
                extra = sorted(values - enums[wire]) if wire in enums else []
                if extra:
                    findings.append(
                        f"{op}.{arg} -> {call.method} {call.path} ?{wire}: Literal "
                        f"values {extra} are not in the spec enum {sorted(enums[wire])}"
                    )
    assert not findings, (
        f"{len(findings)} Literal(s) advertise values the spec enum lacks:\n"
        + "\n".join(f"  {f}" for f in findings)
    )


def test_required_json_body_properties_cannot_be_omitted(spec: _Spec) -> None:
    """That the source names a required field is not enough: with an omitted param it is not sent."""
    findings: list[str] = []
    for op, calls in sorted(extract_ops().analyzed.items()):
        signature = inspect.signature(OPERATIONS[op])
        for call in calls:
            matches = spec.candidates(call.path, call.method)
            if _is_spec_gap(op, call) or len(matches) != 1:
                continue
            required = spec.required_bodies[matches[0], call.method].get("json")
            if not required:
                continue
            where = f"{op}: {call.method} {call.path}"
            if call.json_body is None:
                findings.append(
                    f"{where}: forwards an opaque JSON body, so required properties "
                    f"{sorted(required)} cannot be checked against MCP defaults"
                )
                continue
            for field in sorted(required):
                if field not in call.json_body:
                    findings.append(
                        f"{where}: never sends required JSON body property {field!r}"
                    )
                    continue
                source = call.json_sources.get(field, _UNKNOWN)
                if source is _CONCRETE:
                    continue
                if source is _NULL:
                    findings.append(
                        f"{where}: required JSON body property {field!r} always "
                        "serializes null"
                    )
                    continue
                if source is _UNKNOWN:
                    findings.append(
                        f"{where}: cannot prove required JSON body property {field!r} "
                        "is unconditional"
                    )
                    continue
                default = signature.parameters[source].default
                if _omitting_default(default):
                    findings.append(
                        f"{where}: required JSON body property {field!r} comes from "
                        f"optional MCP argument {source!r} (default {default!r})"
                    )
    assert not findings, (
        f"{len(findings)} required JSON body property/properties can be omitted. "
        "Make the MCP argument required or serialize a concrete valid default:\n"
        + "\n".join(f"  {finding}" for finding in findings)
    )


def _body_findings(
    where: str, call: _WireCall, allowed: dict[str, frozenset[str] | None]
) -> list[str]:
    findings: list[str] = []
    for kind, sent in (("json", call.json_body), ("form", call.form_body)):
        # None is a body without names to compare: that of the caller, or a binary in the documents.
        accepted = allowed.get(kind, frozenset())
        if sent is None or accepted is None:
            continue
        bad = sorted(sent - accepted)
        if bad:
            findings.append(
                f"{where}: {kind} body fields {bad} are not in the spec; "
                f"it accepts {sorted(accepted)}"
            )
    return findings


def test_wire_calls_match_the_spec(spec: _Spec) -> None:
    findings: list[str] = []
    for op, calls in sorted(extract_ops().analyzed.items()):
        for call in calls:
            where = f"{op}: {call.method} {call.path}"
            matches = spec.candidates(call.path, call.method)
            if _is_spec_gap(op, call):
                if matches:
                    findings.append(
                        f"{where}: endpoint is back in the spec - drop it from SPEC_GAPS"
                    )
                continue
            if not matches:
                findings.append(
                    f"{where}: no such endpoint in the spec; it has "
                    f"{spec.describe_pool(call.path)}"
                )
                continue
            if len(matches) > 1:
                findings.append(f"{where}: ambiguous, matches spec paths {matches}")
                continue
            allowed_query = spec.endpoints[matches[0], call.method]
            bad_query = sorted(call.query - allowed_query)
            if bad_query:
                findings.append(
                    f"{where}: query params {bad_query} are not in the spec; "
                    f"it accepts {sorted(allowed_query)}"
                )
            findings += _body_findings(where, call, spec.bodies[matches[0], call.method])
    assert not findings, (
        f"{len(findings)} call(s) disagree with the Jira spec. Jira drops "
        "unknown names silently, so each of these is a request that quietly "
        "does not do what it says:\n" + "\n".join(f"  {f}" for f in findings)
    )
