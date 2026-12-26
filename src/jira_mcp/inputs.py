"""Types of params that have rules of their own; what breaks one is refused before any request."""

from typing import Annotated, Literal, NotRequired, TypedDict

from pydantic import AfterValidator, ConfigDict, Field, with_config

# For what goes into a path, where ".." or a slash would lead to another endpoint: with ".." for the
# id, the deletion of a comment would delete the issue.
PathId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+$")]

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
