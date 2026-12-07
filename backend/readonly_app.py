"""Read-only board for the company inside sales.

Run on its own port against the same SQLite file:

    PORT=8771 python -m backend.readonly_app

Every non-GET request is rejected, and draft queue plus unmatched messages
are not exposed. Pair this process with a tunnel when Kevin and future
inside salespeople should see the pipeline without the operator's mailbox.
"""

from __future__ import annotations

from dataclasses import replace

from backend.app import create_app
from backend.config import Settings


def create_readonly_app(settings: Settings | None = None):
    settings = settings or Settings.from_env()
    return create_app(replace(settings, readonly=True))


app = create_readonly_app()


if __name__ == "__main__":
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run(
        "backend.readonly_app:app",
        host=settings.host,
        port=int(__import__("os").environ.get("PORT", "8771")),
        reload=False,
    )
