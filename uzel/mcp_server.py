"""Official MCP Python SDK 2.x over stdio. The host chooses the file, never the model."""

from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from .checks import Review
from .model import read

Kind = Literal["nodes", "elements"]
Identifier = Annotated[int, Field(gt=0, description="Исходный номер узла или КЭ от 1")]
Limit = Annotated[int, Field(ge=1, le=50, description="Размер страницы, до 50 записей")]
Offset = Annotated[int, Field(ge=0, description="Смещение от начала списка")]
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                            open_world_hint=False)


def page(items, offset, limit):
    end = offset + limit
    return {"items": items[offset:end], "total_count": len(items), "has_more": end < len(items),
            "next_offset": end if end < len(items) else None}


def build(path: Path):
    server = MCPServer("uzel_mcp", version="0.1.0", instructions=(
        "Контроль снимка расчётной схемы. Сначала проверьте источник. Координаты в метрах. "
        "Не выдавайте замечания за результаты расчёта. Проект не меняется."))
    cached = None
    stamp = None

    def current():
        nonlocal cached, stamp
        try:
            st = path.stat()
        except OSError as exc:
            raise ValueError("Нет снимка. Нажмите кнопку «Узел» в SCAD++ или проверьте --model.") from exc
        version = st.st_mtime_ns, st.st_size, st.st_ino
        if stamp != version:
            cached = Review(read(path))
            stamp = version
        return cached

    @server.tool(annotations=READ_ONLY)
    def uzel_summary() -> dict[str, Any]:
        """Источник, число узлов, КЭ, связей, загружений и замечаний снимка."""
        return current().summary()

    @server.tool(annotations=READ_ONLY)
    def uzel_objects(kind: Kind, selected_only: bool = False, offset: Offset = 0, limit: Limit = 20) -> dict[str, Any]:
        """Список узлов или КЭ. selected_only ограничивает выдачу выделением в SCAD++."""
        review = current()
        rows = review.data[kind]
        if selected_only:
            ids = set(review.data["selection"][kind])
            rows = [r for r in rows if r["id"] in ids]
        return page(rows, offset, limit)

    @server.tool(annotations=READ_ONLY)
    def uzel_inspect(kind: Kind, number: Identifier) -> dict[str, Any]:
        """Узел с первыми 100 смежными КЭ или элемент с координатами и длиной по двум узлам."""
        return current().detail(kind, number)

    @server.tool(annotations=READ_ONLY)
    def uzel_issues(offset: Offset = 0, limit: Limit = 20) -> dict[str, Any]:
        """Замечания и следующие шаги для инженера. До 5000 записей, полные счётчики в summary."""
        review = current()
        return dict(page(review.issues, offset, limit), detected=review.counts.total(), notes=review.notes)

    return server
