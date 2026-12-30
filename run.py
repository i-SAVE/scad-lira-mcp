"""One entry point for the browser, SCAD++ plugin and stdio MCP clients."""

import argparse
import json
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
    parser.add_argument("mode", choices=["web", "panel", "mcp", "check", "diagnose"], default="web", nargs="?")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--model", type=Path, help="Снимок .json, SCAD .spr, ФОРУМ .opr или архив ЛИРА .txt")
    group.add_argument("--pick", action="store_true", help="Выбрать локальный проект в диалоге")
    group.add_argument("--scad", action="store_true", help="Последний экспорт из SCAD++")
    group.add_argument("--incoming", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--probe-original", action="store_true",
                        help="Для diagnose дополнительно прочитать оригинал через SCAD API и сравнить с копией")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-open", action="store_true", help="Вывести локальную ссылку и ждать Ctrl+C")
    args = parser.parse_args()
    if args.probe_original and args.mode != "diagnose":
        parser.error("--probe-original доступен только для diagnose.")
    if args.pick:
        if args.mode == "mcp":
            parser.error("Для MCP задайте путь через --model.")
        import tkinter as tk
        from tkinter.filedialog import askopenfilename
        root = tk.Tk()
        root.withdraw()
        filename = askopenfilename(title="Узел · Открыть доверенную схему",
                                   filetypes=[("SCAD++, ФОРУМ, ЛИРА, JSON", "*.spr *.opr *.txt *.json")])
        root.destroy()
        if not filename:
            return
        args.model = Path(filename)
    path = args.model or (live_path() if args.scad or args.incoming else DEMO)
    if args.mode == "diagnose":
        if not args.model or path.suffix.lower() not in (".spr", ".opr"):
            parser.error("Укажите проект SPR или OPR через --model или --pick.")
        from uzel.scad21 import diagnose
        info = diagnose(path, probe_original=args.probe_original)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 2 if info["diagnostic"] else 0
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
        review = Review(read(path))
        print(report(review))
        return 2 if review.diagnostic else 0
    else:
        from uzel.web import Panel
        with Panel(path, args.port) as panel:
            panel.serve(args.mode, args.no_open)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, ImportError) as error:
        if sys.stderr is None and os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(error), "Узел", 16)
        else:
            print(error, file=sys.stderr)
        sys.exit(1)
