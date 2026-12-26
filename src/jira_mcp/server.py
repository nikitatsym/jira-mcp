"""Jira MCP server — auto-discovery, Pydantic validation, schema introspection, dispatch."""

from __future__ import annotations

import contextlib
import functools
import inspect
import re
import string
import types
import typing
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import pydantic_core
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ContentBlock, TextContent
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    create_model,
    field_validator,
)
from pydantic_core import PydanticUndefined

from . import tools as _tools_module
from .client import APIError
from .prepare import UncheckedIssueError
from .registry import ROOT, UNSET, Unset

mcp = MCPServer("jira")

_URL_RE = re.compile(r"[a-z][a-z0-9+.-]*://[^\s'\"<>]+", re.IGNORECASE)
_RELATIVE_QUERY_RE = re.compile(r"/[^\s?,'\"<>]*\?[^ \t\r\n,'\"<>]*")
_SECRET_VALUE_RE = re.compile(
    r"""(?ix)
    (["']?(?:authorization|token|api[_-]?key|secret|password|credential|dsn)
    ["']?\s*[:=]\s*)
    (?:["'][^"']*["']|\[[^\]]*\]|\{[^}]*\}|[^,\s}]+)
    """
)
_AUTHORIZATION_RE = re.compile(
    r"(?i)(authorization\s*[:=]\s*)(?:bearer|basic)\s+[^\s,;]+"
)


def _redact_error_text(value: object) -> str:
    """Remove credentials and query values from an error string."""
    text = str(value)

    def _redact_url(match: re.Match[str]) -> str:
        try:
            parts = urlsplit(match.group())
            host = parts.hostname
            if host is None:
                return "<redacted-url>"
            if ":" in host:
                host = f"[{host}]"
            try:
                port = parts.port
            except ValueError:
                # no-report: an out-of-range port is scrub input, dropping it is the redaction
                port = None
            netloc = f"{host}:{port}" if port is not None else host
            return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
        except ValueError:
            # no-report: an unparsable URL is scrub input, reporting it re-emits the secret
            return "<redacted-url>"

    text = _URL_RE.sub(_redact_url, text)
    text = _RELATIVE_QUERY_RE.sub(lambda match: match.group().split("?", 1)[0], text)
    text = _AUTHORIZATION_RE.sub(r"\1<redacted>", text)
    return _SECRET_VALUE_RE.sub(r"\1<redacted>", text)


def _error_text(exc: Exception) -> str:
    if isinstance(exc, httpx.RequestError):
        try:
            request = exc.request
        except RuntimeError:
            # no-report: httpx raises when a RequestError has no request, absence is normal
            request = None
        method = request.method if request is not None else "REQUEST"
        path = request.url.path if request is not None else "<unknown path>"
        cause = _redact_error_text(exc) or "request failed"
        return f"Jira transport failure: {method} {path}: {type(exc).__name__}: {cause}"
    return _redact_error_text(exc)


# What the caller can act on: bad input, an unreadable or unwritable file, a
# refusal by Jira, no answer from it. Anything else is a bug.
_EXPECTED_FAILURES = (
    ValueError, OSError, APIError, UncheckedIssueError, httpx.InvalidURL, httpx.RequestError,
)


@contextlib.contextmanager
def _expected_failures_as_tool_errors():
    """The SDK gives the caller, and its own log, the text of a ToolError.

    Of any other exception the caller learns only that the tool failed.
    """
    try:
        yield
    except _EXPECTED_FAILURES as exc:
        raise ToolError(_error_text(exc)) from exc


# ── Helpers ──────────────────────────────────────────────────────────────────


def _to_pascal(name: str) -> str:
    """get_today → GetToday"""
    return "".join(w.capitalize() for w in name.split("_"))


def _as_tool(fn):
    """Serialize a data result as one-line JSON and explain an expected failure.

    The SDK pretty-prints non-string results (`indent=2`), which costs the
    caller ~20% more tokens for nothing; a ready TextContent passes through
    untouched. Strings, content blocks and images keep the SDK path. Mirrors
    fn's sync/async flavor so a sync tool stays on the SDK worker thread.
    """
    def to_content(result):
        if result is None or isinstance(result, str | ContentBlock | Image):
            return result
        return TextContent(
            type="text", text=pydantic_core.to_json(result, fallback=str).decode()
        )

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def async_tool(*args, **kwargs):
            with _expected_failures_as_tool_errors():
                result = await fn(*args, **kwargs)
            return to_content(result)
        return async_tool

    @functools.wraps(fn)
    def sync_tool(*args, **kwargs):
        with _expected_failures_as_tool_errors():
            result = fn(*args, **kwargs)
        return to_content(result)
    return sync_tool


def _build_params_model(fn) -> type[BaseModel]:
    """Build a Pydantic model from a function's signature.

    - Parameters without a default become required fields (missing → error).
    - `Annotated[T, Field(description=..., ...)]` is honored — description and
      constraints flow into the generated JSON Schema.
    - `extra='forbid'` — unknown keys are rejected at validation time.
    - Loose string→bool coercion ("true"/"yes"/"1" / "false"/"no"/"0") is
      applied to bool-typed fields before validation, so MCP clients that
      pass JSON-string booleans don't trip Pydantic's strict bool parser.
    """
    hints = typing.get_type_hints(fn, include_extras=True)
    sig = inspect.signature(fn)
    fields: dict[str, Any] = {}
    for name, param in sig.parameters.items():
        ann = hints.get(name, Any)
        if param.default is inspect.Parameter.empty:
            fields[name] = (ann, ...)
        elif isinstance(param.default, Unset):
            # Use default_factory so Pydantic stores `UNSET` only at
            # materialisation time. Combined with `model_dump(exclude_unset=True)`
            # in `_coerce_call`, the caller's "omitted" state survives all the
            # way to `build_payload`, which then drops it from the payload.
            fields[name] = (ann, Field(default_factory=lambda: UNSET))
        else:
            fields[name] = (ann, param.default)

    @field_validator("*", mode="before")
    def _coerce_string_bool(cls, v, info):
        if not isinstance(v, str):
            return v
        ann = cls.model_fields[info.field_name].annotation
        types_in_ann = (ann,) + typing.get_args(ann)
        if bool not in types_in_ann:
            return v
        lower = v.lower()
        if lower in ("true", "1", "yes"):
            return True
        if lower in ("false", "0", "no"):
            return False
        return v

    return create_model(
        f"{_to_pascal(fn.__name__)}Params",
        __config__=ConfigDict(extra="forbid"),
        __validators__={"_coerce_string_bool": _coerce_string_bool},
        **fields,
    )


def _validate(model: type[BaseModel], params: dict, op_name: str, hint: str) -> Any:
    """Validate params; a ValueError names every offending field and its value."""
    try:
        return model.model_validate(params)
    except ValidationError as err:
        lines = [f"Invalid params for {op_name}:"]
        for e in err.errors():
            loc = ".".join(str(x) for x in e["loc"]) or "<root>"
            got = repr(e.get("input"))
            if len(got) > 80:
                got = got[:77] + "..."
            lines.append(f"  - {loc}: {e['msg']} (got {got})")
        raise ValueError("\n".join([*lines, hint])) from err


def _coerce_call(fn, params: dict, op_name: str):
    """Validate params via the function's Pydantic model, then call fn.

    Field-level type mismatches, missing required fields, and unknown keys all
    raise ValueError pointing at the offending field. No silent coercion of
    unrelated types — Pydantic 2 default mode coerces only sane conversions
    (e.g. numeric str → int) and rejects nonsense (e.g. 'frontend' → int).
    """
    hint = f"Call operation='schema', params={{'op': {op_name!r}}} for full parameter spec."
    validated = _validate(fn._params_model, params, op_name, hint)
    return fn(**validated.model_dump(exclude_unset=True))


# ── Type rendering for help text ─────────────────────────────────────────────


def _type_to_str(hint) -> str:
    """Compact human-readable rendering of a type hint for help text.

    Optional[T] is rendered as just `T` — the `?` marker in the parameter name
    already conveys "may be omitted". Use `T|None` explicitly if you need to
    convey that the value itself can be null.
    """
    if hint is type(None):
        return "None"
    if hint is Any:
        return "any"
    origin = typing.get_origin(hint)
    args = typing.get_args(hint)
    if origin is typing.Literal:
        return "|".join(repr(a) for a in args)
    if origin is typing.Union or isinstance(hint, types.UnionType):
        non_none = [a for a in args if a is not type(None)]
        return "|".join(_type_to_str(a) for a in non_none) or "any"
    if origin is list:
        return f"list[{_type_to_str(args[0])}]" if args else "list"
    if origin is dict:
        if len(args) == 2:
            return f"dict[{_type_to_str(args[0])},{_type_to_str(args[1])}]"
        return "dict"
    if origin is tuple:
        return f"tuple[{','.join(_type_to_str(a) for a in args)}]" if args else "tuple"
    if hasattr(hint, "__name__"):
        return hint.__name__
    return str(hint).replace("typing.", "")


def _format_param_for_help(name: str, field) -> str:
    """Render one parameter line: `name: type` (required) or `name?: type[=default]`.

    `Field(default_factory=lambda: UNSET)` defaults Pydantic stores as
    `PydanticUndefined`, not the factory result. We render those (and any
    other factory-defaulted field) as `name?: type` with no `=...` suffix —
    leaking `=PydanticUndefined` into help would be a discovery bug.
    """
    type_str = _type_to_str(field.annotation)
    if field.is_required():
        return f"{name}: {type_str}"
    # Factory-defaulted (including `UNSET`) or sentinel-undefined → render
    # with no default. The `?` marker already conveys "may be omitted".
    if field.default_factory is not None or field.default is PydanticUndefined:
        return f"{name}?: {type_str}"
    if field.default is None:
        return f"{name}?: {type_str}"
    return f"{name}?: {type_str}={field.default!r}"


# ── Module-level state (populated by _register_tools) ────────────────────────

_group_ops: dict[str, dict[str, Any]] = {}    # {group_name: {PascalName: fn}}
_all_grouped: dict[str, str] = {}             # {PascalName: group_name}


def _render_ops_block(ops: dict[str, Any]) -> str:
    """Render the per-op signature block: head on the signature line, body
    indented four spaces under it, then a per-param `name: description`
    bullet for every Pydantic field whose `Field(description=...)` is set.
    """
    lines: list[str] = []
    for pascal_name, fn in ops.items():
        model: type[BaseModel] = fn._params_model
        parts = [
            _format_param_for_help(n, f)
            for n, f in model.model_fields.items()
        ]
        doc = inspect.getdoc(fn) or ""
        head, _, body = doc.partition("\n\n")
        head = " ".join(head.split())
        lines.append(f"  {pascal_name}({', '.join(parts)}) — {head}")
        for body_line in body.rstrip().splitlines():
            lines.append(f"    {body_line}" if body_line else "")
        for name, field in model.model_fields.items():
            if field.description:
                lines.append(f"    {name}: {field.description}")
    return "\n".join(lines)


def _build_help(group_name: str, search: str | None = None) -> str:
    """Per-op signature with types, docstring body, and per-param description
    bullets.

    Without args: lists every op in the group. With `search='foo'`: restricts
    to ops whose snake_case name contains `foo` (case-insensitive); if the
    local match set is empty but the substring matches ops in OTHER groups,
    a cross-group hint is appended so the agent learns where to look.
    """
    ops = _group_ops[group_name]
    header_suffix = (
        " Call operation='schema', params={'op': 'OpName'} for the full JSON Schema."
    )

    if search:
        s = search.lower()

        def _hit(name: str, fn) -> bool:
            # Match op name AND docstring, so intent words (e.g. "access",
            # "gate") find ops named differently.
            return (
                s in name.lower()
                or s in fn.__name__.lower()
                or s in (inspect.getdoc(fn) or "").lower()
            )

        matched = {pn: fn for pn, fn in ops.items() if _hit(pn, fn)}
        elsewhere: dict[str, list[str]] = {}
        for op_name, other_group in _all_grouped.items():
            if other_group == group_name:
                continue
            if _hit(op_name, _group_ops[other_group][op_name]):
                elsewhere.setdefault(other_group, []).append(op_name)
        if not matched:
            msg = f"No ops in {group_name} matching {search!r}."
            if elsewhere:
                msg += " Found in other groups: " + "; ".join(
                    f"{g}: {', '.join(sorted(names))}"
                    for g, names in sorted(elsewhere.items())
                )
            else:
                msg += " Call operation='help' (no params) to list all ops."
            return msg
        header = (
            f"{len(matched)} of {len(ops)} operations in {group_name} "
            f"matching {search!r}.{header_suffix}"
        )
        body = _render_ops_block(matched)
        if elsewhere:
            body += "\n\nAlso matching in other groups: " + "; ".join(
                f"{g}: {', '.join(sorted(names))}"
                for g, names in sorted(elsewhere.items())
            )
        return f"{header}\n{body}"

    header = f"{len(ops)} operations available.{header_suffix}"
    return f"{header}\n{_render_ops_block(ops)}"


def _build_schema(group_name: str, op_name: str | None) -> dict:
    """JSON Schema for one op (params={'op': 'X'}) or list of op names (params={})."""
    ops = _group_ops[group_name]
    if op_name is None:
        return {
            "operations": sorted(ops.keys()),
            "hint": "Pass params={'op': '<OpName>'} to get the full JSON Schema.",
        }
    if op_name not in ops:
        raise ValueError(
            f"Unknown operation {op_name!r} in {group_name}. "
            f"Available: {sorted(ops)}"
        )
    fn = ops[op_name]
    model: type[BaseModel] = fn._params_model
    schema = model.model_json_schema()
    doc = inspect.getdoc(fn) or ""
    if doc:
        schema["description"] = doc
    return schema


class _HelpParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    search: str | None = None


class _SchemaParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: str | None = None


def _dispatch(operation: str, group_name: str, params: dict):
    """Route an operation call."""
    if operation == "help":
        hint = "help takes only 'search', a string."
        return _build_help(group_name, _validate(_HelpParams, params, operation, hint).search)
    if operation == "schema":
        hint = "schema takes only 'op', an operation name."
        return _build_schema(group_name, _validate(_SchemaParams, params, operation, hint).op)
    ops = _group_ops[group_name]
    if operation not in ops:
        if operation in _all_grouped:
            correct = _all_grouped[operation]
            raise ValueError(
                f"{operation!r} belongs to {correct!r}, not {group_name!r}. "
                f"Call {correct}(operation={operation!r}, ...) instead."
            )
        raise ValueError(
            f"Unknown operation {operation!r} in {group_name}. "
            "Use operation='help' to list or operation='schema' for details."
        )
    return _coerce_call(ops[operation], params, operation)


_HARDCODED_OPERATION = re.compile(r"""\boperation\s*=\s*["'](?![$<])""")


def _render_group_doc(group_name: str, doc: str, ops: dict) -> str:
    """Resolve $OpName placeholders in a group doc against the registered operations.

    Examples are hand-written while operation names are derived from the tool
    function names; rendering the names from the registry keeps the two from
    drifting apart, and an unresolved placeholder aborts startup. A hardcoded
    operation name is rejected outright; `<...>` stays available for deliberately
    generic placeholders.
    """
    if _HARDCODED_OPERATION.search(doc):
        raise RuntimeError(
            f"{group_name} doc hardcodes an operation name; use the $OpName form"
        )
    names = {name: name for name in ops} | {"help": "help", "schema": "schema"}
    try:
        return string.Template(doc).substitute(names)
    except (KeyError, ValueError) as exc:
        raise RuntimeError(
            f"{group_name} doc references an unknown operation placeholder: {exc}"
        ) from exc


# ── Registration ─────────────────────────────────────────────────────────────


def _register_tools():
    """Discover @op-decorated functions, build Pydantic models, register MCP tools."""
    groups: dict[str, tuple] = {}

    for name, fn in inspect.getmembers(_tools_module, inspect.isfunction):
        if not hasattr(fn, "_mcp_group"):
            continue
        fn._params_model = _build_params_model(fn)
        group = fn._mcp_group
        if group is ROOT:
            mcp.tool(structured_output=False)(_as_tool(fn))
        else:
            if group.name not in groups:
                groups[group.name] = (group, {})
            groups[group.name][1][name] = fn

    for group_name, (group, fns) in groups.items():
        ops = {_to_pascal(n): fn for n, fn in fns.items()}
        _group_ops[group_name] = ops
        doc = _render_group_doc(group_name, group.doc, ops)
        for pascal_name in ops:
            _all_grouped[pascal_name] = group_name

        def _make_tool(gname, gdoc):
            def tool_fn(operation: str, params: dict | None = None):
                return _dispatch(operation, gname, params or {})
            tool_fn.__name__ = gname
            tool_fn.__qualname__ = gname
            tool_fn.__doc__ = gdoc
            return tool_fn

        mcp.tool(structured_output=False)(_as_tool(_make_tool(group_name, doc)))


_register_tools()
