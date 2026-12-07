from __future__ import annotations

from collections import defaultdict
import difflib
from pathlib import Path
import re
from typing import Iterable

import javalang

from .models import MethodChange, MethodSource


def _type_text(node: object) -> str:
    if node is None:
        return ""
    name = getattr(node, "name", "") or ""
    subtype = getattr(node, "sub_type", None)
    if subtype is not None:
        name = f"{name}.{_type_text(subtype)}" if name else _type_text(subtype)
    arguments = getattr(node, "arguments", None) or []
    if arguments:
        rendered = []
        for argument in arguments:
            value = getattr(argument, "type", None)
            rendered.append(_type_text(value) if value is not None else "?")
        name += "<" + ",".join(rendered) + ">"
    dimensions = getattr(node, "dimensions", None) or []
    return name + "[]" * len(dimensions)


def _line_offsets(source: str) -> list[int]:
    offsets = [0]
    for index, char in enumerate(source):
        if char == "\n":
            offsets.append(index + 1)
    return offsets


def _scan_declaration_end(source: str, start_index: int) -> int:
    in_line_comment = False
    in_block_comment = False
    quote: str | None = None
    escaped = False
    opening = -1

    for index in range(start_index, len(source)):
        char = source[index]
        nxt = source[index + 1] if index + 1 < len(source) else ""
        if in_line_comment:
            if char == "\n":
                in_line_comment = False
            continue
        if in_block_comment:
            if char == "*" and nxt == "/":
                in_block_comment = False
            continue
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char == "/" and nxt == "/":
            in_line_comment = True
            continue
        if char == "/" and nxt == "*":
            in_block_comment = True
            continue
        if char in {"'", '"'}:
            quote = char
            continue
        if char == ";":
            return index + 1
        if char == "{":
            opening = index
            break

    if opening < 0:
        return len(source)

    depth = 0
    in_line_comment = False
    in_block_comment = False
    quote = None
    escaped = False
    for index in range(opening, len(source)):
        char = source[index]
        nxt = source[index + 1] if index + 1 < len(source) else ""
        if in_line_comment:
            if char == "\n":
                in_line_comment = False
            continue
        if in_block_comment:
            if char == "*" and nxt == "/":
                in_block_comment = False
            continue
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char == "/" and nxt == "/":
            in_line_comment = True
            continue
        if char == "/" and nxt == "*":
            in_block_comment = True
            continue
        if char in {"'", '"'}:
            quote = char
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return len(source)


def _line_for_index(offsets: list[int], index: int) -> int:
    import bisect

    return bisect.bisect_right(offsets, index)


def extract_methods(source: str, file: str = "") -> list[MethodSource]:
    if not source.strip():
        return []
    tree = javalang.parse.parse(source)
    offsets = _line_offsets(source)
    lines = source.splitlines()
    result: list[MethodSource] = []
    node_types = (javalang.tree.MethodDeclaration, javalang.tree.ConstructorDeclaration)

    for path, node in tree:
        if not isinstance(node, node_types) or node.position is None:
            continue
        class_nodes = [
            part
            for part in path
            if isinstance(
                part,
                (
                    javalang.tree.ClassDeclaration,
                    javalang.tree.EnumDeclaration,
                    javalang.tree.InterfaceDeclaration,
                    javalang.tree.AnnotationDeclaration,
                ),
            )
        ]
        class_name = "$".join(item.name for item in class_nodes) or Path(file).stem
        candidate_lines = [node.position.line]
        candidate_lines.extend(
            annotation.position.line
            for annotation in (getattr(node, "annotations", None) or [])
            if annotation.position is not None
        )
        start_line = min(candidate_lines)
        start_index = offsets[start_line - 1]
        end_index = _scan_declaration_end(source, start_index)
        end_line = _line_for_index(offsets, max(start_index, end_index - 1))
        method_source = "\n".join(lines[start_line - 1 : end_line])
        parameter_types = []
        for parameter in getattr(node, "parameters", None) or []:
            rendered = _type_text(parameter.type)
            if getattr(parameter, "varargs", False):
                rendered += "..."
            parameter_types.append(rendered)
        result.append(
            MethodSource(
                file=file,
                class_name=class_name,
                name=node.name,
                parameter_types=tuple(parameter_types),
                constructor=isinstance(node, javalang.tree.ConstructorDeclaration),
                start_line=start_line,
                end_line=end_line,
                source=method_source,
            )
        )
    return result


def changed_line_sets(buggy_source: str, fixed_source: str) -> tuple[set[int], set[int]]:
    buggy_lines = buggy_source.splitlines()
    fixed_lines = fixed_source.splitlines()
    matcher = difflib.SequenceMatcher(a=buggy_lines, b=fixed_lines, autojunk=False)
    buggy_changed: set[int] = set()
    fixed_changed: set[int] = set()
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        buggy_changed.update(range(i1 + 1, i2 + 1))
        fixed_changed.update(range(j1 + 1, j2 + 1))
    return buggy_changed, fixed_changed


def _line_has_code(line: str, in_block: bool) -> tuple[bool, bool]:
    text = line.strip()
    if not text:
        return False, in_block
    if in_block:
        end = text.find("*/")
        if end < 0:
            return False, True
        return _line_has_code(text[end + 2 :], False)
    while text:
        if text.startswith("//"):
            return False, False
        if text.startswith("/*"):
            end = text.find("*/", 2)
            if end < 0:
                return False, True
            text = text[end + 2 :].strip()
            continue
        if text.startswith("*"):
            end = text.find("*/")
            if end < 0:
                return False, False
            text = text[end + 2 :].strip()
            continue
        if re.fullmatch(r"[{}();]+", text):
            return False, False
        return True, False
    return False, False


def lexical_effective_lines(source: str, candidates: Iterable[int]) -> list[int]:
    wanted = set(int(value) for value in candidates)
    if not wanted:
        return []
    result: list[int] = []
    in_block = False
    for line_number, line in enumerate(source.splitlines(), start=1):
        has_code, in_block = _line_has_code(line, in_block)
        if line_number in wanted and has_code:
            result.append(line_number)
    return result


def pair_changed_methods(
    buggy_source: str,
    fixed_source: str,
    *,
    file: str,
) -> list[MethodChange]:
    buggy_methods = extract_methods(buggy_source, file)
    fixed_methods = extract_methods(fixed_source, file)
    buggy_changed, fixed_changed = changed_line_sets(buggy_source, fixed_source)
    by_exact: dict[tuple[object, ...], list[MethodSource]] = defaultdict(list)
    by_loose: dict[tuple[object, ...], list[MethodSource]] = defaultdict(list)
    for method in buggy_methods:
        by_exact[method.exact_key].append(method)
        by_loose[method.loose_key].append(method)
    consumed: set[int] = set()
    result: list[MethodChange] = []

    for fixed in fixed_methods:
        fixed_lines = {
            line for line in fixed_changed if fixed.start_line <= line <= fixed.end_line
        }
        exact = [item for item in by_exact.get(fixed.exact_key, []) if id(item) not in consumed]
        buggy = exact[0] if exact else None
        pairing = "EXACT"
        if buggy is None:
            loose = [item for item in by_loose.get(fixed.loose_key, []) if id(item) not in consumed]
            buggy = loose[0] if len(loose) == 1 else None
            pairing = "SIGNATURE_FALLBACK" if buggy is not None else "FUNCTION_ADD"
        buggy_lines: set[int] = set()
        if buggy is not None:
            consumed.add(id(buggy))
            buggy_lines = {
                line for line in buggy_changed if buggy.start_line <= line <= buggy.end_line
            }
        if not fixed_lines and not buggy_lines:
            continue
        effective = lexical_effective_lines(fixed_source, fixed_lines)
        result.append(
            MethodChange(
                file=file,
                buggy=buggy,
                fixed=fixed,
                buggy_changed_lines=sorted(buggy_lines),
                fixed_changed_lines=sorted(fixed_lines),
                lexical_effective_lines=effective,
                pairing=pairing,
            )
        )
    return result


def replace_fixed_method_with_buggy(fixed_file_source: str, change: MethodChange) -> str:
    if change.buggy is None:
        raise ValueError("function additions cannot be method-isolated by replacement")
    lines = fixed_file_source.splitlines(keepends=True)
    replacement = change.buggy.source
    if lines and any(line.endswith("\r\n") for line in lines):
        replacement = replacement.replace("\n", "\r\n")
    if replacement and not replacement.endswith(("\n", "\r\n")):
        replacement += "\r\n" if "\r\n" in replacement else "\n"
    start = change.fixed.start_line - 1
    end = change.fixed.end_line
    return "".join(lines[:start]) + replacement + "".join(lines[end:])


def remove_fixed_method(fixed_file_source: str, change: MethodChange) -> str:
    lines = fixed_file_source.splitlines(keepends=True)
    start = change.fixed.start_line - 1
    end = change.fixed.end_line
    return "".join(lines[:start]) + "".join(lines[end:])


def package_name(source: str) -> str:
    match = re.search(r"^\s*package\s+([\w.]+)\s*;", source, flags=re.MULTILINE)
    return match.group(1) if match else ""

