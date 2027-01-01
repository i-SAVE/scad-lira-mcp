"""One entry point for the browser, SCAD++ plugin and stdio MCP clients."""

import argparse
import json
import os
from pathlib import Path
import sys
import time

ENTERED_MS = time.time_ns() // 1_000_000

# SCAD's launcher runs pythonw -I. Import only from this known project folder.
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from uzel.model import DEMO, live_path, read
from uzel.checks import Review, report


def main():
    parser = argparse.ArgumentParser(description="Узел · SCAD++ и ЛИРА")
    parser.add_argument("mode", choices=["web", "panel", "mcp", "check", "diagnose", "compare"], default="web", nargs="?")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--model", type=Path, help="Снимок .json, SCAD .spr, ФОРУМ .opr или архив ЛИРА .txt")
    group.add_argument("--pick", action="store_true", help="Выбрать локальный проект в диалоге")
    group.add_argument("--scad", action="store_true", help="Последний экспорт из SCAD++")
    group.add_argument("--scad-test", action="store_true", help="Отдельный тестовый снимок из SCAD++")
    group.add_argument("--incoming", type=Path, help=argparse.SUPPRESS)
    group.add_argument("--panel", action="store_true", help="MCP с временным доступом через «Узел»")
    from uzel.review_link import CLIENTS
    parser.add_argument("--client", choices=tuple(CLIENTS), help="Профиль клиента для mcp --panel")
    parser.add_argument("--closed-ms", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--reference", type=Path, help="Доверенный SPR для сравнения со снимком расширения")
    parser.add_argument("--probe-original", action="store_true",
                        help="Для diagnose дополнительно прочитать оригинал через SCAD API и сравнить с копией")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-open", action="store_true", help="Вывести локальную ссылку и ждать Ctrl+C")
    args = parser.parse_args()
    if args.panel or args.client:
        if (args.mode != "mcp" or not args.client or not args.panel or args.reference or args.port
                or args.closed_ms is not None or args.probe_original or args.no_open):
            parser.error("Ожидается mcp --panel --client ПРОФИЛЬ без пути, порта или параметров экспорта.")
        from uzel.mcp_panel import build_panel
        build_panel(args.client).run(transport="stdio")
        return 0
    if args.reference and (args.mode not in ("compare", "mcp") or args.reference.suffix.lower() != ".spr"):
        parser.error("--reference принимает SPR только в режимах compare и mcp.")
    if args.mode == "compare" and not (args.reference and (args.scad or args.scad_test or args.model)):
        parser.error("Для compare укажите снимок --scad, --scad-test или --model и путь --reference к SPR.")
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
    path = args.model or (live_path(test=args.scad_test) if args.scad or args.scad_test else DEMO)
    if args.mode == "diagnose":
        if not args.model or path.suffix.lower() not in (".spr", ".opr"):
            parser.error("Укажите проект SPR или OPR через --model или --pick.")
        from uzel.scad21 import diagnose
        info = diagnose(path, probe_original=args.probe_original)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 2 if info["diagnostic"] else 0
    review, metrics = None, None
    if args.incoming:
        if args.mode != "panel":
            raise ValueError("Ожидался файл расширения SCAD++.")
        from uzel.bridge import receive
        path, review, metrics = receive(args.incoming, closed_ms=args.closed_ms, entered_ms=ENTERED_MS)
        if os.getenv("UZEL_BRIDGE_HEADLESS") == "1":
            return 2 if review.diagnostic else 0
    if args.mode == "mcp":
        from uzel.mcp_server import build
        build(path, args.reference).run(transport="stdio")
    elif args.mode == "compare":
        from uzel.compare import compare_reference
        from uzel.mesh import Mesh
        result = compare_reference(Mesh.from_data(read(path)), args.reference)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["matches"] else 3
    elif args.mode == "check":
        review = Review(read(path))
        print(report(review))
        return 2 if review.diagnostic else 0
    else:
        from uzel.web import Panel
        with Panel(path, args.port, review=review, metrics=metrics, sidebar=args.mode == "panel") as panel:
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
