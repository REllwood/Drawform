"""Command line interface.

    drawform convert diagram.csv -o infra/
    drawform convert --lucid-document <id or URL> -o infra/
    drawform analyse diagram.json
    drawform fetch <id or URL> -o diagram.json
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional

from . import ConversionError, Options, UnknownFormat, __version__, analyse, convert
from .client import LucidApiError, fetch_document
from .ir import CLOUDS
from .parsers import FORMATS, parse


def _pairs(option: str, example: str, values: Optional[list[str]]) -> dict[str, str]:
    """Read repeated NAME=VALUE options."""
    out: dict[str, str] = {}
    for item in values or []:
        name, _, value = (part.strip() for part in item.partition("="))
        if not name or not value:
            raise ValueError(f"{option} needs the form {example}, not {item!r}")
        out[name] = value
    return out


def _options(args: argparse.Namespace) -> Options:
    regions = {cloud.lower(): region for cloud, region in _pairs("--region", "aws=eu-west-2", args.region).items()}
    if unknown := sorted(set(regions) - set(CLOUDS)):
        raise ValueError(f"--region knows {', '.join(CLOUDS)}, not {', '.join(unknown)}")
    if not 0 <= args.min_confidence <= 1:
        raise ValueError(f"--min-confidence is a number from 0 to 1, not {args.min_confidence:g}")
    return Options(
        default_cloud=args.cloud,
        min_confidence=args.min_confidence,
        strict=args.strict,
        name_prefix=args.name_prefix,
        regions=regions,
        allow_expressions=getattr(args, "allow_expressions", False),
        pages=args.page or [],
    )


def _source(args: argparse.Namespace):
    if getattr(args, "lucid_document", None):
        return fetch_document(args.lucid_document)
    if not args.input:
        raise SystemExit("drawform: give an input file or --lucid-document")
    if args.input == "-":
        return sys.stdin.read()
    return args.input


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("input", nargs="?", help="Lucid export: API JSON, 'CSV of shape data', or a .lucid Standard Import file. Use - for stdin.")
    p.add_argument("--lucid-document", metavar="ID_OR_URL", help="Fetch the document from the Lucid API (needs LUCID_API_KEY)")
    p.add_argument("--format", choices=["auto", *FORMATS], default="auto", help="Force the input format")
    p.add_argument("--cloud", choices=CLOUDS, help="Cloud for shapes that do not say which cloud they belong to")
    p.add_argument("--min-confidence", type=float, default=0.6, help="Skip resource matches below this confidence (default 0.6)")
    p.add_argument("--strict", action="store_true", help="Fail on anything uncertain, unsupported or unresolved")
    p.add_argument("--name-prefix", help="Default for the name_prefix variable (default: from the diagram title)")
    p.add_argument("--region", action="append", metavar="CLOUD=REGION", help="Region per cloud, for example aws=eu-west-2")
    p.add_argument("--page", action="append", metavar="PAGE", help="Read only this page, by title or number. Can be repeated (default: every page)")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="drawform", description="Turn Lucidchart architecture diagrams into Terraform.")
    parser.add_argument("--version", action="version", version=f"drawform {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    c = sub.add_parser("convert", help="Generate Terraform from a diagram")
    _add_common(c)
    c.add_argument("-o", "--out", default="terraform", help="Output folder (default: terraform)")
    c.add_argument("--provider-version", action="append", metavar="NAME=CONSTRAINT", help='Provider version constraint, for example aws="~> 6.0"')
    c.add_argument("--report", choices=["text", "json", "none"], default="text", help="What to print when done")
    c.add_argument("--force", action="store_true", help="Replace files in the output folder that were edited since drawform wrote them. Function code is always kept")
    c.add_argument("--allow-expressions", action="store_true", help="Write tf.* shape data values that start with expr: as raw HCL")

    a = sub.add_parser("analyse", aliases=["analyze"], help="Show how each shape and connector is read, without generating Terraform")
    _add_common(a)
    a.add_argument("--json", action="store_true", help="Print the full report as JSON")

    f = sub.add_parser("fetch", help="Download a document's contents from the Lucid API")
    f.add_argument("document", help="Document ID or URL")
    f.add_argument("-o", "--out", help="File to write (default: stdout)")

    args = parser.parse_args(argv)
    try:
        if args.command == "fetch":
            doc = fetch_document(args.document)
            text = json.dumps(doc, indent=2) + "\n"
            if args.out:
                with open(args.out, "w", encoding="utf-8") as fh:
                    fh.write(text)
                print(f"Wrote {args.out}", file=sys.stderr)
            else:
                sys.stdout.write(text)
            return 0

        source = _source(args)
        diagram = parse(source, args.format)
        if args.command in ("analyse", "analyze"):
            _, report = analyse(diagram, _options(args))
            sys.stdout.write(report.to_json() if args.json else report.summary())
            return 1 if report.errors else 0

        try:
            result = convert(diagram, _options(args), provider_versions=_pairs("--provider-version", 'aws="~> 6.0"', args.provider_version))
        except ConversionError as exc:
            sys.stderr.write(exc.report.summary())
            sys.stderr.write(f"drawform: {exc}\n")
            return 1
        written = result.write(args.out, force=args.force)
        if args.report == "text":
            sys.stdout.write(result.report.summary())
            sys.stdout.write(f"Wrote {len(written)} files to {args.out}\n")
            for path in result.kept:
                sys.stdout.write(f"Kept your code in {path}\n")
        elif args.report == "json":
            sys.stdout.write(result.report.to_json())
        return 1 if result.report.errors else 0
    except (UnknownFormat, LucidApiError, ValueError, OSError) as exc:
        sys.stderr.write(f"drawform: {exc}\n")
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
