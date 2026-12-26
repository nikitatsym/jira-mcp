"""Types of params that have rules of their own; what breaks one is refused before any request."""

import re
from datetime import datetime
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BeforeValidator,
    ConfigDict,
    Field,
    with_config,
)

# For what goes into a path, where ".." or a slash would lead to another endpoint: with ".." for the
# id, the deletion of a comment would delete the issue.
PathId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+$")]

AttachmentId = Annotated[
    PathId,
    Field(description='From jira_read.ListAttachments, always a text: "10001", also if Jira shows 10001.'),
]

# If nobody is named, Jira adds the calling user as a watcher.
AccountId = Annotated[
    str,
    Field(
        pattern=r"^\S+$",
        description="accountId from jira_read.SearchUsers, not an email or a name. A user has to be "
        "named, also the one of this server: that is jira_read.GetMyself.",
    ),
]

_NotBlank = Annotated[str, Field(pattern=r"\S")]


@with_config(
    ConfigDict(
        extra="forbid",
        json_schema_extra={"oneOf": [{"required": ["value"]}, {"required": ["identifier"]}]},
    )
)
class Visibility(TypedDict):
    """A project role or a group, named by exactly one of value and identifier."""

    type: Literal["role", "group"]
    value: NotRequired[
        Annotated[_NotBlank, Field(description="Name of the role or group; that of a group can change.")]
    ]
    identifier: NotRequired[
        Annotated[_NotBlank, Field(description="ID of the group, better than its name; for a role its name.")]
    ]


def _one_target(visibility: Visibility) -> Visibility:
    # Jira does not say which of two different ones counts, and the text would be published by then.
    if ("value" in visibility) == ("identifier" in visibility):
        raise ValueError("pass exactly one of value and identifier")
    return visibility


OnlyFor = Annotated[Visibility, AfterValidator(_one_target)]


@with_config(ConfigDict(extra="forbid"))
class FieldAction(TypedDict, total=False):
    """One action, such as {"add": "urgent"} for a label, with a value as Jira takes it."""

    add: Any
    copy: Any
    edit: Any
    remove: Any
    set: Any


def _clear_actions(actions: list[FieldAction]) -> list[FieldAction]:
    if any(len(action) != 1 for action in actions):
        raise ValueError("each object has exactly one action; for more, add objects to the list")
    if sum("set" in action for action in actions) > 1:
        raise ValueError("set replaces the value, so there can be only one")
    return actions


FieldActions = Annotated[list[FieldAction], Field(min_length=1), AfterValidator(_clear_actions)]


_MOMENT = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:?\d\d)", re.ASCII)


def _moment(text: object) -> datetime:
    # Pydantic takes digits for the seconds since 1970, and fromisoformat any character for the T.
    if not isinstance(text, str) or not _MOMENT.fullmatch(text):
        raise ValueError("pass a date, a time and Z or an offset, such as 2026-06-08T10:00:00+02:00")
    return datetime.fromisoformat(text)


Moment = Annotated[AwareDatetime, BeforeValidator(_moment)]
