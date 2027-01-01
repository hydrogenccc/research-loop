"""三种对话接口，各有各的写法。窗口只关心四件事：用了多少 token，最多会答多长，是不是还没开口就用完了长度，怎么改写成流式。

问服务时一律不用流式，一次问完才能记下来给别的版本共用；代码要流式的，再照它那种接口的样子拆开给它。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from research_loop.services import CHAT, MESSAGES, RESPONSES


@dataclass(frozen=True)
class Api:
    wanted: str  # 回答里必须有的那一项
    longest: tuple[str, ...]  # 提问里用哪个字段写“最多答多长”
    usage: Callable  # 回答 → {"input", "cached", "output"}
    blank: Callable  # 回答 → 是不是空的：思考把长度上限用光了，还没开口
    events: Callable  # (回答, 提问里的 stream_options) → 一串 (事件名, 内容)


def as_stream(path, reply, options=None):
    """把一次给全的回答写成流式的样子。"""
    return "".join((f"event: {name}\n" if name else "") + f"data: {data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)}\n\n"
                   for name, data in APIS[path].events(reply, options or {})).encode()


# ---------- /chat/completions ----------

def _chat_usage(reply):
    used = reply.get("usage") or {}
    return {"input": used.get("prompt_tokens", 0), "output": used.get("completion_tokens", 0),
            "cached": used.get("prompt_cache_hit_tokens") or (used.get("prompt_tokens_details") or {}).get("cached_tokens") or 0}


def _chat_blank(reply):
    said = [choice.get("message") or {} for choice in reply["choices"] if choice.get("finish_reason") == "length"]
    return any(not one.get("content") and not one.get("tool_calls") for one in said)


def _chat_events(reply, options):
    head = {"id": reply.get("id", "gate"), "object": "chat.completion.chunk", "created": reply.get("created", 0), "model": reply.get("model", "")}
    first, last = [], []
    for index, choice in enumerate(reply["choices"]):
        said = choice["message"] | {"tool_calls": [{"index": i} | call for i, call in enumerate(choice["message"].get("tool_calls") or [])]}
        first.append({"index": index, "delta": {k: v for k, v in said.items() if k != "tool_calls" or v}, "finish_reason": None})
        last.append({"index": index, "delta": {}, "finish_reason": choice.get("finish_reason", "stop")})
    yield "", head | {"choices": first}
    yield "", head | {"choices": last}
    if options.get("include_usage"):
        yield "", head | {"choices": [], "usage": reply.get("usage")}
    yield "", "[DONE]"


# ---------- /messages ----------

def _messages_usage(reply):
    used = reply.get("usage") or {}  # 这种接口的 input_tokens 不含缓存里的，要加回来
    cached = used.get("cache_read_input_tokens") or 0
    return {"input": used.get("input_tokens", 0) + cached + (used.get("cache_creation_input_tokens") or 0), "cached": cached,
            "output": used.get("output_tokens", 0)}


def _messages_blank(reply):
    return reply.get("stop_reason") == "max_tokens" and not any(block.get("text") or block.get("type") == "tool_use" for block in reply["content"])


def _messages_events(reply, _):
    usage = reply.get("usage") or {}
    yield "message_start", {"type": "message_start", "message": reply | {"content": [], "stop_reason": None, "stop_sequence": None,
                                                                         "usage": usage | {"output_tokens": 0}}}
    for index, block in enumerate(reply["content"]):
        match block.get("type"):
            case "text":
                empty, parts = block | {"text": ""}, [{"type": "text_delta", "text": block["text"]}]
            case "tool_use":
                empty, parts = block | {"input": {}}, [{"type": "input_json_delta", "partial_json": json.dumps(block["input"], ensure_ascii=False)}]
            case "thinking":
                empty = block | {"thinking": "", "signature": ""}
                parts = [{"type": "thinking_delta", "thinking": block["thinking"]}, {"type": "signature_delta", "signature": block.get("signature", "")}]
            case _:
                empty, parts = block, []
        yield "content_block_start", {"type": "content_block_start", "index": index, "content_block": empty}
        for part in parts:
            yield "content_block_delta", {"type": "content_block_delta", "index": index, "delta": part}
        yield "content_block_stop", {"type": "content_block_stop", "index": index}
    yield "message_delta", {"type": "message_delta", "usage": usage,
                            "delta": {"stop_reason": reply.get("stop_reason"), "stop_sequence": reply.get("stop_sequence")}}
    yield "message_stop", {"type": "message_stop"}


# ---------- /responses ----------

def _responses_usage(reply):
    used = reply.get("usage") or {}
    return {"input": used.get("input_tokens", 0), "output": used.get("output_tokens", 0),
            "cached": (used.get("input_tokens_details") or {}).get("cached_tokens") or 0}


def _responses_blank(reply):
    return reply.get("status") == "incomplete" and not any(item.get("type") != "reasoning" for item in reply["output"])


def _responses_events(reply, _):
    started, count = reply | {"status": "in_progress", "output": [], "usage": None}, 0

    def event(kind, **more):
        nonlocal count
        count += 1
        return kind, {"type": kind, "sequence_number": count - 1} | more
    yield event("response.created", response=started)
    yield event("response.in_progress", response=started)
    for index, item in enumerate(reply["output"]):
        at = {"item_id": item.get("id", ""), "output_index": index}
        empty = item | {"status": "in_progress"} | ({"content": []} if item.get("type") == "message" else {"arguments": ""} if item.get("type") == "function_call" else {})
        yield event("response.output_item.added", output_index=index, item=empty)
        if item.get("type") == "function_call":
            yield event("response.function_call_arguments.delta", **at, delta=item["arguments"])
            yield event("response.function_call_arguments.done", **at, arguments=item["arguments"])
        for place, part in enumerate(item.get("content") or [] if item.get("type") == "message" else []):
            here = at | {"content_index": place}
            kind, field = ("response.refusal", "refusal") if part["type"] == "refusal" else ("response.output_text", "text")
            yield event("response.content_part.added", **here, part=part | {field: ""})
            yield event(f"{kind}.delta", **here, delta=part[field], **({} if field == "refusal" else {"logprobs": []}))
            yield event(f"{kind}.done", **here, **{field: part[field]}, **({} if field == "refusal" else {"logprobs": []}))
            yield event("response.content_part.done", **here, part=part)
        yield event("response.output_item.done", output_index=index, item=item)
    yield event("response.incomplete" if reply.get("status") == "incomplete" else "response.completed", response=reply)


APIS = {CHAT: Api("choices", ("max_completion_tokens", "max_tokens"), _chat_usage, _chat_blank, _chat_events),
        MESSAGES: Api("content", ("max_tokens",), _messages_usage, _messages_blank, _messages_events),
        RESPONSES: Api("output", ("max_output_tokens",), _responses_usage, _responses_blank, _responses_events)}
