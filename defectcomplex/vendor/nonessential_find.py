"""
优先使用 AST-assisted detector；如果 javalang 未安装或 AST 解析失败，会 fallback 到原来的保守 token/regex 版本

"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:
    import javalang  # type: ignore
    from javalang.ast import Node as JavaLangNode  # type: ignore
    HAS_JAVALANG = True
except Exception:  # pragma: no cover - depends on user environment
    javalang = None  # type: ignore
    JavaLangNode = object  # type: ignore
    HAS_JAVALANG = False


# =============================================================================
# Public category policy
# =============================================================================

# Hard filter categories. RENAME_INDUCED_MODIFICATION is intentionally excluded
# unless strong external refactoring/binding evidence is added later.
NONESSENTIAL_CATEGORIES = {
    "TRIVIAL_TYPE_UPDATE",
    "TRIVIAL_KEYWORD_MODIFICATION",
    "LOCAL_VARIABLE_EXTRACTION",
    "LOCAL_VARIABLE_RENAME",
}

# Fallback only. In AST mode keywords are handled by the parser, not by this set.
JAVA_KEYWORDS_FALLBACK = {
    "abstract", "assert", "boolean", "break", "byte", "case", "catch", "char",
    "class", "const", "continue", "default", "do", "double", "else", "enum",
    "extends", "final", "finally", "float", "for", "goto", "if", "implements",
    "import", "instanceof", "int", "interface", "long", "native", "new",
    "package", "private", "protected", "public", "return", "short", "static",
    "strictfp", "super", "switch", "synchronized", "this", "throw", "throws",
    "transient", "try", "void", "volatile", "while", "true", "false", "null",
    # Java 9+ / contextual-like terms for fallback safety. The AST mode does not
    # depend on this list.
    "module", "requires", "exports", "opens", "uses", "provides", "with",
    "transitive", "var", "yield", "record", "sealed", "permits", "non", "open",
}

# Fallback only. In AST mode, type equivalence should come from imports and/or
# binding information, not from this map. Kept for backward compatibility.
COMMON_FQ_TYPE_MAP_FALLBACK = {
    "java.util.List": "List",
    "java.util.ArrayList": "ArrayList",
    "java.util.LinkedList": "LinkedList",
    "java.util.Map": "Map",
    "java.util.HashMap": "HashMap",
    "java.util.Set": "Set",
    "java.util.HashSet": "HashSet",
    "java.util.Collection": "Collection",
    "java.util.Collections": "Collections",
    "java.lang.String": "String",
    "java.lang.Integer": "Integer",
    "java.lang.Long": "Long",
    "java.lang.Boolean": "Boolean",
    "java.lang.Double": "Double",
    "java.lang.Float": "Float",
    "java.lang.Object": "Object",
}

JAVA_LANG_TYPES = {
    "String", "Object", "Integer", "Long", "Boolean", "Double", "Float", "Short",
    "Byte", "Character", "Number", "Math", "System", "Exception", "RuntimeException",
    "IllegalArgumentException", "IllegalStateException", "NullPointerException",
    "IndexOutOfBoundsException", "StringBuilder", "StringBuffer", "Class", "Enum",
}


# =============================================================================
# Basic text utilities
# =============================================================================

def strip_java_comments(code: str) -> str:
    """Remove Java comments while preserving string/char literals."""
    if not code:
        return ""

    result: List[str] = []
    i = 0
    n = len(code)

    in_line_comment = False
    in_block_comment = False
    in_string = False
    in_char = False
    escape = False

    while i < n:
        c = code[i]
        nxt = code[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if c == "\n":
                in_line_comment = False
                result.append(c)
            i += 1
            continue

        if in_block_comment:
            if c == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                if c == "\n":
                    result.append("\n")
                i += 1
            continue

        if in_string:
            result.append(c)
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_string = False
            i += 1
            continue

        if in_char:
            result.append(c)
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == "'":
                in_char = False
            i += 1
            continue

        if c == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue

        if c == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue

        if c == '"':
            in_string = True
            result.append(c)
            i += 1
            continue

        if c == "'":
            in_char = True
            result.append(c)
            i += 1
            continue

        result.append(c)
        i += 1

    return "".join(result)


def normalize_ws(code: str) -> str:
    return re.sub(r"\s+", "", strip_java_comments(code or ""))


def _safe_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def _is_nonempty_code(code: str) -> bool:
    return bool((code or "").strip())


def _simple_class_name(class_name: str) -> str:
    class_name = (class_name or "__DiffCatWrapper").strip()
    class_name = class_name.split(".")[-1].split("$")[-1]
    if not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", class_name):
        return "__DiffCatWrapper"
    return class_name


# =============================================================================
# Git / import context for conservative type resolution
# =============================================================================

@dataclass
class JavaFileContext:
    package: str = ""
    imports: Dict[str, str] = field(default_factory=dict)  # simple -> fq
    wildcard_imports: Set[str] = field(default_factory=set)

    def resolve_type_name(self, name: str) -> str:
        """
        Resolve a type name conservatively from imports/package/java.lang.

        This is not a complete Java type solver. It is deliberately conservative:
        - qualified names are returned as-is;
        - explicitly imported simple names are resolved;
        - java.lang common classes are resolved;
        - otherwise simple names are kept unchanged.
        """
        if not name:
            return name
        name = name.strip()
        if not name:
            return name
        if "." in name:
            return name
        if name in self.imports:
            return self.imports[name]
        if name in JAVA_LANG_TYPES:
            return f"java.lang.{name}"
        # Do not guess project-local types unless package/import evidence exists.
        return name


def _extract_java_file_context(source: str) -> JavaFileContext:
    source = source or ""
    package = ""
    imports: Dict[str, str] = {}
    wildcard_imports: Set[str] = set()

    pkg_match = re.search(r"^\s*package\s+([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*;", source, flags=re.M)
    if pkg_match:
        package = pkg_match.group(1)

    for m in re.finditer(r"^\s*import\s+(?:static\s+)?([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*(?:\.\*)?)\s*;", source, flags=re.M):
        imp = m.group(1)
        if imp.endswith(".*"):
            wildcard_imports.add(imp[:-2])
        else:
            imports[imp.split(".")[-1]] = imp

    return JavaFileContext(package=package, imports=imports, wildcard_imports=wildcard_imports)


def _git_show(repo_path: Optional[str], revspec: str) -> str:
    if not repo_path:
        return ""
    try:
        completed = subprocess.run(
            ["git", "-C", repo_path, "show", revspec],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if completed.returncode == 0:
            return completed.stdout
    except Exception:
        pass
    return ""


def _build_file_contexts(entry: dict, repo_path: Optional[str], commit: Optional[str]) -> Tuple[JavaFileContext, JavaFileContext]:
    filename = entry.get("product_info", {}).get("filename", "")
    old_ctx = JavaFileContext()
    new_ctx = JavaFileContext()

    if repo_path and commit and filename:
        old_full = _git_show(repo_path, f"{commit}^:{filename}")
        new_full = _git_show(repo_path, f"{commit}:{filename}")
        if old_full:
            old_ctx = _extract_java_file_context(old_full)
        if new_full:
            new_ctx = _extract_java_file_context(new_full)

    # If full files are not available, method code probably has no imports; still
    # attempt extraction for robustness.
    if not old_ctx.imports and not old_ctx.package:
        old_ctx = _extract_java_file_context(entry.get("product_info", {}).get("old_code", ""))
    if not new_ctx.imports and not new_ctx.package:
        new_ctx = _extract_java_file_context(entry.get("product_info", {}).get("new_code", ""))

    return old_ctx, new_ctx


# =============================================================================
# Java token helpers
# =============================================================================

def java_identifier_tokens(code: str) -> List[str]:
    """
    Return Java identifier tokens.

    In AST mode we use javalang's tokenizer, so keywords/contextual syntax are
    not classified by a hand-written keyword list. Regex fallback is only used
    when javalang is not installed or tokenization fails.
    """
    code = strip_java_comments(code or "")
    if HAS_JAVALANG:
        try:
            toks = list(javalang.tokenizer.tokenize(code))  # type: ignore[attr-defined]
            Identifier = javalang.tokenizer.Identifier  # type: ignore[attr-defined]
            return [t.value for t in toks if isinstance(t, Identifier)]
        except Exception:
            pass

    names = re.findall(r"\b[A-Za-z_$][A-Za-z0-9_$]*\b", code)
    return [n for n in names if n not in JAVA_KEYWORDS_FALLBACK]


def java_tokens_fallback(code: str) -> List[str]:
    code = strip_java_comments(code or "")
    pattern = r"""
        java(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+ |
        "(?:\\.|[^"\\])*" |
        '(?:\\.|[^'\\])*' |
        [A-Za-z_$][A-Za-z0-9_$]* |
        \d+(?:\.\d+)? |
        ==|!=|<=|>=|&&|\|\||\+\+|--|->|:: |
        [^\s]
    """
    return re.findall(pattern, code, flags=re.VERBOSE)


def infer_consistent_identifier_renames(old_code: str, new_code: str) -> Dict[str, str]:
    """
    Token-level safety check for consistent identifier renames.

    This is used only as a guardrail. A rename is filterable as LOCAL_VARIABLE_RENAME
    only if AST local-variable evidence also supports it.
    """
    # Identifier-only sequence is not enough to detect all non-identifier changes,
    # so we additionally require non-identifier tokens to align when using fallback.
    old_toks = java_tokens_fallback(old_code)
    new_toks = java_tokens_fallback(new_code)

    if len(old_toks) != len(new_toks):
        return {}

    old_to_new: Dict[str, str] = {}
    new_to_old: Dict[str, str] = {}

    for old_tok, new_tok in zip(old_toks, new_toks):
        if old_tok == new_tok:
            continue

        old_is_id = re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", old_tok) is not None and old_tok not in JAVA_KEYWORDS_FALLBACK
        new_is_id = re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", new_tok) is not None and new_tok not in JAVA_KEYWORDS_FALLBACK
        if not (old_is_id and new_is_id):
            return {}

        if old_tok in old_to_new and old_to_new[old_tok] != new_tok:
            return {}
        if new_tok in new_to_old and new_to_old[new_tok] != old_tok:
            return {}
        old_to_new[old_tok] = new_tok
        new_to_old[new_tok] = old_tok

    return old_to_new


# =============================================================================
# AST parsing and collection
# =============================================================================

@dataclass
class ParsedMethod:
    ok: bool
    method: Any = None
    tree: Any = None
    reason: str = ""
    wrapped_source: str = ""


def parse_method_ast(method_code: str, class_name: str = "") -> ParsedMethod:
    if not HAS_JAVALANG:
        return ParsedMethod(ok=False, reason="javalang_not_installed")
    if not _is_nonempty_code(method_code):
        return ParsedMethod(ok=False, reason="empty_method_code")

    wrapper = _simple_class_name(class_name)
    wrapped = f"public class {wrapper} {{\n{method_code}\n}}\n"

    try:
        tree = javalang.parse.parse(wrapped)  # type: ignore[attr-defined]
        for type_decl in getattr(tree, "types", []) or []:
            for member in getattr(type_decl, "body", []) or []:
                name = member.__class__.__name__
                if name in {"MethodDeclaration", "ConstructorDeclaration"}:
                    return ParsedMethod(ok=True, method=member, tree=tree, wrapped_source=wrapped)
        return ParsedMethod(ok=False, tree=tree, reason="no_method_or_constructor_found", wrapped_source=wrapped)
    except Exception as e:
        return ParsedMethod(ok=False, reason=f"parse_error:{type(e).__name__}:{e}", wrapped_source=wrapped)


def _iter_nodes(root: Any) -> Iterable[Any]:
    if root is None or not HAS_JAVALANG:
        return []
    try:
        return (node for _, node in root)
    except Exception:
        return []


def _node_class(node: Any) -> str:
    return node.__class__.__name__ if node is not None else "None"


def _node_attrs(node: Any) -> List[str]:
    return list(getattr(node, "attrs", []) or [])


def _is_node(node: Any) -> bool:
    return HAS_JAVALANG and isinstance(node, JavaLangNode)


def _is_method_void(method_node: Any) -> bool:
    if _node_class(method_node) == "ConstructorDeclaration":
        return False
    return_type = getattr(method_node, "return_type", None)
    if return_type is None:
        # javalang uses None for void return_type.
        return True
    return _type_base_name(return_type) == "void"


def _type_base_name(t: Any) -> str:
    if t is None:
        return "void"
    name = getattr(t, "name", None)
    if name:
        sub = getattr(t, "sub_type", None)
        if sub is not None:
            return f"{name}.{_type_base_name(sub)}"
        return str(name)
    return str(t)


def collect_parameter_names(method_node: Any) -> Set[str]:
    names: Set[str] = set()
    for p in getattr(method_node, "parameters", []) or []:
        name = getattr(p, "name", None)
        if name:
            names.add(str(name))
    return names

# local vairable 只收集局部变量，跨文件变量不收集
# 参数、字段、常量、枚举项、错误码、方法名、类名、API 名称变化默认不作为 Local Variable Rename
# 非局部 identifier rename 会标记为 BLOCKED_NONLOCAL_IDENTIFIER_RENAME，不直接过滤
def collect_local_variable_names(method_node: Any) -> Set[str]:
    """
    Collect method-body local variables only.

    Parameters are intentionally excluded: parameter rename is not treated as
    LOCAL_VARIABLE_RENAME in this benchmark filter.
    """
    names: Set[str] = set()
    for node in _iter_nodes(method_node):
        cls = _node_class(node)
        if cls in {"LocalVariableDeclaration", "VariableDeclaration"}:
            for decl in getattr(node, "declarators", []) or []:
                name = getattr(decl, "name", None)
                if name:
                    names.add(str(name))
        elif cls == "CatchClauseParameter":
            name = getattr(node, "name", None)
            if name:
                names.add(str(name))
        elif cls == "EnhancedForControl":
            var = getattr(node, "var", None)
            name = getattr(var, "name", None) if var is not None else None
            if name:
                names.add(str(name))
    return names


def collect_local_declarations_ordered(method_node: Any) -> List[Tuple[str, Any, Any]]:
    """Return ordered local variable declarations: (name, type_node, initializer_node)."""
    result: List[Tuple[str, Any, Any]] = []
    for node in _iter_nodes(method_node):
        cls = _node_class(node)
        if cls in {"LocalVariableDeclaration", "VariableDeclaration"}:
            typ = getattr(node, "type", None)
            for decl in getattr(node, "declarators", []) or []:
                name = getattr(decl, "name", None)
                if name:
                    result.append((str(name), typ, getattr(decl, "initializer", None)))
        elif cls == "CatchClauseParameter":
            name = getattr(node, "name", None)
            if name:
                result.append((str(name), getattr(node, "types", None), None))
        elif cls == "EnhancedForControl":
            var = getattr(node, "var", None)
            name = getattr(var, "name", None) if var is not None else None
            if name:
                result.append((str(name), getattr(var, "type", None), None))
    return result


def collect_this_member_names(method_node: Any) -> Set[str]:
    names: Set[str] = set()
    for node in _iter_nodes(method_node):
        if _node_class(node) == "This":
            for selector in getattr(node, "selectors", []) or []:
                if _node_class(selector) == "MemberReference":
                    member = getattr(selector, "member", None)
                    if member:
                        names.add(str(member))
        elif _node_class(node) == "MemberReference" and getattr(node, "qualifier", None) == "this":
            member = getattr(node, "member", None)
            if member:
                names.add(str(member))
    return names


def collect_simple_member_references(root: Any) -> List[str]:
    refs: List[str] = []
    for node in _iter_nodes(root):
        if _node_class(node) == "MemberReference":
            qualifier = getattr(node, "qualifier", None)
            if qualifier in (None, ""):
                member = getattr(node, "member", None)
                if member:
                    refs.append(str(member))
    return refs


def _count_simple_ref_in_nodes(nodes: Sequence[Any], name: str) -> int:
    count = 0
    for node in nodes:
        for sub in _iter_nodes(node):
            if _node_class(sub) == "MemberReference":
                qualifier = getattr(sub, "qualifier", None)
                if qualifier in (None, "") and getattr(sub, "member", None) == name:
                    count += 1
    return count


def _has_assignment_or_update_to_name(nodes: Sequence[Any], name: str) -> bool:
    for node in nodes:
        for sub in _iter_nodes(node):
            cls = _node_class(sub)
            if cls in {"Assignment", "MemberReference"}:
                # javalang models ++/-- as MemberReference with prefix/postfix operators.
                if cls == "MemberReference":
                    qualifier = getattr(sub, "qualifier", None)
                    member = getattr(sub, "member", None)
                    postfix = getattr(sub, "postfix_operators", None) or []
                    prefix = getattr(sub, "prefix_operators", None) or []
                    if qualifier in (None, "") and member == name and (postfix or prefix):
                        return True
                if cls == "Assignment":
                    left = getattr(sub, "expressionl", None)
                    if _node_class(left) == "MemberReference":
                        qualifier = getattr(left, "qualifier", None)
                        member = getattr(left, "member", None)
                        if qualifier in (None, "") and member == name:
                            return True
    return False


# =============================================================================
# AST serializer / canonicalizer
# =============================================================================

@dataclass
class AstContext:
    side: str
    file_context: JavaFileContext = field(default_factory=JavaFileContext)
    normalize_types: bool = False
    normalize_keywords: bool = False
    normalize_local_rename: bool = False
    inline_local_extractions: bool = False
    class_name: str = ""
    local_placeholder: Dict[str, str] = field(default_factory=dict)  # side-local name -> placeholder
    visible_local_names: Set[str] = field(default_factory=set)       # locals + params on this side
    alias_map_stack: List[Dict[str, Any]] = field(default_factory=list)

    def placeholder_for(self, name: str) -> Optional[str]:
        return self.local_placeholder.get(name)

    def current_aliases(self) -> Dict[str, Any]:
        if not self.alias_map_stack:
            self.alias_map_stack.append({})
        return self.alias_map_stack[-1]


def _normalize_string_identifier(value: Any, ctx: AstContext) -> Any:
    if not isinstance(value, str):
        return value
    placeholder = ctx.placeholder_for(value)
    if placeholder:
        return placeholder
    # qualified local variable, e.g. local.method() qualifier="local".
    for name, ph in ctx.local_placeholder.items():
        if value == name:
            return ph
        if value.startswith(name + "."):
            return ph + value[len(name):]
    return value


def _type_to_tuple(t: Any, ctx: AstContext) -> Any:
    if t is None:
        return ("TYPE", "void")
    if isinstance(t, str):
        name = ctx.file_context.resolve_type_name(t) if ctx.normalize_types else t
        return ("TYPE", name)
    if not _is_node(t):
        return ("TYPE", str(t))

    cls = _node_class(t)
    name = getattr(t, "name", None)
    base = str(name) if name else cls
    if ctx.normalize_types:
        base = ctx.file_context.resolve_type_name(base)

    sub = getattr(t, "sub_type", None)
    args = getattr(t, "arguments", None)
    dims = getattr(t, "dimensions", None)

    return (
        "TYPE",
        cls,
        base,
        _type_to_tuple(sub, ctx) if sub is not None else None,
        _serialize_node(args, ctx),
        _serialize_node(dims, ctx),
    )


def _is_trailing_void_return(stmt: Any, method_node: Any) -> bool:
    return _node_class(stmt) == "ReturnStatement" and getattr(stmt, "expression", None) is None and _is_method_void(method_node)


def _is_default_super_invocation(stmt: Any) -> bool:
    cls = _node_class(stmt)
    if cls not in {"ExplicitConstructorInvocation", "SuperConstructorInvocation"}:
        return False
    qualifier = getattr(stmt, "qualifier", None)
    typ = getattr(stmt, "type", None)
    args = getattr(stmt, "arguments", None) or []
    return qualifier in (None, "") and typ is None and len(args) == 0


def _maybe_simple_local_extraction(stmt: Any, rest: Sequence[Any], ctx: AstContext) -> Optional[Tuple[str, Any]]:
    """
    Detect a very simple local variable extraction in a sequential block.

    Returns (var_name, initializer_fingerprint) when safe.
    """
    if _node_class(stmt) not in {"LocalVariableDeclaration", "VariableDeclaration"}:
        return None
    declarators = getattr(stmt, "declarators", []) or []
    if len(declarators) != 1:
        return None
    decl = declarators[0]
    var = getattr(decl, "name", None)
    init = getattr(decl, "initializer", None)
    if not var or init is None:
        return None
    var = str(var)

    # Conservative: only one later simple use, no later assignment/update.
    if _count_simple_ref_in_nodes(rest, var) != 1:
        return None
    if _has_assignment_or_update_to_name(rest, var):
        return None

    init_fp = _serialize_node(init, ctx)
    return var, init_fp


def _serialize_block(statements: Optional[Sequence[Any]], ctx: AstContext, method_node: Any) -> Any:
    stmts = list(statements or [])

    if ctx.normalize_keywords and _node_class(method_node) == "ConstructorDeclaration" and stmts:
        if _is_default_super_invocation(stmts[0]):
            stmts = stmts[1:]

    if ctx.normalize_keywords and stmts:
        if _is_trailing_void_return(stmts[-1], method_node):
            stmts = stmts[:-1]

    ctx.alias_map_stack.append({})
    out: List[Any] = []
    try:
        i = 0
        while i < len(stmts):
            stmt = stmts[i]
            rest = stmts[i + 1:]
            if ctx.inline_local_extractions:
                extraction = _maybe_simple_local_extraction(stmt, rest, ctx)
                if extraction:
                    var, init_fp = extraction
                    ctx.current_aliases()[var] = init_fp
                    i += 1
                    continue
            out.append(_serialize_node(stmt, ctx))
            i += 1
    finally:
        ctx.alias_map_stack.pop()
    return ("BLOCK", tuple(out))


def _serialize_this_node(node: Any, ctx: AstContext) -> Any:
    selectors = getattr(node, "selectors", []) or []
    if ctx.normalize_keywords and len(selectors) == 1 and _node_class(selectors[0]) == "MemberReference":
        member = getattr(selectors[0], "member", None)
        if member and str(member) not in ctx.visible_local_names:
            # this.x -> x when x is not shadowed by a local/parameter.
            fake = selectors[0]
            return ("MemberReference", "", str(member), _serialize_node(getattr(fake, "selectors", None), ctx))
    return ("This", _serialize_node(selectors, ctx))


def _serialize_member_reference(node: Any, ctx: AstContext) -> Any:
    member = getattr(node, "member", None)
    qualifier = getattr(node, "qualifier", None)
    selectors = getattr(node, "selectors", None)

    member_s = str(member) if member is not None else ""
    qualifier_s = qualifier if qualifier is not None else ""

    # Inline local variable extraction: replace a simple reference with initializer fingerprint.
    if qualifier_s in (None, ""):
        aliases = ctx.current_aliases() if ctx.alias_map_stack else {}
        if member_s in aliases:
            return ("INLINED_LOCAL_EXPR", aliases[member_s])

    # Local variable rename normalization only applies to unqualified local refs
    # or qualifiers that are exactly local variables. It never changes method
    # invocation member names, fields accessed via this, constants, classes, etc.
    if qualifier_s in (None, ""):
        member_s = _normalize_string_identifier(member_s, ctx)
    elif qualifier_s != "this":
        qualifier_s = _normalize_string_identifier(str(qualifier_s), ctx)

    if ctx.normalize_keywords and qualifier_s == "this" and member_s not in ctx.visible_local_names:
        qualifier_s = ""

    return (
        "MemberReference",
        qualifier_s,
        member_s,
        _serialize_node(getattr(node, "prefix_operators", None), ctx),
        _serialize_node(getattr(node, "postfix_operators", None), ctx),
        _serialize_node(selectors, ctx),
    )


def _serialize_method_invocation(node: Any, ctx: AstContext) -> Any:
    qualifier = getattr(node, "qualifier", None)
    qualifier_s = qualifier if qualifier is not None else ""
    if qualifier_s and qualifier_s != "this":
        qualifier_s = _normalize_string_identifier(str(qualifier_s), ctx)
    # Do NOT normalize invocation member names as local variables.
    return (
        "MethodInvocation",
        qualifier_s,
        str(getattr(node, "member", "")),
        _serialize_node(getattr(node, "arguments", None), ctx),
        _serialize_node(getattr(node, "selectors", None), ctx),
        _serialize_node(getattr(node, "type_arguments", None), ctx),
    )


def _serialize_variable_declarator(node: Any, ctx: AstContext) -> Any:
    name = str(getattr(node, "name", ""))
    if ctx.normalize_local_rename:
        name = _normalize_string_identifier(name, ctx)
    return (
        "VariableDeclarator",
        name,
        _serialize_node(getattr(node, "dimensions", None), ctx),
        _serialize_node(getattr(node, "initializer", None), ctx),
    )


def _serialize_parameter(node: Any, ctx: AstContext) -> Any:
    # Parameter names are preserved intentionally. Parameter rename is not
    # LOCAL_VARIABLE_RENAME in this benchmark filter.
    return (
        "FormalParameter",
        tuple(sorted(getattr(node, "modifiers", []) or [])),
        _type_to_tuple(getattr(node, "type", None), ctx),
        str(getattr(node, "name", "")),
        bool(getattr(node, "varargs", False)),
    )


def _serialize_method_node(node: Any, ctx: AstContext) -> Any:
    body = getattr(node, "body", None)
    cls = _node_class(node)
    return (
        cls,
        str(getattr(node, "name", "")),
        tuple(sorted(getattr(node, "modifiers", []) or [])),
        _type_to_tuple(getattr(node, "return_type", None), ctx) if cls == "MethodDeclaration" else None,
        _serialize_node(getattr(node, "parameters", None), ctx),
        _serialize_node(getattr(node, "throws", None), ctx),
        _serialize_block(body, ctx, node),
    )


def _serialize_node(node: Any, ctx: AstContext) -> Any:
    if node is None:
        return None
    if isinstance(node, (str, int, float, bool)):
        return _normalize_string_identifier(node, ctx) if isinstance(node, str) else node
    if isinstance(node, (list, tuple, set)):
        return tuple(_serialize_node(x, ctx) for x in list(node))
    if not _is_node(node):
        return str(node)

    cls = _node_class(node)

    if cls in {"ReferenceType", "BasicType"}:
        return _type_to_tuple(node, ctx)
    if cls in {"MethodDeclaration", "ConstructorDeclaration"}:
        return _serialize_method_node(node, ctx)
    if cls == "FormalParameter":
        return _serialize_parameter(node, ctx)
    if cls == "VariableDeclarator":
        return _serialize_variable_declarator(node, ctx)
    if cls == "MemberReference":
        return _serialize_member_reference(node, ctx)
    if cls == "MethodInvocation":
        return _serialize_method_invocation(node, ctx)
    if cls == "This":
        return _serialize_this_node(node, ctx)

    # Generic node serialization. Exclude position-like data. javalang positions
    # are not normally in attrs, but keep this robust.
    values: List[Tuple[str, Any]] = []
    for attr in _node_attrs(node):
        if attr in {"position", "documentation"}:
            continue
        values.append((attr, _serialize_node(getattr(node, attr, None), ctx)))
    return (cls, tuple(values))


def _ast_fingerprint(parsed: ParsedMethod, ctx: AstContext) -> Any:
    if not parsed.ok:
        return ("PARSE_FAILED", parsed.reason, normalize_ws(parsed.wrapped_source))
    return _serialize_node(parsed.method, ctx)


# =============================================================================
# AST detector context and helpers
# =============================================================================

@dataclass
class AstPairContext:
    old_code: str
    new_code: str
    class_name: str
    old_parsed: ParsedMethod
    new_parsed: ParsedMethod
    old_file_ctx: JavaFileContext
    new_file_ctx: JavaFileContext
    old_params: Set[str]
    new_params: Set[str]
    old_locals: Set[str]
    new_locals: Set[str]
    local_placeholder_old: Dict[str, str] = field(default_factory=dict)
    local_placeholder_new: Dict[str, str] = field(default_factory=dict)

    @property
    def parse_ok(self) -> bool:
        return self.old_parsed.ok and self.new_parsed.ok


def _make_ast_contexts(pair: AstPairContext, **flags: Any) -> Tuple[AstContext, AstContext]:
    old_ctx = AstContext(
        side="old",
        file_context=pair.old_file_ctx,
        class_name=pair.class_name,
        visible_local_names=set(pair.old_locals) | set(pair.old_params),
        local_placeholder=pair.local_placeholder_old if flags.get("normalize_local_rename", False) else {},
        **{k: v for k, v in flags.items() if k in {
            "normalize_types", "normalize_keywords", "normalize_local_rename", "inline_local_extractions"
        }},
    )
    new_ctx = AstContext(
        side="new",
        file_context=pair.new_file_ctx,
        class_name=pair.class_name,
        visible_local_names=set(pair.new_locals) | set(pair.new_params),
        local_placeholder=pair.local_placeholder_new if flags.get("normalize_local_rename", False) else {},
        **{k: v for k, v in flags.items() if k in {
            "normalize_types", "normalize_keywords", "normalize_local_rename", "inline_local_extractions"
        }},
    )
    return old_ctx, new_ctx


def _fingerprints_equal(pair: AstPairContext, **flags: Any) -> Tuple[bool, Any, Any]:
    old_ctx, new_ctx = _make_ast_contexts(pair, **flags)
    old_fp = _ast_fingerprint(pair.old_parsed, old_ctx)
    new_fp = _ast_fingerprint(pair.new_parsed, new_ctx)
    return old_fp == new_fp, old_fp, new_fp


def _raw_ast_equal(pair: AstPairContext) -> bool:
    eq, _, _ = _fingerprints_equal(pair)
    return eq


def _infer_local_rename_placeholders(pair: AstPairContext) -> Tuple[Dict[str, str], Dict[str, str], Dict[str, str]]:
    """
    Infer candidate local variable rename map by ordered local declarations.

    Returns:
    - old_placeholder: old local name -> placeholder
    - new_placeholder: new local name -> placeholder
    - old_to_new: old name -> new name

    Parameters are deliberately excluded.
    """
    if not pair.parse_ok:
        return {}, {}, {}

    old_decls = collect_local_declarations_ordered(pair.old_parsed.method)
    new_decls = collect_local_declarations_ordered(pair.new_parsed.method)
    if len(old_decls) != len(new_decls):
        return {}, {}, {}

    old_to_new: Dict[str, str] = {}
    old_ph: Dict[str, str] = {}
    new_ph: Dict[str, str] = {}

    for idx, ((old_name, _old_type, _old_init), (new_name, _new_type, _new_init)) in enumerate(zip(old_decls, new_decls)):
        if old_name != new_name:
            placeholder = f"__LOCAL_RENAMED_{idx}__"
            old_to_new[old_name] = new_name
            old_ph[old_name] = placeholder
            new_ph[new_name] = placeholder

    return old_ph, new_ph, old_to_new


def _token_rename_subset_of_local_map(token_map: Dict[str, str], local_map: Dict[str, str]) -> bool:
    if not token_map:
        return False
    for old_name, new_name in token_map.items():
        if local_map.get(old_name) != new_name:
            return False
    return True


# =============================================================================
# AST-based detectors
# =============================================================================

def detect_trivial_type_update_ast(pair: AstPairContext) -> dict:
    if not pair.parse_ok:
        return {"matched": False, "category": "TRIVIAL_TYPE_UPDATE", "reason": "parse_failed"}

    raw_equal = _raw_ast_equal(pair)
    if raw_equal:
        return {"matched": False, "category": "TRIVIAL_TYPE_UPDATE", "reason": "no_ast_change"}

    eq, old_fp, new_fp = _fingerprints_equal(pair, normalize_types=True)
    if eq:
        return {
            "matched": True,
            "category": "TRIVIAL_TYPE_UPDATE",
            "normalized_old": old_fp,
            "normalized_new": new_fp,
            "reason": "ast_type_nodes_equivalent_after_conservative_resolution",
        }

    return {
        "matched": False,
        "category": "TRIVIAL_TYPE_UPDATE",
        "reason": "type_normalized_ast_not_equal",
    }


def detect_trivial_keyword_update_ast(pair: AstPairContext) -> dict:
    if not pair.parse_ok:
        return {"matched": False, "category": "TRIVIAL_KEYWORD_MODIFICATION", "reason": "parse_failed"}

    old_this = collect_this_member_names(pair.old_parsed.method)
    new_this = collect_this_member_names(pair.new_parsed.method)
    visible_old = pair.old_locals | pair.old_params
    visible_new = pair.new_locals | pair.new_params
    shadowed = sorted((old_this | new_this) & (visible_old | visible_new))

    raw_equal = _raw_ast_equal(pair)
    if raw_equal:
        return {"matched": False, "category": "TRIVIAL_KEYWORD_MODIFICATION", "reason": "no_ast_change"}

    eq, old_fp, new_fp = _fingerprints_equal(pair, normalize_keywords=True)
    if shadowed and eq:
        return {
            "matched": False,
            "category": "TRIVIAL_KEYWORD_MODIFICATION",
            "blocked_category": "BLOCKED_UNSAFE_THIS_KEYWORD_CHANGE",
            "blocked": [f"this_shadowed_by_local_or_param:{x}" for x in shadowed],
            "reason": "this_reference_may_change_binding",
        }

    if eq:
        return {
            "matched": True,
            "category": "TRIVIAL_KEYWORD_MODIFICATION",
            "normalized_old": old_fp,
            "normalized_new": new_fp,
            "reason": "only_ast_trivial_keyword_update",
        }

    return {
        "matched": False,
        "category": "TRIVIAL_KEYWORD_MODIFICATION",
        "reason": "keyword_normalized_ast_not_equal",
    }


def detect_local_variable_extraction_ast(pair: AstPairContext) -> dict:
    if not pair.parse_ok:
        return {"matched": False, "category": "LOCAL_VARIABLE_EXTRACTION", "reason": "parse_failed"}

    raw_equal = _raw_ast_equal(pair)
    if raw_equal:
        return {"matched": False, "category": "LOCAL_VARIABLE_EXTRACTION", "reason": "no_ast_change"}

    eq, old_fp, new_fp = _fingerprints_equal(pair, inline_local_extractions=True)
    if eq:
        return {
            "matched": True,
            "category": "LOCAL_VARIABLE_EXTRACTION",
            "normalized_old": old_fp,
            "normalized_new": new_fp,
            "reason": "only_simple_ast_local_variable_extraction",
        }

    return {
        "matched": False,
        "category": "LOCAL_VARIABLE_EXTRACTION",
        "reason": "local_extraction_normalized_ast_not_equal",
    }


def detect_local_variable_rename_ast(pair: AstPairContext) -> dict:
    if not pair.parse_ok:
        return {"matched": False, "category": "LOCAL_VARIABLE_RENAME", "reason": "parse_failed"}

    old_ph, new_ph, local_map = _infer_local_rename_placeholders(pair)
    if not local_map:
        return {"matched": False, "category": "LOCAL_VARIABLE_RENAME", "reason": "no_local_variable_rename_candidate"}

    token_map = infer_consistent_identifier_renames(pair.old_code, pair.new_code)
    if token_map and not _token_rename_subset_of_local_map(token_map, local_map):
        return {
            "matched": False,
            "category": "LOCAL_VARIABLE_RENAME",
            "blocked_category": "BLOCKED_NONLOCAL_IDENTIFIER_RENAME",
            "reason": "identifier_rename_not_limited_to_method_local_variables",
            "rename_map": token_map,
            "local_candidate_map": local_map,
        }

    pair.local_placeholder_old = old_ph
    pair.local_placeholder_new = new_ph
    eq, old_fp, new_fp = _fingerprints_equal(pair, normalize_local_rename=True)
    pair.local_placeholder_old = {}
    pair.local_placeholder_new = {}

    if eq:
        return {
            "matched": True,
            "category": "LOCAL_VARIABLE_RENAME",
            "normalized_old": old_fp,
            "normalized_new": new_fp,
            "rename_map": local_map,
            "reason": "only_ast_local_variable_rename",
        }

    return {
        "matched": False,
        "category": "LOCAL_VARIABLE_RENAME",
        "reason": "local_rename_normalized_ast_not_equal",
        "rename_map": local_map,
    }


def detect_rename_induced_modification_ast(pair: AstPairContext) -> dict:
    """
    Conservative placeholder for rename-induced modifications.

    Without RefactoringMiner/JDT/SymbolSolver evidence, non-local identifier
    renames are blocked, not filtered. This preserves the previous setting and
    avoids misclassifying constants/error codes/API names as non-essential.
    """
    token_map = infer_consistent_identifier_renames(pair.old_code, pair.new_code)
    if not token_map:
        return {
            "matched": False,
            "category": "RENAME_INDUCED_MODIFICATION",
            "reason": "no_consistent_identifier_rename",
        }

    _old_ph, _new_ph, local_map = _infer_local_rename_placeholders(pair)
    if local_map and _token_rename_subset_of_local_map(token_map, local_map):
        return {
            "matched": False,
            "category": "RENAME_INDUCED_MODIFICATION",
            "reason": "handled_by_local_variable_rename",
            "rename_map": token_map,
        }

    # Parameter rename is also not treated as local variable rename in this module.
    param_pairs = {
        old: new for old, new in token_map.items()
        if old in pair.old_params or new in pair.new_params
    }
    if param_pairs:
        return {
            "matched": False,
            "category": "RENAME_INDUCED_MODIFICATION",
            "blocked_category": "BLOCKED_PARAMETER_OR_NONLOCAL_IDENTIFIER_RENAME",
            "reason": "parameter_or_nonlocal_rename_requires_external_refactoring_evidence",
            "rename_map": token_map,
        }

    return {
        "matched": False,
        "category": "RENAME_INDUCED_MODIFICATION",
        "blocked_category": "BLOCKED_NONLOCAL_IDENTIFIER_RENAME",
        "reason": "no_binding_or_refactoring_evidence_for_nonlocal_rename",
        "rename_map": token_map,
    }


# =============================================================================
# AST detection orchestrator
# =============================================================================

def detect_nonessential_by_ast(entry: dict, repo_path: Optional[str] = None, commit: Optional[str] = None) -> dict:
    old_code = entry.get("product_info", {}).get("old_code", "") or ""
    new_code = entry.get("product_info", {}).get("new_code", "") or ""
    class_name = entry.get("class_product", "") or entry.get("_meta", {}).get("clazz", "") or "__DiffCatWrapper"

    # Function add/delete is an essential benchmark category here. Do not filter.
    if not _is_nonempty_code(old_code) or not _is_nonempty_code(new_code):
        return {
            "is_nonessential": False,
            "categories": [],
            "blocked_categories": [],
            "normalized_old_equals_new": False,
            "details": [{
                "matched": False,
                "category": "AST_NONESSENTIAL",
                "reason": "function_add_or_delete_not_nonessential",
            }],
            "method": entry.get("_meta", {}).get("method"),
            "class": entry.get("class_product"),
            "filename": entry.get("product_info", {}).get("filename"),
            "detector": "ast_assisted",
        }

    old_file_ctx, new_file_ctx = _build_file_contexts(entry, repo_path, commit)
    old_parsed = parse_method_ast(old_code, class_name)
    new_parsed = parse_method_ast(new_code, class_name)

    if not (old_parsed.ok and new_parsed.ok):
        # Fallback rather than failing the benchmark collection pipeline.
        fb = detect_nonessential_by_normalization_fallback(entry)
        fb["detector"] = "fallback_regex_token"
        fb["details"].insert(0, {
            "matched": False,
            "category": "AST_PARSE",
            "reason": "ast_parse_failed_or_javalang_missing",
            "old_parse_reason": old_parsed.reason,
            "new_parse_reason": new_parsed.reason,
        })
        return fb

    pair = AstPairContext(
        old_code=old_code,
        new_code=new_code,
        class_name=_simple_class_name(class_name),
        old_parsed=old_parsed,
        new_parsed=new_parsed,
        old_file_ctx=old_file_ctx,
        new_file_ctx=new_file_ctx,
        old_params=collect_parameter_names(old_parsed.method),
        new_params=collect_parameter_names(new_parsed.method),
        old_locals=collect_local_variable_names(old_parsed.method),
        new_locals=collect_local_variable_names(new_parsed.method),
    )

    details: List[dict] = []
    categories: List[str] = []

    # Sequentially apply detectors; final non-essential decision still requires
    # full normalized AST equivalence and no blocked categories.
    detectors = [
        detect_trivial_type_update_ast,
        detect_trivial_keyword_update_ast,
        detect_local_variable_extraction_ast,
        detect_local_variable_rename_ast,
        detect_rename_induced_modification_ast,
    ]

    # For final combined normalization, use the categories that matched.
    for detector in detectors:
        result = detector(pair)
        details.append(result)
        if result.get("matched"):
            categories.append(result["category"])

    effective_categories = sorted(set(categories) & NONESSENTIAL_CATEGORIES)
    blocked_categories = sorted({d.get("blocked_category") for d in details if d.get("blocked_category")})

    # Combined final equivalence check. This preserves the previous setting:
    # matched categories alone are not enough; all differences must disappear.
    combined_flags = {
        "normalize_types": "TRIVIAL_TYPE_UPDATE" in effective_categories,
        "normalize_keywords": "TRIVIAL_KEYWORD_MODIFICATION" in effective_categories,
        "inline_local_extractions": "LOCAL_VARIABLE_EXTRACTION" in effective_categories,
        "normalize_local_rename": "LOCAL_VARIABLE_RENAME" in effective_categories,
    }

    if combined_flags["normalize_local_rename"]:
        old_ph, new_ph, _local_map = _infer_local_rename_placeholders(pair)
        pair.local_placeholder_old = old_ph
        pair.local_placeholder_new = new_ph

    normalized_equal, norm_old, norm_new = _fingerprints_equal(pair, **combined_flags)
    pair.local_placeholder_old = {}
    pair.local_placeholder_new = {}

    is_nonessential = bool(effective_categories) and normalized_equal and not blocked_categories

    return {
        "is_nonessential": is_nonessential,
        "categories": effective_categories,
        "blocked_categories": blocked_categories,
        "normalized_old_equals_new": normalized_equal,
        "details": details,
        "method": entry.get("_meta", {}).get("method"),
        "class": entry.get("class_product"),
        "filename": entry.get("product_info", {}).get("filename"),
        "detector": "ast_assisted",
        "ast_parse": {
            "old": old_parsed.reason if not old_parsed.ok else "ok",
            "new": new_parsed.reason if not new_parsed.ok else "ok",
        },
        # Keep these short by default. They are useful for debugging but can be large.
        "normalized_digest": {
            "old": _safe_json(norm_old)[:1000],
            "new": _safe_json(norm_new)[:1000],
        },
    }


# =============================================================================
# Conservative fallback: previous style token/regex approximation
# =============================================================================

def _fallback_is_identifier(tok: str) -> bool:
    return re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", tok) is not None and tok not in JAVA_KEYWORDS_FALLBACK


def _fallback_extract_method_header_and_body(code: str) -> Tuple[str, str]:
    if not code:
        return "", ""
    start = code.find("{")
    end = code.rfind("}")
    if start == -1:
        return code, ""
    if end == -1 or end <= start:
        return code[:start], code[start + 1:]
    return code[:start], code[start + 1:end]


def _fallback_split_top_level_commas(text: str) -> List[str]:
    parts: List[str] = []
    current: List[str] = []
    angle = paren = bracket = 0
    for ch in text:
        if ch == "<":
            angle += 1
        elif ch == ">":
            angle = max(0, angle - 1)
        elif ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        if ch == "," and angle == 0 and paren == 0 and bracket == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    last = "".join(current).strip()
    if last:
        parts.append(last)
    return parts


def _fallback_extract_parameter_names(method_code: str) -> Set[str]:
    header, _ = _fallback_extract_method_header_and_body(method_code)
    m = re.search(r"\((.*)\)", header, flags=re.S)
    if not m:
        return set()
    params_text = m.group(1).strip()
    if not params_text:
        return set()
    names: Set[str] = set()
    for p in _fallback_split_top_level_commas(params_text):
        p = re.sub(r"@\w+(?:\([^)]*\))?\s*", "", p.strip())
        p = re.sub(r"\bfinal\s+", "", p)
        parts = p.split()
        if len(parts) >= 2:
            name = parts[-1].replace("...", "").replace("[]", "").strip()
            if _fallback_is_identifier(name):
                names.add(name)
    return names


def _fallback_extract_local_variable_names(method_code: str) -> Set[str]:
    _, body = _fallback_extract_method_header_and_body(method_code)
    names: Set[str] = set()
    decl_pattern = re.compile(
        r"""
        (?:^|[;\{\}])\s*
        (?:final\s+)?
        (?:[A-Za-z_$][\w$]*(?:\s*<[^;=(){}]+>)?(?:\[\])?\s+)+
        ([A-Za-z_$][\w$]*)\s*(?==|;|,)
        """,
        re.VERBOSE | re.M,
    )
    for m in decl_pattern.finditer(body):
        name = m.group(1)
        if _fallback_is_identifier(name):
            names.add(name)
    return names


def _fallback_known_type_pair(a: str, b: str) -> bool:
    return COMMON_FQ_TYPE_MAP_FALLBACK.get(a) == b or COMMON_FQ_TYPE_MAP_FALLBACK.get(b) == a


def _fallback_canonical_type_token(tok: str) -> str:
    if tok in COMMON_FQ_TYPE_MAP_FALLBACK:
        return "__TYPE_" + tok.replace(".", "_") + "__"
    for fq, simple in COMMON_FQ_TYPE_MAP_FALLBACK.items():
        if tok == simple:
            return "__TYPE_" + fq.replace(".", "_") + "__"
    return tok


def _fallback_detect_trivial_type_update_only(old_code: str, new_code: str) -> dict:
    old_tokens = java_tokens_fallback(old_code)
    new_tokens = java_tokens_fallback(new_code)
    if old_tokens == new_tokens:
        return {"matched": False, "category": "TRIVIAL_TYPE_UPDATE", "reason": "no_token_change"}
    if len(old_tokens) != len(new_tokens):
        return {"matched": False, "category": "TRIVIAL_TYPE_UPDATE", "reason": "token_length_changed"}
    pairs = []
    for old_tok, new_tok in zip(old_tokens, new_tokens):
        if old_tok == new_tok:
            continue
        if not _fallback_known_type_pair(old_tok, new_tok):
            return {"matched": False, "category": "TRIVIAL_TYPE_UPDATE", "reason": f"non_type_token_change:{old_tok}->{new_tok}", "pairs": pairs}
        pairs.append((old_tok, new_tok))
    if not pairs:
        return {"matched": False, "category": "TRIVIAL_TYPE_UPDATE", "reason": "no_type_pair_change"}
    old_norm = " ".join(_fallback_canonical_type_token(t) for t in old_tokens)
    new_norm = " ".join(_fallback_canonical_type_token(t) for t in new_tokens)
    if old_norm == new_norm:
        return {"matched": True, "category": "TRIVIAL_TYPE_UPDATE", "normalized_old": old_norm, "normalized_new": new_norm, "pairs": pairs, "reason": "fallback_only_fq_simple_type_updates"}
    return {"matched": False, "category": "TRIVIAL_TYPE_UPDATE", "reason": "canonical_tokens_not_equal", "pairs": pairs}


def _fallback_remove_safe_this(code: str, visible: Set[str]) -> Tuple[str, List[str]]:
    blocked: List[str] = []
    def repl(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in visible:
            blocked.append(f"this_shadowed_by_local_or_param:{name}")
            return m.group(0)
        return name
    return re.sub(r"\bthis\s*\.\s*([A-Za-z_$][A-Za-z0-9_$]*)", repl, code or ""), blocked


def _fallback_remove_trailing_void_return(code: str) -> str:
    header, _ = _fallback_extract_method_header_and_body(code)
    if not re.search(r"\bvoid\b", header):
        return code
    return re.sub(r"\breturn\s*;\s*(?=\s*\}\s*$)", "", code, flags=re.S)


def _fallback_remove_default_super(code: str, class_name: str) -> str:
    header, _ = _fallback_extract_method_header_and_body(code)
    if not class_name or not re.search(r"\b" + re.escape(class_name) + r"\s*\(", header):
        return code
    return re.sub(r"(\{\s*)super\s*\(\s*\)\s*;", r"\1", code, count=1)


def _fallback_detect_trivial_keyword_update_only(old_code: str, new_code: str, class_name: str) -> dict:
    old_visible = _fallback_extract_parameter_names(old_code) | _fallback_extract_local_variable_names(old_code)
    new_visible = _fallback_extract_parameter_names(new_code) | _fallback_extract_local_variable_names(new_code)
    old_norm, old_blocked = _fallback_remove_safe_this(old_code, old_visible)
    new_norm, new_blocked = _fallback_remove_safe_this(new_code, new_visible)
    old_norm = _fallback_remove_trailing_void_return(old_norm)
    new_norm = _fallback_remove_trailing_void_return(new_norm)
    old_norm = _fallback_remove_default_super(old_norm, class_name)
    new_norm = _fallback_remove_default_super(new_norm, class_name)
    blocked = old_blocked + new_blocked
    if blocked:
        return {"matched": False, "category": "TRIVIAL_KEYWORD_MODIFICATION", "blocked_category": "BLOCKED_UNSAFE_THIS_KEYWORD_CHANGE", "blocked": blocked, "reason": "unsafe_this_removal"}
    if normalize_ws(old_code) != normalize_ws(new_code) and normalize_ws(old_norm) == normalize_ws(new_norm):
        return {"matched": True, "category": "TRIVIAL_KEYWORD_MODIFICATION", "normalized_old": old_norm, "normalized_new": new_norm, "reason": "fallback_only_trivial_keyword_update"}
    return {"matched": False, "category": "TRIVIAL_KEYWORD_MODIFICATION", "reason": "not_keyword_only"}


def _fallback_inline_simple_local_extractions(method_code: str) -> Tuple[str, List[dict]]:
    code = method_code or ""
    decl_pattern = re.compile(
        r"""
        ^(?P<indent>\s*)
        (?:final\s+)?
        (?P<type>[A-Za-z_$][\w$]*(?:\s*<[^;=(){}]+>)?(?:\[\])?)\s+
        (?P<var>[A-Za-z_$][\w$]*)\s*=\s*(?P<expr>[^;]+);\s*$
        """,
        re.VERBOSE | re.M,
    )
    declarations = []
    details = []
    for m in decl_pattern.finditer(code):
        var = m.group("var")
        expr = m.group("expr").strip()
        rest = code[m.end():]
        uses = list(re.finditer(r"\b" + re.escape(var) + r"\b", rest))
        if len(uses) == 1:
            declarations.append((m.start(), m.end(), var, expr))
            details.append({"var": var, "expr": expr, "use_count": 1})
    for start, end, var, expr in reversed(declarations):
        before = code[:start]
        after = code[end:]
        after = re.sub(r"\b" + re.escape(var) + r"\b", f"({expr})", after, count=1)
        code = before + after
    return code, details


def _fallback_detect_local_variable_extraction_only(old_code: str, new_code: str) -> dict:
    old_inlined, old_details = _fallback_inline_simple_local_extractions(old_code)
    new_inlined, new_details = _fallback_inline_simple_local_extractions(new_code)
    details = old_details + new_details
    if normalize_ws(old_code) == normalize_ws(new_code):
        return {"matched": False, "category": "LOCAL_VARIABLE_EXTRACTION", "reason": "no_change"}
    if details and normalize_ws(old_inlined) == normalize_ws(new_inlined):
        return {"matched": True, "category": "LOCAL_VARIABLE_EXTRACTION", "normalized_old": old_inlined, "normalized_new": new_inlined, "details": details, "reason": "fallback_only_simple_local_variable_extraction"}
    return {"matched": False, "category": "LOCAL_VARIABLE_EXTRACTION", "reason": "not_extract_local_only", "details": details}


def _fallback_apply_rename_map(code: str, rename_map: Dict[str, str]) -> str:
    replacement: Dict[str, str] = {}
    for i, (old_name, new_name) in enumerate(sorted(rename_map.items())):
        ph = f"__RENAMED_{i}__"
        replacement[old_name] = ph
        replacement[new_name] = ph
    return re.sub(r"\b[A-Za-z_$][A-Za-z0-9_$]*\b", lambda m: replacement.get(m.group(0), m.group(0)), code or "")


def _fallback_rename_map_is_local_variable_only(rename_map: Dict[str, str], old_code: str, new_code: str) -> bool:
    old_locals = _fallback_extract_local_variable_names(old_code)
    new_locals = _fallback_extract_local_variable_names(new_code)
    if not old_locals or not new_locals:
        return False
    for old_name, new_name in rename_map.items():
        if old_name not in old_locals or new_name not in new_locals:
            return False
    return True


def _fallback_detect_local_variable_rename_only(old_code: str, new_code: str) -> dict:
    rename_map = infer_consistent_identifier_renames(old_code, new_code)
    if not rename_map:
        return {"matched": False, "category": "LOCAL_VARIABLE_RENAME", "reason": "no_consistent_identifier_rename"}
    if not _fallback_rename_map_is_local_variable_only(rename_map, old_code, new_code):
        return {"matched": False, "category": "LOCAL_VARIABLE_RENAME", "reason": "rename_not_local_variable_only", "rename_map": rename_map}
    old_norm = _fallback_apply_rename_map(old_code, rename_map)
    new_norm = _fallback_apply_rename_map(new_code, rename_map)
    if normalize_ws(old_code) != normalize_ws(new_code) and normalize_ws(old_norm) == normalize_ws(new_norm):
        return {"matched": True, "category": "LOCAL_VARIABLE_RENAME", "normalized_old": old_norm, "normalized_new": new_norm, "rename_map": rename_map, "reason": "fallback_only_local_variable_rename"}
    return {"matched": False, "category": "LOCAL_VARIABLE_RENAME", "reason": "rename_normalization_not_equal", "rename_map": rename_map}


def _fallback_detect_rename_induced(old_code: str, new_code: str) -> dict:
    rename_map = infer_consistent_identifier_renames(old_code, new_code)
    if not rename_map:
        return {"matched": False, "category": "RENAME_INDUCED_MODIFICATION", "reason": "no_consistent_identifier_rename"}
    if _fallback_rename_map_is_local_variable_only(rename_map, old_code, new_code):
        return {"matched": False, "category": "RENAME_INDUCED_MODIFICATION", "reason": "handled_by_local_variable_rename", "rename_map": rename_map}
    return {"matched": False, "category": "RENAME_INDUCED_MODIFICATION", "blocked_category": "BLOCKED_NONLOCAL_IDENTIFIER_RENAME", "reason": "no_binding_or_refactoring_evidence", "rename_map": rename_map}


def detect_nonessential_by_normalization_fallback(entry: dict) -> dict:
    old_code = entry.get("product_info", {}).get("old_code", "") or ""
    new_code = entry.get("product_info", {}).get("new_code", "") or ""
    class_name = entry.get("class_product", "") or entry.get("_meta", {}).get("clazz", "") or ""

    details = [
        _fallback_detect_trivial_type_update_only(old_code, new_code),
        _fallback_detect_trivial_keyword_update_only(old_code, new_code, class_name),
        _fallback_detect_local_variable_extraction_only(old_code, new_code),
        _fallback_detect_local_variable_rename_only(old_code, new_code),
        _fallback_detect_rename_induced(old_code, new_code),
    ]
    categories = sorted({d["category"] for d in details if d.get("matched")} & NONESSENTIAL_CATEGORIES)
    blocked_categories = sorted({d.get("blocked_category") for d in details if d.get("blocked_category")})

    # Sequentially apply only matched normalizations for final equality.
    norm_old = old_code
    norm_new = new_code
    for d in details:
        if d.get("matched"):
            norm_old = str(d.get("normalized_old", norm_old))
            norm_new = str(d.get("normalized_new", norm_new))

    normalized_equal = normalize_ws(norm_old) == normalize_ws(norm_new)
    is_nonessential = bool(categories) and normalized_equal and not blocked_categories

    return {
        "is_nonessential": is_nonessential,
        "categories": categories,
        "blocked_categories": blocked_categories,
        "normalized_old_equals_new": normalized_equal,
        "details": details,
        "method": entry.get("_meta", {}).get("method"),
        "class": entry.get("class_product"),
        "filename": entry.get("product_info", {}).get("filename"),
    }


# =============================================================================
# Public API
# =============================================================================

def run_diffcat_on_entry(entry: dict, repo_path: Optional[str] = None, commit: Optional[str] = None) -> dict:
    """
    Public entry point used by test_python.py.

    Returns fields compatible with previous implementation:
    - is_nonessential
    - categories
    - blocked_categories
    - normalized_old_equals_new
    - details
    - method / class / filename

    The function first attempts AST-assisted detection with javalang. If parsing
    is unavailable or fails, it falls back to the previous conservative token/
    regex approximation.
    """
    return detect_nonessential_by_ast(entry=entry, repo_path=repo_path, commit=commit)
