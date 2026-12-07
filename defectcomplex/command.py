from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
from typing import Iterable, Mapping, Sequence


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    cwd: str
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class CommandError(RuntimeError):
    def __init__(self, result: CommandResult):
        rendered = " ".join(result.argv)
        tail = (result.stderr or result.stdout)[-4000:]
        super().__init__(f"command failed ({result.returncode}): {rendered}\n{tail}")
        self.result = result


def run(
    argv: Sequence[str | os.PathLike[str]],
    *,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    timeout: int | None = None,
    check: bool = False,
) -> CommandResult:
    args = tuple(str(value) for value in argv)
    workdir = str(Path(cwd).resolve()) if cwd is not None else os.getcwd()
    completed = subprocess.run(
        args,
        cwd=workdir,
        env=dict(env) if env is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    result = CommandResult(
        argv=args,
        cwd=workdir,
        returncode=completed.returncode,
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
    )
    if check and not result.ok:
        raise CommandError(result)
    return result


def which(executable: str) -> str | None:
    from shutil import which as shutil_which

    return shutil_which(executable)

