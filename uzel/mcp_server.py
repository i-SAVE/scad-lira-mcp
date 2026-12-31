"""Official MCP Python SDK 2.x over stdio. The host chooses the file, never the model."""

from pathlib import Path
from threading import Lock
from time import perf_counter
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .bridge import matching_metrics
from .checks import Review, report
from .compare import compare_reference
from .diagnostics import describe
from .findings import INTERSECTIONS
from .handbook import lookup
from .model import read
from .whatif import preview_node_move as simulate_move, trace_support as support_path

Kind = Literal["nodes", "elements"]
Identifier = Annotated[int, Field(gt=0, description="Исходный номер узла или КЭ от 1")]
Limit = Annotated[int, Field(ge=1, le=50, description="Размер страницы, до 50 записей")]
Offset = Annotated[int, Field(ge=0, description="Смещение от начала списка")]
Coordinates = Annotated[list[Annotated[float, Field(strict=True, ge=-1e10, le=1e10)]],
                        Field(min_length=3, max_length=3, description="Координаты X, Y, Z в метрах")]
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                            open_world_hint=False)


def build(path: Path, reference: Path | None = None):
    server = MCPServer("uzel_mcp", version="0.1.0", instructions=(
        "Начните с read_model, проверьте источник и время снимка. Координаты в метрах. "
        "При status=unavailable сообщите diagnostic и остановите проверку. "
        "run_check перечитывает доступный снимок или файл. Свежий снимок создаётся только кнопкой «Узел». "
        "Перед рекомендацией вызовите get_repair_rules. Различие версий не доказывает ошибку. "
        "Не выдавайте замечания за результаты расчёта. Проект не меняется."))
    cached = None
    stamp = None
    lock = Lock()

    def current(*, require_geometry=True, refresh=False):
        nonlocal cached, stamp
        with lock:
            try:
                st = path.stat()
                version = st.st_mtime_ns, st.st_size, st.st_ino
                if stamp != version or refresh:
                    start = perf_counter()
                    data = read(path)
                    read_ms = round((perf_counter() - start) * 1000, 2)
                    next_review = Review(data)
                    next_review.read_ms = read_ms
                    end = path.stat()
                    if version != (end.st_mtime_ns, end.st_size, end.st_ino):
                        raise ToolError("Источник изменился во время проверки. Повторите запрос.")
                    cached = next_review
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

    @server.tool(annotations=READ_ONLY)
    def read_model() -> dict[str, Any]:
        """Прочитать источник, выбранный при запуске. Сводка и состояние адаптера без передачи всей сетки."""
        review = current(require_geometry=False)
        meta = review.mesh.meta
        return dict(review.summary(), read_ms=review.read_ms, check_ms=round(review.seconds*1000, 2),
                    has_reference=reference is not None, is_editor_snapshot="started_ms" in meta,
                    api_version=meta.get("api_version"), editable=False,
                    bridge_timings=matching_metrics(path, review))

    @server.tool(annotations=READ_ONLY)
    def list_elements(selected_only: bool = False, offset: Offset = 0, limit: Limit = 20) -> dict[str, Any]:
        """Страница активных КЭ со списками узлов, типами и номерами жёсткостей. Сохраняет исходные номера."""
        review = current()
        return dict(review.objects("elements", selected_only, offset, limit),
                    snapshot_started_ms=review.mesh.meta.get("started_ms"))

    @server.tool(annotations=READ_ONLY)
    def find_intersections(offset: Offset = 0, limit: Limit = 20) -> dict[str, Any]:
        """Пересечения в 3D, наложения и другие узлы внутри двухузловых осей. Проверяйте coverage.complete."""
        review = current()
        return dict(review.issues.page(offset, limit, codes=INTERSECTIONS), coverage=review.coverage,
                    notes=review.notes, scope="Только оси двухузловых КЭ. Поверхности и объёмы не проверялись.",
                    snapshot_started_ms=review.mesh.meta.get("started_ms"))

    @server.tool(annotations=READ_ONLY)
    def run_check() -> dict[str, Any]:
        """Заново прочитать источник и проверить всю схему локально. Не вызывает решатель и не управляет окном."""
        review = current(require_geometry=False, refresh=True)
        return dict(review.summary(), read_ms=review.read_ms, check_ms=round(review.seconds*1000, 2))

    @server.tool(annotations=READ_ONLY)
    def export_report(limit: Limit = 20) -> dict[str, Any]:
        """Вернуть текст отчёта с первыми замечаниями, без записи на диск. Следующие страницы через uzel_issues."""
        review = current(require_geometry=False)
        return {"text": report(review, limit=limit), "status": review.summary()["status"],
                "snapshot_started_ms": review.mesh.meta.get("started_ms")}

    @server.tool(annotations=READ_ONLY)
    def compare_scad_snapshot() -> dict[str, Any]:
        """Сверить полный снимок JScript с сохранённым SPR, заданным пользователем при запуске через --reference."""
        review = current()
        try:
            result = compare_reference(review.mesh, reference)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        except OSError as exc:
            raise ToolError("Не удалось открыть выбранный эталонный SPR.") from exc
        if current() is not review:
            raise ToolError("Снимок обновлён во время сравнения. Повторите запрос.")
        return result

    @server.tool(annotations=READ_ONLY)
    def get_repair_rules(code: Annotated[str, Field(max_length=60)] = "") -> dict[str, Any]:
        """Справочник проверок и ограничений. Без кода вернёт все правила. Данные проекта не используются."""
        try:
            return lookup(code)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(annotations=READ_ONLY)
    def trace_support(element: Identifier) -> dict[str, Any]:
        """Для КЭ 51 проследить связь через стержень КЭ 5 с пластинами 42 или 44 по общим узлам."""
        try:
            return support_path(current(), element)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(annotations=READ_ONLY)
    def preview_node_move(node: Identifier, expected_xyz_m: Coordinates,
                          proposed_xyz_m: Coordinates) -> dict[str, Any]:
        """Сравнить до и после перемещения одного узла в памяти. Проект не меняется. Не является расчётом."""
        review = current()
        try:
            preview = simulate_move(review, node, expected_xyz_m, proposed_xyz_m)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        if current() is not review:
            raise ToolError("Источник обновился. Получите заново исходные координаты узла.")
        return preview

    return server
