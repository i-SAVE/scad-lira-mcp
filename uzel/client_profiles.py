"""Write optional local stdio profiles, without changing client settings."""
import argparse
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys

from .research_demo import example
from .revision import write_json


def _destination(folder):
    folder = Path(folder).resolve()
    if not folder.name.endswith(".uzel-private") or folder.exists():
        raise ValueError("Укажите новый локальный каталог с окончанием .uzel-private.")
    if version("mcp").split(".")[0] != "2":
        raise ValueError("Нужен официальный Python SDK mcp 2.x.")
    folder.mkdir(parents=True)
    return folder


def _toml(folder, name, launch):
    def quote(value):
        return json.dumps(value, ensure_ascii=False)

    text = (f"[mcp_servers.{name}]\n"
            f"command = {quote(launch['command'])}\n"
            f"args = {quote(launch['args'])}\n"
            "startup_timeout_sec = 45\ntool_timeout_sec = 90\n")
    for key, value in launch.get("env", {}).items():
        text += f"env.{key} = {quote(value)}\n"
    (folder / "codex.local.toml").write_text(text, encoding="utf-8")


def generate_link(folder):
    """Client selection routes an explicit panel grant. No model path or token is embedded."""
    from .review_link import CLIENTS
    folder = _destination(folder)
    script = Path(__file__).resolve().parents[1] / "run.py"
    for client in CLIENTS:
        launch = dict(command=sys.executable, args=["-I", str(script), "mcp", "--panel", "--client", client])
        if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            launch["env"] = {"LOCALAPPDATA": os.environ["LOCALAPPDATA"]}
        write_json(folder / f"{client}.local.json", {"mcpServers": {"uzel-scad": launch}})
        if client == "chatgpt":
            _toml(folder, "uzel-scad", launch)
    return folder


def generate(folder):
    folder = _destination(folder)
    mesh = example(True)
    file = folder / "demo.local.json"
    write_json(file, {"source": "SCAD++", "units": "m", "load_cases": 1,
                      "nodes": list(mesh.nodes), "elements": list(mesh.elements)})
    script = Path(__file__).resolve().parents[1] / "run.py"
    launch = dict(command=sys.executable, args=["-I", str(script), "mcp", "--model", str(file)])
    write_json(folder / "mcp-servers.local.json", {"mcpServers": {"uzel-demo": launch}})
    _toml(folder, "uzel-demo", launch)
    return folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Сформировать профили MCP без изменения настроек клиента")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--panel", action="store_true", help="Создать профили с разрешением через «Узел»")
    args = parser.parse_args()
    try:
        print(generate_link(args.out) if args.panel else generate(args.out))
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(1, f"{exc}\n")
