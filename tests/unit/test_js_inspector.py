"""Unit tests for the pure-Python JavaScript lexical and structural inspector."""

from __future__ import annotations

import unittest

import pytest

from tests.support.oracles.js_inspector import JsModule, JsSyntaxError

pytestmark = [pytest.mark.domain_architecture, pytest.mark.quick]


class JsTokenizerUnitTests(unittest.TestCase):
    def test_comments_and_strings_do_not_trigger_code_queries(self):
        mod = JsModule(
            """
            // import { fake } from "./screens/fake.js";
            /* location.hash = "#x"; JSON.stringify(obj); export let stoppers = []; */
            const msg = "location.replace('/x') and 'JSON.stringify(1)' and \\"escaped\\"";
            const single = 'import "./screens/bad.js"';
            export function realFn() { return msg + single; }
            """
        )
        self.assertEqual(mod.static_imports(), [])
        self.assertFalse(mod.has_member_access("location", "hash"))
        self.assertFalse(mod.has_call("location.replace"))
        self.assertFalse(mod.has_call("JSON.stringify"))
        self.assertEqual(mod.exported_bindings(), [("function", "realFn")])

    def test_template_literals_with_nested_expressions_and_braces(self):
        mod = JsModule(
            """
            function build(currentWorkspace, n) {
              const nested = `outer ${fn({ a: `inner ${n}` })}`;
              const manual = `/workspaces/${encodeURIComponent(currentWorkspace)}/items`;
              return `${nested}:${manual}`;
            }
            """
        )
        self.assertTrue(mod.has_template_interpolation("/workspaces/", "encodeURIComponent(currentWorkspace)"))
        self.assertTrue(mod.function_body("build").has_call("fn"))

    def test_regex_literals_are_distinguished_from_division(self):
        mod = JsModule(
            """
            export function check(x, y, s) {
              const ratio = (x + y) / 2 / y;
              const objPropDiv = ({ value: 10 }).value / 2;
              const objExprDiv = { value: 10 } / 2 / y;
              const nestedObjDiv = { inner: { value: 10 } / 2 }.inner / 2;
              const ternaryObjDiv = x > 0 ? { a: 1 } : { b: 2 } / 2;
              const pat = /a\\/b[\\/]c/gi;
              if (x > 0) /foo/.test(s);
              if (y > 0) { doWork(); } /bar/g.test(s);
              label: { doWork(); } /lbl/g.test(s);
              switch (x) {
                case 1: { doWork(); } /caseRe/.test(s); break;
                default: { doWork(); } /defaultRe/.test(s); break;
              }
              return pat.test(s) ? ratio + objPropDiv + objExprDiv + nestedObjDiv + ternaryObjDiv : 0;
            }
            """
        )
        regex_tokens = [t.value for t in mod.tokens if t.kind == "regex"]
        self.assertEqual(
            regex_tokens,
            [r"/a\/b[\/]c/gi", "/foo/", "/bar/g", "/lbl/g", "/caseRe/", "/defaultRe/"],
        )
        body = mod.function_body("check", exported=True)
        self.assertTrue(body.has_call("pat.test"))
        self.assertTrue(body.has_call("doWork"))

    def test_function_body_uses_brace_matching_with_nested_blocks(self):
        mod = JsModule(
            """
            function first() {
              const s = "} not a brace";
              function inner() { return { ok: true }; }
              return inner() && helperA(s);
            }
            export async function second() {
              return helperB();
            }
            """
        )
        first_body = mod.function_body("first", exported=False)
        second_body = mod.function_body("second", exported=True)
        self.assertTrue(first_body.has_call("helperA"))
        self.assertFalse(first_body.has_call("helperB"))
        self.assertTrue(second_body.has_call("helperB"))
        self.assertFalse(second_body.has_call("helperA"))

    def test_jsdoc_type_imports_only_inspect_block_comments(self):
        mod = JsModule(
            """
            /** @typedef {import("../../docs/generated/api-v1.d.ts").TaskResponse} TaskResponse */
            const notJsdoc = 'import("../../docs/generated/api-v1.d.ts").FakeType';
            // import("../../docs/generated/api-v1.d.ts").LineCommentType
            """
        )
        self.assertEqual(
            mod.jsdoc_type_imports("api-v1.d.ts"),
            [("../../docs/generated/api-v1.d.ts", "TaskResponse")],
        )

    def test_top_level_call_distinguishes_module_scope_from_function_body(self):
        safe = JsModule("export function init() { refreshKnowledgePresets(); }")
        unsafe = JsModule("export function init() {}\n  refreshKnowledgePresets();\n")
        self.assertFalse(safe.has_top_level_call("refreshKnowledgePresets"))
        self.assertTrue(unsafe.has_top_level_call("refreshKnowledgePresets"))

    def test_malformed_inputs_raise_js_syntax_error(self):
        malformed_samples = [
            "/* unterminated block comment",
            'const s = "unterminated string;',
            "const t = `unterminated template ${x;",
            "const r = /unterminated_regex\n;",
            "export function broken() { if (true) { return 1; }",
            "export function extraClose() { return 1; }}",
        ]
        for sample in malformed_samples:
            with self.subTest(sample=sample), self.assertRaises(JsSyntaxError):
                JsModule(sample)
