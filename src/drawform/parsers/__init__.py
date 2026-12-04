"""Read any supported Lucid export into the format-neutral diagram model."""

from __future__ import annotations

import json
import os
from typing import Any, Union

from ..model import Diagram
from . import lucid_api, lucid_csv, lucid_import

FORMATS = ("lucid-api", "lucid-csv", "lucid-standard-import")


class UnknownFormat(ValueError):
    pass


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
            return lucid_import.parse(lucid_import.read_lucid_zip(source))
        source = source.decode("utf-8-sig")
    if isinstance(source, str):
        stripped = source.lstrip("﻿").lstrip()
        if fmt == "lucid-csv" or (fmt == "auto" and not stripped.startswith(("{", "["))):
            if fmt == "auto" and not lucid_csv.looks_like(stripped):
                raise UnknownFormat("Text is neither Lucid JSON nor a Lucid 'CSV of shape data' export")
            return lucid_csv.parse(stripped)
        source = json.loads(stripped)
    if isinstance(source, dict):
        if fmt == "lucid-api" or (fmt == "auto" and lucid_api.looks_like(source)):
            return lucid_api.parse(source)
        if fmt == "lucid-standard-import" or (fmt == "auto" and lucid_import.looks_like(source)):
            return lucid_import.parse(source)
        raise UnknownFormat("JSON is neither Lucid document contents nor Lucid Standard Import")
    raise UnknownFormat(f"Cannot read a {type(source).__name__} as a Lucid document")


def _is_path(text: str) -> bool:
    if "\n" in text or len(text) > 4096 or text.lstrip().startswith(("{", "[")):
        return False
    return os.path.isfile(text)


__all__ = ["parse", "UnknownFormat", "FORMATS", "Any"]
