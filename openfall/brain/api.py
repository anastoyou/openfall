"""The tool loop for every service that speaks the OpenAI format, such as Ollama."""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

import openai

from ..core.errors import AgentError
from ..core.registry import Tool
from .agent import Stopped, Task
from .context import (
    checkpoint_message,
    compaction_point,
    estimate_tokens,
    is_image,
    prepare_history,
    summary_request,
)
from .engines import Engine, create_client, friendly_error
from .prompt import system_prompt

log = logging.getLogger(__name__)


def simplify_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Drop JSON Schema keywords that some services reject."""
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key in ("title", "additionalProperties"):
            continue
        if key == "properties":
            # Keys in here are argument names, so all of them are kept.
            value = {name: simplify_schema(item) for name, item in value.items()}
        elif isinstance(value, dict) and key != "default":
            value = simplify_schema(value)
        elif key in ("anyOf", "allOf", "oneOf"):
            value = [simplify_schema(item) for item in value]
        result[key] = value
    return result


def tool_schema(tool: Tool) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": simplify_schema(tool.parameters()),
        },
    }


def image_message(image: bytes) -> dict[str, Any]:
    data = base64.b64encode(image).decode("ascii")
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": "Screenshot returned by the tool:"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}},
        ],
    }


async def work(task: Task, engine: Engine) -> str:
    task.save({"role": "user", "content": task.text})
    client = create_client(engine)
    try:
        return await _loop(task, engine, client)
    except openai.OpenAIError as exc:
        log.warning("AI request failed: %s", exc)
        raise friendly_error(exc) from exc
    finally:
        await client.close()


async def _loop(task: Task, engine: Engine, client: openai.AsyncOpenAI) -> str:
    saved = task.store.messages(task.conversation)
    summary, covered = task.store.checkpoint(task.conversation)
    messages = saved[covered:]
    earlier = [checkpoint_message(summary, saved[:covered])] if summary else []
    if task.note:
        messages[-1]["content"] += "\n\n" + task.note
    system = {"role": "system", "content": system_prompt(task.settings, task.store)}
    tools = [tool_schema(tool) for tool in task.registry.all()]
    options: dict[str, Any] = {"tools": tools} if tools else {}
    may_compact = True

    for _ in range(task.settings.max_steps):
        await task.emit({"type": "thinking"})
        point = compaction_point(messages) if may_compact else 0
        if point:
            old = messages[:point]
            new = await _summarise(task, engine, client, old, summary)
            if new:
                summary = new
                # Screenshots are not saved, so they do not count.
                covered += sum(not is_image(message) for message in old)
                messages = messages[point:]
                task.store.save_checkpoint(task.conversation, summary, covered)
                before = task.store.messages(task.conversation)[:covered]
                earlier = [checkpoint_message(summary, before)]
            else:
                may_compact = False  # Not again in this task
        history = prepare_history(messages, engine.provider == "gemini")
        request = [system, *earlier, *history]
        response = await task.or_stop(
            client.chat.completions.create(
                model=engine.model, messages=request, **options
            )
        )
        if not response.choices:
            raise AgentError("The AI service returned no answer. Try again.")
        answer = response.choices[0].message
        _add_usage(task, response, request, tools)
        await task.show_usage()
        if not answer.tool_calls:
            if not answer.content:
                raise AgentError("The AI service returned an empty answer. Try again.")
            return answer.content

        # Extra fields, such as Gemini's thought signatures, are kept.
        calls = [call.model_dump(exclude_none=True) for call in answer.tool_calls]
        parsed = [_parse_arguments(call) for call in calls]
        message = {
            "role": "assistant", "content": answer.content or "", "tool_calls": calls
        }
        messages.append(message)
        task.save(message)
        await task.progress(answer.content or "")

        images = []
        for call, arguments in zip(calls, parsed, strict=True):
            result = await task.call(call["id"], call["function"]["name"], arguments)
            messages.append(
                {"role": "tool", "tool_call_id": call["id"], "content": result.text()}
            )
            if result.image_png:
                images.append(result.image_png)
        # Screenshots stay in working memory and are never saved to disk.
        messages.extend(map(image_message, images))
        if task.agent.stopping:
            raise Stopped
    return task.paused()


async def _summarise(
    task: Task, engine: Engine, client: openai.AsyncOpenAI,
    messages: list[dict[str, Any]], previous: str,
) -> str:
    """A checkpoint of older messages, or nothing if the service cannot write one."""
    request = summary_request(messages, previous)
    try:
        response = await task.or_stop(
            client.chat.completions.create(model=engine.model, messages=request)
        )
    except openai.OpenAIError as exc:
        log.warning("Could not summarise the older messages: %s", exc)
        return ""
    _add_usage(task, response, request)
    text = response.choices[0].message.content if response.choices else ""
    return (text or "").strip()


def _add_usage(
    task: Task, response: Any, request: list[dict[str, Any]], tools: Any = ()
) -> None:
    usage = task.usage
    usage.requests += 1
    if response.usage and response.usage.prompt_tokens:
        usage.input += response.usage.prompt_tokens
        usage.output += response.usage.completion_tokens
        return
    usage.estimated = True
    usage.input += estimate_tokens(request, tools)
    if response.choices:
        answer = response.choices[0].message.model_dump(exclude_none=True)
        usage.output += estimate_tokens([answer])


def _parse_arguments(call: dict[str, Any]) -> dict[str, Any]:
    try:
        arguments = json.loads(call["function"].get("arguments") or "{}")
    except json.JSONDecodeError:
        arguments = None
    if not isinstance(arguments, dict):
        call["function"]["arguments"] = "{}"  # Services reject invalid JSON
        return {"these_arguments_were_not_valid_json": True}
    return arguments
