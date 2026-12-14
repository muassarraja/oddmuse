#!/usr/bin/env python3
"""Uvicorn entrypoint for the Oddmuse Python wiki server."""

from __future__ import annotations

import os

import uvicorn

from oddmuse.app import create_app


app = create_app()


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "3000"))
    uvicorn.run(app, host=host, port=port, proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
