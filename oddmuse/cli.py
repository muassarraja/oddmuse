"""CLI entrypoint to run the Oddmuse FastAPI server with uvicorn."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .app import create_app
from .config import WikiConfig


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the Oddmuse Python wiki server.")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=3000, help="Bind port (default: 3000)")
    parser.add_argument("--data-dir", default=None, help="Wiki data directory (default: $WIKI_DATA_DIR or /tmp/oddmuse)")
    parser.add_argument("--site-name", default=None, help="Wiki site name")
    parser.add_argument("--admin-pass", default=None, help="Admin password")
    args = parser.parse_args(argv)

    cfg = WikiConfig.from_env()
    if args.data_dir:
        cfg.data_dir = Path(args.data_dir)
    if args.site_name:
        cfg.site_name = args.site_name
    if args.admin_pass:
        cfg.admin_pass = args.admin_pass

    app = create_app(cfg)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
