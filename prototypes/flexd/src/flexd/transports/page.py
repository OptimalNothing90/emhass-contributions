"""The page for people, at `/`. Static files; what it shows and does goes through the
REST API like every other client."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

FILES = Path(__file__).parent.parent / "page"
HEADERS = {
    # nothing from other servers, no script in the document, not inside another page
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",  # ask whether it changed: flexd is updated in place
}


class _Files(StaticFiles):
    def file_response(self, *args, **kw):
        response = super().file_response(*args, **kw)
        response.headers.update(HEADERS)
        return response


def add_page(app: FastAPI) -> None:
    @app.get("/", include_in_schema=False)
    def page():
        return FileResponse(FILES / "index.html", headers=HEADERS)

    app.mount("/page", _Files(directory=FILES), name="page")
