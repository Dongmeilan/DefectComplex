from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .command import run, which
from .defects4j import Defects4J
from .screening import ScreenConfig, ScreenEngine


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="defectcomplex")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="validate the external toolchain")
    doctor.add_argument("--defects4j", default="defects4j")
    doctor.add_argument("--java", default="java")
    doctor.add_argument("--jacoco-agent", type=Path, required=True)
    doctor.add_argument("--jacoco-cli", type=Path, required=True)

    screen = sub.add_parser("screen", help="screen one Defects4J bug at method level")
    screen.add_argument("--project", required=True)
    screen.add_argument("--bug", type=int, required=True)
    screen.add_argument("--workspace", type=Path, required=True)
    screen.add_argument("--output", type=Path, required=True)
    screen.add_argument("--defects4j", default="defects4j")
    screen.add_argument("--java", default="java")
    screen.add_argument("--jacoco-agent", type=Path, required=True)
    screen.add_argument("--jacoco-cli", type=Path, required=True)
    screen.add_argument("--changedistiller-jar", type=Path)
    screen.add_argument("--cdmain-dir", type=Path)
    screen.add_argument("--min-effective-lines", type=int, default=4)
    screen.add_argument("--max-old-mcc", type=float, default=0.60)
    screen.add_argument("--timeout", type=int, default=1200)
    screen.add_argument("--max-candidate-tests", type=int)
    return parser


def doctor(args: argparse.Namespace) -> int:
    checks: dict[str, object] = {}
    java = run([args.java, "-version"], check=False)
    checks["java"] = {
        "ok": java.ok,
        "version": (java.stderr or java.stdout).splitlines()[:2],
    }
    checks["jacoco_agent"] = {
        "ok": args.jacoco_agent.is_file(),
        "path": str(args.jacoco_agent.resolve()),
    }
    checks["jacoco_cli"] = {
        "ok": args.jacoco_cli.is_file(),
        "path": str(args.jacoco_cli.resolve()),
    }
    try:
        info = Defects4J(args.defects4j, timeout=120).info("Lang")
        checks["defects4j"] = {"ok": info.ok, "head": info.stdout.splitlines()[:3]}
    except Exception as exc:
        checks["defects4j"] = {"ok": False, "error": str(exc)}
    ok = all(bool(value.get("ok")) for value in checks.values() if isinstance(value, dict))
    print(json.dumps({"ok": ok, "checks": checks}, indent=2, ensure_ascii=False))
    return 0 if ok else 2


def screen(args: argparse.Namespace) -> int:
    if args.min_effective_lines < 1:
        raise SystemExit("--min-effective-lines must be positive")
    if not 0 < args.max_old_mcc <= 1:
        raise SystemExit("--max-old-mcc must be in (0, 1]")
    config = ScreenConfig(
        project=args.project,
        bug_id=args.bug,
        workspace=args.workspace,
        output=args.output,
        defects4j_executable=args.defects4j,
        jacoco_agent=args.jacoco_agent,
        jacoco_cli=args.jacoco_cli,
        changedistiller_jar=args.changedistiller_jar,
        cdmain_dir=args.cdmain_dir,
        java=args.java,
        min_effective_lines=args.min_effective_lines,
        max_old_mcc=args.max_old_mcc,
        timeout=args.timeout,
        max_candidate_tests=args.max_candidate_tests,
    )
    results = ScreenEngine(config).screen()
    admitted = sum(result.admitted for result in results)
    print(
        json.dumps(
            {
                "project": args.project,
                "bug_id": args.bug,
                "method_count": len(results),
                "admitted_count": admitted,
                "output": str(args.output.resolve()),
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "doctor":
        return doctor(args)
    if args.command == "screen":
        return screen(args)
    raise AssertionError(args.command)


if __name__ == "__main__":
    sys.exit(main())

