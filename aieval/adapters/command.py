"""Run a command-line agent once per case and collect its output files.

Target keys:
  command:  list (preferred) or string; `{out}`, `{case_id}`, `{suite_dir}` and any case input key are filled in
  cwd:      working directory, relative to the suite file
  env:      extra environment variables
  report:   output file (relative to {out}) to use as the case's text; stdout otherwise
  collect:  globs (relative to {out}) of files to read into Result.files, default "**/*"

Case input: `args` (appended to the command), `command` (replaces it), or keys used in placeholders.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from ..result import Result
from .base import Adapter, render

MAX_FILE = 200_000


class CommandAdapter(Adapter):
    def __init__(self, target, base_dir):
        super().__init__(target, base_dir)
        self.cwd = (self.base_dir / target.get("cwd", ".")).resolve()

    def health(self):
        if not self.cwd.is_dir():
            return f"working directory {self.cwd} does not exist (set the path variable in the suite)"
        return None

    def call(self, case_input, ctx):
        inp = self.merged_input(case_input)
        with tempfile.TemporaryDirectory(prefix="aieval-") as out:
            variables = {**{k: v for k, v in inp.items() if isinstance(v, (str, int, float))},
                         "out": out, "case_id": ctx.get("case_id", ""), "suite_dir": str(self.base_dir.resolve())}
            cmd = render(inp.get("command") or self.target["command"], variables)
            shell = isinstance(cmd, str)
            if not shell:
                cmd = [str(c) for c in cmd] + [str(a) for a in render(inp.get("args", []), variables)]
            elif inp.get("args"):
                cmd += " " + " ".join(shlex.quote(str(a)) for a in render(inp["args"], variables))
            env = {**os.environ, **{k: str(v) for k, v in render(self.target.get("env", {}), variables).items()}}
            res, t0 = Result(), time.perf_counter()
            try:
                p = subprocess.run(cmd, cwd=self.cwd, env=env, shell=shell, capture_output=True,
                                   text=True, timeout=self.timeout, input=inp.get("stdin"))
                res.exit_code = p.returncode
                res.meta["stdout"], res.meta["stderr"] = p.stdout[-8000:], p.stderr[-8000:]
            except subprocess.TimeoutExpired:
                res.error = f"timed out after {self.timeout:.0f}s"
            except OSError as exc:
                res.error = f"could not start {cmd if shell else cmd[0]}: {exc}"
            res.latency_ms = (time.perf_counter() - t0) * 1000
            res.files = self._collect(Path(out), self.target.get("collect", ["**/*"]))
            report = self.target.get("report")
            res.text = res.files.get(report, "") if report else res.meta.get("stdout", "")
            if report and report not in res.files and res.error is None:
                res.meta["note"] = f"report file '{report}' was not written"
        return res

    @staticmethod
    def _collect(root: Path, globs) -> dict[str, str]:
        files = {}
        for g in globs if isinstance(globs, list) else [globs]:
            for p in root.glob(g):
                if p.is_file():
                    rel = p.relative_to(root).as_posix()
                    try:
                        files[rel] = p.read_text(encoding="utf-8", errors="replace")[:MAX_FILE]
                    except OSError:
                        pass
        return files
