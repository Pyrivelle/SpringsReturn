"""Stateless Responses API protocol shared by API-key and subscription transports."""
from __future__ import annotations

import json
import time

from .tools import continuation, definitions
from .web_search import WebRun


def _continuation_items(output, call):
    # Stateless reasoning models need the encrypted reasoning item in this
    # same request chain. Never persist it, log it, or put it in the transcript.
    for item in output:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "reasoning" and item.get("encrypted_content"):
            yield {k: item[k] for k in ("type", "id", "summary", "encrypted_content") if k in item}
        elif item.get("type") == "web_search_call" and item.get("status") == "completed":
            yield {k: item[k] for k in ("type", "id", "status", "action") if k in item}
        elif item is call:
            yield {k: item[k] for k in ("type", "name", "call_id", "arguments")}


def generate(request, model, messages, timeout, *, usage, tools, image_data_url=None,
             reasoning_effort="", text_format=None, web: WebRun | None = None):
    inputs = [{"role": "developer" if entry["role"] == "system" else entry["role"],
               "content": entry["content"]} for entry in messages]
    if image_data_url is not None:
        if not inputs or inputs[-1]["role"] != "user" or not isinstance(inputs[-1]["content"], str):
            raise ValueError("图片需要附在当前用户消息中")
        inputs[-1]["content"] = [
            {"type": "input_text", "text": inputs[-1]["content"]},
            {"type": "input_image", "image_url": image_data_url, "detail": "high"},
        ]
    body = {"model": model, "input": inputs, "store": False, "stream": True}
    if reasoning_effort:
        body["reasoning"] = {"effort": reasoning_effort}
    if text_format is not None:
        body["text"] = {"format": text_format}
    if tools:
        body.update(tools=definitions(tools, responses=True), parallel_tool_calls=False,
                    include=["reasoning.encrypted_content"])
    if web is not None:
        inputs.insert(1 if inputs and inputs[0]["role"] == "developer" else 0,
                      {"role": "developer", "content": web.guidance})
        body.setdefault("tools", []).append({"type": "web_search"})
        body.setdefault("include", []).append("web_search_call.action.sources")
    deadline = time.monotonic() + timeout
    return _read_reply(request, body, timeout, deadline, usage, web)


def _read_reply(request, body, timeout, deadline, usage, web=None):
    from .providers import ModelRequestError

    pieces, items = [], []
    try:
        if timeout <= 0:
            raise ModelRequestError("工具回执超时", kind="timeout")
        with request("/responses", timeout, body) as response:
            received = 0
            for line in response:
                received += len(line)
                if received > 8_000_000:
                    raise ValueError
                if time.monotonic() >= deadline:
                    raise TimeoutError("Responses deadline exceeded")
                if not line.startswith(b"data:"):
                    continue
                raw = line[5:].strip()
                if not raw or raw == b"[DONE]":
                    continue
                event = json.loads(raw)
                kind = event.get("type")
                if web is not None and isinstance(kind, str) and kind.startswith("response.web_search_call."):
                    web.started = True
                if usage is not None and kind in {"response.completed", "response.incomplete", "response.failed"}:
                    result_data = event.get("response")
                    counters = result_data.get("usage") if isinstance(result_data, dict) else None
                    if counters is None:
                        counters = event.get("usage")
                    if kind == "response.completed" or counters is not None:
                        usage.record(counters)
                if kind == "response.output_text.delta":
                    pieces.append(event["delta"])
                elif kind == "response.output_item.done":
                    item = event.get("item")
                    if web is not None and isinstance(item, dict) and item.get("type") == "web_search_call":
                        web.started = True
                    items.append(item)
                elif kind == "response.completed":
                    payload = event.get("response") or {}
                    output = payload.get("output") or items
                    if web is not None:
                        web.observe(output)
                    calls = [c for c in output if isinstance(c, dict) and c.get("type") == "function_call"]
                    if calls:
                        if (not any(t["type"] == "function" for t in body.get("tools", ()))
                                or len(calls) != 1):
                            raise ValueError
                        c = calls[0]
                        cid, name, args = c["call_id"], c["name"], c["arguments"]

                        def resume(text):
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise ModelRequestError("工具回执超时", kind="timeout")
                            follow = {k: v for k, v in body.items() if k not in ("tools", "parallel_tool_calls", "include")}
                            follow["input"] = [*body["input"], *_continuation_items(output, c),
                                {"type": "function_call_output", "call_id": cid, "output": text}]
                            return _read_reply(request, follow, remaining, deadline,
                                               usage.continuation() if usage is not None else None, web)
                        return continuation(cid, name, args, resume)
                    result = "".join(pieces).strip()
                    if not result:
                        result = "".join(p.get("text", "") for i in output if i.get("type") == "message"
                                         for p in i.get("content", ()) if p.get("type") == "output_text").strip()
                    if result:
                        return web.answer(output, result) if web is not None else result
                    break
                elif kind in {"response.failed", "response.incomplete", "error"}:
                    break
    except ModelRequestError as exc:
        if exc.status in (400, 422) and "tools" in body:
            from ..observability.activity_log import log_event
            if web is not None and any(t["type"] == "web_search" for t in body["tools"]):
                if web.started:
                    raise
                # Keep existing local tools and use the same route. Never retry
                # a paid search, nor claim success when a provider declines it.
                web.issue = "unsupported"
                log_event("模型", "联网不可用", "当前模型拒绝搜索工具，保留已授权的本地工具")
                retry = {k: v for k, v in body.items() if k not in ("tools", "include")}
                retry["input"] = [
                    {"role": "developer", "content": "本轮无法联网。不要声称已搜索或编造来源，需要查证时说明限制。"}
                    if entry.get("role") == "developer" and entry.get("content") == web.guidance else entry
                    for entry in body["input"]]
                local = [t for t in body["tools"] if t["type"] == "function"]
                if local:
                    retry.update(tools=local, include=["reasoning.encrypted_content"])
                return _read_reply(request, retry, deadline-time.monotonic(), deadline, usage)
            log_event("模型", "工具未启用", "服务拒绝工具请求，本轮改为普通回复")
            plain = {k: v for k, v in body.items() if k not in ("tools", "parallel_tool_calls", "include")}
            return _read_reply(request, plain, deadline-time.monotonic(), deadline, usage)
        raise
    except TimeoutError:
        raise ModelRequestError("Responses 正文读取超时。", kind="timeout", phase="读取正文", retryable=True) from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ModelRequestError("Responses 回复读取失败。", kind="protocol", retryable=True) from None
    raise ModelRequestError("Responses 未返回完整文本回复。", kind="protocol", retryable=True)
