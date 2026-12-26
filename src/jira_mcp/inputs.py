"""Types of params that have rules of their own; what breaks one is refused before any request."""

from datetime import datetime
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import AfterValidator, AwareDatetime, ConfigDict, Field, with_config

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


FieldActions = Annotated[list[FieldAction], AfterValidator(_clear_actions)]


def _of_this_century(moment: datetime) -> datetime:
    # Pydantic counts a text of digits from 1970, so that 20260608 would be a day of that year.
    if not 2000 <= moment.year < 2100:
        raise ValueError(f"this is the year {moment.year}; write it as 2026-06-08T10:00:00+02:00")
    return moment


Moment = Annotated[AwareDatetime, AfterValidator(_of_this_century)]
