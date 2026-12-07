from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Iterable

from .defects4j import find_test_file, fqn_to_relative_java, git_file
from .java_methods import extract_methods


@dataclass(frozen=True)
class TestProvenance:
    test: str
    status: str
    pre_fix_path: str | None
    fixed_path: str | None
    old_method: str | None
    fixed_method: str | None

    @property
    def visible_to_agent(self) -> bool:
        return self.status in {"OLD_UNCHANGED", "OLD_MODIFIED"}

    @property
    def fixed_form_withheld(self) -> bool:
        return self.status in {"NEW_AFTER_FIX", "OLD_MODIFIED"}


def _method_name(test: str) -> str:
    if "::" in test:
        return test.rsplit("::", 1)[1]
    if "#" in test:
        return test.rsplit("#", 1)[1]
    return ""


def _normalize_java(text: str) -> str:
    without_comments = re.sub(r"/\*.*?\*/|//[^\r\n]*", "", text, flags=re.DOTALL)
    return re.sub(r"\s+", "", without_comments)


def _extract_named_method(source: str | None, method_name: str, file: str) -> str | None:
    if not source or not method_name:
        return None
    try:
        methods = extract_methods(source, file)
    except Exception:
        return None
    candidates = [method.source for method in methods if method.name == method_name]
    return candidates[0] if len(candidates) == 1 else None


def classify_test_provenance(
    test: str,
    *,
    raw_repo: Path,
    pre_fix_revision: str,
    fixed_workspace: Path,
    test_roots: Iterable[str],
) -> TestProvenance:
    relative_tail = fqn_to_relative_java(test)
    old_path = None
    old_file = None
    for root in test_roots:
        candidate = str(Path(root) / relative_tail).replace("\\", "/")
        content = git_file(raw_repo, pre_fix_revision, candidate)
        if content is not None:
            old_path = candidate
            old_file = content
            break
    fixed_path_obj = find_test_file(fixed_workspace, test_roots, test)
    fixed_path = (
        str(fixed_path_obj.relative_to(fixed_workspace)).replace("\\", "/")
        if fixed_path_obj is not None
        else None
    )
    fixed_file = (
        fixed_path_obj.read_text(encoding="utf-8", errors="replace")
        if fixed_path_obj is not None
        else None
    )
    method_name = _method_name(test)
    old_method = _extract_named_method(old_file, method_name, old_path or "")
    fixed_method = _extract_named_method(fixed_file, method_name, fixed_path or "")
    if old_method is None:
        status = "NEW_AFTER_FIX"
    elif fixed_method is None:
        status = "REMOVED_OR_UNRESOLVED"
    elif _normalize_java(old_method) == _normalize_java(fixed_method):
        status = "OLD_UNCHANGED"
    else:
        status = "OLD_MODIFIED"
    return TestProvenance(
        test=test,
        status=status,
        pre_fix_path=old_path,
        fixed_path=fixed_path,
        old_method=old_method,
        fixed_method=fixed_method,
    )

