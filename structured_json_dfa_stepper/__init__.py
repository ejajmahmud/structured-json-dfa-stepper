"""Structured JSON DFA Stepper: incremental schema-constrained JSON char/token masker."""
from .core import (
    DfaSyntaxError,
    JsonSchemaDfaStepper,
    SchemaCompileError,
    SchemaNode,
    compile_schema,
)

__version__ = "0.1.0"
__all__ = [
    "DfaSyntaxError",
    "JsonSchemaDfaStepper",
    "SchemaCompileError",
    "SchemaNode",
    "compile_schema",
]
