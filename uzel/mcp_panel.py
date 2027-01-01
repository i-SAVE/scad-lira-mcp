"""An opt-in stdio MCP server for the current review in the Uzel sidebar."""

from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .handbook import lookup
from .mcp_server import READ_ONLY
from .review_link import BAD, CLIENTS, OPERATIONS, request

Group = Annotated[int, Field(strict=True, ge=1, le=100_000, description="Номер группы КЭ")]
Element = Annotated[int, Field(strict=True, ge=1, le=3_000_000)]
Elements = Annotated[list[Element], Field(max_length=50, description="До 50 разных номеров КЭ для сверки")]
Offset = Annotated[int, Field(strict=True, ge=0, le=3_000_000)]
Limit = Annotated[int, Field(strict=True, ge=1, le=50)]
Identifier = Annotated[str, Field(strict=True, pattern="^[a-f0-9]{32}$")]
PROPOSAL = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True,
                           open_world_hint=False)


class PanelServer(MCPServer):
    """Reject extra keys explicitly before the SDK has a chance to drop them."""

    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            tool.input_schema["additionalProperties"] = False
        return tools

    async def call_tool(self, name, arguments, context=None):
        allowed = {"code"} if name == "get_repair_rules" else OPERATIONS.get(name)
        if allowed is None or not isinstance(arguments, dict) or set(arguments) - allowed:
            raise ToolError(BAD)
        return await super().call_tool(name, arguments, context)


def build_panel(client: str):
    if client not in CLIENTS:
        raise ValueError("Неизвестный профиль MCP.")
    server = PanelServer("uzel_scad", version="0.1.0", log_level="WARNING", instructions=(
        "Работайте только с разрешённым снимком в «Узле». Начните с read_model, затем run_check. "
        "При MCP_DISCONNECTED, STALE_REVIEW или status=unavailable остановитесь. "
        "Обновление снимка выполняет инженер кнопкой «Узел» в SCAD++. "
        "Отделяйте замечания uzel_issues от возможных пропусков в группах find_group_gaps. "
        "Проверьте inspect_group и get_repair_rules. Пропуск в группе — гипотеза, требующая проверки "
        "её назначения. По просьбе пользователя передайте candidate_id в propose_group_edit один раз, "
        "сообщите о необходимости подтверждения в «Узле». Не пытайтесь применять правки другими средствами. "
        "Уточняйте результат через get_proposal_status. Только verified означает проверенную копию. "
        "Решатель не запускается. Не запрашивайте пути к файлам, пароли и коды подтверждения."))

    def invoke(operation, **arguments):
        try:
            return request(client, operation, **arguments)
        except ValueError as exc:
            raise ToolError(str(exc)) from None

    @server.tool(annotations=READ_ONLY)
    def read_model() -> dict[str, Any]:
        """Сводка разрешённой схемы SCAD++ и границы проверки. Без доступа возвращает MCP_DISCONNECTED."""
        return invoke("read_model")

    @server.tool(annotations=READ_ONLY)
    def run_check() -> dict[str, Any]:
        """Повторно проверить геометрию и состав групп текущего снимка. Не обновляет снимок из редактора."""
        return invoke("run_check")

    @server.tool(annotations=READ_ONLY)
    def uzel_issues(offset: Offset = 0, limit: Limit = 20) -> dict[str, Any]:
        """Страница замечаний по узлам и КЭ с кодами правил. Проверьте полноту в coverage."""
        return invoke("uzel_issues", offset=offset, limit=limit)

    @server.tool(annotations=READ_ONLY)
    def find_intersections(offset: Offset = 0, limit: Limit = 20) -> dict[str, Any]:
        """Пересечения осей двухузловых КЭ. Поверхности и объёмы не проверяются. Учитывайте поле coverage."""
        return invoke("find_intersections", offset=offset, limit=limit)

    @server.tool(annotations=READ_ONLY)
    def find_group_gaps(offset: Offset = 0, limit: Limit = 20) -> dict[str, Any]:
        """Кандидаты на перенос назначений при разбиении пластин. До 32 групп, назначение сверяет инженер."""
        return invoke("find_group_gaps", offset=offset, limit=limit)

    @server.tool(annotations=READ_ONLY)
    def inspect_group(group: Group, elements: Elements | None = None) -> dict[str, Any]:
        """Сверить состав группы и указанные КЭ. Возвращает допустимый diff с candidate_id, если он найден."""
        return invoke("inspect_group", group=group, elements=elements or [])

    @server.tool(annotations=READ_ONLY)
    def get_repair_rules(code: Annotated[str, Field(max_length=60)] = "") -> dict[str, Any]:
        """Локальный справочник без данных проекта. Для групп используйте assignment_transfer."""
        try:
            return lookup(code)
        except ValueError as exc:
            raise ToolError(str(exc)) from None

    @server.tool(annotations=PROPOSAL)
    def propose_group_edit(group: Group, candidate_id: Identifier) -> dict[str, Any]:
        """Отправить проверенный diff в «Узел» для решения инженера. Повтор безопасен. Файл не меняется."""
        return invoke("propose_group_edit", group=group, candidate_id=candidate_id)

    @server.tool(annotations=READ_ONLY)
    def get_proposal_status(proposal_id: Identifier) -> dict[str, Any]:
        """Узнать статус карточки в текущем сеансе. list_only означает сохранение только списка КЭ."""
        return invoke("get_proposal_status", proposal_id=proposal_id)

    return server
