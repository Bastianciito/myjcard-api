import json
import sys
from pathlib import Path

from app.main import build_api


def render_openapi() -> str:
    schema = build_api().openapi()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def export_openapi(target: Path) -> None:
    target.write_text(render_openapi(), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    export_openapi(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("openapi.json"))
