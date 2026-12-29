import logging
import re
from functools import lru_cache
from importlib import import_module
from typing import NamedTuple

from tree_sitter import Language, Parser

from app.parser.language import STRUCTURE

log = logging.getLogger(__name__)
KINDS = {
    "class": "class class_specifier class_definition class_declaration record_declaration",
    "interface": "interface_declaration trait_item protocol_declaration",
    "function": "function_definition function_declaration function_item function_expression arrow_function function",
    "method": "method method_definition method_declaration constructor_declaration singleton_method",
    "struct": "struct_item struct_specifier struct_declaration",
    "enum": "enum_item enum_declaration enum_specifier",
    "type": "type_spec type_definition type_alias_declaration type_item",
    "module": "module mod_item namespace_definition namespace_declaration impl_item internal_module",
    "import": "import_statement import_from_statement import_declaration use_declaration preproc_include using_directive namespace_use_declaration",
    "route": "expression_statement",
    "config": "pair block_mapping_pair rule_set element section create_table create_function create_view create_procedure",
}
NODE_KIND = {node: kind for kind, names in KINDS.items() for node in names.split()}


class Span(NamedTuple):
    start: int
    stop: int
    kind: str
    name: str


@lru_cache(None)
def grammar(lang):
    module, factory = {
        "typescript": ("typescript", "language_typescript"),
        "tsx": ("typescript", "language_tsx"),
        "php": ("php", "language_php"),
        "csharp": ("c_sharp", "language"),
    }.get(lang, (lang, "language"))
    return Language(getattr(import_module("tree_sitter_" + module), factory)())


def symbol(node):
    if node.type in ("arrow_function", "function_expression"):
        node = node.parent
    name = node.child_by_field_name("name") or node.child_by_field_name("key")
    if node.type == "impl_item":
        name = node.child_by_field_name("type")
    if node.type.startswith("create_"):
        name = next(
            (n for n in node.named_children if n.type == "object_reference"), name
        )
    decl = node.child_by_field_name("declarator")
    while decl:
        name = decl
        decl = decl.child_by_field_name("declarator")
    if (
        not name
        and node.named_children
        and node.type in ("element", "rule_set", "section")
    ):
        name = node.named_children[0]
    return name.text[:160].decode(errors="replace").strip('"') if name else ""


def markdown_fallback(lines):
    start = 0
    fence = None
    for i, line in enumerate(lines):
        if fence:
            if fence.fullmatch(line):
                yield Span(start, i + 1, "fenced_code_block", "")
                start, fence = i + 1, None
            continue
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        heading = re.match(r"^ {0,3}(#{1,6})\s+(.+)", line)
        if marker or heading or not line.strip():
            if start < i:
                yield Span(start, i, "paragraph", "")
            start = i + 1
            if marker:
                start = i
                fence = re.compile(r" {0,3}" + marker[1] + marker[1][0] + r"*\s*")
            elif heading:
                yield Span(i, i + 1, f"h{len(heading[1])}", heading[2].strip()[:160])
    if start < len(lines):
        yield Span(start, len(lines), "fenced_code_block" if fence else "paragraph", "")


def markdown_blocks(root):
    """Flatten section containers, leaving fenced examples and lists intact."""
    stack = list(reversed(root.named_children))
    while stack:
        node = stack.pop()
        if node.type == "section":
            stack.extend(reversed(node.named_children))
            continue
        kind, title = node.type, ""
        if kind in ("atx_heading", "setext_heading"):
            marker = node.named_children[0 if kind == "atx_heading" else -1]
            level = re.search(r"h([1-6])", marker.type)
            content = node.child_by_field_name("heading_content")
            if level and content:
                kind = "h" + level[1]
                title = " ".join(content.text.decode().split())[:160]
        stop = node.end_point.row + int(node.end_point.column > 0)
        yield Span(node.start_point.row, stop, kind, title)


def extract(root):
    stack = list(reversed(root.named_children))
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        kind = NODE_KIND.get(node.type)
        if (
            node.type == "statement"
            and node.named_children
            and node.named_children[0].type in ("select", "insert", "delete", "update")
        ):
            kind = "query"
        if not kind:
            continue
        name = symbol(node)
        if kind == "route":
            call = node.named_children[0] if node.named_children else None
            if not call or call.type != "call_expression":
                continue
            match = re.match(
                rb"""[\w.]+\.(get|post|put|patch|delete|use)\s*\(\s*['"]([^'"]+)""",
                call.text[:200],
            )
            if not match:
                continue
            name = match[2].decode(errors="replace")
        if node.type == "type_spec" and node.child_by_field_name("type"):
            kind = {"struct_type": "struct", "interface_type": "interface"}.get(
                node.child_by_field_name("type").type, kind
            )
        parent = node.parent
        if parent and parent.type in (
            "decorated_definition",
            "export_statement",
            "type_declaration",
            "template_declaration",
        ):
            node = parent
        stop = node.end_point.row + int(node.end_point.column > 0)
        yield Span(
            node.start_point.row, max(stop, node.start_point.row + 1), kind, name
        )
        if node.type == "decorated_definition":
            for child in node.named_children:
                if child.type == "decorator":
                    match = re.match(
                        rb"""@[\w.]+\.(get|post|delete|put|patch|route)\(\s*['"]([^'"]+)""",
                        child.text,
                    )
                    if match:
                        yield Span(
                            node.start_point.row,
                            stop,
                            "route",
                            match[2].decode(errors="replace"),
                        )


class CodeParser:
    def __init__(self):
        self.parsers = {}

    def parse(self, code, language, path):
        key = "tsx" if path.lower().endswith(".tsx") else language
        try:
            if key not in self.parsers:
                self.parsers[key] = Parser(grammar(key))
            root = self.parsers[key].parse(code.encode()).root_node
            if root.has_error:
                raise ValueError("syntax errors")
            if language == "markdown":
                return list(markdown_blocks(root)), "ast"
            return list(extract(root)), "ast"
        except Exception as exc:  # noqa: BLE001 - optional grammar failures must preserve the file
            log.warning(
                "Structural fallback path=%s language=%s reason=%s", path, key, exc
            )
        if language == "markdown":
            return list(markdown_fallback(code.split("\n"))), "structural"
        pattern = STRUCTURE.get(
            language,
            r".*?\b(?:function|class|interface|struct|enum|type|namespace)\s+|(?:[\w:*<>]+[ \t]+){1,6}(?=\w+\s*\()",
        )
        regex = re.compile(r"^\s*(?:" + pattern + r")([\w.$/-]*)", re.IGNORECASE)
        lines = code.split("\n")
        starts = [(i, m[1]) for i, line in enumerate(lines) if (m := regex.match(line))]
        return [
            Span(i, stop, "section", name)
            for (i, name), (stop, _) in zip(starts, starts[1:] + [(len(lines), "")])
        ], "structural"
