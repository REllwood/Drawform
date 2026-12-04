from __future__ import annotations

from .aws import AwsGenerator
from .azure import AzureGenerator
from .base import BaseGenerator, Module, Settings
from .gcp import GcpGenerator

GENERATORS: dict[str, type[BaseGenerator]] = {"aws": AwsGenerator, "gcp": GcpGenerator, "azure": AzureGenerator}

__all__ = ["GENERATORS", "BaseGenerator", "Module", "Settings"]
