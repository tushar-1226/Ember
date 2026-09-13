"""
Ember Code — the client-side tool contract.

When Ember runs in a terminal or an editor, its filesystem and shell tools have
to execute on the user's machine, in their real working directory. That is the
opposite of agent/coding_tools.py, which confines the same operations to a
server-side sandbox under backend/workspaces/ for the web UI.

This module holds the contract for that client-executed mode:

  * TOOL_SPECS      — one spec per tool (name, description, argument schema).
                      This is the single source of truth. The server binds these
                      to the model; the CLI implements them. Adding a tool means
                      adding it here and in the client, in that order.
  * build_client_tools(bridge)
                    — turns the specs into LangChain tools whose implementation
                      is a round trip to the connected client.
  * the bridge registry
                    — a connection registers its bridge under an id; the graph
                      carries only that id in its config, so nothing
                      unserializable ever reaches the checkpointer.

Argument schemas are deliberately flat (str/int/bool only, no nested objects or
arrays). The NIM-hosted models this backend targets have proven unreliable with
nested function-call schemas, and a tool the model calls wrongly is worse than
one that doesn't exist. A batch-edit tool is the obvious casualty; edit_file's
replace_all covers most of what it would have been for.
"""

from typing import Any, Dict, Optional, Protocol

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

# Bumped when the frame format or the tool contract changes incompatibly.
# The client sends the version it speaks; the server refuses a mismatch rather
# than failing later in a way that looks like a model problem.
PROTOCOL_VERSION = 1


class ToolBridge(Protocol):
    """Executes a tool on the connected client and returns its output as text."""

    async def call(self, name: str, args: Dict[str, Any]) -> str: ...


# --- Argument schemas -------------------------------------------------------

class ListDirArgs(BaseModel):
    path: str = Field(".", description="Directory path, relative to the project root.")


class ReadFileArgs(BaseModel):
    path: str = Field(..., description="File path, relative to the project root.")
    offset: Optional[int] = Field(
        None, description="1-based line number to start reading from. Use for large files."
    )
    limit: Optional[int] = Field(
        None, description="Maximum number of lines to read, starting at offset."
    )


class WriteFileArgs(BaseModel):
    path: str = Field(..., description="File path, relative to the project root.")
    content: str = Field(..., description="The complete new contents of the file.")


class EditFileArgs(BaseModel):
    path: str = Field(..., description="File path, relative to the project root.")
    old: str = Field(
        ..., description="Exact text to replace, copied verbatim from the file including indentation."
    )
    new: str = Field(..., description="Text to replace it with.")
    replace_all: bool = Field(
        False, description="Replace every occurrence instead of requiring exactly one."
    )


class GrepArgs(BaseModel):
    pattern: str = Field(..., description="Regular expression to search for.")
    path: str = Field(".", description="File or directory to search, relative to the project root.")
    glob: Optional[str] = Field(
        None, description="Only search files matching this glob, e.g. '*.py' or '**/*.ts'."
    )
    case_insensitive: bool = Field(False, description="Ignore case when matching.")
    max_results: int = Field(100, description="Stop after this many matching lines.")


class GlobArgs(BaseModel):
    pattern: str = Field(..., description="Glob pattern to match file paths, e.g. 'src/**/*.ts'.")
    path: str = Field(".", description="Directory to search from, relative to the project root.")


class RunCommandArgs(BaseModel):
    command: str = Field(..., description="Shell command to run from the project root.")
    timeout: int = Field(120, description="Seconds to wait before killing the command.")


# --- Specs ------------------------------------------------------------------

class ToolSpec(BaseModel):
    name: str
    description: str
    args_schema: type[BaseModel]
    # Whether the client should ask the user before running this. The server
    # states the intent; the client owns the actual gate and may be stricter.
    mutates: bool = False


TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="list_dir",
        description=(
            "List the files and folders at a path in the user's project. "
            "Use this to orient yourself before reading or editing anything."
        ),
        args_schema=ListDirArgs,
    ),
    ToolSpec(
        name="read_file",
        description=(
            "Read a text file from the user's project. Output is line-numbered so you can "
            "refer to specific lines. For a large file, read the part you need with offset "
            "and limit rather than pulling in the whole thing."
        ),
        args_schema=ReadFileArgs,
    ),
    ToolSpec(
        name="write_file",
        description=(
            "Create a new file, or completely replace an existing one, with the given content. "
            "To change part of a file that already exists, use edit_file instead — write_file "
            "discards everything currently in the file."
        ),
        args_schema=WriteFileArgs,
        mutates=True,
    ),
    ToolSpec(
        name="edit_file",
        description=(
            "Replace exact text in an existing file. Read the file first and copy `old` "
            "verbatim, including indentation. `old` must match exactly once unless you set "
            "replace_all. This is the right tool for almost every change to existing code."
        ),
        args_schema=EditFileArgs,
        mutates=True,
    ),
    ToolSpec(
        name="grep",
        description=(
            "Search file contents across the project with a regular expression. Returns "
            "matching lines with their file and line number. Use this to find where "
            "something is defined or used before reading whole files."
        ),
        args_schema=GrepArgs,
    ),
    ToolSpec(
        name="glob",
        description=(
            "Find files by path pattern, e.g. 'src/**/*.ts'. Use this when you know roughly "
            "what a file is called but not where it lives."
        ),
        args_schema=GlobArgs,
    ),
    ToolSpec(
        name="run_command",
        description=(
            "Run a shell command from the project root and return its exit code and output. "
            "Use it to run tests, builds, linters, and git. The user is asked to approve each "
            "command, so prefer one clear command over a long chain, and never run something "
            "destructive without being asked to."
        ),
        args_schema=RunCommandArgs,
        mutates=True,
    ),
]

TOOL_NAMES = {spec.name for spec in TOOL_SPECS}


def tool_manifest() -> list[dict]:
    """The contract in JSON form, so a client can check it implements all of it."""
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "mutates": spec.mutates,
            "parameters": spec.args_schema.model_json_schema(),
        }
        for spec in TOOL_SPECS
    ]


# --- Bridge registry --------------------------------------------------------
#
# A live connection object can't travel in the graph's config: LangGraph copies
# configurable keys into checkpoint metadata, which has to be JSON-serializable.
# So connections register here and the config carries only the string id.

_BRIDGES: Dict[str, ToolBridge] = {}


def register_bridge(bridge_id: str, bridge: ToolBridge) -> None:
    _BRIDGES[bridge_id] = bridge


def unregister_bridge(bridge_id: str) -> None:
    _BRIDGES.pop(bridge_id, None)


def get_bridge(bridge_id: Optional[str]) -> Optional[ToolBridge]:
    if not bridge_id:
        return None
    return _BRIDGES.get(bridge_id)


# --- Tool construction ------------------------------------------------------

def _build(spec: ToolSpec, bridge: ToolBridge) -> StructuredTool:
    async def _run(**kwargs: Any) -> str:
        # Drop unset optionals so the client sees only what the model actually
        # chose to pass, and can apply its own defaults.
        args = {k: v for k, v in kwargs.items() if v is not None}
        return await bridge.call(spec.name, args)

    def _run_sync(**kwargs: Any) -> str:
        raise RuntimeError(
            f"{spec.name} is a client-executed tool and has no synchronous path; "
            "the graph must be invoked with astream_events/ainvoke."
        )

    return StructuredTool.from_function(
        func=_run_sync,
        coroutine=_run,
        name=spec.name,
        description=spec.description,
        args_schema=spec.args_schema,
    )


def build_client_tools(bridge: ToolBridge) -> list[StructuredTool]:
    """LangChain tools that execute on the connected client instead of the server."""
    return [_build(spec, bridge) for spec in TOOL_SPECS]
