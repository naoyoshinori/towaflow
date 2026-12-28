import unittest

import pytest

from towaflow.infra.redaction import MASK, is_sensitive_name, redact_argv, redact_mapping, redact_text, redact_value

pytestmark = [pytest.mark.domain_platform, pytest.mark.quick]


class SensitiveNameTests(unittest.TestCase):
    def test_names_are_recognised_by_their_words_in_any_style(self):
        for name in (
            "authorization", "Authorization", "Cookie", "Set-Cookie", "token", "api_token", "launchToken", "X-Api-Key",
            "apiKey", "api_key", "password", "OPENCODE_SERVER_PASSWORD", "client_secret", "credentials", "private_key",
            "startup_token", "access-key",
        ):  # fmt: skip
            self.assertTrue(is_sensitive_name(name), name)

    def test_ordinary_names_are_not(self):
        for name in ("name", "title", "permissions", "key", "tokenizer_model" and "model", "created_at", "workspace"):
            self.assertFalse(is_sensitive_name(name), name)


class MappingTests(unittest.TestCase):
    def test_nested_dictionaries_and_lists_are_covered_and_the_input_is_not_changed(self):
        original = {"a": {"b": [{"Authorization": "Bearer abcdefgh"}, {"ok": 1}], "password": "x"}, "n": None}
        result = redact_mapping(original)
        self.assertEqual(result, {"a": {"b": [{"Authorization": MASK}, {"ok": 1}], "password": MASK}, "n": None})
        self.assertEqual(original["a"]["password"], "x")

    def test_a_missing_secret_stays_missing_and_other_values_keep_their_type(self):
        result = redact_mapping({"token": None, "count": 3, "flag": True, "ids": [1, 2], "pair": ("a", "b")})
        self.assertEqual(result, {"token": None, "count": 3, "flag": True, "ids": [1, 2], "pair": ("a", "b")})

    def test_extra_sensitive_keys_are_added_to_the_default_ones(self):
        self.assertEqual(
            redact_mapping({"pin": "1234", "name": "x"}, sensitive_keys={"PIN"}), {"pin": MASK, "name": "x"}
        )

    def test_the_shape_of_a_text_value_is_masked_whatever_its_key(self):
        result = redact_mapping({"message": "failed with Bearer abcdefghijkl and password=hunter2"})
        self.assertNotIn("abcdefghijkl", result["message"])
        self.assertNotIn("hunter2", result["message"])


class TextTests(unittest.TestCase):
    def test_url_credentials_and_query_secrets(self):
        text = redact_text("GET http://user:pw@host:8080/a?token=abc&page=2 failed")
        self.assertEqual(text, f"GET http://{MASK}@host:8080/a?token={MASK}&page=2 failed")

    def test_authorization_headers_and_assignments(self):
        self.assertEqual(redact_text("Authorization: Bearer abcdefgh1234"), f"Authorization: {MASK}")
        self.assertNotIn("sk-123456", redact_text("api_key=sk-123456 next"))
        self.assertNotIn("s3cr3t", redact_text('{"password": "s3cr3t"}'))
        self.assertNotIn("abcd1234", redact_text("Cookie: sid=abcd1234"))

    def test_a_permission_name_is_not_a_secret(self):
        self.assertEqual(redact_text("missing permission: tokens"), "missing permission: tokens")

    def test_plain_text_and_already_masked_text_are_unchanged(self):
        for text in ("", "the Job failed", f"token={MASK}", "path /a/b?page=2"):
            self.assertEqual(redact_text(text), text)


class ArgvTests(unittest.TestCase):
    def test_a_secret_option_loses_its_value_in_both_spellings(self):
        self.assertEqual(
            redact_argv(
                ["agent", "--token", "abc", "--password=pw", "--access-token", "t", "--model", "gpt", "-p", "hello"]
            ),
            ["agent", "--token", MASK, "--password=" + MASK, "--access-token", MASK, "--model", "gpt", "-p", "hello"],
        )

    def test_a_list_inside_a_mapping_is_treated_as_arguments(self):
        self.assertEqual(redact_value({"options": ["--api-key", "k"]}), {"options": ["--api-key", MASK]})


class OptionsTextTests(unittest.TestCase):
    def test_options_typed_as_text_lose_a_secret_value_and_keep_the_rest(self):
        from towaflow.infra.redaction import redact_options

        self.assertEqual(redact_options("run --model gpt-5"), "run --model gpt-5")
        self.assertEqual(redact_options("--api-key abc123 --name 'a b'"), "--api-key *** --name 'a b'")
        self.assertEqual(redact_options("--token=abc123"), "--token=***")
        self.assertNotIn("abc123", redact_options("--x 'open --token abc123"))  # not valid options: scanned as text

    def test_the_option_fields_of_a_mapping_are_masked_by_their_content(self):
        masked = redact_mapping({"options": "--password hunter2 run", "name": "n"})
        self.assertEqual(masked["options"], "--password *** run")
