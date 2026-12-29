"""Tool and plugin system.

A tool is a normal typed function marked with @tool. Its type hints and docstring
become the schema that the AI model sees. A plugin is a .py file containing tools.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import json
import logging
import pkgutil
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Annotated, Any, get_type_hints

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from .permissions import ApprovalRequest, PermissionGate, Risk

log = logging.getLogger(__name__)

RiskRule = Risk | Callable[[dict[str, Any]], Risk]
MAX_TEXT = 20_000


class ToolError(Exception):
    """An expected failure, with a message the AI model can act on."""


@dataclass
class ToolResult:
    ok: bool
    content: Any
    image_png: bytes | None = None
    file: str = ""  # The full path of a file to show in the chat
    change: int = 0  # The number of a change to a file, which can be undone

    def text(self) -> str:
        """What the AI model and the interface see."""
        content = self.content
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False, default=str)
        if len(content) > MAX_TEXT:
            content = content[:MAX_TEXT] + "\n[shortened]"
        return content if self.ok else f"Error: {content}"


def simplify_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Drop keywords that cost tokens without helping, and that some services reject."""
    if not isinstance(schema, dict):
        return schema  # Such as true, for anything
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key in ("title", "additionalProperties", "$schema", "$id", "$comment"):
            continue
        if key in ("properties", "$defs", "definitions") and isinstance(value, dict):
            # Keys in here are names, so all of them are kept.
            value = {name: simplify_schema(item) for name, item in value.items()}
        elif isinstance(value, dict) and key != "default":
            value = simplify_schema(value)
        elif key in ("anyOf", "allOf", "oneOf") and isinstance(value, list):
            value = [simplify_schema(item) for item in value]
        result[key] = value
    return result


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    function: Callable[..., Any]
    risk: RiskRule
    timeout: float
    arguments: type[BaseModel] | None = None
    schema: dict[str, Any] | None = None  # Instead, when a connected server checks them
    source: str = ""  # The name of that server

    def risk_for(self, arguments: dict[str, Any]) -> Risk:
        return self.risk(arguments) if callable(self.risk) else self.risk

    @property
    def only_reads(self) -> bool:
        return self.risk == Risk.SAFE

    def parameters(self) -> dict[str, Any]:
        return self.schema or simplify_schema(self.arguments.model_json_schema())

    def read(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.arguments is None:
            return arguments
        parsed = self.arguments.model_validate(arguments)
        return {key: getattr(parsed, key) for key in self.arguments.model_fields}


def tool(*, risk: RiskRule = Risk.SAFE, timeout: float = 60) -> Callable:
    """Mark a function as a tool the assistant can call."""

    def decorate(function: Callable) -> Callable:
        description = inspect.getdoc(function)
        if not description:
            raise ValueError(f"Tool {function.__name__} needs a docstring")
        hints = get_type_hints(function, include_extras=True)
        fields: dict[str, Any] = {}
        for name, parameter in inspect.signature(function).parameters.items():
            if name not in hints:
                raise ValueError(f"{function.__name__}: {name} needs a type hint")
            default = (
                ... if parameter.default is inspect.Parameter.empty else parameter.default
            )
            fields[name] = (hints[name], default)
        arguments = create_model(
            f"{function.__name__}_arguments",
            __config__=ConfigDict(extra="forbid"),
            **fields,
        )
        function.__openfall_tool__ = Tool(
            name=function.__name__,
            description=description,
            function=function,
            arguments=arguments,
            risk=risk,
            timeout=timeout,
        )
        return function

    return decorate


# Shown to the user in place of a command. It changes nothing about what is run.
About = Annotated[
    str,
    Field(description="What this does, in 2 to 6 plain words in the user's language, such "
          "as: Checking free disk space"),
]


def _prepare_thread() -> None:
    if sys.platform == "win32":
        import pythoncom

        pythoncom.CoInitialize()


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self.stop_event = threading.Event()
        self._executor = self._new_executor()

    @staticmethod
    def _new_executor() -> ThreadPoolExecutor:
        # Desktop and browser objects belong to one thread, so tools share a worker.
        return ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="openfall-tool", initializer=_prepare_thread
        )

    @property
    def names(self) -> list[str]:
        return sorted(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return [self._tools[name] for name in self.names]

    def add(self, function: Callable) -> None:
        self.add_tool(function.__openfall_tool__)

    def add_tool(self, item: Tool) -> None:
        if item.name in self._tools:
            raise ValueError(f"A tool named {item.name} already exists")
        self._tools[item.name] = item

    def remove(self, name: str) -> None:
        self._tools.pop(name, None)

    def add_module(self, module: ModuleType) -> int:
        functions = [
            value
            for value in vars(module).values()
            if inspect.isfunction(value)
            and value.__module__ == module.__name__
            and hasattr(value, "__openfall_tool__")
        ]
        for function in functions:
            self.add(function)
        return len(functions)

    def load_package(self, package_name: str) -> None:
        package = importlib.import_module(package_name)
        for info in pkgutil.iter_modules(package.__path__):
            self.add_module(importlib.import_module(f"{package_name}.{info.name}"))

    def load_plugins(self, folder: Path) -> dict[str, str]:
        """Load every plugin file. One broken plugin does not affect the others."""
        errors: dict[str, str] = {}
        for path in sorted(folder.glob("*.py")):
            if path.name.startswith("_"):
                continue
            try:
                spec = importlib.util.spec_from_file_location(
                    f"openfall_plugin_{path.stem}", path
                )
                module = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = module
                spec.loader.exec_module(module)
                self.add_module(module)
            except Exception as exc:
                log.exception("Plugin %s failed to load", path.name)
                errors[path.name] = str(exc)
        return errors

    async def run(
        self, name: str, arguments: dict[str, Any], gate: PermissionGate
    ) -> ToolResult:
        """Validate, authorise and run a tool. Failures are returned, not raised."""
        item = self.get(name)
        if item is None:
            return ToolResult(False, f"Unknown tool: {name}")
        try:
            values = item.read(arguments)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
                for error in exc.errors()
            )
            return ToolResult(False, f"Invalid arguments: {problems}")

        try:
            risk = item.risk_for(values)
        except ToolError as exc:
            return ToolResult(False, str(exc))  # Such as a window that has closed
        except Exception:
            log.exception("Risk check for %s failed, treating it as sensitive", name)
            risk = Risk.SENSITIVE
        request = ApprovalRequest(name, item.description, values, risk)
        if not await gate.check(request):
            return ToolResult(False, "The user did not approve this action.")
        if self.stop_event.is_set():
            return ToolResult(False, "Stopped by the user.")

        try:
            if inspect.iscoroutinefunction(item.function):
                pending = item.function(**values)
            else:
                pending = asyncio.get_running_loop().run_in_executor(
                    self._executor, lambda: item.function(**values)
                )
            result = await asyncio.wait_for(pending, item.timeout)
        except TimeoutError:
            # The old worker may still be blocked, so later tools get a new one.
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = self._new_executor()
            return ToolResult(
                False,
                f"No response after {item.timeout:g} seconds. The action may still "
                "have taken effect, so check before trying again.",
            )
        except ToolError as exc:
            return ToolResult(False, str(exc))
        except Exception as exc:
            log.exception("Tool %s failed", name)
            return ToolResult(False, f"{type(exc).__name__}: {exc}")
        return result if isinstance(result, ToolResult) else ToolResult(True, result)

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
