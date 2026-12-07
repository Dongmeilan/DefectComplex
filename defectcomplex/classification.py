from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

import javalang

from .models import MethodChange
from .vendor.change_category import (
    BODY_CHANGE_TYPES,
    extract_changedistiller_types,
    map_to_benchmark_categories,
)
from .vendor.nonessential_find import detect_nonessential_by_ast


@dataclass(frozen=True)
class Classification:
    categories: tuple[str, ...]
    fine_grained_types: tuple[str, ...]
    dependency_evidence: tuple[dict[str, Any], ...]
    nonessential: bool
    nonessential_categories: tuple[str, ...]
    raw_output: str


def _wrapper(method_source: str, class_name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_$]", "_", class_name or "ChangedClass")
    if safe[:1].isdigit():
        safe = "_" + safe
    return f"class {safe} {{\n{method_source or ''}\n}}\n"


def run_changedistiller(
    change: MethodChange,
    *,
    jar_path: Path,
    cdmain_dir: Path,
    java: str = "java",
) -> str:
    with tempfile.TemporaryDirectory(prefix="defectcomplex_cd_") as temp:
        root = Path(temp)
        old_file = root / "Old.java"
        new_file = root / "New.java"
        class_name = change.fixed.class_name.split("$")[-1]
        old_file.write_text(
            _wrapper(change.buggy.source if change.buggy else "", class_name),
            encoding="utf-8",
        )
        new_file.write_text(_wrapper(change.fixed.source, class_name), encoding="utf-8")
        separator = ";" if os.name == "nt" else ":"
        classpath = f"{cdmain_dir.resolve()}{separator}{jar_path.resolve()}"
        completed = subprocess.run(
            [java, "-cp", classpath, "CDMain", str(old_file), str(new_file)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        return (completed.stdout or "") + ("\n" + completed.stderr if completed.stderr else "")


def dependency_evidence(fixed_file_source: str, change: MethodChange) -> list[dict[str, Any]]:
    """Conservative field/static/super dependency evidence on changed lines."""
    try:
        tree = javalang.parse.parse(fixed_file_source)
    except Exception:
        return []
    candidates = []
    node_types = (javalang.tree.MethodDeclaration, javalang.tree.ConstructorDeclaration)
    for _path, node in tree:
        if not isinstance(node, node_types) or node.position is None:
            continue
        if node.name != change.fixed.name:
            continue
        if change.fixed.start_line <= node.position.line <= change.fixed.end_line:
            candidates.append(node)
    if len(candidates) != 1:
        return []
    method = candidates[0]
    changed = set(change.lexical_effective_lines)
    locals_: set[str] = {
        parameter.name for parameter in (getattr(method, "parameters", None) or [])
    }
    for _path, local in method.filter(javalang.tree.LocalVariableDeclaration):
        locals_.update(item.name for item in local.declarators)
    evidence: list[dict[str, Any]] = []
    for _path, invocation in method.filter(javalang.tree.MethodInvocation):
        line = invocation.position.line if invocation.position else None
        if line not in changed:
            continue
        qualifier = invocation.qualifier or ""
        root = qualifier.split(".", 1)[0] if qualifier else ""
        if qualifier == "super":
            kind = "SUPER_METHOD_INVOCATION"
        elif qualifier.startswith("this."):
            kind = "CURRENT_FIELD_METHOD_INVOCATION"
        elif root and root not in locals_ and root[:1].isupper():
            kind = "PROJECT_OR_EXTERNAL_STATIC_INVOCATION"
        elif root and root not in locals_:
            kind = "LIKELY_FIELD_OBJECT_INVOCATION"
        else:
            continue
        evidence.append(
            {
                "kind": kind,
                "line": line,
                "qualifier": qualifier,
                "method": invocation.member,
            }
        )
    for _path, invocation in method.filter(javalang.tree.SuperMethodInvocation):
        line = invocation.position.line if invocation.position else None
        if line in changed:
            evidence.append(
                {"kind": "SUPER_METHOD_INVOCATION", "line": line, "method": invocation.member}
            )
    return evidence


def classify_change(
    change: MethodChange,
    *,
    fixed_file_source: str,
    jar_path: Path,
    cdmain_dir: Path,
    java: str = "java",
) -> Classification:
    raw = run_changedistiller(
        change,
        jar_path=jar_path,
        cdmain_dir=cdmain_dir,
        java=java,
    )
    details = extract_changedistiller_types(raw)
    evidence = dependency_evidence(fixed_file_source, change)
    categories = map_to_benchmark_categories(
        details,
        has_dependency_invocation=bool(evidence),
    )
    if change.buggy is None:
        categories.add("FUNCTION_ADD")
    if change.pairing == "SIGNATURE_FALLBACK":
        categories.add("SIGNATURE_CHANGE")

    entry = {
        "product_info": {
            "filename": change.file,
            "old_code": change.buggy.source if change.buggy else "",
            "new_code": change.fixed.source,
        },
        "class_product": change.fixed.class_name.split("$")[-1],
        "change_info": {
            "new_effective_changed_lines": change.lexical_effective_lines,
        },
        "_meta": {"method": change.fixed.name, "clazz": change.fixed.class_name},
    }
    nonessential = detect_nonessential_by_ast(entry)
    return Classification(
        categories=tuple(sorted(categories)),
        fine_grained_types=tuple(sorted(details)),
        dependency_evidence=tuple(evidence),
        nonessential=bool(nonessential.get("is_nonessential", False)),
        nonessential_categories=tuple(sorted(nonessential.get("categories", []) or [])),
        raw_output=raw,
    )

