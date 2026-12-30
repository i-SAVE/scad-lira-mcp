"""Official MCP Python SDK 2.x over stdio. The host chooses the file, never the model."""

from pathlib import Path
from threading import Lock
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .checks import Review
from .diagnostics import describe
from .model import read

Kind = Literal["nodes", "elements"]
Identifier = Annotated[int, Field(gt=0, description="Исходный номер узла или КЭ от 1")]
Limit = Annotated[int, Field(ge=1, le=50, description="Размер страницы, до 50 записей")]
Offset = Annotated[int, Field(ge=0, description="Смещение от начала списка")]
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                            open_world_hint=False)


def build(path: Path):
    server = MCPServer("uzel_mcp", version="0.1.0", instructions=(
        "Контроль снимка расчётной схемы. Сначала проверьте источник. Координаты в метрах. "
        "При status=unavailable сообщите diagnostic и остановите проверку. "
        "Не выдавайте замечания за результаты расчёта. Проект не меняется."))
    cached = None
    stamp = None
    lock = Lock()

    def current(*, require_geometry=True):
        nonlocal cached, stamp
        with lock:
            try:
                st = path.stat()
                version = st.st_mtime_ns, st.st_size, st.st_ino
                if stamp != version:
                    cached = Review(read(path))
                    stamp = version
            except OSError as exc:
                raise ToolError("Нет снимка. Нажмите кнопку «Узел» в SCAD++ или проверьте --model.") from exc
            except ValueError as exc:
                raise ToolError(str(exc)) from exc
            if require_geometry and cached.diagnostic:
                raise ToolError(describe(cached.diagnostic))
            return cached

    @server.tool(annotations=READ_ONLY)
    def uzel_summary() -> dict[str, Any]:
        """Источник, число узлов, КЭ, связей, загружений и замечаний снимка."""
        return current(require_geometry=False).summary()

    @server.tool(annotations=READ_ONLY)
    def uzel_objects(kind: Kind, selected_only: bool = False, offset: Offset = 0, limit: Limit = 20) -> dict[str, Any]:
        """Список узлов или КЭ. selected_only ограничивает выдачу выделением в SCAD++."""
        return current().objects(kind, selected_only, offset, limit)

    @server.tool(annotations=READ_ONLY)
    def uzel_inspect(kind: Kind, number: Identifier) -> dict[str, Any]:
        """Узел с первыми 100 смежными КЭ или элемент с координатами и длиной по двум узлам."""
        try:
            return current().detail(kind, number)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(annotations=READ_ONLY)
    def uzel_issues(offset: Offset = 0, limit: Limit = 20) -> dict[str, Any]:
        """Замечания и следующие шаги для инженера. Полные счётчики в summary."""
        review = current()
        return dict(review.issues.page(offset, limit), notes=review.notes)

    return server
