from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import xml.etree.ElementTree as ET
from typing import Iterable

from .command import run
from .defects4j import Defects4J, TestOutcome
from .java_methods import package_name
from .models import CoverageEvidence


@dataclass(frozen=True)
class CoverageRun:
    outcome: TestOutcome
    xml_path: Path | None
    exec_path: Path | None
    error: str = ""


def _path_list(value: str) -> list[str]:
    parts = [value]
    for separator in ("\n", ";"):
        parts = [piece for item in parts for piece in item.split(separator)]
    if os.pathsep != ";":
        parts = [piece for item in parts for piece in item.split(os.pathsep)]
    return [part.strip() for part in parts if part.strip()]


def parse_jacoco_source_lines(
    xml_path: Path,
    *,
    package: str,
    source_filename: str,
) -> tuple[set[int], set[int]]:
    root = ET.parse(xml_path).getroot()
    package_path = package.replace(".", "/")
    sourcefiles = root.findall(
        f".//package[@name='{package_path}']/sourcefile[@name='{source_filename}']"
    )
    instruction_lines: set[int] = set()
    covered_lines: set[int] = set()
    for sourcefile in sourcefiles:
        for line in sourcefile.findall("line"):
            number = int(line.get("nr", "0"))
            missed = int(line.get("mi", "0"))
            covered = int(line.get("ci", "0"))
            if missed + covered > 0:
                instruction_lines.add(number)
            if covered > 0:
                covered_lines.add(number)
    return instruction_lines, covered_lines


def coverage_evidence(
    *,
    lexical_changed_lines: Iterable[int],
    instruction_lines: Iterable[int],
    covered_lines: Iterable[int],
) -> CoverageEvidence:
    lexical = set(int(value) for value in lexical_changed_lines)
    instructions = set(int(value) for value in instruction_lines)
    covered = set(int(value) for value in covered_lines)
    effective = lexical & instructions
    covered_effective = effective & covered
    mcc = len(covered_effective) / len(effective) if effective else None
    return CoverageEvidence(
        jacoco_instruction_lines=sorted(instructions),
        covered_lines=sorted(covered),
        lexical_changed_lines=sorted(lexical),
        effective_changed_lines=sorted(effective),
        covered_effective_lines=sorted(covered_effective),
        mcc=mcc,
    )


class JaCoCoRunner:
    def __init__(
        self,
        *,
        defects4j: Defects4J,
        agent_jar: Path,
        cli_jar: Path,
        java: str = "java",
    ):
        self.defects4j = defects4j
        self.agent_jar = agent_jar.resolve()
        self.cli_jar = cli_jar.resolve()
        self.java = java

    def run_visible_tests(
        self,
        workspace: Path,
        *,
        selectors: Iterable[str],
        target_class_fqn: str,
        output_dir: Path,
    ) -> CoverageRun:
        output_dir.mkdir(parents=True, exist_ok=True)
        exec_path = output_dir / "jacoco.exec"
        xml_path = output_dir / "jacoco.xml"
        for stale in (exec_path, xml_path):
            if stale.exists():
                stale.unlink()

        compile_result = self.defects4j.compile(workspace)
        if not compile_result.ok:
            outcome = TestOutcome(
                passed=False,
                returncode=compile_result.returncode,
                failing_tests=(),
                stdout=compile_result.stdout,
                stderr=compile_result.stderr,
            )
            return CoverageRun(outcome, None, None, "compile_failed")

        env = os.environ.copy()
        agent_option = (
            f"-javaagent:{self.agent_jar}=destfile={exec_path},"
            f"append=true,dumponexit=true,includes={target_class_fqn}*"
        )
        existing = env.get("JAVA_TOOL_OPTIONS", "").strip()
        env["JAVA_TOOL_OPTIONS"] = f"{existing} {agent_option}".strip()
        outcome = self.defects4j.test(workspace, selectors, env=env)
        if not exec_path.exists():
            return CoverageRun(outcome, None, None, "jacoco_exec_missing")

        class_dirs = [
            workspace / value
            for value in _path_list(self.defects4j.export(workspace, "dir.bin.classes"))
        ]
        source_dirs = [
            workspace / value
            for value in _path_list(self.defects4j.export(workspace, "dir.src.classes"))
        ]
        args = [self.java, "-jar", str(self.cli_jar), "report", str(exec_path)]
        for directory in class_dirs:
            if directory.exists():
                args += ["--classfiles", str(directory)]
        for directory in source_dirs:
            if directory.exists():
                args += ["--sourcefiles", str(directory)]
        args += ["--xml", str(xml_path)]
        report = run(args, cwd=workspace, check=False, timeout=600)
        if not report.ok or not xml_path.exists():
            return CoverageRun(outcome, None, exec_path, "jacoco_report_failed")
        return CoverageRun(outcome, xml_path, exec_path)


def evidence_from_report(
    xml_path: Path,
    *,
    fixed_source: str,
    source_filename: str,
    lexical_changed_lines: Iterable[int],
) -> CoverageEvidence:
    instructions, covered = parse_jacoco_source_lines(
        xml_path,
        package=package_name(fixed_source),
        source_filename=source_filename,
    )
    return coverage_evidence(
        lexical_changed_lines=lexical_changed_lines,
        instruction_lines=instructions,
        covered_lines=covered,
    )

