"""Lightweight pure-Python ECMAScript lexical tokenizer and structural inspector.

Used by frontend architectural invariant tests to inspect JavaScript ES modules
without relying on fragile raw-string or regex scans.

Supported syntax and limitations:
- Supported: line comments (`//`), block/JSDoc comments (`/* ... */`), single- and
  double-quoted string literals with escapes, template literals (`` `...` ``) with
  arbitrarily nested `${...}` expressions and nested braces/templates, numeric
  literals, identifiers/keywords, ES punctuators/operators, and regex literals
  (`/.../[flags]`) disambiguated from division (`/`, `/=`) via token context.
- Limitations: this is a lexical/structural inspector, not a full ECMAScript AST
  parser. It does not evaluate constant expressions, resolve runtime aliasing or
  reassignment, or parse JSX/TypeScript syntax.
- Fail-loud error handling: malformed inputs (unterminated comments, strings,
  template literals, or regex literals, and unbalanced `()` / `[]` / `{}` / `${}`)
  raise `JsSyntaxError` instead of being silently misparsed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

_REGEX_PRECEDING_KEYWORDS = frozenset(
    {
        "return",
        "case",
        "throw",
        "typeof",
        "void",
        "delete",
        "in",
        "instanceof",
        "of",
        "new",
        "yield",
        "await",
        "else",
        "do",
    }
)
_CONTROL_PAREN_KEYWORDS = frozenset({"if", "while", "for", "with"})
_OBJECT_LITERAL_PRECEDING_KEYWORDS = frozenset(
    {
        "return",
        "yield",
        "await",
        "throw",
        "case",
        "in",
        "of",
        "instanceof",
        "typeof",
        "void",
        "delete",
        "new",
        "default",
    }
)
_MULTI_CHAR_PUNCTS = (
    ">>>=",
    "===",
    "!==",
    ">>>",
    "...",
    "&&=",
    "||=",
    "??=",
    "**=",
    "<<=",
    ">>=",
    "=>",
    "&&",
    "||",
    "??",
    "?.",
    "++",
    "--",
    "<=",
    ">=",
    "==",
    "!=",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "**",
    "<<",
    ">>",
    "&=",
    "|=",
    "^=",
)
_JSDOC_TYPE_IMPORT_RE = re.compile(r"""import\(\s*["']([^"']+)["']\s*\)\.([A-Za-z0-9_$]+)""")


class JsSyntaxError(ValueError):
    """Raised when JavaScript source has malformed lexical or delimiter structure."""


@dataclass(frozen=True)
class JsToken:
    kind: str  # ident|number|string|template_*|regex|punct|comment
    value: str
    start: int
    end: int
    line: int


def _is_ident_start(ch: str) -> bool:
    return ch.isalpha() or ch in ("_", "$")


def _is_ident_part(ch: str) -> bool:
    return ch.isalnum() or ch in ("_", "$")


def unquote_js_string(raw: str) -> str:
    if len(raw) < 2 or raw[0] not in ("'", '"') or raw[-1] != raw[0]:
        raise JsSyntaxError(f"Invalid JS string literal: {raw!r}")
    out: list[str] = []
    i = 1
    end = len(raw) - 1
    while i < end:
        ch = raw[i]
        if ch == "\\" and i + 1 < end:
            nxt = raw[i + 1]
            escape_map = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "'": "'", '"': '"', "0": "\0"}
            out.append(escape_map.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _is_colon_statement_boundary(tokens: list[JsToken], delim_stack: list[tuple[str, int, bool]]) -> bool:
    """Return True when a trailing `:` ends a label or switch case/default rather than an object key or ternary."""
    # Inside parens, brackets, or an object literal, `:` is always an object property or ternary expression.
    if delim_stack and (delim_stack[-1][0] != "{" or not delim_stack[-1][2]):
        return False
    # At statement/block level, distinguish ternary `cond ? a : { ... }` from `label: { ... }` / `case x: { ... }`.
    nest = 0
    ternary_colons = 0
    for idx in range(len(tokens) - 2, -1, -1):
        tok = tokens[idx]
        if tok.kind == "punct":
            if tok.value in (")", "]", "}"):
                nest += 1
            elif tok.value in ("(", "[", "{"):
                if nest == 0:
                    return True
                nest -= 1
            elif nest == 0:
                if tok.value == ";":
                    return True
                if tok.value == ":":
                    ternary_colons += 1
                elif tok.value == "?":
                    if ternary_colons > 0:
                        ternary_colons -= 1
                    else:
                        return False
    return True


def _is_block_brace(tokens: list[JsToken], delim_stack: list[tuple[str, int, bool]]) -> bool:
    """Return True when `{` opens a block/body rather than an object literal expression."""
    prev = tokens[-1] if tokens else None
    if prev is None:
        return True
    if prev.kind == "punct":
        if prev.value in (")", "=>"):
            return True
        if prev.value in (";", "}"):
            return not delim_stack or delim_stack[-1][0] not in ("(", "[")
        if prev.value == ":":
            return _is_colon_statement_boundary(tokens, delim_stack)
        return False
    if prev.kind == "ident":
        return prev.value not in _OBJECT_LITERAL_PRECEDING_KEYWORDS
    return False


def _can_start_regex(
    prev: JsToken | None,
    prev_closed_control_paren: bool,
    prev_closed_block_brace: bool,
) -> bool:
    if prev is None:
        return True
    if prev.kind in ("template_head", "template_middle"):
        return True
    if prev.kind == "ident":
        return prev.value in _REGEX_PRECEDING_KEYWORDS
    if prev.kind == "punct":
        if prev.value == ")":
            return prev_closed_control_paren
        if prev.value == "}":
            return prev_closed_block_brace
        return prev.value not in ("]", "++", "--")
    return False


def tokenize_js(source: str, *, require_balanced: bool = True) -> tuple[tuple[JsToken, ...], tuple[JsToken, ...]]:
    """Tokenize JavaScript source into `(code_tokens, comment_tokens)`.

    Raises `JsSyntaxError` on unterminated comments/strings/templates/regexes
    and (when `require_balanced=True`) on unbalanced `()`, `[]`, `{}`, or `${}`.
    """
    tokens: list[JsToken] = []
    comments: list[JsToken] = []
    n = len(source)
    i = 0
    line = 1
    # Stack entries: (kind, open_line, meta)
    # kind in {"(", "[", "{", "${"}
    delim_stack: list[tuple[str, int, bool]] = []
    prev_closed_control_paren = False
    prev_closed_block_brace = False

    def scan_template(start_idx: int, start_line: int, is_continuation: bool) -> tuple[int, int]:
        """Scan template text starting right after opening `` ` `` or closing `}`."""
        nonlocal prev_closed_control_paren, prev_closed_block_brace
        j = start_idx
        cur_line = start_line
        tok_start = start_idx - 1
        while j < n:
            ch = source[j]
            if ch == "\\":
                if j + 1 >= n:
                    raise JsSyntaxError(f"Unterminated template literal escape at line {start_line}")
                if source[j + 1] == "\n":
                    cur_line += 1
                j += 2
                continue
            if ch == "`":
                kind = "template_tail" if is_continuation else "template_no_sub"
                tokens.append(JsToken(kind, source[tok_start : j + 1], tok_start, j + 1, start_line))
                prev_closed_control_paren = False
                prev_closed_block_brace = False
                return j + 1, cur_line
            if ch == "$" and j + 1 < n and source[j + 1] == "{":
                kind = "template_middle" if is_continuation else "template_head"
                tokens.append(JsToken(kind, source[tok_start : j + 2], tok_start, j + 2, start_line))
                delim_stack.append(("${", cur_line, False))
                prev_closed_control_paren = False
                prev_closed_block_brace = False
                return j + 2, cur_line
            if ch == "\n":
                cur_line += 1
            j += 1
        raise JsSyntaxError(f"Unterminated template literal starting at line {start_line}")

    while i < n:
        ch = source[i]

        # Whitespace
        if ch in (" ", "\t", "\r", "\n", "\f", "\v"):
            if ch == "\n":
                line += 1
            i += 1
            continue

        # Line comment
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            start = i
            start_line = line
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            comments.append(JsToken("comment", source[start:i], start, i, start_line))
            continue

        # Block / JSDoc comment
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            start = i
            start_line = line
            i += 2
            closed = False
            while i + 1 < n:
                if source[i] == "*" and source[i + 1] == "/":
                    i += 2
                    closed = True
                    break
                if source[i] == "\n":
                    line += 1
                i += 1
            if not closed:
                raise JsSyntaxError(f"Unterminated block comment starting at line {start_line}")
            comments.append(JsToken("comment", source[start:i], start, i, start_line))
            continue

        # String literal
        if ch in ("'", '"'):
            quote = ch
            start = i
            start_line = line
            i += 1
            closed = False
            while i < n:
                cur = source[i]
                if cur == "\\":
                    if i + 1 >= n:
                        raise JsSyntaxError(f"Unterminated string escape at line {start_line}")
                    if source[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                if cur == quote:
                    i += 1
                    closed = True
                    break
                if cur == "\n":
                    raise JsSyntaxError(f"Unterminated string literal at line {start_line}")
                i += 1
            if not closed:
                raise JsSyntaxError(f"Unterminated string literal starting at line {start_line}")
            tokens.append(JsToken("string", source[start:i], start, i, start_line))
            prev_closed_control_paren = False
            prev_closed_block_brace = False
            continue

        # Template literal start
        if ch == "`":
            i, line = scan_template(i + 1, line, is_continuation=False)
            continue

        # Closing brace: might resume a template literal `${...}`
        if ch == "}":
            if delim_stack and delim_stack[-1][0] == "${":
                delim_stack.pop()
                i, line = scan_template(i + 1, line, is_continuation=True)
                continue
            closed_block = False
            if require_balanced:
                if not delim_stack or delim_stack[-1][0] != "{":
                    raise JsSyntaxError(f"Unmatched '}}' at line {line}")
                _, _, closed_block = delim_stack.pop()
            elif delim_stack and delim_stack[-1][0] == "{":
                _, _, closed_block = delim_stack.pop()
            tokens.append(JsToken("punct", "}", i, i + 1, line))
            prev_closed_control_paren = False
            prev_closed_block_brace = closed_block
            i += 1
            continue

        # Regex literal vs division operator
        if ch == "/":
            prev = tokens[-1] if tokens else None
            if _can_start_regex(prev, prev_closed_control_paren, prev_closed_block_brace):
                start = i
                start_line = line
                i += 1
                in_class = False
                closed = False
                while i < n:
                    cur = source[i]
                    if cur == "\\":
                        if i + 1 >= n or source[i + 1] == "\n":
                            raise JsSyntaxError(f"Unterminated regex escape at line {start_line}")
                        i += 2
                        continue
                    if cur == "\n":
                        raise JsSyntaxError(f"Unterminated regex literal at line {start_line}")
                    if cur == "[":
                        in_class = True
                    elif cur == "]" and in_class:
                        in_class = False
                    elif cur == "/" and not in_class:
                        i += 1
                        closed = True
                        break
                    i += 1
                if not closed:
                    raise JsSyntaxError(f"Unterminated regex literal starting at line {start_line}")
                while i < n and source[i].isalpha():
                    i += 1
                tokens.append(JsToken("regex", source[start:i], start, i, start_line))
                prev_closed_control_paren = False
                prev_closed_block_brace = False
                continue

        # Numeric literal
        if ch.isdigit() or (ch == "." and i + 1 < n and source[i + 1].isdigit()):
            start = i
            start_line = line
            if ch == "0" and i + 1 < n and source[i + 1] in ("x", "X", "b", "B", "o", "O"):
                i += 2
                while i < n and (source[i].isalnum() or source[i] == "_"):
                    i += 1
            else:
                while i < n and (source[i].isdigit() or source[i] == "_"):
                    i += 1
                if i < n and source[i] == ".":
                    i += 1
                    while i < n and (source[i].isdigit() or source[i] == "_"):
                        i += 1
                if i < n and source[i] in ("e", "E"):
                    i += 1
                    if i < n and source[i] in ("+", "-"):
                        i += 1
                    while i < n and (source[i].isdigit() or source[i] == "_"):
                        i += 1
            if i < n and source[i] == "n":
                i += 1
            tokens.append(JsToken("number", source[start:i], start, i, start_line))
            prev_closed_control_paren = False
            prev_closed_block_brace = False
            continue

        # Identifier / keyword
        if _is_ident_start(ch):
            start = i
            start_line = line
            i += 1
            while i < n and _is_ident_part(source[i]):
                i += 1
            tokens.append(JsToken("ident", source[start:i], start, i, start_line))
            prev_closed_control_paren = False
            prev_closed_block_brace = False
            continue

        # Multi-character punctuators
        matched_punct: str | None = None
        for op in _MULTI_CHAR_PUNCTS:
            if source.startswith(op, i):
                matched_punct = op
                break
        if matched_punct is not None:
            tokens.append(JsToken("punct", matched_punct, i, i + len(matched_punct), line))
            prev_closed_control_paren = False
            prev_closed_block_brace = False
            i += len(matched_punct)
            continue

        # Single-character punctuators and delimiters
        if ch in ("(", "[", "{"):
            prev_tok = tokens[-1] if tokens else None
            if ch == "(":
                meta = prev_tok is not None and prev_tok.kind == "ident" and prev_tok.value in _CONTROL_PAREN_KEYWORDS
            elif ch == "{":
                meta = _is_block_brace(tokens, delim_stack)
            else:
                meta = False
            delim_stack.append((ch, line, meta))
            tokens.append(JsToken("punct", ch, i, i + 1, line))
            prev_closed_control_paren = False
            prev_closed_block_brace = False
            i += 1
            continue

        if ch in (")", "]"):
            expected = "(" if ch == ")" else "["
            closed_control = False
            if require_balanced:
                if not delim_stack or delim_stack[-1][0] != expected:
                    raise JsSyntaxError(f"Unmatched '{ch}' at line {line}")
                _, _, closed_control = delim_stack.pop()
            elif delim_stack and delim_stack[-1][0] == expected:
                _, _, closed_control = delim_stack.pop()
            tokens.append(JsToken("punct", ch, i, i + 1, line))
            prev_closed_control_paren = ch == ")" and closed_control
            prev_closed_block_brace = False
            i += 1
            continue

        tokens.append(JsToken("punct", ch, i, i + 1, line))
        prev_closed_control_paren = False
        prev_closed_block_brace = False
        i += 1

    if require_balanced and delim_stack:
        open_kind, open_line, _ = delim_stack[-1]
        raise JsSyntaxError(f"Unclosed '{open_kind}' starting at line {open_line}")

    return tuple(tokens), tuple(comments)


def _tokens_match(actual: JsToken, expected: JsToken) -> bool:
    if actual.kind != expected.kind:
        return False
    if actual.kind == "string":
        return unquote_js_string(actual.value) == unquote_js_string(expected.value)
    return actual.value == expected.value


def _find_matching_delimiter(tokens: tuple[JsToken, ...], open_idx: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for idx in range(open_idx, len(tokens)):
        tok = tokens[idx]
        if tok.kind == "punct" and tok.value == open_ch:
            depth += 1
        elif tok.kind == "punct" and tok.value == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    raise JsSyntaxError(f"Unmatched '{open_ch}' at line {tokens[open_idx].line}")


class JsScope:
    """Structured query view over a slice of non-comment JavaScript code tokens."""

    def __init__(self, tokens: tuple[JsToken, ...], comments: tuple[JsToken, ...] = ()) -> None:
        self.tokens = tokens
        self.comments = comments

    def has_identifier(self, name: str) -> bool:
        return any(tok.kind == "ident" and tok.value == name for tok in self.tokens)

    def has_string_containing(self, substring: str) -> bool:
        return any(tok.kind == "string" and substring in unquote_js_string(tok.value) for tok in self.tokens)

    def has_template_containing(self, substring: str) -> bool:
        return any(
            tok.kind in ("template_no_sub", "template_head", "template_middle", "template_tail")
            and substring in tok.value
            for tok in self.tokens
        )

    def has_comment_containing(self, substring: str) -> bool:
        return any(substring in tok.value for tok in self.comments)

    def contains_sequence(self, snippet: str) -> bool:
        expected, _ = tokenize_js(snippet, require_balanced=False)
        if not expected:
            return False
        m = len(expected)
        limit = len(self.tokens) - m + 1
        return any(all(_tokens_match(self.tokens[i + j], expected[j]) for j in range(m)) for i in range(max(0, limit)))

    def _call_open_paren_indices(self, callee: str) -> list[int]:
        parts = callee.split(".")
        indices: list[int] = []
        tokens = self.tokens
        n = len(tokens)
        for i in range(n):
            if tokens[i].kind != "ident" or tokens[i].value != parts[0]:
                continue
            # Avoid matching property access `other.foo(...)` when searching for bare `foo(...)`
            if i > 0 and tokens[i - 1].kind == "punct" and tokens[i - 1].value in (".", "?."):
                continue
            pos = i + 1
            matched = True
            for part in parts[1:]:
                if (
                    pos + 1 < n
                    and tokens[pos].kind == "punct"
                    and tokens[pos].value in (".", "?.")
                    and tokens[pos + 1].kind == "ident"
                    and tokens[pos + 1].value == part
                ):
                    pos += 2
                else:
                    matched = False
                    break
            if matched and pos < n and tokens[pos].kind == "punct" and tokens[pos].value == "(":
                indices.append(pos)
        return indices

    def has_call(self, callee: str) -> bool:
        return bool(self._call_open_paren_indices(callee))

    def call_arguments(self, callee: str) -> list[list[tuple[JsToken, ...]]]:
        """Return argument token slices for every call to `callee(...)`."""
        calls: list[list[tuple[JsToken, ...]]] = []
        for open_idx in self._call_open_paren_indices(callee):
            close_idx = _find_matching_delimiter(self.tokens, open_idx, "(", ")")
            args: list[tuple[JsToken, ...]] = []
            cur: list[JsToken] = []
            depth = 0
            for tok in self.tokens[open_idx + 1 : close_idx]:
                if tok.kind == "punct" and tok.value in ("(", "[", "{"):
                    depth += 1
                elif tok.kind == "punct" and tok.value in (")", "]", "}"):
                    depth -= 1
                elif tok.kind == "punct" and tok.value == "," and depth == 0:
                    args.append(tuple(cur))
                    cur = []
                    continue
                cur.append(tok)
            if cur or args:
                args.append(tuple(cur))
            calls.append(args)
        return calls

    def has_top_level_call(self, callee: str) -> bool:
        """Return True if `callee(...)` is invoked at brace depth 0."""
        call_opens = set(self._call_open_paren_indices(callee))
        if not call_opens:
            return False
        brace_depth = 0
        for idx, tok in enumerate(self.tokens):
            if tok.kind == "punct" and tok.value == "{":
                brace_depth += 1
            elif tok.kind == "punct" and tok.value == "}":
                brace_depth = max(0, brace_depth - 1)
            elif idx in call_opens and brace_depth == 0:
                return True
        return False

    def has_member_access(self, obj: str, prop: str) -> bool:
        tokens = self.tokens
        for i in range(len(tokens) - 2):
            if tokens[i].kind != "ident" or tokens[i].value != obj:
                continue
            if i > 0 and tokens[i - 1].kind == "punct" and tokens[i - 1].value in (".", "?."):
                continue
            if (
                tokens[i + 1].kind == "punct"
                and tokens[i + 1].value in (".", "?.")
                and tokens[i + 2].kind == "ident"
                and tokens[i + 2].value == prop
            ):
                return True
        return False

    def has_template_interpolation(self, chunk_suffix: str, expr_snippet: str) -> bool:
        """Return True when a template chunk ends with `<chunk_suffix>${` followed by `expr_snippet`."""
        expected_expr, _ = tokenize_js(expr_snippet, require_balanced=False)
        if not expected_expr:
            return False
        m = len(expected_expr)
        for i, tok in enumerate(self.tokens):
            if tok.kind not in ("template_head", "template_middle"):
                continue
            if not tok.value.endswith(f"{chunk_suffix}${{"):
                continue
            if i + m < len(self.tokens) and all(
                _tokens_match(self.tokens[i + 1 + j], expected_expr[j]) for j in range(m)
            ):
                return True
        return False


class JsModule(JsScope):
    """Parsed JavaScript ES module with import/export, function, and JSDoc queries."""

    def __init__(self, source: str) -> None:
        tokens, comments = tokenize_js(source, require_balanced=True)
        super().__init__(tokens, comments)

    def static_imports(self) -> list[str]:
        """Return module specifiers from static ES `import` statements."""
        specifiers: list[str] = []
        tokens = self.tokens
        n = len(tokens)
        i = 0
        while i < n:
            tok = tokens[i]
            if tok.kind == "ident" and tok.value == "import":
                # Ignore `obj.import` and dynamic `import(...)` and `import.meta`
                if i > 0 and tokens[i - 1].kind == "punct" and tokens[i - 1].value in (".", "?."):
                    i += 1
                    continue
                if i + 1 < n and tokens[i + 1].kind == "punct" and tokens[i + 1].value in ("(", "."):
                    i += 1
                    continue
                # Side-effect import: `import "./foo.js"`
                if i + 1 < n and tokens[i + 1].kind == "string":
                    specifiers.append(unquote_js_string(tokens[i + 1].value))
                    i += 2
                    continue
                # Standard import: `import ... from "./foo.js"`
                j = i + 1
                while j < n:
                    if (
                        tokens[j].kind == "ident"
                        and tokens[j].value == "from"
                        and j + 1 < n
                        and tokens[j + 1].kind == "string"
                    ):
                        specifiers.append(unquote_js_string(tokens[j + 1].value))
                        i = j + 1
                        break
                    if tokens[j].kind == "punct" and tokens[j].value == ";":
                        i = j
                        break
                    j += 1
            i += 1
        return specifiers

    def dynamic_imports(self) -> list[tuple[JsToken, ...]]:
        """Return argument token slices for every dynamic `import(...)` expression."""
        results: list[tuple[JsToken, ...]] = []
        tokens = self.tokens
        for i, tok in enumerate(tokens):
            if tok.kind != "ident" or tok.value != "import":
                continue
            if i > 0 and tokens[i - 1].kind == "punct" and tokens[i - 1].value in (".", "?."):
                continue
            if i + 1 < len(tokens) and tokens[i + 1].kind == "punct" and tokens[i + 1].value == "(":
                close_idx = _find_matching_delimiter(tokens, i + 1, "(", ")")
                results.append(tokens[i + 2 : close_idx])
        return results

    def has_dynamic_import(self) -> bool:
        return bool(self.dynamic_imports())

    def exported_bindings(self) -> list[tuple[str, str]]:
        """Return `(kind, name)` pairs for `export [async] function/const/let/var/class <name>`."""
        bindings: list[tuple[str, str]] = []
        tokens = self.tokens
        n = len(tokens)
        i = 0
        while i < n:
            if tokens[i].kind == "ident" and tokens[i].value == "export":
                j = i + 1
                if j < n and tokens[j].kind == "ident" and tokens[j].value == "default":
                    j += 1
                if j < n and tokens[j].kind == "ident" and tokens[j].value == "async":
                    j += 1
                if (
                    j + 1 < n
                    and tokens[j].kind == "ident"
                    and tokens[j].value in ("function", "const", "let", "var", "class")
                    and tokens[j + 1].kind == "ident"
                ):
                    bindings.append((tokens[j].value, tokens[j + 1].value))
            i += 1
        return bindings

    def function_body(self, name: str, *, exported: bool | None = None) -> JsScope:
        """Extract the brace-matched body of `[export] [default] [async] function <name>(...) { ... }`."""
        tokens = self.tokens
        n = len(tokens)
        for i, tok in enumerate(tokens):
            if tok.kind != "ident" or tok.value != "function":
                continue
            if i + 1 >= n or tokens[i + 1].kind != "ident" or tokens[i + 1].value != name:
                continue
            # Check export status by looking back past optional `async` / `default`
            k = i - 1
            if k >= 0 and tokens[k].kind == "ident" and tokens[k].value == "async":
                k -= 1
            if k >= 0 and tokens[k].kind == "ident" and tokens[k].value == "default":
                k -= 1
            is_exported = k >= 0 and tokens[k].kind == "ident" and tokens[k].value == "export"
            if exported is not None and is_exported != exported:
                continue
            paren_idx = i + 2
            if paren_idx >= n or tokens[paren_idx].kind != "punct" or tokens[paren_idx].value != "(":
                continue
            close_paren = _find_matching_delimiter(tokens, paren_idx, "(", ")")
            brace_idx = close_paren + 1
            if brace_idx >= n or tokens[brace_idx].kind != "punct" or tokens[brace_idx].value != "{":
                continue
            close_brace = _find_matching_delimiter(tokens, brace_idx, "{", "}")
            return JsScope(tokens[brace_idx + 1 : close_brace])
        raise LookupError(f"Function {name!r} (exported={exported!r}) not found")

    def jsdoc_type_imports(self, suffix: str = "api-v1.d.ts") -> list[tuple[str, str]]:
        """Extract `(relative_path, TypeName)` from JSDoc/block comment `import("...").TypeName` tags."""
        found: list[tuple[str, str]] = []
        for comment in self.comments:
            if not comment.value.startswith("/*"):
                continue
            for rel_target, type_name in _JSDOC_TYPE_IMPORT_RE.findall(comment.value):
                if rel_target.endswith(suffix):
                    found.append((rel_target, type_name))
        return found


@cache
def parse_js_module(path: Path) -> JsModule:
    return JsModule(path.read_text(encoding="utf-8"))
