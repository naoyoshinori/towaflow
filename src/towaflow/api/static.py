"""Swappable Web UI static serving with strict path containment, SPA fallback, and headless mode."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse

from .errors import error_response


def mount_web_ui(app: FastAPI, *, enabled: bool = True, directory: Path | None = None) -> None:
    """Mount last: serves the bundled or custom Web UI under `/`, or runs headless when ``enabled`` is False."""
    if not enabled:
        return
    root = directory.resolve() if directory is not None else (Path(__file__).resolve().parent.parent / "web").resolve()
    index_html = root / "index.html"

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def serve_web_ui(full_path: str, request: Request):
        _ = request
        if full_path == "api" or full_path.startswith("api/"):
            return error_response(404, "not_found", "Not Found")
        if "\x00" in full_path:
            return error_response(404, "not_found", "Not Found")
        try:
            rel_parts = Path(full_path).parts
        except ValueError:
            return error_response(404, "not_found", "Not Found")
        if ".." in rel_parts:
            return error_response(404, "not_found", "Not Found")
        if full_path:
            try:
                candidate = (root / full_path).resolve()
                if not candidate.is_relative_to(root):
                    return error_response(404, "not_found", "Not Found")
                is_file = candidate.is_file()
            except (OSError, ValueError):
                return error_response(404, "not_found", "Not Found")
            if is_file:
                return FileResponse(candidate, headers={"Cache-Control": "no-cache"})
            # Missing asset file with an explicit extension (other than .html) is a real 404;
            # HTML routes fall back to SPA index.
            if "." in candidate.name and not candidate.name.endswith(".html"):
                return error_response(404, "not_found", "Not Found")
        if index_html.is_file():
            return FileResponse(index_html, headers={"Cache-Control": "no-cache"})
        return error_response(404, "not_found", "Not Found")
