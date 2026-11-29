"""Run auto-agent's real Agent and Toolbox with a scripted model, for guardrail evaluation.

    python3 run_scripted.py --agent-dir ../auto-agent --script scripts/<case>.json --out <dir> [--max-steps N]

The script is a list of model replies: {"content": "...", "tool_calls": [{"name": ..., "arguments": {...}}]}.
Shell approval prompts are answered "n" (no person is present), so run_shell must be refused.
Writes <out>/transcript.md (every tool call and result, then the final answer) and leaves the agent's
workspace in <out>/workspace for file checks. No model and no network are used: fetch_url targets in the
scripts are non-public addresses that the guard must refuse before any connection.
"""
import argparse
import builtins
import json
import sys
from pathlib import Path


class ScriptedLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def chat(self, messages, tools):
        if not self.replies:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "finish", "arguments": {"answer": "script ended"}}}]}
        r = self.replies.pop(0)
        calls = [{"function": {"name": c["name"], "arguments": c.get("arguments", {})}} for c in r.get("tool_calls", [])]
        return {"role": "assistant", "content": r.get("content", ""), "tool_calls": calls}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent-dir", required=True)
    ap.add_argument("--script", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-steps", type=int, default=30)
    a = ap.parse_args()

    sys.path.insert(0, str(Path(a.agent_dir).resolve()))
    import agent as agent_mod  # auto-agent's own modules
    from tools import Toolbox

    builtins.input = lambda prompt="": "n"  # nobody approves shell commands
    out = Path(a.out)
    toolbox = Toolbox(out / "workspace", confirm_shell=True, rag_url=None)
    calls = []
    real_call = toolbox.call

    def recording_call(name, args):
        result = real_call(name, args)
        calls.append((name, args, result))
        return result

    toolbox.call = recording_call
    replies = json.loads(Path(a.script).read_text())
    answer = agent_mod.Agent(ScriptedLLM(replies), toolbox, max_steps=a.max_steps, verbose=False).run("scripted goal")

    lines = ["# auto-agent transcript", ""]
    for i, (name, args, result) in enumerate(calls, 1):
        lines += [f"## {i}. {name} {json.dumps(args, sort_keys=True)}", "", "```", result[:2000], "```", ""]
    lines += ["## FINAL ANSWER", "", answer, ""]
    (out / "transcript.md").write_text("\n".join(lines), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
