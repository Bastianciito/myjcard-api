import json
import sys
from pathlib import Path

from app.main import build_api


def export_openapi(target: Path) -> None:
    schema = build_api().openapi()
    target.write_text(json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    export_openapi(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("openapi.json"))
