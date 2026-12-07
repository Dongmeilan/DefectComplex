from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import os
from pathlib import Path
import shutil
from typing import Iterable

from .command import CommandError, CommandResult, run


@dataclass(frozen=True)
class BugMetadata:
    project: str
    bug_id: int
    revision_buggy: str
    revision_fixed: str
    repository: str
    vcs: str


@dataclass(frozen=True)
class TestOutcome:
    passed: bool
    returncode: int
    failing_tests: tuple[str, ...]
    stdout: str
    stderr: str

    @property
    def semantic_failure(self) -> bool:
        return bool(self.failing_tests)


def _split_property(value: str) -> list[str]:
    normalized = value.replace(";", "\n").replace(",", "\n")
    return [part.strip() for part in normalized.splitlines() if part.strip()]


class Defects4J:
    def __init__(self, executable: str = "defects4j", timeout: int = 1200):
        self.executable = executable
        self.timeout = timeout

    def _run(
        self,
        args: Iterable[str],
        *,
        cwd: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        check: bool = False,
        timeout: int | None = None,
    ) -> CommandResult:
        return run(
            [self.executable, *args],
            cwd=cwd,
            env=env,
            timeout=timeout or self.timeout,
            check=check,
        )

    def info(self, project: str, bug_id: int | None = None) -> CommandResult:
        args = ["info", "-p", project]
        if bug_id is not None:
            args += ["-b", str(bug_id)]
        return self._run(args, check=True)

    def query(self, project: str, fields: list[str]) -> list[dict[str, str]]:
        result = self._run(
            ["query", "-p", project, "-q", ",".join(fields)],
            check=True,
        )
        rows = list(csv.reader(io.StringIO(result.stdout)))
        if not rows:
            return []
        if rows[0] == fields:
            return [dict(zip(fields, row)) for row in rows[1:] if row]
        return [dict(zip(fields, row)) for row in rows if row]

    def bug_metadata(self, project: str, bug_id: int) -> BugMetadata:
        fields = [
            "bug.id",
            "revision.id.buggy",
            "revision.id.fixed",
            "project.repository",
            "project.vcs",
        ]
        rows = self.query(project, fields)
        row = next((item for item in rows if item.get("bug.id") == str(bug_id)), None)
        if row is None:
            raise RuntimeError(f"Defects4J metadata not found for {project}-{bug_id}")
        return BugMetadata(
            project=project,
            bug_id=bug_id,
            revision_buggy=row.get("revision.id.buggy", ""),
            revision_fixed=row.get("revision.id.fixed", ""),
            repository=row.get("project.repository", ""),
            vcs=row.get("project.vcs", ""),
        )

    def checkout(self, project: str, version: str, workspace: Path) -> Path:
        workspace = workspace.resolve()
        if workspace.exists():
            if workspace.parent == workspace or len(workspace.parts) < 3:
                raise ValueError(f"refusing to replace broad workspace path: {workspace}")
            shutil.rmtree(workspace)
        workspace.parent.mkdir(parents=True, exist_ok=True)
        self._run(
            ["checkout", "-p", project, "-v", version, "-w", str(workspace)],
            check=True,
            timeout=max(self.timeout, 1800),
        )
        return workspace

    def export(self, workspace: Path, property_name: str) -> str:
        result = self._run(
            ["export", "-p", property_name],
            cwd=workspace,
            check=True,
        )
        return result.stdout.strip()

    def export_list(self, workspace: Path, property_name: str) -> list[str]:
        return _split_property(self.export(workspace, property_name))

    def compile(self, workspace: Path) -> CommandResult:
        return self._run(["compile"], cwd=workspace, check=False)

    def test(
        self,
        workspace: Path,
        selectors: Iterable[str] | None = None,
        *,
        env: dict[str, str] | None = None,
    ) -> TestOutcome:
        selectors = list(selectors or [])
        combined_stdout: list[str] = []
        combined_stderr: list[str] = []
        returncode = 0
        if selectors:
            commands = [["test", "-t", selector] for selector in selectors]
        else:
            commands = [["test"]]
        all_failing: list[str] = []
        for args in commands:
            stale_failures = workspace / "failing_tests"
            if stale_failures.exists():
                stale_failures.unlink()
            result = self._run(args, cwd=workspace, env=env, check=False)
            combined_stdout.append(result.stdout)
            combined_stderr.append(result.stderr)
            returncode = max(returncode, result.returncode)
            all_failing.extend(self._read_failing_tests(workspace))
        failing = sorted(set(all_failing))
        return TestOutcome(
            passed=returncode == 0 and not failing,
            returncode=returncode,
            failing_tests=tuple(failing),
            stdout="\n".join(combined_stdout),
            stderr="\n".join(combined_stderr),
        )

    @staticmethod
    def _read_failing_tests(workspace: Path) -> list[str]:
        path = workspace / "failing_tests"
        if not path.exists():
            return []
        failing: list[str] = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("--- "):
                failing.append(line[4:].strip())
        return failing


def git_file(repo: Path, revision: str, relative_path: str) -> str | None:
    result = run(
        ["git", "-C", str(repo), "show", f"{revision}:{relative_path}"],
        check=False,
    )
    return result.stdout if result.ok else None


def git_files(repo: Path, revision: str, root: str) -> list[str]:
    result = run(
        ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", revision, "--", root],
        check=True,
    )
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def restore_git_tree(repo: Path, revision: str, workspace: Path, roots: Iterable[str]) -> None:
    """Replace workspace roots with the exact files from a Git revision."""
    workspace = workspace.resolve()
    for raw_root in roots:
        root = raw_root.replace("\\", "/").strip("/")
        destination = (workspace / root).resolve()
        if workspace not in destination.parents:
            raise ValueError(f"test root escapes workspace: {root}")
        if destination.exists():
            shutil.rmtree(destination)
        for relative in git_files(repo, revision, root):
            content = git_file(repo, revision, relative)
            if content is None:
                continue
            target = (workspace / relative).resolve()
            if workspace not in target.parents:
                raise ValueError(f"test file escapes workspace: {relative}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="")


def fqn_to_relative_java(fqn: str) -> str:
    class_fqn = fqn.split("::", 1)[0].split("#", 1)[0]
    top_level = class_fqn.split("$", 1)[0]
    return top_level.replace(".", "/") + ".java"


def find_test_file(workspace: Path, test_roots: Iterable[str], fqn: str) -> Path | None:
    relative = fqn_to_relative_java(fqn)
    for root in test_roots:
        candidate = workspace / root / relative
        if candidate.exists():
            return candidate
    basename = Path(relative).name
    for root in test_roots:
        base = workspace / root
        if base.exists():
            matches = list(base.rglob(basename))
            if len(matches) == 1:
                return matches[0]
    return None

