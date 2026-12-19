"""Checks that the published contract, runtime schema and examples agree."""

import unittest

from dentcourse.api import app
from pilot_contract import (
    SchemaValidator,
    content_examples,
    example_value,
    load_contract,
    resolve_ref,
    validate_document_examples,
)


METHODS = {"get", "post", "put", "patch", "delete"}


def operation_parameters(document, operation):
    result = {}
    for parameter in operation.get("parameters", ()):
        resolved = (
            resolve_ref(document, parameter["$ref"])
            if "$ref" in parameter
            else parameter
        )
        result[(resolved["in"], resolved["name"])] = resolved
    return result


def parameter_examples(parameter):
    if "example" in parameter:
        yield parameter["example"]
    for example in parameter.get("examples", ()):
        yield example_value(example)


def media_examples(media):
    yield from (value for _name, value, _schema in content_examples({"m": media}))


class PublishedContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pilot = load_contract()
        cls.runtime = app.openapi()
        cls.pilot_validator = SchemaValidator(cls.pilot)
        cls.runtime_validator = SchemaValidator(cls.runtime)

    def validate_both(self, value, pilot_schema, runtime_schema, location):
        for label, schema, validator in (
            ("pilot", pilot_schema, self.pilot_validator),
            ("runtime", runtime_schema, self.runtime_validator),
        ):
            if schema is None:
                continue
            with self.subTest(location=location, schema=label):
                try:
                    validator.validate(value, schema)
                except AssertionError as error:
                    self.fail(f"{location} [{label}]: {error}")

    def test_operations_parameters_and_responses_match(self):
        self.assertEqual(set(self.pilot["paths"]), set(self.runtime["paths"]))
        for path in sorted(self.pilot["paths"]):
            pilot_item = self.pilot["paths"][path]
            runtime_item = self.runtime["paths"][path]
            pilot_methods = {method for method in pilot_item if method in METHODS}
            runtime_methods = {method for method in runtime_item if method in METHODS}
            self.assertEqual(pilot_methods, runtime_methods, path)
            for method in sorted(pilot_methods):
                pilot_op = pilot_item[method]
                runtime_op = runtime_item[method]
                with self.subTest(method=method.upper(), path=path):
                    self.assertEqual(
                        set(pilot_op["responses"]),
                        set(runtime_op["responses"]),
                        "response codes",
                    )
                    self.assertEqual(
                        pilot_op.get("security"), runtime_op.get("security")
                    )
                    pilot_params = operation_parameters(self.pilot, pilot_op)
                    runtime_params = operation_parameters(self.runtime, runtime_op)
                    self.assertEqual(
                        {
                            key: bool(value.get("required", False))
                            for key, value in pilot_params.items()
                        },
                        {
                            key: bool(value.get("required", False))
                            for key, value in runtime_params.items()
                        },
                        "parameters",
                    )
                    pilot_body = pilot_op.get("requestBody")
                    runtime_body = runtime_op.get("requestBody")
                    self.assertEqual(pilot_body is not None, runtime_body is not None)
                    if pilot_body is not None:
                        pilot_media = set(pilot_body.get("content", {}))
                        runtime_media = set(runtime_body.get("content", {}))
                        self.assertEqual(pilot_media, runtime_media, "request media")
                        self.assertEqual(
                            bool(pilot_body.get("required", False)),
                            bool(runtime_body.get("required", False)),
                        )
                    for status in pilot_op["responses"]:
                        pilot_response = pilot_op["responses"][status]
                        runtime_response = runtime_op["responses"][status]
                        if "$ref" in pilot_response:
                            pilot_response = resolve_ref(
                                self.pilot, pilot_response["$ref"]
                            )
                        if "$ref" in runtime_response:
                            runtime_response = resolve_ref(
                                self.runtime, runtime_response["$ref"]
                            )
                        pilot_content = pilot_response.get("content", {})
                        runtime_content = runtime_response.get("content", {})
                        self.assertEqual(
                            set(pilot_content),
                            set(runtime_content),
                            f"{status} response media",
                        )
                        self.assertEqual(
                            set(pilot_response.get("headers", {})),
                            set(runtime_response.get("headers", {})),
                            f"{status} response headers",
                        )

    def test_published_examples_match_own_schemas(self):
        self.assertGreater(validate_document_examples(self.pilot), 0)
        self.assertGreater(validate_document_examples(self.runtime), 0)

    def test_examples_match_both_published_schemas(self):
        checked = 0
        for path, pilot_item in self.pilot["paths"].items():
            runtime_item = self.runtime["paths"][path]
            for method, pilot_op in pilot_item.items():
                if method not in METHODS:
                    continue
                runtime_op = runtime_item[method]
                location = f"{method.upper()} {path}"
                pilot_params = operation_parameters(self.pilot, pilot_op)
                runtime_params = operation_parameters(self.runtime, runtime_op)
                for key in set(pilot_params) & set(runtime_params):
                    pilot_param = pilot_params[key]
                    runtime_param = runtime_params[key]
                    for value in (
                        *parameter_examples(pilot_param),
                        *parameter_examples(runtime_param),
                    ):
                        self.validate_both(
                            value,
                            pilot_param.get("schema"),
                            runtime_param.get("schema"),
                            f"{location} parameter {key[1]}",
                        )
                        checked += 1
                pilot_body = pilot_op.get("requestBody")
                runtime_body = runtime_op.get("requestBody")
                if pilot_body is not None and runtime_body is not None:
                    for media_type, pilot_media in pilot_body["content"].items():
                        runtime_media = runtime_body["content"][media_type]
                        for name, value, schema in (
                            *content_examples({media_type: pilot_media}),
                            *content_examples({media_type: runtime_media}),
                        ):
                            self.validate_both(
                                value,
                                pilot_media.get("schema"),
                                runtime_media.get("schema"),
                                f"{location} request {name}",
                            )
                            checked += 1
                for status, pilot_ref in pilot_op["responses"].items():
                    runtime_ref = runtime_op["responses"][status]
                    pilot_response = (
                        resolve_ref(self.pilot, pilot_ref["$ref"])
                        if "$ref" in pilot_ref
                        else pilot_ref
                    )
                    runtime_response = (
                        resolve_ref(self.runtime, runtime_ref["$ref"])
                        if "$ref" in runtime_ref
                        else runtime_ref
                    )
                    pilot_content = pilot_response.get("content", {})
                    runtime_content = runtime_response.get("content", {})
                    for media_type in set(pilot_content) & set(runtime_content):
                        pilot_media = pilot_content[media_type]
                        runtime_media = runtime_content[media_type]
                        for name, value, schema in (
                            *content_examples({media_type: pilot_media}),
                            *content_examples({media_type: runtime_media}),
                        ):
                            self.validate_both(
                                value,
                                pilot_media.get("schema"),
                                runtime_media.get("schema"),
                                f"{location} {status} {name}",
                            )
                            checked += 1
        self.assertGreater(checked, 200)


if __name__ == "__main__":
    unittest.main()
