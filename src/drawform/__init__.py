"""drawform: turn a Lucidchart architecture diagram into Terraform.

    import drawform

    result = drawform.convert("diagram.csv")          # or a dict from the Lucid API
    result.write("infra/")                            # one folder per cloud
    print(result.report.summary())

`convert` accepts the Lucid REST API document contents (a dict or JSON text),
a "CSV of shape data" export, or a Standard Import `.lucid` file.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

from .generators import GENERATORS, Settings
from .ir import CLOUDS, Architecture
from .model import Diagram
from .naming import prefix_from, prefix_problem
from .output import write_files
from .parsers import UnknownFormat, parse
from .report import ConversionError, Report
from .topology import Options, build

__version__ = "0.1.0"
__all__ = [
    "STRICT_CODES",
    "convert",
    "parse",
    "analyse",
    "Options",
    "ConversionResult",
    "ConversionError",
    "UnknownFormat",
    "Diagram",
    "Architecture",
    "Report",
    "CLOUDS",
]


# Warnings that mean the output may not match the diagram. Strict mode fails on
# these. Other warnings are advice about the generated infrastructure.
STRICT_CODES = frozenset({
    # Something in the diagram could not be read with certainty.
    "low-confidence", "unsupported-service", "unknown-cloud", "ambiguous-direction", "unsupported-connection", "cross-cloud", "unreachable", "placement-unknown",
    "ambiguous-vpc", "multiple-regions", "bad-parent", "bad-region", "expression-blocked", "parse", "dangling-connection", "cloud-conflict", "several-pages",
    # Something was read, and then built differently from how it is drawn.
    "bad-cidr", "bad-shape-data", "bad-zone", "ignored-option", "ignored-path", "adjusted-option", "port-mismatch", "duplicate-path", "route-path", "shared-listener",
    "moved-subnet", "small-subnet", "overlapping-boxes", "shared-template", "unused-nat", "chosen-domain", "unused-firewall", "lb-type", "lb-without-targets", "api-without-routes", "one-way", "https-not-generated", "public-service", "iam-auth",
})


@dataclass
class ConversionResult:
    report: Report
    architecture: Architecture
    modules: dict[str, dict[str, str]] = field(default_factory=dict)
    """Terraform files per cloud: {"aws": {"main.tf": "...", ...}}."""
    kept: list[Path] = field(default_factory=list)
    """Edited function code that the last `write` left alone."""

    def files(self) -> dict[str, str]:
        """Every output file keyed by relative path, including the report."""
        out: dict[str, str] = {}
        single = len(self.modules) == 1
        for cloud, files in self.modules.items():
            prefix = "" if single else f"{cloud}/"
            for name, text in files.items():
                out[prefix + name] = text
        out["drawform-report.json"] = self.report.to_json()
        return out

    def write(self, directory: Union[str, os.PathLike], force: bool = False) -> list[Path]:
        """Write the files. With several clouds, each gets its own subfolder.

        Files of an earlier run are replaced, or removed when no longer needed. If
        somebody edited them, FileExistsError is raised and nothing changes, unless
        `force` is set. Function code that was edited is always kept.
        """
        written, self.kept = write_files(Path(directory), self.files(), force)
        return written


def analyse(source: Union[dict, str, bytes, os.PathLike, Diagram], options: Optional[Options] = None) -> tuple[Architecture, Report]:
    """Parse and classify a diagram without generating Terraform."""
    diagram = source if isinstance(source, Diagram) else parse(source)
    return build(diagram, options or Options())


def convert(
    source: Union[dict, str, bytes, os.PathLike, Diagram],
    options: Optional[Options] = None,
    provider_versions: Optional[dict[str, str]] = None,
) -> ConversionResult:
    """Convert a Lucid diagram into Terraform.

    Raises ConversionError in strict mode when anything is unresolved, and
    when no cloud resources were found at all.
    """
    options = options or Options()
    if options.name_prefix is not None and (problem := prefix_problem(options.name_prefix)):
        raise ValueError(f"name_prefix {options.name_prefix!r} cannot be used. {problem}")
    diagram = source if isinstance(source, Diagram) else parse(source)
    arch, report = build(diagram, options)
    prefix = options.name_prefix or prefix_from(diagram.title)
    modules: dict[str, dict[str, str]] = {}
    for cloud in report.clouds:
        generator = GENERATORS[cloud](
            arch,
            report,
            Settings(
                name_prefix=prefix,
                provider_versions=dict(provider_versions or {}),
                region=options.regions.get(cloud),
                allow_expressions=options.allow_expressions,
            ),
        )
        modules[cloud] = generator.generate().render()
    result = ConversionResult(report=report, architecture=arch, modules=modules)
    if options.strict:
        blocking = [f for f in report.findings if f.level == "error" or f.code in STRICT_CODES]
        if blocking:
            raise ConversionError(f"Strict mode: {len(blocking)} uncertain or unsupported item(s). See the report", report)
    if not modules:
        raise ConversionError("No cloud resources were recognised in the diagram. See the report", report)
    return result
