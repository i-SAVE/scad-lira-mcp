"""Static guidance for the local assistant, model prompts and read-only MCP clients."""
import json
from pathlib import Path

from .findings import RULES

_POLICY = (
    "Сначала укажи наблюдение и границы проверки, затем гипотезу, проверку и безопасный вариант действий. "
    "Не выдавай различие версий за подтверждённую ошибку или успешный расчёт. "
    "Не применяй правки самостоятельно. Для записи нужны карточка до и после, разрешение инженера, "
    "резервная копия исходника до первой записи и повторная проверка записей, знаков и равнодействующих. "
    "Если какие-то данные недоступны, укажи это явно."
)
_GENERAL = [
    dict(code=code, title=title, when="Сработало правило проверки снимка.",
         check="Сверить номера объектов, их типы и назначение по исходному проекту.",
         action=action, verify="Повторить проверку и оценить затронутые связи и нагрузки.",
         scope="single_snapshot", auto_apply=False)
    for code, (title, action) in RULES.items()
]
_PAIR = json.loads(Path(__file__).with_name("repair_rules.json").read_text(encoding="utf-8"))
HANDBOOK = {item["code"]: item for item in _GENERAL + _PAIR}
if len(HANDBOOK) != len(_GENERAL) + len(_PAIR) or any(row["auto_apply"] is not False for row in HANDBOOK.values()):
    raise ValueError("Invalid rule catalog")


def lookup(code=""):
    """Never use a supplied code as a filename or load project-specific overrides."""
    if code and code not in HANDBOOK:
        raise ValueError("Неизвестный код. Для перечня вызовите get_repair_rules без аргументов.")
    rules = [HANDBOOK[code]] if code else list(HANDBOOK.values())
    return {"policy": _POLICY, "rules": rules, "count": len(rules), "auto_apply": False}


def system_guidance(codes=()):
    # Only the bundled generalizations are shared. Local annotations and examples stay on disk.
    lines = [_POLICY]
    lines.extend(f"{row['title']}. {row['when']} {row['action']}" for row in _PAIR)
    lines.extend(f"{row['title']}. {row['action']}" for row in _GENERAL if row["code"] in codes)
    return "\n".join(lines)


def local_rules(text):
    if not any(w in text for w in ("справочник", "правило ", "правила правок")):
        return None
    for code, rule in HANDBOOK.items():
        if code in text:
            return "\n".join(rule[k] for k in ("title", "when", "check", "action", "verify"))
    return "Например, «правило spring_parameters».\n" + "\n".join(
        f"{r['code']} — {r['title']}" for r in HANDBOOK.values())
