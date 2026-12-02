"""Load recorded Cloudflare HTTP responses."""

from pathlib import Path

import httpx


def recorded(name):
    path = Path(__file__).parent / "fixtures" / "responses" / f"{name}.txt"
    body, status = path.read_text().rsplit("\nHTTP ", 1)
    return httpx.Response(int(status), content=body)
