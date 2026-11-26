import hashlib
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Literal

from pleiad.contracts import JsonObject, JsonValue
from pleiad.messages.results import OperationResultReference, ToolResultReference
from pleiad.tools.contracts import ToolResult
from pydantic import TypeAdapter, ValidationError

JSON_VALUE: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)
type DisplayFormat = Literal["text", "markdown", "code"]
type ObservationFormatter = Callable[[JsonObject], tuple[str, DisplayFormat] | None]

FIELD_LABELS: dict[str, str] = {
    "name": "名称",
    "description": "说明",
    "title": "标题",
    "path": "文件",
    "url": "链接",
    "content": "内容",
    "text": "正文",
    "summary": "摘要",
    "items": "内容",
    "results": "结果",
    "sources": "来源",
    "status": "状态",
    "reason": "原因",
    "message": "说明",
    "size": "文件大小 / 字节",
    "bytes_written": "已写入字节数",
    "count": "数量",
    "total": "总数",
    "query": "查询内容",
    "stdout": "输出",
    "stderr": "错误输出",
    "exit_code": "退出码",
    "error_message": "失败原因",
    "warning": "提醒",
    "warnings": "提醒",
    "line_start": "起始行",
    "line_end": "结束行",
    "purpose": "用途",
    "instructions": "工作要求",
    "objective": "任务要求",
    "result": "结果",
    "body": "消息正文",
    "state": "处理状态",
    "execution": "任务",
    "inputs": "收到的内容",
    "messages": "相关消息",
    "responsibilities": "处理情况",
    "objective_preview": "任务要求节选",
    "body_preview": "消息正文节选",
    "required": "需要完成",
}

PRODUCT_RECORD_FIELDS: dict[str, tuple[str, ...]] = {
    "space": ("name", "purpose", "instructions"),
    "execution": ("objective", "objective_preview", "status", "reason", "result"),
    "message": ("body", "body_preview"),
    "disposition": ("state", "required"),
}

PRODUCT_STATUS_LABELS: dict[str, str] = {
    "queued": "排队中",
    "running": "进行中",
    "waiting_input": "等待补充",
    "waiting_approval": "等待批准",
    "waiting_children": "等待子任务",
    "blocked": "受阻",
    "paused": "已暂停",
    "cancelling": "正在取消",
    "cancelled": "已取消",
    "succeeded": "已完成",
    "failed": "执行失败",
    "owned": "由当前任务处理",
    "handled": "已处理",
    "returned": "已转交",
    "resource_unavailable": "资源不可用",
    "unhandled_failure": "执行失败",
    "recovery_unknown": "结果待核实",
}

WORK_OVERVIEW_FIELDS = frozenset(
    {
        "execution",
        "inputs",
        "messages",
        "next_cursor",
        "responsibilities",
        "tool_results",
        "total_inputs",
        "total_messages",
        "total_responsibilities",
    }
)


def readable_fields(value: JsonValue) -> str:
    """Render business data without discarding unknown fields or identifiers."""
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            if item is None:
                continue
            content = readable_fields(item)
            if content:
                lines.append(f"{FIELD_LABELS.get(key, key.replace('_', ' '))}\n{content}")
        return "\n\n".join(lines)
    if isinstance(value, list):
        return "\n\n".join(f"• {content}" for item in value if (content := readable_fields(item)))
    if isinstance(value, bool):
        return "是" if value else "否"
    if value is None:
        return ""
    return str(value)


def display_product_record(record: JsonObject, kind: str) -> JsonObject:
    """Select user-facing fields from a known product record or bounded preview."""
    visible: JsonObject = {}
    for key in PRODUCT_RECORD_FIELDS[kind]:
        item = record.get(key)
        if isinstance(item, str):
            visible[key] = PRODUCT_STATUS_LABELS.get(item, item) if key in {"status", "state", "reason"} else item
        elif isinstance(item, bool):
            visible[key] = item
    return visible


def display_product_source(value: JsonObject, reference: str) -> str:
    """Render known product source records without guessing incomplete JSON."""
    content = value["content"]
    if not isinstance(content, str):
        raise ValueError("The product source has no text content")
    kind = reference.split(":", 2)[1]
    if kind not in PRODUCT_RECORD_FIELDS:
        return content
    if value.get("truncated") is True or value.get("start_char") != 0:
        return "资料记录不完整。"
    try:
        record = JSON_VALUE.validate_json(content)
    except ValidationError as error:
        raise ValueError("The stored product source is not a JSON record") from error
    if not isinstance(record, dict):
        raise ValueError("The stored product source is not an object")
    return readable_fields(display_product_record(record, kind))


def display_work_overview(value: JsonObject) -> str:
    """Project the owned query_work overview without exposing reference hints."""
    execution = value["execution"]
    if not isinstance(execution, dict):
        raise ValueError("The work overview has no execution record")
    visible: JsonObject = {"execution": display_product_record(execution, "execution")}
    for key, kind in (("messages", "message"), ("responsibilities", "disposition")):
        records = value[key]
        if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
            raise ValueError(f"The work overview has invalid {key}")
        visible[key] = [display_product_record(record, kind) for record in records if isinstance(record, dict)]
    inputs = value["inputs"]
    if not isinstance(inputs, list):
        raise ValueError("The work overview has invalid inputs")
    contents: list[JsonValue] = []
    for item in inputs:
        if not isinstance(item, dict):
            raise ValueError("The work overview has an invalid input")
        content = item.get("content")
        if isinstance(content, str):
            contents.append(content)
        elif isinstance(content, dict) and isinstance(content.get("reference"), str):
            contents.append("输入正文未包含在本次结果中。")
        else:
            raise ValueError("The work overview input has no content")
    visible["inputs"] = contents
    for key, label in (
        ("total_inputs", "收到的内容总数"),
        ("total_messages", "相关消息总数"),
        ("total_responsibilities", "处理记录总数"),
    ):
        visible[label] = value[key]
    results = value["tool_results"]
    if not isinstance(results, list):
        raise ValueError("The work overview has invalid tool results")
    visible["本次读取的工具结果数"] = len(results)
    content = readable_fields(visible)
    return content + ("\n\n还有更多记录。" if value["next_cursor"] is not None else "")


def display_result_page(value: JsonObject, reference: JsonObject) -> tuple[str, DisplayFormat]:
    """Unwrap complete SDK result pages and retain incomplete-read facts."""
    parsed = (
        OperationResultReference.model_validate(reference)
        if "operation_id" in reference
        else ToolResultReference.model_validate(reference)
    )
    content, start, end = value["content"], value["start_char"], value["next_start_char"]
    if (
        not isinstance(content, str)
        or not isinstance(start, int)
        or isinstance(start, bool)
        or not isinstance(end, int)
        or isinstance(end, bool)
        or not 0 <= start <= end <= parsed.total_chars
        or end - start != len(content)
        or value["truncated"] is not (end < parsed.total_chars)
    ):
        raise ValueError("The stored SDK result page is inconsistent")
    if start != 0 or value["truncated"]:
        return "结果记录不完整。" + ("\n\n内容已截断。" if value["truncated"] else ""), "text"
    if hashlib.sha256(content.encode("utf-8")).hexdigest() != parsed.sha256:
        raise ValueError("The stored SDK result page does not match its digest")
    if isinstance(parsed, OperationResultReference):
        ToolResult.model_validate_json(content)
    return display_tool_observation(content)


def unwrap_tool_envelope(value: JsonObject) -> tuple[JsonObject | None, tuple[str, DisplayFormat] | None]:
    """Unwrap a standard SDK tool envelope into either its output object or a formatted failure."""
    if not isinstance(value["ok"], bool):
        raise ValueError("The stored tool result has an invalid success flag")
    if not value["ok"]:
        error = value.get("error_message")
        if not isinstance(error, str) or not error:
            raise ValueError("The failed tool result has no error description")
        output = value.get("output")
        if output is not None and not isinstance(output, dict):
            raise ValueError("The failed tool result has an invalid partial output")
        details = readable_fields(output)
        return None, (f"操作未完成\n\n{error}" + (f"\n\n{details}" if details else ""), "text")
    output = value.get("output")
    if not isinstance(output, dict):
        raise ValueError("The successful tool result has no object output")
    return output, None


def format_work_overview(value: JsonObject) -> tuple[str, DisplayFormat] | None:
    """Format query_work overview dictionaries when all overview keys are present."""
    execution = value.get("execution")
    if value.keys() == WORK_OVERVIEW_FIELDS and isinstance(execution, dict) and "execution_id" in execution:
        return display_work_overview(value), "text"
    return None


def format_started_operation(value: JsonObject) -> tuple[str, DisplayFormat] | None:
    """Format background operation admission acknowledgements."""
    if value.get("status") == "started" and isinstance(value.get("operation_id"), str):
        return "操作已启动", "text"
    return None


def format_command_result(value: JsonObject) -> tuple[str, DisplayFormat] | None:
    """Format sandbox command outputs including stdout, stderr, and exit flags."""
    if "stdout" not in value and "stderr" not in value:
        return None
    stdout, stderr, exit_code = value.get("stdout"), value.get("stderr"), value.get("exit_code")
    if (
        not isinstance(stdout, str)
        or not isinstance(stderr, str)
        or not isinstance(exit_code, int)
        or isinstance(exit_code, bool)
    ):
        raise ValueError("The stored command result is incomplete")
    parts = [f"命令已结束。退出码 {exit_code}。"]
    if stdout:
        parts.append(f"输出\n{stdout}")
    if stderr:
        parts.append(f"错误输出\n{stderr}")
    if value.get("timed_out") is True:
        parts.append("命令执行超时。")
    if value.get("output_truncated") is True:
        parts.append("输出已截断。")
    if value.get("decoding_loss") is True:
        parts.append("输出包含无法识别的字符。")
    return "\n\n".join(parts), "code"


def format_write_file_result(value: JsonObject) -> tuple[str, DisplayFormat] | None:
    """Format write_file summaries while omitting raw SHA-256 digests."""
    if {"path", "bytes_written", "sha256"} <= value.keys():
        return readable_fields({key: item for key, item in value.items() if key != "sha256"}), "text"
    return None


def format_content_result(value: JsonObject) -> tuple[str, DisplayFormat] | None:
    """Format text, markdown, file-read, product-source, and SDK result pages."""
    content = value.get("content")
    if not isinstance(content, str):
        return None
    omitted = {"content"}
    reference = value.get("reference")
    if (
        isinstance(reference, dict)
        and reference.keys() in (OperationResultReference.model_fields.keys(), ToolResultReference.model_fields.keys())
        and value.keys() == {"reference", "content", "start_char", "next_start_char", "truncated"}
    ):
        return display_result_page(value, reference)
    source_reference = reference.get("reference") if isinstance(reference, dict) else None
    source_page = (
        isinstance(source_reference, str)
        and source_reference.startswith("weave:")
        and {"start_char", "next_start_char", "total_chars", "truncated"} <= value.keys()
    )
    file_content = {"path", "line_start", "line_end", "sha256", "truncated"} <= value.keys()
    if source_page:
        omitted.update({"reference", "start_char", "next_start_char", "total_chars", "truncated"})
        if not isinstance(source_reference, str):
            raise ValueError("The product source has no reference")
        content = display_product_source(value, source_reference)
    if file_content:
        omitted.update({"sha256", "truncated"})
    details = readable_fields({key: item for key, item in value.items() if key not in omitted})
    if details:
        content = f"{details}\n\n{content}"
    if (source_page or file_content) and value.get("truncated") is True:
        content += "\n\n内容已截断。"
    path = value.get("path")
    if isinstance(path, str) and PurePosixPath(path).suffix.lower() not in {".md", ".markdown"}:
        return content, "text"
    return content, "markdown"


OBSERVATION_FORMATTERS: tuple[ObservationFormatter, ...] = (
    format_work_overview,
    format_started_operation,
    format_command_result,
    format_write_file_result,
    format_content_result,
)


def display_tool_observation(text: str) -> tuple[str, DisplayFormat]:
    """Extract readable tool content before paging while retaining error facts."""
    try:
        value = JSON_VALUE.validate_json(text)
    except ValidationError:
        return text, "text"
    if isinstance(value, dict) and "ok" in value:
        unwrapped, failed = unwrap_tool_envelope(value)
        if failed is not None:
            return failed
        if unwrapped is None:
            raise ValueError("The successful tool result has no object output")
        value = unwrapped
    if isinstance(value, dict):
        for formatter in OBSERVATION_FORMATTERS:
            formatted = formatter(value)
            if formatted is not None:
                return formatted
    content = readable_fields(value)
    return (content if content else "此操作未返回可展示的正文。"), "text"
