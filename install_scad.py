"""Install the SCAD++ toolbar button. Run under the account that will use SCAD++."""

import argparse
import os
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parent


def icon():
    # 24x24 BGRA Windows icon. White triangular truss on cobalt.
    pixels = bytearray()
    for y in range(23, -1, -1):
        for x in range(24):
            joint = any((x - a)**2 + (y - b)**2 <= 5 for a, b in ((4, 17), (12, 5), (20, 17)))
            brace = (5 <= y <= 17 and abs(abs(x - 12) * 1.5 - (y - 5)) <= 1.45)
            line = (4 <= x <= 20 and y in (16, 17))
            pixels.extend((255, 255, 255, 255) if joint or brace or line else (225, 85, 37, 255))
    dib = struct.pack("<IiiHHIIiiII", 40, 24, 48, 1, 32, 0, len(pixels), 0, 0, 0, 0)
    body = dib + pixels + bytes(24 * 4)
    return struct.pack("<HHHBBBBHHII", 0, 1, 1, 24, 24, 0, 0, 1, 32, len(body), 22) + body


def install(plugins, local, pythonw):
    if not plugins.is_dir() or not pythonw.is_file():
        raise ValueError("Не найден каталог расширений SCAD++ или pythonw.exe.")
    folder = plugins / "UzelFEM"
    if folder.exists() and not (folder / ".uzel-plugin").is_file():
        raise ValueError("Каталог UzelFEM уже занят. Чужие файлы не изменены.")
    if not (ROOT / "run.py").is_file():
        raise ValueError("Распакуйте проект целиком.")
    folder.mkdir(exist_ok=True)
    (folder / ".uzel-plugin").write_text("scad-lira-mcp\n", encoding="ascii")
    (folder / "1049").mkdir(exist_ok=True)
    # SCAD 21.1 uses the Windows ANSI code page, including UTF-8 on some systems.
    codepage = "mbcs" if os.name == "nt" else "cp1251"
    label = "Узел | Помощник SCAD и ЛИРА"
    try:
        if label.encode(codepage).decode(codepage) != label:
            label = "Uzel | SCAD + LIRA MCP"
    except UnicodeError:
        label = "Uzel | SCAD + LIRA MCP"
    (folder / "1049" / "Plugin.cfg").write_text(f"[Plugin]\nName={label}\n", encoding=codepage)
    (folder / "Uzel.ico").write_bytes(icon())
    for name in ("Plugin.cfg", "Plugin.js"):
        (folder / name).write_text((ROOT / "scad" / name).read_text(encoding="ascii"), encoding="ascii")
    local.mkdir(parents=True, exist_ok=True)
    (local / "launcher.txt").write_text(f"{pythonw}\n{ROOT / 'run.py'}\n", encoding="utf-16")
    return folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Установка кнопки «Узел» в SCAD++")
    parser.add_argument("--test-next", action="store_true", help="Следующий успешный экспорт в отдельную папку")
    args = parser.parse_args()
    if os.name != "nt":
        sys.exit("Установщик кнопки требует Windows.")
    try:
        local = Path(os.environ["LOCALAPPDATA"]) / "UzelFEM"
        path = install(Path(os.environ["ProgramData"]) / "SCAD Soft/Plugins/PreProcessor",
                       local, Path(sys.executable).with_name("pythonw.exe"))
        if args.test_next:
            (local / "bridge-test").mkdir(exist_ok=True)
            (local / "bridge-test.once").write_text("uzel.scad.v2\n", encoding="ascii")
            print("Следующий успешный снимок будет сохранён в", local / "bridge-test")
    except (OSError, ValueError) as error:
        sys.exit(f"Не удалось установить расширение. {error}")
    print(f"Установлено в {path}\nВ SCAD++ откройте Вид → Панели инструментов → Расширения → Обновить.")
