"""Exercise the installed stdio server with the opt-in local test profile."""
import argparse
import asyncio
import os
from pathlib import Path
import sys

import mcp


async def inspect(client, group=None, propose=False):
    """Use only the public tool contract, never panel internals or editor credentials."""
    async def call(tool, **args):
        result = await client.call_tool(tool, args)
        if result.is_error:
            message = result.content[0].text
            if "MCP_DISCONNECTED" in message:
                raise ValueError("В «Узле» нажмите MCP, выберите «Локальный тест» и разрешите доступ.")
            raise ValueError(message)
        return result.structured_content

    summary = await call("read_model")
    if summary["status"] == "unavailable":
        raise ValueError("Проверка недоступна. Откройте свежий снимок в «Узле».")
    checked = await call("run_check")
    print(f"Узлов {checked['nodes']}, КЭ {checked['elements']}, замечаний {checked['issue_count']}.")
    if not checked["coverage"]["complete"]:
        print("Проверка геометрии частичная.")
    if checked["group_count"] is None:
        print("В снимке нет данных о группах. Выберите пример «Перекрытие» или снимок SCAD++.")
        return
    gaps = await call("find_group_gaps", limit=50)
    candidates = [row["group"] for row in gaps["items"]]
    if group is None:
        if not candidates:
            print("Возможных пропусков по правилу разбиения пластин не найдено.")
            return
        if len(candidates) != 1 or gaps["group_limit_reached"]:
            print("Возможные пропуски в группах", ", ".join(map(str, candidates)))
            print("Уточните одну группу через --group НОМЕР.")
            return
        group, = candidates
    row = await call("inspect_group", group=group)
    card = row["candidate"]
    print(f"Группа № {group}. Активных КЭ {row['active']}, неактивных ссылок {row['inactive']}.")
    if not card:
        print("Нет нового предложения для этой группы.")
        return
    rules = await call("get_repair_rules", code=card["rule"])
    if rules["auto_apply"] or card["remove"] or not card["requires_engineer"]:
        raise ValueError("Неподдерживаемая операция.")
    print(f"Предложение {card['active_before']} → {card['active_after']} активных КЭ.")
    print("Добавить", ", ".join(map(str, card["add"])))
    print(card["condition"])
    if propose:
        sent = await call("propose_group_edit", group=group, candidate_id=card["candidate_id"])
        state = await call("get_proposal_status", proposal_id=sent["proposal_id"])
        if state["status"] == "awaiting_engineer":
            print("Карточка ждёт решения в «Узле». Модель не изменена.")
        else:
            print("Статус карточки", state["status"])
        return state


async def main():
    parser = argparse.ArgumentParser(description="Проверить передачу из локального клиента MCP в «Узел»")
    parser.add_argument("--group", type=int, help="Сверить конкретную группу КЭ")
    parser.add_argument("--propose", action="store_true", help="Передать одно предложение в «Узел»")
    args = parser.parse_args()
    script = Path(__file__).resolve().parents[1] / "run.py"
    launch = mcp.StdioServerParameters(
        command=sys.executable, args=["-I", str(script), "mcp", "--panel", "--client", "local"],
        env={"LOCALAPPDATA": os.environ["LOCALAPPDATA"]} if "LOCALAPPDATA" in os.environ else {})
    async with mcp.Client(launch, read_timeout_seconds=90) as client:
        try:
            await inspect(client, args.group, args.propose)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
