"""One entry point for the browser, SCAD++ plugin and stdio MCP clients."""

import argparse
import os
from pathlib import Path
import sys

# SCAD's launcher runs pythonw -I. Import only from this known project folder.
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from uzel.model import DEMO, live_path, read
from uzel.checks import Review, report


def main():
    parser = argparse.ArgumentParser(description="Узел · SCAD++ и ЛИРА")
    parser.add_argument("mode", choices=["web", "panel", "mcp", "check"], default="web", nargs="?")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--model", type=Path, help="Снимок .json, SCAD .spr или текстовый архив ЛИРА .txt")
    group.add_argument("--pick", action="store_true", help="Выбрать локальный проект в диалоге")
    group.add_argument("--scad", action="store_true", help="Последний экспорт из SCAD++")
    group.add_argument("--incoming", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-open", action="store_true", help="Вывести локальную ссылку и ждать Ctrl+C")
    args = parser.parse_args()
    if args.pick:
        if args.mode == "mcp":
            parser.error("Для MCP задайте путь через --model.")
        import tkinter as tk
        from tkinter.filedialog import askopenfilename
        root = tk.Tk()
        root.withdraw()
        filename = askopenfilename(title="Узел · Открыть доверенную схему",
                                   filetypes=[("SCAD++, ЛИРА, JSON", "*.spr *.txt *.json")])
        root.destroy()
        if not filename:
            return
        args.model = Path(filename)
    path = args.model or (live_path() if args.scad or args.incoming else DEMO)
    if args.incoming:
        temp = args.incoming.resolve()
        if args.mode != "panel" or temp.parent != path.parent.resolve() or temp.suffix.lower() != ".tmp":
            raise ValueError("Ожидался файл расширения SCAD++.")
        from uzel.model import MAX_BYTES, parse
        try:
            with temp.open("rb") as f:
                data = parse(f.read(MAX_BYTES + 1), ".json")
            if data["source"] != "SCAD++":
                raise ValueError("Недопустимый источник снимка.")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    if args.mode == "mcp":
        from uzel.mcp_server import build
        build(path).run(transport="stdio")
    elif args.mode == "check":
        print(report(Review(read(path))))
    else:
        from uzel.web import Panel
        with Panel(path, args.port) as panel:
            panel.serve(args.mode, args.no_open)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, ImportError) as error:
        if sys.stderr is None and os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(error), "Узел", 16)
        else:
            print(error, file=sys.stderr)
        sys.exit(1)
