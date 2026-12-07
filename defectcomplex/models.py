from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class MethodSource:
    file: str
    class_name: str
    name: str
    parameter_types: tuple[str, ...]
    constructor: bool
    start_line: int
    end_line: int
    source: str

    @property
    def exact_key(self) -> tuple[Any, ...]:
        return (
            self.class_name,
            self.name,
            self.parameter_types,
            self.constructor,
        )

    @property
    def loose_key(self) -> tuple[Any, ...]:
        return (
            self.class_name,
            self.name,
            len(self.parameter_types),
            self.constructor,
        )


@dataclass
class MethodChange:
    file: str
    buggy: MethodSource | None
    fixed: MethodSource
    buggy_changed_lines: list[int]
    fixed_changed_lines: list[int]
    lexical_effective_lines: list[int]
    pairing: str

    @property
    def method_id(self) -> str:
        params = ",".join(self.fixed.parameter_types)
        return f"{self.fixed.class_name}#{self.fixed.name}({params})"


@dataclass
class CoverageEvidence:
    jacoco_instruction_lines: list[int]
    covered_lines: list[int]
    lexical_changed_lines: list[int]
    effective_changed_lines: list[int]
    covered_effective_lines: list[int]
    mcc: float | None


@dataclass
class Gate:
    name: str
    passed: bool
    status: str = "PASS"
    reason: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def fail(cls, name: str, reason: str, **evidence: Any) -> "Gate":
        return cls(name=name, passed=False, status="FAIL", reason=reason, evidence=evidence)

    @classmethod
    def invalid(cls, name: str, reason: str, **evidence: Any) -> "Gate":
        return cls(name=name, passed=False, status="INVALID", reason=reason, evidence=evidence)


@dataclass
class MethodScreenResult:
    project: str
    bug_id: int
    method_id: str
    file: str
    categories: list[str]
    gates: list[Gate]
    change: MethodChange
    coverage: CoverageEvidence | None = None
    workspaces: dict[str, str] = field(default_factory=dict)
    test_provenance: dict[str, Any] = field(default_factory=dict)

    @property
    def admitted(self) -> bool:
        return bool(self.gates) and all(gate.passed for gate in self.gates)

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["admitted"] = self.admitted
        return result


def path_text(path: str | Path) -> str:
    return str(Path(path).resolve())

