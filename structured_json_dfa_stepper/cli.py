"""CLI for Structured JSON DFA Stepper."""
import argparse
import json
from typing import List, Optional
from .core import DfaSyntaxError, JsonSchemaDfaStepper


_DEMO_SCHEMA = {
    "type": "object",
    "properties": {
        "tool": {"type": "string", "enum": ["sql_query", "web_search"]},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        "dry_run": {"type": "boolean"},
    },
    "required": ["tool", "limit"],
}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate and mask JSON generation against a JSON Schema DFA")
    parser.add_argument("--schema", help="Path to JSON Schema file")
    parser.add_argument("--prefix", default="", help="Partial or full JSON prefix to step")
    args = parser.parse_args(argv)

    if args.schema:
        with open(args.schema, "r", encoding="utf-8") as fh:
            schema = json.load(fh)
        prefix = args.prefix
    else:
        schema = _DEMO_SCHEMA
        prefix = args.prefix or '{"tool":"sql_query","limit":25,"dry_run":true}'

    stepper = JsonSchemaDfaStepper.from_schema(schema)
    try:
        if prefix:
            stepper.feed_text(prefix)
        valid_prefix = True
        error = None
    except DfaSyntaxError as exc:
        valid_prefix = False
        error = str(exc)

    print(json.dumps({
        "prefix": stepper.current_text(),
        "validPrefix": valid_prefix,
        "isComplete": stepper.is_complete() if valid_prefix else False,
        "allowedNextChars": sorted(stepper.allowed_chars())[:32],
        "error": error,
    }, indent=2))
    return 0 if valid_prefix else 1


if __name__ == "__main__":
    raise SystemExit(main())
