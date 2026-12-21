"""Read any supported Lucid export into the format-neutral diagram model."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Union

from ..model import Diagram
from . import lucid_api, lucid_csv, lucid_import
from ._json import UnknownFormat

FORMATS = ("lucid-api", "lucid-csv", "lucid-standard-import")


def parse(source: Union[dict, str, bytes, os.PathLike], fmt: str = "auto") -> Diagram:
    """Parse a Lucid document.

    `source` may be:
    - a dict: the parsed JSON of the Lucid API or Standard Import,
    - a string holding JSON or CSV text,
    - bytes of a `.lucid` zip, JSON or CSV,
    - a path to a `.json`, `.csv` or `.lucid` file.

    `fmt` forces a format: "lucid-api", "lucid-csv" or "lucid-standard-import".
    """
    if isinstance(source, os.PathLike) or (isinstance(source, str) and _is_path(source)):
        with open(source, "rb") as fh:
            return parse(fh.read(), fmt)
    if isinstance(source, bytes):
        if source[:2] == b"PK":
            return _parse_json(lucid_import.read_lucid_zip(source), "lucid-standard-import")
        try:
            source = source.decode("utf-16" if source[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
        except UnicodeDecodeError:
            raise UnknownFormat("The file is not text, so it is not a Lucid JSON or CSV export") from None
    if isinstance(source, str):
        stripped = source.lstrip("\ufeff").lstrip()
        if fmt == "lucid-csv" or (fmt == "auto" and not stripped.startswith(("{", "["))):
            if fmt == "auto" and not lucid_csv.looks_like(stripped):
                if "\n" not in stripped and re.search(r"\.(csv|json|lucid)$", stripped, re.IGNORECASE):
                    raise FileNotFoundError(f"There is no file {stripped!r}")
                raise UnknownFormat("Text is neither Lucid JSON nor a Lucid 'CSV of shape data' export")
            return lucid_csv.parse(stripped)
        try:
            source = json.loads(stripped)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise UnknownFormat(f"The JSON cannot be read: {exc}") from None
    return _parse_json(source, fmt)


def _parse_json(doc: Any, fmt: str) -> Diagram:
    if not isinstance(doc, dict):
        raise UnknownFormat(f"Cannot read a {type(doc).__name__} as a Lucid document")
    if fmt == "lucid-api" or (fmt == "auto" and lucid_api.looks_like(doc)):
        return lucid_api.parse(doc)
    if fmt == "lucid-standard-import" or (fmt == "auto" and lucid_import.looks_like(doc)):
        return lucid_import.parse(doc)
    raise UnknownFormat("JSON is neither Lucid document contents nor Lucid Standard Import")


def _is_path(text: str) -> bool:
    if "\n" in text or len(text) > 4096 or text.lstrip().startswith(("{", "[")):
        return False
    return os.path.isfile(text)


__all__ = ["parse", "UnknownFormat", "FORMATS", "Any"]
