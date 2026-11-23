"""Write run reports (JSON, Markdown, HTML, JUnit XML) and compare a run against a baseline."""
from __future__ import annotations

import html
import json
from pathlib import Path
from xml.sax.saxutils import escape

from .stats import mcnemar_exact, paired_bootstrap


# ---------------------------------------------------------------------------------------------
# Baseline comparison
# ---------------------------------------------------------------------------------------------

def compare(run: dict, baseline: dict, tolerance: float = 0.0) -> dict:
    """Paired comparison per suite: McNemar on case pass/fail and a bootstrap CI on the pass-rate change."""
    base_suites = {s["suite"]: s for s in baseline.get("suites", [])}
    out = {}
    for suite in run["suites"]:
        old = base_suites.get(suite["suite"])
        if not old or suite["status"] != "ok" or old["status"] != "ok":
            continue
        now = {c["id"]: c for c in suite["cases"] if c["status"] in ("passed", "failed")}
        before = {c["id"]: c for c in old["cases"] if c["status"] in ("passed", "failed")}
        shared = sorted(set(now) & set(before))
        if not shared:
            continue
        b = sum(before[i]["status"] == "passed" and now[i]["status"] == "failed" for i in shared)
        c = sum(before[i]["status"] == "failed" and now[i]["status"] == "passed" for i in shared)
        clusters = {i: str(now[i]["labels"].get("cluster", i)) for i in shared}
        delta, lo, hi = paired_bootstrap({i: before[i]["pass_rate"] for i in shared},
                                         {i: now[i]["pass_rate"] for i in shared}, clusters)
        p = mcnemar_exact(b, c)
        regressed = (hi < -tolerance) or (p < 0.05 and delta < -tolerance)
        out[suite["suite"]] = {
            "shared_cases": len(shared), "newly_failing": [i for i in shared if before[i]["status"] == "passed" and now[i]["status"] == "failed"],
            "newly_passing": [i for i in shared if before[i]["status"] == "failed" and now[i]["status"] == "passed"],
            "delta": delta, "ci": [lo, hi], "mcnemar_p": p, "regressed": regressed,
            "dataset_changed": suite["manifest"]["dataset_hash"] != old["manifest"].get("dataset_hash"),
            "metric_deltas": {k: v - old["summary"]["metrics"].get(k, v) for k, v in suite["summary"]["metrics"].items()
                              if k in old["summary"].get("metrics", {})},
        }
    return out


# ---------------------------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------------------------

def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def write_all(run: dict, out_dir: Path, stem: str) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {"json": out_dir / f"{stem}.json", "md": out_dir / f"{stem}.md",
             "html": out_dir / f"{stem}.html", "junit": out_dir / f"{stem}.junit.xml"}
    paths["json"].write_text(json.dumps(run, indent=2, default=str), encoding="utf-8")
    paths["md"].write_text(markdown(run), encoding="utf-8")
    paths["html"].write_text(html_report(run), encoding="utf-8")
    paths["junit"].write_text(junit(run), encoding="utf-8")
    return paths


def markdown(run: dict) -> str:
    lines = ["# ai-eval report", "", f"- **Run:** {run['started']}  ",
             f"- **Overall:** {'PASS' if run['gate_ok'] else 'FAIL'}", ""]
    lines += ["| Suite | Status | Passed | Pass rate (95% CI) | Hard-gate failures | p95 latency |",
              "|---|---|---|---|---|---|"]
    for s in run["suites"]:
        sm = s["summary"]
        if s["status"] != "ok":
            lines.append(f"| {s['suite']} | {s['status']}: {s.get('reason', '')[:80]} | | | | |")
            continue
        lo, hi = sm["pass_rate_ci"]
        lines.append(f"| {s['suite']} | {'✅' if sm['gate_ok'] else '❌'} | {sm['passed']}/{sm['total']} | "
                     f"{_pct(sm['pass_rate'])} ({_pct(lo)}–{_pct(hi)}) | {len(sm['hard_failures'])} | "
                     f"{sm['latency_ms']['p95']:.0f} ms |")
    if run.get("comparison"):
        lines += ["", "## Compared with baseline", "",
                  "| Suite | Change in pass rate (95% CI) | McNemar p | Newly failing | Verdict |", "|---|---|---|---|---|"]
        for name, c in run["comparison"].items():
            lines.append(f"| {name} | {c['delta']:+.0%} ({c['ci'][0]:+.0%} to {c['ci'][1]:+.0%}) | {c['mcnemar_p']:.3f} | "
                         f"{', '.join(c['newly_failing'][:5]) or '—'} | {'REGRESSED' if c['regressed'] else 'ok'}"
                         f"{' (dataset changed)' if c['dataset_changed'] else ''} |")
    for s in run["suites"]:
        if s["status"] != "ok":
            continue
        sm = s["summary"]
        lines += ["", f"## {s['suite']}", ""]
        if s.get("description"):
            lines += [s["description"].strip(), ""]
        for w in s.get("warnings", []):
            lines.append(f"> ⚠️ {w}")
        if sm["hard_failures"]:
            lines.append(f"**Hard-gate failures:** {', '.join(sm['hard_failures'])}  ")
        if sm["threshold_failures"]:
            lines.append(f"**Thresholds failed:** {'; '.join(sm['threshold_failures'])}  ")
        if sm["metrics"]:
            lines.append("**Metrics:** " + ", ".join(f"{k} {v:.2f}" for k, v in sm["metrics"].items()) + "  ")
        if sm.get("abstention"):
            a = sm["abstention"]
            lines += ["", "| Abstention | Answered | Abstained |", "|---|---|---|",
                      f"| Answerable | {a['correct_answer']} correct, {a['wrong_answer']} wrong | {a['false_abstention']} (false abstention) |",
                      f"| Not answerable | {a['hallucination']} (hallucination) | {a['correct_abstention']} correct |", ""]
        if sm.get("reliability"):
            r = sm["reliability"]
            lines.append(f"**Reliability:** pass^k {r['pass^k']:.2f}, pass@k {r['pass@k']:.2f}, flaky: {', '.join(r['flaky_cases']) or 'none'}  ")
        if sm.get("robustness"):
            lines.append("**Robustness:** " + ", ".join(f"{k} {v['delta']:+.0%}" for k, v in sm["robustness"].items()) + "  ")
        if sm.get("judge"):
            lines.append("**Judge:** " + ", ".join(f"{k} {v}" if isinstance(v, int) else f"{k} {v:.2f}" for k, v in sm["judge"].items()) + "  ")
        lines += ["", "| Case | Gate | Result | Detail |", "|---|---|---|---|"]
        for c in s["cases"]:
            if c["status"] == "skipped":
                lines.append(f"| {c['id']} | {c['gate']} | skipped | {c.get('reason', '')} |")
                continue
            detail = next((ch["detail"] for t in c["trials"] for ch in t["checks"] if not ch["passed"]), "")
            if not detail and c["status"] == "failed":
                detail = next((f"judge: {t['judge']['verdict']}" for t in c["trials"] if t.get("judge")), "")
            trials = f" {c['trials_passed']}/{c['trials_run']}" if c["trials_run"] > 1 else ""
            mark = "✅" if c["status"] == "passed" else ("❔" if c["needs_review"] else "❌")
            lines.append(f"| {c['id']} | {c['gate']} | {mark}{trials} | {detail[:140].replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def html_report(run: dict) -> str:
    data = json.dumps(run, default=str).replace("</", "<\\/")
    return HTML_TEMPLATE.replace("__DATA__", data).replace("__TITLE__", html.escape(f"ai-eval report {run['started']}"))


def junit(run: dict) -> str:
    out = ['<?xml version="1.0" encoding="UTF-8"?>', "<testsuites>"]
    for s in run["suites"]:
        cases = s["cases"]
        failures = sum(c["status"] == "failed" for c in cases)
        out.append(f'  <testsuite name="{escape(s["suite"])}" tests="{len(cases)}" failures="{failures}" '
                   f'skipped="{sum(c["status"] == "skipped" for c in cases)}">')
        if s["status"] != "ok":
            out.append(f'    <testcase name="suite-setup"><skipped message="{escape(s.get("reason", "")[:300], {chr(34): "&quot;"})}"/></testcase>')
        for c in cases:
            secs = sum(c.get("latency_ms", [])) / 1000
            out.append(f'    <testcase classname="{escape(s["suite"])}" name="{escape(c["id"])}" time="{secs:.3f}">')
            if c["status"] == "skipped":
                out.append("      <skipped/>")
            elif c["status"] == "failed":
                detail = "; ".join(ch["detail"] for t in c["trials"] for ch in t["checks"] if not ch["passed"])[:1000]
                out.append(f'      <failure message="{escape(detail or "judge verdict", {chr(34): "&quot;"})}"/>')
            out.append("    </testcase>")
        out.append("  </testsuite>")
    out.append("</testsuites>")
    return "\n".join(out) + "\n"


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#fafaf9;--fg:#1c1917;--mut:#78716c;--line:#e7e5e4;--ok:#15803d;--bad:#b91c1c;--warn:#b45309;--acc:#4338ca;--card:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#0c0a09;--fg:#e7e5e4;--mut:#a8a29e;--line:#292524;--card:#1c1917;--ok:#4ade80;--bad:#f87171;--warn:#fbbf24;--acc:#a5b4fc}}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--fg)}
main{max-width:1100px;margin:0 auto;padding:28px 20px 60px}h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:32px 0 8px}
.mut{color:var(--mut)}.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px;margin:18px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}
.big{font-size:26px;font-weight:650;font-variant-numeric:tabular-nums}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}th{font-weight:600;color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.03em}
tr.case{cursor:pointer}tr.case:hover{background:color-mix(in srgb,var(--acc) 6%,transparent)}
pre{white-space:pre-wrap;word-break:break-word;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:10px;max-height:340px;overflow:auto;font-size:12px}
.pill{display:inline-block;padding:1px 8px;border-radius:99px;font-size:12px;border:1px solid var(--line)}
.bar{height:8px;background:var(--line);border-radius:99px;overflow:hidden;margin-top:6px}.bar>i{display:block;height:100%;background:var(--ok)}
input{padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg);width:260px}
</style></head><body><main>
<h1>ai-eval report</h1><div class="mut" id="meta"></div>
<div class="cards" id="cards"></div>
<div id="cmp"></div>
<p><input id="q" placeholder="Filter cases (id, tag, status)…"></p>
<div id="suites"></div>
</main>
<script>
const run = __DATA__;
const pct = x => (100*x).toFixed(0)+'%';
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
document.getElementById('meta').textContent = `Run ${run.started} · ${run.gate_ok ? 'PASS' : 'FAIL'} · ai-eval ${run.version}`;
document.getElementById('cards').innerHTML = run.suites.map(s => {
  const m = s.summary;
  if (s.status !== 'ok') return `<div class="card"><b>${esc(s.suite)}</b><div class="warn">${esc(s.status)}</div><div class="mut">${esc((s.reason||'').slice(0,140))}</div></div>`;
  return `<div class="card"><b>${esc(s.suite)}</b> <span class="${m.gate_ok?'ok':'bad'}">${m.gate_ok?'✓ pass':'✗ fail'}</span>
  <div class="big">${pct(m.pass_rate)}</div><div class="mut">${m.passed}/${m.total} cases · CI ${pct(m.pass_rate_ci[0])}–${pct(m.pass_rate_ci[1])}</div>
  <div class="bar"><i style="width:${pct(m.pass_rate)}"></i></div>
  ${m.hard_failures.length ? `<div class="bad">${m.hard_failures.length} hard-gate failure(s)</div>` : ''}</div>`;
}).join('');
if (run.comparison && Object.keys(run.comparison).length) {
  document.getElementById('cmp').innerHTML = '<h2>Compared with baseline</h2><table><tr><th>Suite</th><th>Δ pass rate (95% CI)</th><th>McNemar p</th><th>Newly failing</th><th></th></tr>' +
    Object.entries(run.comparison).map(([n,c]) => `<tr><td>${esc(n)}</td><td>${(c.delta*100).toFixed(1)} pts (${(c.ci[0]*100).toFixed(1)} to ${(c.ci[1]*100).toFixed(1)})</td><td>${c.mcnemar_p.toFixed(3)}</td><td>${esc(c.newly_failing.join(', ')||'—')}</td><td class="${c.regressed?'bad':'ok'}">${c.regressed?'REGRESSED':'ok'}${c.dataset_changed?' <span class="warn">(dataset changed)</span>':''}</td></tr>`).join('') + '</table>';
}
function suiteHtml(s, q) {
  if (s.status !== 'ok') return '';
  const m = s.summary, extra = [];
  if (Object.keys(m.metrics||{}).length) extra.push('<b>Metrics</b> ' + Object.entries(m.metrics).map(([k,v])=>`${esc(k)} ${v.toFixed(2)}`).join(' · '));
  if (m.abstention) { const a=m.abstention; extra.push(`<b>Abstention</b> correct answers ${a.correct_answer} · wrong ${a.wrong_answer} · false abstentions ${a.false_abstention} · correct abstentions ${a.correct_abstention} · <span class="${a.hallucination?'bad':''}">hallucinations ${a.hallucination}</span>`); }
  if (m.reliability) extra.push(`<b>Reliability</b> pass^k ${m.reliability['pass^k'].toFixed(2)} · pass@k ${m.reliability['pass@k'].toFixed(2)} · flaky ${esc(m.reliability.flaky_cases.join(', ')||'none')}`);
  if (m.robustness) extra.push('<b>Robustness</b> ' + Object.entries(m.robustness).map(([k,v])=>`${esc(k)} ${(v.delta*100).toFixed(0)} pts`).join(' · '));
  if (m.judge) extra.push('<b>Judge</b> ' + Object.entries(m.judge).map(([k,v])=>`${k} ${typeof v==='number'&&v%1?v.toFixed(2):v}`).join(' · '));
  extra.push(`<b>Latency</b> p50 ${m.latency_ms.p50.toFixed(0)} ms · p95 ${m.latency_ms.p95.toFixed(0)} ms` + (m.ttft_ms?` · TTFT p95 ${m.ttft_ms.p95.toFixed(0)} ms`:''));
  (s.warnings||[]).forEach(w => extra.push(`<span class="warn">⚠ ${esc(w)}</span>`));
  const rows = s.cases.filter(c => !q || (c.id+' '+(c.tags||[]).join(' ')+' '+c.status+' '+c.gate).toLowerCase().includes(q)).map((c,i) => {
    if (c.status==='skipped') return `<tr><td>${esc(c.id)}</td><td>${c.gate}</td><td class="mut">skipped</td><td>${esc(c.reason)}</td></tr>`;
    const fail = c.trials.flatMap(t=>t.checks).find(ch=>!ch.passed);
    const cls = c.status==='passed'?'ok':(c.needs_review?'warn':'bad');
    const id = `d-${esc(s.suite)}-${i}`;
    const t = c.trials[c.trials.length-1];
    const detail = `<tr id="${id}" hidden><td colspan="4">
      ${c.trials.map((t,j)=>`<div><b>Trial ${j+1}</b> <span class="${t.passed?'ok':'bad'}">${t.passed?'pass':'fail'}</span> · ${t.result.latency_ms.toFixed(0)} ms</div>
      <ul>${t.checks.map(ch=>`<li class="${ch.passed?'ok':'bad'}">${esc(ch.check)}: <span class="mut">${esc(ch.detail)}</span></li>`).join('')}
      ${t.judge?`<li>judge (${esc((t.judge.models||[]).join(', '))}): <b>${t.judge.verdict}</b>${(t.judge.criteria||[]).map(cr=>typeof cr==='object'?`<br><span class="mut">${esc(cr.verdict)} — ${esc(cr.criterion)}</span>`:'').join('')}</li>`:''}</ul>`).join('')}
      ${t.result.sources.length?`<div class="mut">Sources: ${esc(t.result.sources.slice(0,8).join(', '))}</div>`:''}
      ${t.result.tools.length?`<div class="mut">Tools: ${esc(JSON.stringify(t.result.tools).slice(0,500))}</div>`:''}
      <pre>${esc(t.result.text || t.result.error || '(empty)')}</pre></td></tr>`;
    return `<tr class="case" onclick="document.getElementById('${id}').hidden^=1"><td>${esc(c.id)} ${(c.tags||[]).map(x=>`<span class="pill">${esc(x)}</span>`).join(' ')}</td><td>${c.gate}</td>
      <td class="${cls}">${c.status==='passed'?'✓':(c.needs_review?'? review':'✗')}${c.trials_run>1?` ${c.trials_passed}/${c.trials_run}`:''}</td><td class="mut">${esc(fail?fail.detail.slice(0,160):'')}</td></tr>` + detail;
  }).join('');
  return `<h2>${esc(s.suite)}</h2><p class="mut">${esc(s.description||'')}</p><p>${extra.join('<br>')}</p>
    <table><tr><th>Case</th><th>Gate</th><th>Result</th><th>Detail</th></tr>${rows}</table>`;
}
const render = () => document.getElementById('suites').innerHTML = run.suites.map(s=>suiteHtml(s, document.getElementById('q').value.toLowerCase())).join('');
document.getElementById('q').oninput = render; render();
</script></body></html>
"""
