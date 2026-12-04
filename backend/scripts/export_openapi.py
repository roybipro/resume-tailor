"""Write the app's OpenAPI schema to a JSON file (no database needed).

Usage: ``uv run python scripts/export_openapi.py [output_path]``
Default output: ``../web/src/api/openapi.json``.
"""

import json
import sys
from pathlib import Path

from app.main import create_app

DEFAULT_OUT = Path(__file__).resolve().parents[2] / "web" / "src" / "api" / "openapi.json"


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
