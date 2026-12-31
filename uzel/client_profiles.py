"""Write optional, local stdio client fragments for the synthetic SCAD example only."""
import argparse
from importlib.metadata import version
import json
from pathlib import Path
import sys

from .research_demo import example
from .revision import write_json


def generate(folder):
    folder = Path(folder).resolve()
    if not folder.name.endswith(".uzel-private") or folder.exists():
        raise ValueError("Укажите новый локальный каталог с окончанием .uzel-private.")
    if version("mcp").split(".")[0] != "2":
        raise ValueError("Нужен официальный Python SDK mcp 2.x.")
    mesh = example(True)
    folder.mkdir(parents=True)
    file = folder / "demo.local.json"
    write_json(file, {"source": "SCAD++", "units": "m", "load_cases": 1,
                      "nodes": list(mesh.nodes), "elements": list(mesh.elements)})
    script = Path(__file__).resolve().parents[1] / "run.py"
    launch = dict(command=sys.executable, args=["-I", str(script), "mcp", "--model", str(file)])
    write_json(folder / "mcp-servers.local.json", {"mcpServers": {"uzel-demo": launch}})
    quote = lambda v: json.dumps(v, ensure_ascii=False)
    text = ("[mcp_servers.uzel-demo]\n"
            f"command = {quote(launch['command'])}\n"
            f"args = {quote(launch['args'])}\n"
            "startup_timeout_sec = 45\ntool_timeout_sec = 90\n")
    (folder / "codex.local.toml").write_text(text, encoding="utf-8")
    return folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Сформировать профили MCP без изменения настроек клиента")
    parser.add_argument("--out", type=Path, required=True)
    try:
        print(generate(parser.parse_args().out))
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(1, f"{exc}\n")
