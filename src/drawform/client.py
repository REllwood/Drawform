"""Fetch a document's contents from the Lucid REST API.

Uses `GET https://api.lucid.co/documents/{id}/contents` with an API key or
OAuth token that has read access to the document (API key grant
`DocumentReadonly`, or OAuth scope `lucidchart.document.content:readonly`).

The token is read from the LUCID_API_KEY environment variable unless passed
in. It is only ever sent in the Authorization header and is never logged.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Optional

API_BASE = "https://api.lucid.co"
API_VERSION = "1"
_DOC_ID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class LucidApiError(RuntimeError):
    pass


def document_id(value: str) -> str:
    """Accept a document id or a Lucid document URL and return the id."""
    m = _DOC_ID.search(value)
    if not m:
        raise ValueError("No Lucid document id (a UUID) found in the value given")
    return m.group(0)


def fetch_document(document: str, token: Optional[str] = None, timeout: float = 30.0) -> dict[str, Any]:
    token = token or os.environ.get("LUCID_API_KEY")
    if not token:
        raise LucidApiError("Set LUCID_API_KEY or pass a token to fetch from the Lucid API")
    doc_id = document_id(document)
    request = urllib.request.Request(
        f"{API_BASE}/documents/{doc_id}/contents",
        headers={
            "Authorization": f"Bearer {token}",
            "Lucid-Api-Version": API_VERSION,
            "Accept": "application/json",
            "User-Agent": "drawform",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https host
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        hints = {
            401: "the token was rejected",
            403: "the token cannot read this document, or the document does not exist",
            404: "the document was not found",
            429: "rate limited (100 requests per 5 seconds). Try again shortly",
        }
        raise LucidApiError(f"Lucid API returned {exc.code}: {hints.get(exc.code, exc.reason)}") from None
    except urllib.error.URLError as exc:
        raise LucidApiError(f"Could not reach the Lucid API: {exc.reason}") from None
