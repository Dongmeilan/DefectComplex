from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shutil
from typing import Any, Iterable

from .classification import Classification, classify_change
from .coverage import JaCoCoRunner, evidence_from_report, parse_jacoco_source_lines
from .defects4j import (
    Defects4J,
    TestOutcome,
    find_test_file,
    fqn_to_relative_java,
    git_file,
    restore_git_tree,
)
from .java_methods import (
    extract_methods,
    pair_changed_methods,
    remove_fixed_method,
    replace_fixed_method_with_buggy,
)
from .models import CoverageEvidence, Gate, MethodChange, MethodScreenResult
from .provenance import TestProvenance, classify_test_provenance


SUPPORTED_CATEGORIES = {
    "FUNCTION_ADD",
    "SIGNATURE_CHANGE",
    "BEHAVIORAL_LOCAL_CHANGE",
    "DEPENDENCY_INVOCATION_CHANGE",
}


def _split_dirs(value: str) -> list[str]:
    value = value.replace(";", "\n")
    if os.pathsep != ";":
        value = value.replace(os.pathsep, "\n")
    return [item.strip().replace("\\", "/") for item in value.splitlines() if item.strip()]


def _copy_workspace(source: Path, destination: Path) -> None:
    if destination.exists():
        if destination.parent == destination or len(destination.parts) < 3:
            raise ValueError(f"refusing to replace broad path: {destination}")
        shutil.rmtree(destination)
    shutil.copytree(
        source,
        destination,
        ignore=shutil.ignore_patterns("target", "build", ".gradle", "jacoco.exec"),
    )


def _relative_source_file(workspace: Path, source_roots: Iterable[str], class_fqn: str) -> str | None:
    tail = class_fqn.split("$", 1)[0].replace(".", "/") + ".java"
    for root in source_roots:
        candidate = workspace / root / tail
        if candidate.exists():
            return str(candidate.relative_to(workspace)).replace("\\", "/")
    basename = Path(tail).name
    matches: list[Path] = []
    for root in source_roots:
        base = workspace / root
        if base.exists():
            matches.extend(base.rglob(basename))
    unique = sorted(set(path.resolve() for path in matches))
    if len(unique) == 1:
        return str(unique[0].relative_to(workspace.resolve())).replace("\\", "/")
    return None


def discover_visible_test_methods(
    workspace: Path,
    test_roots: Iterable[str],
    relevant_test_classes: Iterable[str],
) -> list[str]:
    selectors: list[str] = []
    for test_class in sorted(set(relevant_test_classes)):
        path = find_test_file(workspace, test_roots, test_class)
        if path is None:
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        try:
            methods = extract_methods(source, str(path))
        except Exception:
            continue
        for method in methods:
            header = method.source[: min(len(method.source), 600)]
            junit_annotation = any(
                marker in header
                for marker in (
                    "@Test",
                    "@ParameterizedTest",
                    "@RepeatedTest",
                    "@TestFactory",
                    "@Theory",
                )
            )
            junit3 = method.name.startswith("test") and not method.parameter_types
            if junit_annotation or junit3:
                selectors.append(f"{test_class}::{method.name}")
    return sorted(set(selectors))


@dataclass
class ScreenConfig:
    project: str
    bug_id: int
    workspace: Path
    output: Path
    defects4j_executable: str = "defects4j"
    jacoco_agent: Path | None = None
    jacoco_cli: Path | None = None
    changedistiller_jar: Path | None = None
    cdmain_dir: Path | None = None
    java: str = "java"
    min_effective_lines: int = 4
    max_old_mcc: float = 0.60
    timeout: int = 1200
    max_candidate_tests: int | None = None


class ScreenEngine:
    def __init__(self, config: ScreenConfig):
        self.config = config
        self.d4j = Defects4J(config.defects4j_executable, timeout=config.timeout)
        if config.jacoco_agent is None or config.jacoco_cli is None:
            raise ValueError("JaCoCo agent and CLI jars are required")
        self.jacoco = JaCoCoRunner(
            defects4j=self.d4j,
            agent_jar=config.jacoco_agent,
            cli_jar=config.jacoco_cli,
            java=config.java,
        )
        project_root = Path(__file__).resolve().parents[1]
        self.changedistiller_jar = (
            config.changedistiller_jar
            or project_root / "tools" / "changedistiller-0.0.1-SNAPSHOT-jar-with-dependencies.jar"
        )
        self.cdmain_dir = config.cdmain_dir or project_root / "tools"

    def _write_results(self, results: list[MethodScreenResult], bug_gates: list[Gate]) -> None:
        self.config.output.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "project": self.config.project,
            "bug_id": self.config.bug_id,
            "policy": {
                "min_effective_lines": self.config.min_effective_lines,
                "max_old_mcc_exclusive": self.config.max_old_mcc,
                "coverage_denominator": "fixed_changed_lines_intersect_jacoco_instruction_lines",
                "test_visibility": "real_pre_fix_provenance",
                "method_fault": "fixed_version_with_only_target_method_reverted",
            },
            "bug_gates": [asdict(gate) for gate in bug_gates],
            "methods": [result.to_dict() for result in results],
            "admitted_count": sum(result.admitted for result in results),
        }
        self.config.output.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def screen(self) -> list[MethodScreenResult]:
        cfg = self.config
        root = cfg.workspace.resolve()
        root.mkdir(parents=True, exist_ok=True)
        buggy = self.d4j.checkout(cfg.project, f"{cfg.bug_id}b", root / "buggy")
        fixed = self.d4j.checkout(cfg.project, f"{cfg.bug_id}f", root / "fixed")
        bug_gates: list[Gate] = []

        buggy_compile = self.d4j.compile(buggy)
        fixed_compile = self.d4j.compile(fixed)
        bug_gates.append(
            Gate(
                "BUGGY_AND_FIXED_COMPILE",
                buggy_compile.ok and fixed_compile.ok,
                status="PASS" if buggy_compile.ok and fixed_compile.ok else "INVALID",
                reason="" if buggy_compile.ok and fixed_compile.ok else "Defects4J compile failed",
            )
        )
        if not bug_gates[-1].passed:
            self._write_results([], bug_gates)
            return []

        triggers = self.d4j.export_list(fixed, "tests.trigger")
        fixed_trigger = self.d4j.test(fixed, triggers)
        buggy_trigger = self.d4j.test(buggy, triggers)
        reproducible = fixed_trigger.passed and buggy_trigger.semantic_failure
        bug_gates.append(
            Gate(
                "DEFECTS4J_REAL_FAULT_REPRODUCIBLE",
                reproducible,
                status="PASS" if reproducible else "INVALID",
                reason="" if reproducible else "trigger behavior is not fixed-pass/buggy-fail",
                evidence={
                    "triggers": triggers,
                    "buggy_failures": list(buggy_trigger.failing_tests),
                    "fixed_failures": list(fixed_trigger.failing_tests),
                },
            )
        )
        if not reproducible:
            self._write_results([], bug_gates)
            return []

        metadata = self.d4j.bug_metadata(cfg.project, cfg.bug_id)
        raw_repo = Path(metadata.repository)
        git_supported = metadata.vcs.lower() == "git" and raw_repo.exists()
        bug_gates.append(
            Gate(
                "TRUE_PRE_FIX_TEST_PROVENANCE_AVAILABLE",
                git_supported,
                status="PASS" if git_supported else "INVALID",
                reason="" if git_supported else "initial adapter requires a local Git project repository",
                evidence={"repository": metadata.repository, "vcs": metadata.vcs},
            )
        )
        if not git_supported:
            self._write_results([], bug_gates)
            return []

        source_roots = _split_dirs(self.d4j.export(fixed, "dir.src.classes"))
        test_roots = _split_dirs(self.d4j.export(fixed, "dir.src.tests"))
        modified_classes = self.d4j.export_list(fixed, "classes.modified")
        relevant_classes = self.d4j.export_list(fixed, "tests.relevant")

        reference_visible = root / "reference-visible-old-tests"
        _copy_workspace(fixed, reference_visible)
        restore_git_tree(raw_repo, metadata.revision_buggy, reference_visible, test_roots)
        selectors = discover_visible_test_methods(reference_visible, test_roots, relevant_classes)
        if cfg.max_candidate_tests is not None:
            selectors = selectors[: cfg.max_candidate_tests]
        visible_suite = self.d4j.test(reference_visible, relevant_classes)
        visible_baseline_ok = visible_suite.passed
        bug_gates.append(
            Gate(
                "VISIBLE_OLD_TEST_BASELINE_PASSES_REFERENCE",
                visible_baseline_ok,
                status="PASS" if visible_baseline_ok else "INVALID",
                reason="" if visible_baseline_ok else "real pre-fix tests do not pass on fixed production",
                evidence={"failures": list(visible_suite.failing_tests), "candidate_methods": len(selectors)},
            )
        )
        if not visible_baseline_ok:
            self._write_results([], bug_gates)
            return []

        trigger_provenance = [
            classify_test_provenance(
                trigger,
                raw_repo=raw_repo,
                pre_fix_revision=metadata.revision_buggy,
                fixed_workspace=fixed,
                test_roots=test_roots,
            )
            for trigger in triggers
        ]

        results: list[MethodScreenResult] = []
        for class_fqn in modified_classes:
            relative = _relative_source_file(fixed, source_roots, class_fqn)
            buggy_relative = _relative_source_file(buggy, source_roots, class_fqn)
            if relative is None or buggy_relative is None:
                continue
            fixed_source = (fixed / relative).read_text(encoding="utf-8", errors="replace")
            buggy_source = (buggy / buggy_relative).read_text(encoding="utf-8", errors="replace")
            try:
                changes = pair_changed_methods(buggy_source, fixed_source, file=relative)
            except Exception:
                continue

            report_by_selector: dict[str, Path] = {}
            for index, selector in enumerate(selectors):
                run_result = self.jacoco.run_visible_tests(
                    reference_visible,
                    selectors=[selector],
                    target_class_fqn=class_fqn,
                    output_dir=root / "coverage" / class_fqn / f"candidate-{index:05d}",
                )
                if run_result.outcome.passed and run_result.xml_path is not None:
                    report_by_selector[selector] = run_result.xml_path

            for change in changes:
                classification = classify_change(
                    change,
                    fixed_file_source=fixed_source,
                    jar_path=self.changedistiller_jar,
                    cdmain_dir=self.cdmain_dir,
                    java=cfg.java,
                )
                gates = self._static_gates(change, classification)
                selected_selector, coverage = self._select_old_test(
                    change,
                    fixed_source,
                    report_by_selector,
                )
                if coverage is None:
                    gates.append(Gate.fail("VISIBLE_OLD_TEST_DYNAMIC_ASSOCIATION", "no old test method dynamically reached target method below threshold"))
                else:
                    gates.extend(self._coverage_gates(coverage, selected_selector or ""))

                result = MethodScreenResult(
                    project=cfg.project,
                    bug_id=cfg.bug_id,
                    method_id=change.method_id,
                    file=relative,
                    categories=list(classification.categories),
                    gates=gates,
                    change=change,
                    coverage=coverage,
                    test_provenance={
                        "selected_old_test": selected_selector,
                        "triggers": [asdict(item) for item in trigger_provenance],
                    },
                )
                if coverage is not None and all(gate.passed for gate in gates):
                    self._isolation_gates(
                        result,
                        fixed=fixed,
                        reference_visible=reference_visible,
                        relative_file=relative,
                        fixed_source=fixed_source,
                        selected_old_test=selected_selector or "",
                        visible_test_classes=relevant_classes,
                        triggers=triggers,
                        visible_triggers=[
                            item.test for item in trigger_provenance if item.visible_to_agent
                        ],
                        expected_trigger_failures=set(buggy_trigger.failing_tests),
                        root=root,
                    )
                results.append(result)

        self._write_results(results, bug_gates)
        return results

    def _static_gates(self, change: MethodChange, classification: Classification) -> list[Gate]:
        supported = bool(set(classification.categories) & SUPPORTED_CATEGORIES)
        return [
            Gate(
                "SUPPORTED_CHANGE_TYPE",
                supported,
                status="PASS" if supported else "FAIL",
                reason="" if supported else "no supported ChangeDistiller category",
                evidence={
                    "categories": list(classification.categories),
                    "fine_grained": list(classification.fine_grained_types),
                    "dependency_evidence": list(classification.dependency_evidence),
                },
            ),
            Gate(
                "BEHAVIORALLY_SUBSTANTIVE_STATIC",
                not classification.nonessential,
                status="PASS" if not classification.nonessential else "FAIL",
                reason="" if not classification.nonessential else "AST normalization classified the repair as nonessential",
                evidence={"categories": list(classification.nonessential_categories)},
            ),
        ]

    def _select_old_test(
        self,
        change: MethodChange,
        fixed_source: str,
        reports: dict[str, Path],
    ) -> tuple[str | None, CoverageEvidence | None]:
        candidates: list[tuple[float, str, CoverageEvidence]] = []
        source_filename = Path(change.file).name
        for selector, xml in reports.items():
            evidence = evidence_from_report(
                xml,
                fixed_source=fixed_source,
                source_filename=source_filename,
                lexical_changed_lines=change.lexical_effective_lines,
            )
            _instructions, covered = parse_jacoco_source_lines(
                xml,
                package=self._package(fixed_source),
                source_filename=source_filename,
            )
            method_reached = any(
                change.fixed.start_line <= line <= change.fixed.end_line for line in covered
            )
            if not method_reached:
                continue
            candidates.append((evidence.mcc if evidence.mcc is not None else -1.0, selector, evidence))
        if not candidates:
            return None, None
        qualifying = [
            item
            for item in candidates
            if item[2].mcc is not None and item[2].mcc < self.config.max_old_mcc
        ]
        pool = qualifying or candidates
        _score, selector, evidence = sorted(pool, key=lambda item: (-item[0], item[1]))[0]
        return selector, evidence

    @staticmethod
    def _package(source: str) -> str:
        from .java_methods import package_name

        return package_name(source)

    def _coverage_gates(self, coverage: CoverageEvidence, selected_test: str) -> list[Gate]:
        size_ok = len(coverage.effective_changed_lines) >= self.config.min_effective_lines
        gap_ok = coverage.mcc is not None and coverage.mcc < self.config.max_old_mcc
        return [
            Gate(
                "JACOCO_EFFECTIVE_REPAIR_LINES_AT_LEAST_MINIMUM",
                size_ok,
                status="PASS" if size_ok else "FAIL",
                reason="" if size_ok else "too few fixed changed lines with JaCoCo instructions",
                evidence={
                    "minimum": self.config.min_effective_lines,
                    "effective_lines": coverage.effective_changed_lines,
                    "lexical_lines": coverage.lexical_changed_lines,
                },
            ),
            Gate(
                "VISIBLE_OLD_TEST_MCC_BELOW_THRESHOLD",
                gap_ok,
                status="PASS" if gap_ok else "FAIL",
                reason="" if gap_ok else "old-test method coverage does not satisfy strict threshold",
                evidence={"test": selected_test, "mcc": coverage.mcc, "threshold": self.config.max_old_mcc},
            ),
        ]

    def _isolation_gates(
        self,
        result: MethodScreenResult,
        *,
        fixed: Path,
        reference_visible: Path,
        relative_file: str,
        fixed_source: str,
        selected_old_test: str,
        visible_test_classes: list[str],
        triggers: list[str],
        visible_triggers: list[str],
        expected_trigger_failures: set[str],
        root: Path,
    ) -> None:
        safe_id = result.method_id.replace("#", "_").replace("(", "_").replace(")", "_").replace(",", "_")
        safe_id = "".join(char if char.isalnum() or char in "._-" else "_" for char in safe_id)
        fault_visible = root / "method-faults" / safe_id / "visible-old-tests"
        fault_evaluator = root / "method-faults" / safe_id / "evaluator-tests"
        _copy_workspace(reference_visible, fault_visible)
        _copy_workspace(fixed, fault_evaluator)
        if result.change.buggy is None:
            fault_source = remove_fixed_method(fixed_source, result.change)
        else:
            fault_source = replace_fixed_method_with_buggy(fixed_source, result.change)
        for workspace in (fault_visible, fault_evaluator):
            target = workspace / relative_file
            target.write_text(fault_source, encoding="utf-8", newline="")

        compile_visible = self.d4j.compile(fault_visible)
        compile_evaluator = self.d4j.compile(fault_evaluator)
        compile_ok = compile_visible.ok and compile_evaluator.ok
        result.gates.append(
            Gate(
                "METHOD_ISOLATED_FAULT_COMPILES",
                compile_ok,
                status="PASS" if compile_ok else "INVALID",
                reason="" if compile_ok else "target-method-only reversion does not compile",
            )
        )
        if not compile_ok:
            return
        old_outcome = self.d4j.test(fault_visible, [selected_old_test])
        result.gates.append(
            Gate(
                "SELECTED_VISIBLE_OLD_TEST_DOES_NOT_ALREADY_EXPOSE_FAULT",
                old_outcome.passed,
                status="PASS" if old_outcome.passed else "FAIL",
                reason="" if old_outcome.passed else "genuine old test already detects the isolated fault",
                evidence={"failures": list(old_outcome.failing_tests)},
            )
        )
        visible_suite_outcome = self.d4j.test(fault_visible, visible_test_classes)
        result.gates.append(
            Gate(
                "ALL_VISIBLE_OLD_RELEVANT_TESTS_PASS_METHOD_FAULT",
                visible_suite_outcome.passed,
                status="PASS" if visible_suite_outcome.passed else "FAIL",
                reason="" if visible_suite_outcome.passed else "the genuine pre-fix suite already detects the isolated method fault",
                evidence={"failures": list(visible_suite_outcome.failing_tests)},
            )
        )
        visible_trigger_outcome = self.d4j.test(fault_visible, visible_triggers) if visible_triggers else None
        no_visible_trigger_detects = (
            visible_trigger_outcome is None or visible_trigger_outcome.passed
        )
        result.gates.append(
            Gate(
                "ALL_VISIBLE_OLD_TRIGGER_TESTS_DO_NOT_ALREADY_EXPOSE_METHOD_FAULT",
                no_visible_trigger_detects,
                status="PASS" if no_visible_trigger_detects else "FAIL",
                reason="" if no_visible_trigger_detects else "a genuine pre-fix trigger already detects the isolated method fault",
                evidence={
                    "visible_triggers": visible_triggers,
                    "failures": (
                        list(visible_trigger_outcome.failing_tests)
                        if visible_trigger_outcome is not None
                        else []
                    ),
                },
            )
        )
        trigger_outcome = self.d4j.test(fault_evaluator, triggers)
        observed = set(trigger_outcome.failing_tests)
        semantic = bool(observed & expected_trigger_failures)
        result.gates.append(
            Gate(
                "METHOD_ISOLATED_FAULT_HAS_SEMANTIC_WITNESS",
                semantic,
                status="PASS" if semantic else "FAIL",
                reason="" if semantic else "isolating this method does not reproduce a Defects4J trigger failure",
                evidence={
                    "observed_failures": sorted(observed),
                    "expected_bug_failures": sorted(expected_trigger_failures),
                },
            )
        )
        result.workspaces = {
            "V_ref": str(fixed),
            "V_ref_visible_old_tests": str(reference_visible),
            "V_fault_method_visible_old_tests": str(fault_visible),
            "V_fault_method_evaluator_tests": str(fault_evaluator),
        }

