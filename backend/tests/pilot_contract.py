"""Read the published OpenAPI contract and validate response examples.

The locked runtime environment has no YAML package, so this module parses the
constrained YAML subset used by ``openapi-pilot.yaml`` (block and flow
collections, plain and single-quoted scalars, and a small set of keywords).
"""

from datetime import date, datetime
import json
from pathlib import Path
import re


CONTRACT_PATH = Path(__file__).resolve().parents[1] / "openapi-pilot.yaml"
_INT = re.compile(r"-?[0-9]+")


class ContractViolation(AssertionError):
    """An HTTP payload does not match the published contract."""


def _quoted(text, start):
    quote = text[start]
    index = start + 1
    parts = []
    while index < len(text):
        char = text[index]
        if char == quote:
            if quote == "'" and index + 1 < len(text) and text[index + 1] == "'":
                parts.append("'")
                index += 2
                continue
            return "".join(parts), index + 1
        if quote == '"' and char == "\\" and index + 1 < len(text):
            parts.append(text[index + 1])
            index += 2
            continue
        parts.append(char)
        index += 1
    raise ValueError("Unterminated quoted scalar")


def _scalar(text):
    text = text.strip()
    if text.startswith("'"):
        value, end = _quoted(text, 0)
        if text[end:].strip():
            raise ValueError("Unexpected text after quoted scalar")
        return value
    if text in {"null", "~"}:
        return None
    if text == "true":
        return True
    if text == "false":
        return False
    if _INT.fullmatch(text):
        return int(text)
    return text


def _flow_balance(text):
    depth = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char in "'\"":
            _, index = _quoted(text, index)
            continue
        if char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        index += 1
    return depth


class _FlowParser:
    def __init__(self, text):
        self.text = text
        self.index = 0

    def _skip(self):
        while self.index < len(self.text) and self.text[self.index].isspace():
            self.index += 1

    def parse(self):
        value = self._value(",]}")
        self._skip()
        if self.index != len(self.text):
            raise ValueError("Unexpected text after flow value")
        return value

    def _value(self, stops):
        self._skip()
        char = self.text[self.index]
        if char == "{":
            return self._mapping()
        if char == "[":
            return self._sequence()
        if char in "'\"":
            value, self.index = _quoted(self.text, self.index)
            return value
        start = self.index
        while self.index < len(self.text) and self.text[self.index] not in stops:
            self.index += 1
        return _scalar(self.text[start : self.index])

    def _mapping(self):
        self.index += 1
        result = {}
        self._skip()
        if self.text[self.index] == "}":
            self.index += 1
            return result
        while True:
            self._skip()
            if self.text[self.index] in "'\"":
                key, self.index = _quoted(self.text, self.index)
            else:
                start = self.index
                while self.index < len(self.text) and self.text[self.index] not in ":}":
                    self.index += 1
                key = self.text[start : self.index].strip()
            self._skip()
            if self.text[self.index] != ":":
                raise ValueError("Expected ':' in flow mapping")
            self.index += 1
            value = self._value(",}")
            result[key] = value
            self._skip()
            if self.text[self.index] == ",":
                self.index += 1
                continue
            if self.text[self.index] == "}":
                self.index += 1
                return result
            raise ValueError("Expected ',' or '}' in flow mapping")

    def _sequence(self):
        self.index += 1
        items = []
        self._skip()
        if self.text[self.index] == "]":
            self.index += 1
            return items
        while True:
            items.append(self._value(",]"))
            self._skip()
            if self.text[self.index] == ",":
                self.index += 1
                continue
            if self.text[self.index] == "]":
                self.index += 1
                return items
            raise ValueError("Expected ',' or ']' in flow sequence")


def _split_key(text):
    if text.startswith("'"):
        key, index = _quoted(text, 0)
    else:
        index = text.find(":")
        if index < 0:
            raise ValueError("Expected a mapping key")
        key = text[:index].strip()
    rest = text[index:]
    if not rest.startswith(":"):
        raise ValueError("Expected ':' after a mapping key")
    return key, rest[1:]


class _BlockParser:
    def __init__(self, text):
        self.lines = []
        for raw in text.splitlines():
            if not raw.strip():
                self.lines.append((None, ""))
            else:
                indent = len(raw) - len(raw.lstrip(" "))
                self.lines.append((indent, raw[indent:]))

    def _skip_blank(self, index):
        while index < len(self.lines) and self.lines[index][0] is None:
            index += 1
        return index

    def parse(self):
        index = self._skip_blank(0)
        value, index = self._block(index, self.lines[index][0])
        index = self._skip_blank(index)
        if index != len(self.lines):
            raise ValueError("Unexpected trailing YAML lines")
        return value

    def _block(self, index, indent):
        line_indent, text = self.lines[index]
        if line_indent == indent and text.startswith("- "):
            return self._sequence(index, indent)
        return self._mapping(index, indent)

    def _sequence(self, index, indent):
        items = []
        while True:
            index = self._skip_blank(index)
            if index >= len(self.lines):
                break
            line_indent, text = self.lines[index]
            if line_indent != indent or not text.startswith("- "):
                break
            content = text[2:]
            index += 1
            if content.startswith(("{", "[")):
                items.append(self._flow(content, index))
                index = self._flow_end
            elif ":" in content:
                value, index = self._mapping(index, indent + 2, content)
                items.append(value)
            else:
                items.append(_scalar(content))
        return items, index

    def _flow(self, first, index):
        parts = [first]
        while _flow_balance("\n".join(parts)) > 0:
            if index >= len(self.lines):
                raise ValueError("Unterminated flow collection")
            line_indent, text = self.lines[index]
            if line_indent is not None:
                parts.append(text.strip())
            index += 1
        self._flow_end = index
        return _FlowParser("\n".join(parts)).parse()

    def _mapping(self, index, indent, first=None):
        result = {}
        while True:
            if first is not None:
                text = first
                first = None
            else:
                index = self._skip_blank(index)
                if index >= len(self.lines):
                    break
                line_indent, text = self.lines[index]
                if line_indent != indent or text.startswith("- "):
                    break
                index += 1
            key, rest = _split_key(text)
            rest = rest.strip()
            if not rest:
                next_index = self._skip_blank(index)
                if next_index < len(self.lines):
                    next_indent, next_text = self.lines[next_index]
                    if next_indent > indent:
                        value, index = self._block(next_index, next_indent)
                    elif next_indent == indent and next_text.startswith("- "):
                        value, index = self._sequence(next_index, indent)
                    else:
                        value = None
                else:
                    value = None
            elif rest in {"|", "|-", ">", ">-"}:
                value, index = self._block_scalar(rest, index, indent)
            elif rest.startswith(("{", "[")):
                value = self._flow(rest, index)
                index = self._flow_end
            elif rest.startswith("'"):
                value, end = _quoted(rest, 0)
                if rest[end:].strip():
                    raise ValueError("Unexpected text after quoted scalar")
            else:
                parts = [rest]
                while index < len(self.lines):
                    next_indent, next_text = self.lines[index]
                    if next_indent is None or next_indent <= indent:
                        break
                    parts.append(next_text.strip())
                    index += 1
                value = _scalar(" ".join(parts))
            result[key] = value
        return result, index

    def _block_scalar(self, style, index, indent):
        lines = []
        base = None
        while index < len(self.lines):
            next_indent, next_text = self.lines[index]
            if next_indent is None:
                probe = self._skip_blank(index)
                if probe >= len(self.lines) or self.lines[probe][0] <= indent:
                    break
                lines.append("")
                index += 1
                continue
            if next_indent <= indent:
                break
            if base is None:
                base = next_indent
            lines.append(" " * (next_indent - base) + next_text)
            index += 1
        text = "\n".join(lines)
        if style in {"|", ">"}:
            text += "\n"
        if style == ">":
            text = text.replace("\n", " ")
        return text, index


def load_contract(text=None):
    """Parse the constrained YAML subset used by the published contract."""
    if text is None:
        text = CONTRACT_PATH.read_text(encoding="utf-8")
    return _BlockParser(text).parse()


def resolve_ref(document, reference):
    if not reference.startswith("#/"):
        raise ValueError("Only local references are supported")
    current = document
    for part in reference[2:].split("/"):
        current = current[part.replace("~1", "/").replace("~0", "~")]
    return current


class SchemaValidator:
    """Validate JSON values against the OpenAPI schema keywords in the contract."""

    _IGNORED = {
        "default",
        "description",
        "examples",
        "title",
        "writeOnly",
    }

    def __init__(self, document):
        self.document = document

    def validate(self, value, schema, path="$"):
        if "$ref" in schema:
            return self.validate(
                value, resolve_ref(self.document, schema["$ref"]), path
            )
        if "anyOf" in schema:
            errors = []
            for option in schema["anyOf"]:
                try:
                    self.validate(value, option, path)
                    return
                except ContractViolation as error:
                    errors.append(str(error))
            raise ContractViolation(f"{path}: value matches no anyOf branch")
        if "const" in schema and not _same(value, schema["const"]):
            raise ContractViolation(f"{path}: value differs from const")
        if "enum" in schema and not any(
            _same(value, option) for option in schema["enum"]
        ):
            raise ContractViolation(f"{path}: value is not in enum")
        expected = schema.get("type")
        if expected is not None and not _matches_type(value, expected):
            raise ContractViolation(f"{path}: expected {expected}")
        if isinstance(value, str):
            if "minLength" in schema and len(value) < schema["minLength"]:
                raise ContractViolation(f"{path}: shorter than minLength")
            if "maxLength" in schema and len(value) > schema["maxLength"]:
                raise ContractViolation(f"{path}: longer than maxLength")
            if "pattern" in schema and not re.search(schema["pattern"], value):
                raise ContractViolation(f"{path}: does not match pattern")
            self._validate_format(value, schema.get("format"), path)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in schema and value < schema["minimum"]:
                raise ContractViolation(f"{path}: below minimum")
            if "maximum" in schema and value > schema["maximum"]:
                raise ContractViolation(f"{path}: above maximum")
        if isinstance(value, list):
            if "minItems" in schema and len(value) < schema["minItems"]:
                raise ContractViolation(f"{path}: fewer than minItems")
            if "maxItems" in schema and len(value) > schema["maxItems"]:
                raise ContractViolation(f"{path}: more than maxItems")
            if schema.get("uniqueItems"):
                encoded = [
                    json.dumps(item, ensure_ascii=False, sort_keys=True)
                    for item in value
                ]
                if len(set(encoded)) != len(encoded):
                    raise ContractViolation(f"{path}: duplicate items")
            if "items" in schema:
                for position, item in enumerate(value):
                    self.validate(item, schema["items"], f"{path}[{position}]")
        if isinstance(value, dict):
            for name in schema.get("required", ()):
                if name not in value:
                    raise ContractViolation(f"{path}: missing {name}")
            properties = schema.get("properties", {})
            for name, item in value.items():
                if name in properties:
                    self.validate(item, properties[name], f"{path}.{name}")
                elif schema.get("additionalProperties") is False:
                    raise ContractViolation(f"{path}: unexpected property")
        for keyword in schema:
            if keyword in self._IGNORED or keyword in _SUPPORTED:
                continue
            raise ContractViolation(f"{path}: unsupported schema keyword {keyword}")

    def _validate_format(self, value, format_name, path):
        if format_name == "date":
            try:
                date.fromisoformat(value)
            except ValueError:
                raise ContractViolation(f"{path}: invalid date") from None
        elif format_name == "date-time":
            try:
                parsed = datetime.fromisoformat(
                    value[:-1] + "+00:00" if value.endswith("Z") else value
                )
            except ValueError:
                raise ContractViolation(f"{path}: invalid date-time") from None
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ContractViolation(f"{path}: date-time lacks an offset")


_SUPPORTED = {
    "$ref",
    "additionalProperties",
    "anyOf",
    "const",
    "enum",
    "format",
    "items",
    "maxItems",
    "maxLength",
    "maximum",
    "minItems",
    "minLength",
    "minimum",
    "pattern",
    "properties",
    "required",
    "type",
    "uniqueItems",
}


def _same(left, right):
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return left == right


def _matches_type(value, expected):
    checks = {
        "string": lambda item: isinstance(item, str),
        "integer": lambda item: type(item) is int,
        "number": lambda item: (
            isinstance(item, (int, float)) and not isinstance(item, bool)
        ),
        "boolean": lambda item: isinstance(item, bool),
        "array": lambda item: isinstance(item, list),
        "object": lambda item: isinstance(item, dict),
        "null": lambda item: item is None,
    }
    return checks.get(expected, lambda _item: False)(value)


def example_value(example):
    if isinstance(example, dict) and "value" in example:
        return example["value"]
    return example


def content_examples(content):
    for media_type, media in content.items():
        schema = media.get("schema")
        if schema is None:
            continue
        if "example" in media:
            yield f"{media_type}.example", media["example"], schema
        for name, example in media.get("examples", {}).items():
            yield f"{media_type}.examples.{name}", example_value(example), schema


def iter_document_examples(document):
    """Yield (location, value, schema) for the top-level examples in a schema doc."""
    for name, schema in document.get("components", {}).get("schemas", {}).items():
        for position, example in enumerate(schema.get("examples", ())):
            yield f"components.schemas.{name}.examples[{position}]", example, schema
    for path, item in document.get("paths", {}).items():
        for method, operation in item.items():
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            base = f"{method.upper()} {path}"
            for parameter in operation.get("parameters", ()):
                resolved = (
                    resolve_ref(document, parameter["$ref"])
                    if "$ref" in parameter
                    else parameter
                )
                schema = resolved.get("schema")
                if schema is None:
                    continue
                if "example" in resolved:
                    yield (
                        f"{base} parameter {resolved['name']}",
                        resolved["example"],
                        schema,
                    )
                for position, example in enumerate(resolved.get("examples", ())):
                    yield (
                        f"{base} parameter {resolved['name']} examples[{position}]",
                        example_value(example),
                        schema,
                    )
            request = operation.get("requestBody")
            if request is not None:
                if "$ref" in request:
                    request = resolve_ref(document, request["$ref"])
                for name, value, schema in content_examples(request.get("content", {})):
                    yield f"{base} request {name}", value, schema
            for status, response in operation.get("responses", {}).items():
                if "$ref" in response:
                    response = resolve_ref(document, response["$ref"])
                for name, value, schema in content_examples(
                    response.get("content", {})
                ):
                    yield f"{base} {status} {name}", value, schema
    for name, response in document.get("components", {}).get("responses", {}).items():
        for media, value, schema in content_examples(response.get("content", {})):
            yield f"components.responses.{name} {media}", value, schema


def validate_document_examples(document):
    validator = SchemaValidator(document)
    checked = 0
    for location, value, schema in iter_document_examples(document):
        try:
            validator.validate(value, schema)
        except ContractViolation as error:
            raise ContractViolation(f"{location}: {error}") from None
        checked += 1
    return checked
