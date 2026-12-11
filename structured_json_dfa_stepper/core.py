"""Deterministic incremental JSON Schema DFA/pushdown stepper for constrained decoding."""
import json
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

_DIGITS = frozenset("0123456789")
_NONZERO_DIGITS = frozenset("123456789")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_ESCAPE_CHARS = frozenset('"\\/bfnrtu')
_SAFE_STR_CHARS = frozenset(chr(c) for c in range(0x20, 0x7F) if chr(c) not in ('"', "\\"))


class SchemaCompileError(ValueError):
    """Raised when a JSON Schema uses unsupported or malformed constructs."""


class DfaSyntaxError(ValueError):
    """Raised when an input character or token violates the compiled schema DFA."""


@dataclass(frozen=True)
class SchemaNode:
    """Base compiled schema AST node."""


@dataclass(frozen=True)
class NullSchema(SchemaNode):
    pass


@dataclass(frozen=True)
class BooleanSchema(SchemaNode):
    pass


@dataclass(frozen=True)
class NumberSchema(SchemaNode):
    integer_only: bool = False
    minimum: Optional[float] = None
    maximum: Optional[float] = None


@dataclass(frozen=True)
class StringSchema(SchemaNode):
    min_length: int = 0
    max_length: Optional[int] = None


@dataclass(frozen=True)
class EnumSchema(SchemaNode):
    literals: Tuple[str, ...]


@dataclass(frozen=True)
class ArraySchema(SchemaNode):
    items: SchemaNode
    min_items: int = 0
    max_items: Optional[int] = None


@dataclass(frozen=True)
class ObjectSchema(SchemaNode):
    properties: Tuple[Tuple[str, SchemaNode], ...]
    required: FrozenSet[str]
    additional_properties: bool = False

    def prop_map(self) -> Dict[str, SchemaNode]:
        return dict(self.properties)


def compile_schema(schema: Dict[str, Any]) -> SchemaNode:
    """Compiles a JSON Schema subset dictionary into an immutable SchemaNode AST."""
    if not isinstance(schema, dict):
        raise SchemaCompileError("Schema must be a dict")

    if "const" in schema:
        lit = json.dumps(schema["const"], separators=(",", ":"), ensure_ascii=True)
        return EnumSchema(literals=(lit,))

    if "enum" in schema:
        vals = schema["enum"]
        if not isinstance(vals, list) or not vals:
            raise SchemaCompileError("enum must be a non-empty list")
        lits = tuple(dict.fromkeys(json.dumps(v, separators=(",", ":"), ensure_ascii=True) for v in vals))
        return EnumSchema(literals=lits)

    stype = schema.get("type")
    if stype == "null":
        return NullSchema()
    if stype == "boolean":
        return BooleanSchema()
    if stype in ("integer", "number"):
        return NumberSchema(
            integer_only=(stype == "integer"),
            minimum=schema.get("minimum"),
            maximum=schema.get("maximum"),
        )
    if stype == "string":
        min_len = int(schema.get("minLength", 0))
        max_len = schema.get("maxLength")
        if min_len < 0 or (max_len is not None and int(max_len) < min_len):
            raise SchemaCompileError("Invalid string minLength/maxLength")
        return StringSchema(min_length=min_len, max_length=int(max_len) if max_len is not None else None)
    if stype == "array":
        items_raw = schema.get("items")
        if not isinstance(items_raw, dict):
            raise SchemaCompileError("array schema requires an 'items' object schema")
        min_items = int(schema.get("minItems", 0))
        max_items = schema.get("maxItems")
        if min_items < 0 or (max_items is not None and int(max_items) < min_items):
            raise SchemaCompileError("Invalid array minItems/maxItems")
        return ArraySchema(
            items=compile_schema(items_raw),
            min_items=min_items,
            max_items=int(max_items) if max_items is not None else None,
        )
    if stype == "object":
        raw_props = schema.get("properties", {})
        if not isinstance(raw_props, dict):
            raise SchemaCompileError("object 'properties' must be a dict")
        compiled_props = tuple((str(k), compile_schema(v)) for k, v in raw_props.items())
        req = frozenset(str(k) for k in schema.get("required", ()))
        add_props = bool(schema.get("additionalProperties", False))
        prop_names = {k for k, _ in compiled_props}
        if not req.issubset(prop_names) and not add_props:
            missing = sorted(req - prop_names)
            raise SchemaCompileError(f"Required keys {missing} missing from properties")
        return ObjectSchema(properties=compiled_props, required=req, additional_properties=add_props)

    raise SchemaCompileError(f"Unsupported or missing schema type: {stype!r}")


@dataclass
class _LiteralFrame:
    choices: Tuple[str, ...]
    buf: str = ""

    def allowed_continuation(self) -> Set[str]:
        n = len(self.buf)
        return {c[n] for c in self.choices if c.startswith(self.buf) and len(c) > n}

    def is_satisfied(self) -> bool:
        return self.buf in self.choices

    def clone(self) -> "_LiteralFrame":
        return _LiteralFrame(choices=self.choices, buf=self.buf)


@dataclass
class _StringFrame:
    min_length: int
    max_length: Optional[int]
    length: int = 0
    in_escape: bool = False
    unicode_rem: int = 0
    closed: bool = False

    def allowed_chars(self) -> Set[str]:
        if self.closed:
            return set()
        if self.unicode_rem > 0:
            return set(_HEX_DIGITS)
        if self.in_escape:
            return set(_ESCAPE_CHARS)
        allowed: Set[str] = set()
        if self.max_length is None or self.length < self.max_length:
            allowed.update(_SAFE_STR_CHARS)
            allowed.add("\\")
        if self.length >= self.min_length:
            allowed.add('"')
        return allowed

    def clone(self) -> "_StringFrame":
        return _StringFrame(
            min_length=self.min_length,
            max_length=self.max_length,
            length=self.length,
            in_escape=self.in_escape,
            unicode_rem=self.unicode_rem,
            closed=self.closed,
        )


@dataclass
class _NumberFrame:
    integer_only: bool
    minimum: Optional[float]
    maximum: Optional[float]
    buf: str = ""

    def _is_complete_syntax(self) -> bool:
        if not self.buf or self.buf == "-":
            return False
        return self.buf[-1] in _DIGITS

    def is_satisfied(self) -> bool:
        if not self._is_complete_syntax():
            return False
        val = float(self.buf)
        if self.minimum is not None and val < self.minimum:
            return False
        if self.maximum is not None and val > self.maximum:
            return False
        return True

    def allowed_continuation(self) -> Set[str]:
        if not self.buf:
            chars = set(_DIGITS)
            if self.minimum is None or self.minimum < 0:
                chars.add("-")
            return chars
        if self.buf == "-":
            return set(_DIGITS)
        if self.buf in ("0", "-0"):
            chars: Set[str] = set()
            if not self.integer_only:
                chars.update({".", "e", "E"})
            return chars
        if self.buf.endswith("."):
            return set(_DIGITS)
        if self.buf.endswith(("e", "E")):
            return set(_DIGITS) | {"+", "-"}
        if self.buf.endswith(("+", "-")):
            return set(_DIGITS)
        if "e" in self.buf or "E" in self.buf:
            return set(_DIGITS)
        if "." in self.buf:
            return set(_DIGITS) | {"e", "E"}
        chars = set(_DIGITS)
        if not self.integer_only:
            chars.update({".", "e", "E"})
        return chars

    def clone(self) -> "_NumberFrame":
        return _NumberFrame(
            integer_only=self.integer_only,
            minimum=self.minimum,
            maximum=self.maximum,
            buf=self.buf,
        )


@dataclass
class _ObjectFrame:
    schema: ObjectSchema
    phase: str  # EXPECT_KEY_OR_END, IN_KEY, EXPECT_COLON, AFTER_VALUE, EXPECT_KEY
    seen_keys: Set[str]
    key_buf: str = ""
    closed: bool = False

    def remaining_known_keys(self) -> List[str]:
        return [k for k, _ in self.schema.properties if k not in self.seen_keys]

    def missing_required(self) -> Set[str]:
        return set(self.schema.required) - self.seen_keys

    def can_add_more_keys(self) -> bool:
        return self.schema.additional_properties or bool(self.remaining_known_keys())

    def clone(self) -> "_ObjectFrame":
        return _ObjectFrame(
            schema=self.schema,
            phase=self.phase,
            seen_keys=set(self.seen_keys),
            key_buf=self.key_buf,
            closed=self.closed,
        )


@dataclass
class _ArrayFrame:
    schema: ArraySchema
    phase: str  # EXPECT_ITEM_OR_END, AFTER_ITEM, EXPECT_ITEM
    count: int = 0
    closed: bool = False

    def can_close(self) -> bool:
        return self.count >= self.schema.min_items

    def can_add_item(self) -> bool:
        return self.schema.max_items is None or self.count < self.schema.max_items

    def clone(self) -> "_ArrayFrame":
        return _ArrayFrame(schema=self.schema, phase=self.phase, count=self.count, closed=self.closed)


@dataclass
class _ExpectValueFrame:
    schema: SchemaNode

    def clone(self) -> "_ExpectValueFrame":
        return _ExpectValueFrame(schema=self.schema)


class JsonSchemaDfaStepper:
    """Deterministic incremental stepper enforcing JSON Schema syntax and constraints."""

    def __init__(self, root_schema: SchemaNode, allow_whitespace: bool = False) -> None:
        self.root_schema = root_schema
        self.allow_whitespace = allow_whitespace
        self._stack: List[Any] = [_ExpectValueFrame(root_schema)]
        self._buffer: List[str] = []

    @classmethod
    def from_schema(cls, schema: Dict[str, Any], allow_whitespace: bool = False) -> "JsonSchemaDfaStepper":
        return cls(compile_schema(schema), allow_whitespace=allow_whitespace)

    def clone(self) -> "JsonSchemaDfaStepper":
        copy = JsonSchemaDfaStepper(self.root_schema, allow_whitespace=self.allow_whitespace)
        copy._stack = [f.clone() for f in self._stack]
        copy._buffer = list(self._buffer)
        return copy

    def current_text(self) -> str:
        return "".join(self._buffer)

    def _start_chars_for(self, schema: SchemaNode) -> Set[str]:
        if isinstance(schema, NullSchema):
            return {"n"}
        if isinstance(schema, BooleanSchema):
            return {"t", "f"}
        if isinstance(schema, NumberSchema):
            chars = set(_DIGITS)
            if schema.minimum is None or schema.minimum < 0:
                chars.add("-")
            return chars
        if isinstance(schema, StringSchema):
            return {'"'}
        if isinstance(schema, EnumSchema):
            return {lit[0] for lit in schema.literals if lit}
        if isinstance(schema, ArraySchema):
            return {"["}
        if isinstance(schema, ObjectSchema):
            return {"{"}
        return set()

    def _can_pop_delimited(self) -> bool:
        if not self._stack:
            return False
        top = self._stack[-1]
        if isinstance(top, (_LiteralFrame, _NumberFrame)):
            return top.is_satisfied()
        return False

    def _parent_allowed_after_value(self) -> Set[str]:
        if len(self._stack) < 2:
            return set()
        parent = self._stack[-2]
        if isinstance(parent, _ObjectFrame):
            chars: Set[str] = set()
            if not parent.missing_required():
                chars.add("}")
            if parent.can_add_more_keys():
                chars.add(",")
            return chars
        if isinstance(parent, _ArrayFrame):
            chars = set()
            if parent.can_close():
                chars.add("]")
            if parent.can_add_item():
                chars.add(",")
            return chars
        return set()

    def allowed_chars(self) -> FrozenSet[str]:
        """Returns the exact set of valid next single characters from the current DFA state."""
        if not self._stack:
            return frozenset()
        top = self._stack[-1]

        if isinstance(top, _ExpectValueFrame):
            chars = self._start_chars_for(top.schema)
            if self.allow_whitespace:
                chars.add(" ")
            return frozenset(chars)

        if isinstance(top, _LiteralFrame):
            chars = top.allowed_continuation()
            if top.is_satisfied():
                chars.update(self._parent_allowed_after_value())
            return frozenset(chars)

        if isinstance(top, _NumberFrame):
            chars = top.allowed_continuation()
            if top.is_satisfied():
                chars.update(self._parent_allowed_after_value())
            return frozenset(chars)

        if isinstance(top, _StringFrame):
            return frozenset(top.allowed_chars())

        if isinstance(top, _ObjectFrame):
            chars = set()
            if top.phase == "EXPECT_KEY_OR_END":
                if not top.missing_required():
                    chars.add("}")
                if top.can_add_more_keys():
                    chars.add('"')
            elif top.phase == "EXPECT_KEY":
                if top.can_add_more_keys():
                    chars.add('"')
            elif top.phase == "IN_KEY":
                rem = top.remaining_known_keys()
                if not top.schema.additional_properties or rem:
                    n = len(top.key_buf)
                    # If additionalProperties is False, strictly follow trie of remaining known keys
                    if not top.schema.additional_properties:
                        for k in rem:
                            if k.startswith(top.key_buf):
                                if len(k) == n:
                                    chars.add('"')
                                else:
                                    chars.add(k[n])
                        return frozenset(chars)
                chars.update(_SAFE_STR_CHARS)
                if top.key_buf not in top.seen_keys:
                    chars.add('"')
                return frozenset(chars)
            elif top.phase == "EXPECT_COLON":
                chars.add(":")
            elif top.phase == "AFTER_VALUE":
                if not top.missing_required():
                    chars.add("}")
                if top.can_add_more_keys():
                    chars.add(",")
            if self.allow_whitespace and top.phase != "IN_KEY":
                chars.add(" ")
            return frozenset(chars)

        if isinstance(top, _ArrayFrame):
            chars = set()
            if top.phase == "EXPECT_ITEM_OR_END":
                if top.can_close():
                    chars.add("]")
                if top.can_add_item():
                    chars.update(self._start_chars_for(top.schema.items))
            elif top.phase == "AFTER_ITEM":
                if top.can_close():
                    chars.add("]")
                if top.can_add_item():
                    chars.add(",")
            elif top.phase == "EXPECT_ITEM":
                chars.update(self._start_chars_for(top.schema.items))
            if self.allow_whitespace:
                chars.add(" ")
            return frozenset(chars)

        return frozenset()

    def is_complete(self) -> bool:
        """Returns True when the prefix is a complete, schema-valid JSON document."""
        if not self._stack:
            return len(self._buffer) > 0
        if len(self._stack) == 1 and self._can_pop_delimited():
            return True
        return False

    def step_char(self, ch: str) -> None:
        """Advances the DFA by one character or raises DfaSyntaxError."""
        if len(ch) != 1:
            raise DfaSyntaxError(f"Expected single character, got {ch!r}")
        allowed = self.allowed_chars()
        if ch not in allowed:
            raise DfaSyntaxError(f"Character {ch!r} not allowed after {self.current_text()!r}")

        top = self._stack[-1]

        # Handle whitespace on non-string/non-literal/non-number transitions
        if self.allow_whitespace and ch == " " and not isinstance(top, (_StringFrame, _LiteralFrame, _NumberFrame)):
            if isinstance(top, _ObjectFrame) and top.phase == "IN_KEY":
                pass
            else:
                self._buffer.append(ch)
                return

        # Pop completed delimited scalar (number or enum literal) if parent delimiter arrives
        if isinstance(top, (_LiteralFrame, _NumberFrame)) and ch not in top.allowed_continuation():
            self._stack.pop()
            self._advance_parent_with_char(ch)
            self._buffer.append(ch)
            return

        if isinstance(top, _ExpectValueFrame):
            self._open_value(top.schema, ch)
            self._buffer.append(ch)
            return

        if isinstance(top, _LiteralFrame):
            top.buf += ch
            # If literal is a quoted string, bool, or null and has no longer prefix, auto-pop!
            if top.is_satisfied() and not top.allowed_continuation():
                self._stack.pop()
            self._buffer.append(ch)
            return

        if isinstance(top, _NumberFrame):
            top.buf += ch
            self._buffer.append(ch)
            return

        if isinstance(top, _StringFrame):
            if top.unicode_rem > 0:
                top.unicode_rem -= 1
                if top.unicode_rem == 0:
                    top.length += 1
            elif top.in_escape:
                top.in_escape = False
                if ch == "u":
                    top.unicode_rem = 4
                else:
                    top.length += 1
            elif ch == "\\":
                top.in_escape = True
            elif ch == '"':
                top.closed = True
                self._stack.pop()
            else:
                top.length += 1
            self._buffer.append(ch)
            return

        if isinstance(top, (_ObjectFrame, _ArrayFrame)):
            self._advance_parent_with_char(ch)
            self._buffer.append(ch)
            return

        raise DfaSyntaxError(f"Unexpected DFA state for {ch!r}")

    def _open_value(self, schema: SchemaNode, ch: str) -> None:
        self._stack.pop()  # remove _ExpectValueFrame
        if isinstance(schema, NullSchema):
            self._stack.append(_LiteralFrame(choices=("null",), buf=ch))
        elif isinstance(schema, BooleanSchema):
            self._stack.append(_LiteralFrame(choices=("true", "false"), buf=ch))
        elif isinstance(schema, NumberSchema):
            self._stack.append(_NumberFrame(schema.integer_only, schema.minimum, schema.maximum, buf=ch))
        elif isinstance(schema, StringSchema):
            self._stack.append(_StringFrame(min_length=schema.min_length, max_length=schema.max_length))
        elif isinstance(schema, EnumSchema):
            frame = _LiteralFrame(choices=schema.literals, buf=ch)
            if not (frame.is_satisfied() and not frame.allowed_continuation()):
                self._stack.append(frame)
        elif isinstance(schema, ArraySchema):
            self._stack.append(_ArrayFrame(schema=schema, phase="EXPECT_ITEM_OR_END"))
        elif isinstance(schema, ObjectSchema):
            self._stack.append(_ObjectFrame(schema=schema, phase="EXPECT_KEY_OR_END", seen_keys=set()))

    def _advance_parent_with_char(self, ch: str) -> None:
        top = self._stack[-1]
        if isinstance(top, _ObjectFrame):
            if top.phase in ("EXPECT_KEY_OR_END", "AFTER_VALUE") and ch == "}":
                top.closed = True
                self._stack.pop()
                return
            if top.phase in ("EXPECT_KEY_OR_END", "EXPECT_KEY") and ch == '"':
                top.phase = "IN_KEY"
                top.key_buf = ""
                return
            if top.phase == "IN_KEY":
                if ch == '"':
                    key = top.key_buf
                    top.seen_keys.add(key)
                    top.phase = "EXPECT_COLON"
                else:
                    top.key_buf += ch
                return
            if top.phase == "EXPECT_COLON" and ch == ":":
                prop_schema = top.schema.prop_map().get(top.key_buf, StringSchema())
                top.phase = "AFTER_VALUE"
                self._stack.append(_ExpectValueFrame(prop_schema))
                return
            if top.phase == "AFTER_VALUE" and ch == ",":
                top.phase = "EXPECT_KEY"
                return
            raise DfaSyntaxError(f"Invalid object transition {ch!r} in phase {top.phase}")

        if isinstance(top, _ArrayFrame):
            if top.phase in ("EXPECT_ITEM_OR_END", "AFTER_ITEM") and ch == "]":
                top.closed = True
                self._stack.pop()
                return
            if top.phase == "AFTER_ITEM" and ch == ",":
                top.phase = "EXPECT_ITEM"
                return
            if top.phase in ("EXPECT_ITEM_OR_END", "EXPECT_ITEM"):
                top.count += 1
                top.phase = "AFTER_ITEM"
                self._stack.append(_ExpectValueFrame(top.schema.items))
                self._open_value(top.schema.items, ch)
                return
            raise DfaSyntaxError(f"Invalid array transition {ch!r} in phase {top.phase}")

        raise DfaSyntaxError(f"Cannot advance parent frame {type(top).__name__} with {ch!r}")

    def feed_text(self, text: str) -> None:
        """Feeds an entire multi-character token or string atomically."""
        checkpoint = self.clone()
        try:
            for ch in text:
                self.step_char(ch)
        except DfaSyntaxError:
            self._stack = checkpoint._stack
            self._buffer = checkpoint._buffer
            raise

    def can_accept_token(self, token: str) -> bool:
        """Returns True if `token` can be appended cleanly without syntax or schema errors."""
        if not token:
            return False
        probe = self.clone()
        try:
            for ch in token:
                probe.step_char(ch)
            return True
        except DfaSyntaxError:
            return False

    def filter_vocab(self, vocab: Sequence[str]) -> List[str]:
        """Filters a candidate vocabulary list to tokens valid at the current DFA state."""
        return [tok for tok in vocab if self.can_accept_token(tok)]
