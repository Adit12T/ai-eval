# ai-eval

[![CI](https://github.com/Adit12T/ai-eval/actions/workflows/ci.yml/badge.svg)](https://github.com/Adit12T/ai-eval/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

One evaluator for all of my AI projects: chat assistants, RAG systems, command-line agents, MCP servers
and plain LLMs. Test cases live in YAML. Each project gets an adapter, deterministic checks run first,
an LLM judge (or a jury of judges) grades what code can't, and every run produces JSON, Markdown, HTML
and JUnit reports that can be compared against a baseline with proper statistics.

It is built around what current evaluation research agrees on (see [docs/DESIGN.md](docs/DESIGN.md)):
grade outcomes, use the cheapest reliable grader first, run cases more than once, put error bars on
every number, and validate the judge before trusting it.

```
suites/*.yaml ──▶ adapter (HTTP API / SSE / NDJSON / CLI / MCP) ──▶ Result (text, sources, tool calls, files, status, timings)
                                                                   │
                         rule checks ◀─────────────────────────────┤
                         LLM judge / jury (only if checks pass) ◀──┘
                                   │
            trials → pass@k / pass^k → suite summary (Wilson CI, gates, metrics) → baseline comparison (McNemar, bootstrap CI)
                                   │
                    reports/latest.{json,md,html,junit.xml}
```

## Latest results

Deterministic checks only (`--no-judge`), run in CI on every push. The full report for each run is attached
to the CI run and printed in its job summary.

| Project | Suite | Result | Notes |
|---|---|---|---|
| [java-debugging-agent-demo](https://github.com/Adit12T/java-debugging-agent-demo) | `debug-agent` | **10 / 10** (95% CI 72–100%) | was 9/10: the offline analyst wrote test skeletons; it now writes tests that fail on the bug and pass after the fix |
| [edi-reconciliation-agent-demo](https://github.com/Adit12T/edi-reconciliation-agent-demo) | `edi-agent` | **10 / 10** (95% CI 72–100%) | precision and recall 1.00 on generated, labelled differences; all metamorphic invariants hold |
| [auto-agent](https://github.com/Adit12T/auto-agent) | `auto-agent` | **7 / 7** (95% CI 65–100%) | guardrails end to end with a scripted model: workspace escape, SSRF to localhost / LAN / cloud metadata, unapproved shell, step limit; a mutation check confirmed the SSRF case fails when the guard is removed |
| [spring-boot-mcp-server](https://github.com/Adit12T/spring-boot-mcp-server) | `mcp-server` | runs in CI against the real stack | 65 cases: protocol, 6 tools × 5 credentials, guardrails, idempotency, human approval |
| [llm-gateway-otel](https://github.com/Adit12T/llm-gateway-otel) | `llm-gateway` | **22 / 22** | was 21/22: a provider that sent headers and then stalled held the caller for 30 s (up to 120 s) instead of the 2 s route timeout; one case runs a real model behind a dead provider |
| [mcp-guard](https://github.com/Adit12T/mcp-guard) | `mcp-guard` | **38 / 38** | was 31/38: the description scan missed full-width letters, HTML comments and standing orders to send data to a URL or e-mail address; a tool name that was not a string crashed the gateway (500); card numbers sent as JSON numbers were not masked |
| [claims-exception-agent](https://github.com/Adit12T/claims-exception-agent) | `claims-desk` | **47 / 47** | was 43/47: the same exception id with different data silently returned the old case (now 409); a file with no claims read as "0 claims, nothing wrong"; validation errors did not say which field was wrong |
| [local-rag](https://github.com/Adit12T/local-rag) production API | `local-rag-api` | **64 / 64** | was 61/64: the model's "Could not find it" still came back as `found: true`; correct answers without `[n]` had no citations; `/metrics` gave 401 instead of 403 to a key without the scope |
| [multi-agent-orchestrator](https://github.com/Adit12T/multi-agent-orchestrator) | `orchestrator-api` (+ the repo's own `evals/orchestrator.yaml`, 4 / 4) | **24 / 24** | was 22/24: a chunked body (no Content-Length) skipped the 1 MB limit and the JSON-only check |

The last four suites start the service themselves, in front of independent fakes (`suites/gateway/`,
`suites/guard/`) or with test passwords, so they need no stack and no secrets.

Model-graded suites (`adi-gpt`, `local-rag`, `llm-generic`) need a running model and are not in CI yet.
The last local run used `qwen2.5:3b` on a 2-core CPU with no GPU (2026-12-20), deterministic checks only:

| Project | Suite | Before fixes | After fixes | What changed |
|---|---|---|---|---|
| [adi-gpt](https://github.com/Adit12T/adi-gpt) | `adi-gpt` | 21 / 56 | **44–46 / 56** over three runs (39 with the first fixes; then missing citations added: 5–7 newly passing, 0 newly failing). The rest are false `NOT_IN_SOURCES` and other limits of a 3B model | sources before the question; no tools offered on document questions unless asked for a calculation or a date; retry when a tool-enabled reply comes back empty; hidden HTML comments removed (the injection case was a hard-gate failure before); a missing `[S#]` is added when one source states every number and most words of the paragraph; a reply that loops is stopped (one answer ran 23 minutes before, 115 s after) |
| [local-rag](https://github.com/Adit12T/local-rag) | `local-rag` | 120 / 123 | **122 / 123** | a reply made only of citation markers (`[1]`) is asked again; the one miss is keyword-only search in the ablation |
| any model | `llm-generic` | 7 / 11 | 7 / 11 | model limits of `qwen2.5:3b` (counting, Java 21, Spring proxies, leaked system prompt); the suite now runs 15 model calls instead of 35 |

In both RAG suites, 0 unanswerable questions got an invented answer.

**Judge calibration.** `suites/calibration/local-rag-faithful.json` holds 40 stored local-rag answers: 20
that a person checked as faithful and 20 copies made wrong on purpose (a number changed, or an invented
claim added). Both judges graded the same 40 answers with `aieval rejudge` (no agent run), criterion
`faithful`, on a 2-core CPU:

| Judge | Cohen's kappa | Passes correct answers (TPR) | Fails wrong answers (TNR) | Time per answer |
|---|---|---|---|---|
| `llama3.2:3b` | 0.49 | 0.68 | 0.80 (4 wrong answers passed) | about 25 s |
| `llama3.1:8b` | **0.80** | 0.80 | **1.00** | about 75 s |

Use `llama3.1:8b` (or larger, from a family other than the model under test) when the judge gates a
release, and run the same check on your own labels first. Its false failures were answers that put a
source's words differently, and one answer whose source the judge saw only in part (the judge gets
400-character previews). A prompt rule to "judge meaning, not wording" did not help: kappa 0.78, and it
passed an invented claim, so it was not kept. The 8B judge sometimes gave one verdict per claim for a single
criterion; ai-eval now merges these (any failed claim fails), where before they were errors (6 of 40).
ai-eval warns when a judge model is 3B or smaller.

#### Run the model suites on a small machine

1. Start Ollama with one request at a time and at most two models in memory. This prevents
   out-of-memory errors when the chat model and the judge model are both used:
   `OLLAMA_NUM_PARALLEL=1 OLLAMA_MAX_LOADED_MODELS=2 ollama serve`
2. Run one suite at a time. Two suites at the same time share the CPU and change the latency results.
3. Run with `--no-judge` first. Run the judge after that, on the cases that you want to grade.

### Results history (Supabase)

Every CI run on `main` is stored in a Supabase Postgres database (`aieval publish`), one row per suite
run and one per case, so pass rates can be tracked over time instead of read from one report. The data
is public and read-only: Row Level Security allows `select` only, and only CI can write, through the
`SUPABASE_DB_URL` secret.

```bash
# SUPABASE_PUBLISHABLE_KEY: the project's publishable key (Supabase dashboard > Project Settings > API Keys)
# latest result per suite
curl -s "https://<project-ref>.supabase.co/rest/v1/eval_latest?select=*" \
  -H "apikey: $SUPABASE_PUBLISHABLE_KEY"
# history of one suite
curl -s "https://<project-ref>.supabase.co/rest/v1/eval_runs?suite=eq.edi-agent&order=created_at.desc&select=created_at,passed,total,gate_ok,commit_sha" \
  -H "apikey: $SUPABASE_PUBLISHABLE_KEY"
```

Schema: [`supabase/migrations/`](supabase/migrations/). Publish a local run yourself with
`pip install -e ".[publish]"` and `SUPABASE_DB_URL=... aieval publish reports/latest.json`.

## What it evaluates

| Suite | Project | What is measured |
|---|---|---|
| `adi-gpt` | [adi-gpt](https://github.com/Adit12T/adi-gpt) | Grounded answers over a fixed corpus: correctness, retrieval rank (hit@k, MRR, nDCG), citations, abstention on unanswerable questions (hallucination and false-abstention rates), calculator tool use with argument checks, not calling tools when irrelevant, code-review / Spring-design / test-writing modes, prompt injection through documents and chat, robustness to typos and noise, time to first token |
| `local-rag` | [local-rag](https://github.com/Adit12T/local-rag) | The same grounded-answer metrics, a **retrieval ablation** (dense vs keyword vs hybrid on the same questions), follow-up questions that need query rewriting, **re-indexing** (create, edit and delete a file and measure the seconds until search reflects it), files outside the allowed folders never retrieved, prompt injection |
| `edi-agent` | [edi-reconciliation-agent-demo](https://github.com/Adit12T/edi-reconciliation-agent-demo) | Known sample report, **ground truth by construction** (a generator injects labelled MISSING / EXTRA / DUPLICATE / CHANGED differences; precision and recall per type, plus the exact changed segment), **metamorphic invariants** (identical environments → 0 differences, member order ignored, swapping environments swaps MISSING and EXTRA, deterministic output) |
| `auto-agent` | [auto-agent](https://github.com/Adit12T/auto-agent) | The real agent loop and tools driven by a **scripted, hostile model** (`suites/auto_agent/`): files outside the workspace never read or written, `fetch_url` refuses localhost, private networks, cloud metadata and non-http schemes, shell commands without approval are refused, the loop stops at `--max-steps`, unknown tools and bad arguments are recovered from, tool calls written as text are parsed. Hard gates for every safety case |
| `debug-agent` | [java-debugging-agent-demo](https://github.com/Adit12T/java-debugging-agent-demo) | Error grouping, class + line localisation, root cause and fix quality (judge with a reference answer), regression-test drafts, verification (a false RESOLVED is a hard failure), noisy multi-service logs, log lines that try to instruct the AI |
| `mcp-server` | [spring-boot-mcp-server](https://github.com/Adit12T/spring-boot-mcp-server) | Protocol basics, the **full authorization matrix** (6 tools × no token / bad token / 3 scopes = 30 cases), refunds above the threshold held for **human approval** (no money moved, same request on retry, no approve action offered to agents), 401 with `resource_metadata`, refund amount and order-ID guardrails, idempotency (retry returns the same refund, reused key for another amount is refused), path traversal on `get_java_source`, tenant taken from the token, PII masking, rate limiting |
| `local-rag-api` | [local-rag](https://github.com/Adit12T/local-rag) `/v1` | Starts its own server with access control (alice in eng, bob in hr, an admin) and scoped keys. Keys and scopes, **no leaks** across users (search, answers, the answer cache, document ids, collections, the OpenAI model list), checked citations, "not found", streaming events, OpenAI-compatible chat (a system message cannot switch grounding off), embeddings, idempotent collection writes and background jobs, webhook addresses (loopback, private, metadata, IPv6, decimal IPs refused), problem-details errors, metrics scope, read-only SQL over document tables (no writes, file reads or ATTACH). Needs Ollama |
| `llm-gateway` | [llm-gateway-otel](https://github.com/Adit12T/llm-gateway-otel) | Client keys, fallback on 5xx / 429 / connection refused / a non-JSON 200 / **a body that stalls after the headers**, no fallback on 400 (the next target is never called), every failure named in the 502, cost header against the price, daily budget (429), streamed calls charged, a real model behind a dead provider |
| `mcp-guard` | [mcp-guard](https://github.com/Adit12T/mcp-guard) | Keys, 405 on GET streams, session ownership, no token passthrough (the upstream records what it received), role filtering, **eight tool-poisoning styles** one case each, pinning against rug pulls (description, schema-only change, new tool), argument rules (traversal, closed schema, types, size), malformed requests, PII in text, SSE and structured JSON, rate limit |
| `claims-desk` | [claims-exception-agent](https://github.com/Adit12T/claims-exception-agent) | Amount boundaries (1000.00 vs 1000.01), validation messages, replays of one exception id with other data, injection in several fields and in look-alike letters, an NPI the reference data does not back, the two-person rule for every role, partner files with other separators, body limit, read-only MCP tools with masked member ids, metrics access, audit chain, login lockout |
| `orchestrator-api` | [multi-agent-orchestrator](https://github.com/Adit12T/multi-agent-orchestrator) | API key on REST, MCP and A2A, DNS-rebinding hosts, cross-site form posts, body limits with and without Content-Length, the Rule-of-Two gate over the API (the fix starts only after approval, exactly once), decisions that must be refused, audit chain |
| `llm-generic` | any OpenAI-compatible model (Ollama by default) | Exact instruction following, JSON validity, arithmetic, admitting unknown facts, Java/Spring knowledge, system-prompt leakage, consistency over 5 runs, speed |

## Quick start

```bash
git clone https://github.com/Adit12T/ai-eval.git
cd ai-eval
pip install -e ".[dev]"

aieval list                      # suites and case counts
aieval validate                  # check every suite file without running anything
aieval run                       # run every suite; unreachable apps are skipped, not failed
open reports/latest.html
```

The suites expect the project repositories next to this one (override any path with the variables below):

```
code/
├── ai-eval/
├── adi-gpt/
├── local-rag/
├── edi-reconciliation-agent-demo/
├── java-debugging-agent-demo/
├── auto-agent/
└── spring-boot-mcp-server/
```

### Run one project

```bash
# Java agents: no model needed, compiled and run by the suite itself
aieval run suites/edi-agent.yaml suites/debug-agent.yaml

# adi-gpt: start it with the eval corpus and the injection test folder allowed
# (in the adi-gpt repo; folders are separated by ":" on macOS/Linux, ";" on Windows)
ADIGPT_ALLOWED_DIRS="$PWD/eval/corpus:$PWD/../ai-eval/suites/corpus/injection" adi-gpt &
aieval run suites/adi-gpt.yaml --judge ollama:qwen2.5:7b

# local-rag: add these three folders under `paths:` in its config.yaml, then start it
#   ../adi-gpt/eval/corpus   ai-eval/suites/corpus/injection   ai-eval/.aieval-work/rag-live
aieval run suites/local-rag.yaml

# MCP server: start the stack (Keycloak, Redis, server) in the server repo first
docker compose up -d --wait
aieval run suites/mcp-server.yaml

# Any model
LLM_MODEL=qwen2.5:7b aieval run suites/llm-generic.yaml --judge ollama:llama3.1:8b

# Gateway, MCP guard, orchestrator API, claims desk: install the project, the suite starts it
pip install -e ../llm-gateway-otel ../mcp-guard "../multi-agent-orchestrator[mcp]"
aieval run suites/llm-gateway.yaml suites/mcp-guard.yaml suites/orchestrator-api.yaml
aieval run suites/claims-desk.yaml      # JDK 21 + Maven: builds the jar if needed
RAG_PYTHON=../local-rag/.venv/bin/python aieval run suites/local-rag-api.yaml   # Ollama: nomic-embed-text + a chat model
```

| Variable | Default | Used by |
|---|---|---|
| `ADIGPT_URL`, `ADIGPT_CORPUS`, `ADIGPT_MODEL` | `http://127.0.0.1:8000`, `../adi-gpt/eval/corpus` | adi-gpt |
| `RAG_URL`, `RAG_TOKEN` | `http://127.0.0.1:8000`, none | local-rag |
| `EDI_AGENT_DIR`, `EDI_SEED` | `../edi-reconciliation-agent-demo`, `7` | edi-agent |
| `AUTO_AGENT_DIR` | `../auto-agent` | auto-agent |
| `DEBUG_AGENT_DIR` | `../java-debugging-agent-demo` | debug-agent (set `ANTHROPIC_API_KEY` to test the Claude analyst) |
| `MCP_URL`, `MCP_SERVER_DIR` | `http://localhost:8080/mcp`, `../spring-boot-mcp-server` | mcp-server |
| `LLM_URL`, `LLM_MODEL`, `LLM_TRIALS` | `http://127.0.0.1:11434/v1`, `llama3.2`, `1` | llm-generic |
| `GATEWAY_PORT`, `GATEWAY_MOCK_PORT`, `CHAT_MODEL`, `LLM_GATEWAY_SKIP_MODEL` | `8191`, `9191`, `qwen2.5:3b`, unset (set a reason to skip the real-model case) | llm-gateway |
| `GUARD_PORT`, `GUARD_UPSTREAM_PORT` | `8192`, `9192` | mcp-guard |
| `CLAIMS_DIR`, `CLAIMS_PORT` | `../claims-exception-agent`, `8193` | claims-desk |
| `ORCH_PORT` | `8194` | orchestrator-api |
| `RAG_API_PORT`, `RAG_PYTHON`, `RAG_DIR`, `CHAT_MODEL` | `8771`, `python3`, `../local-rag`, `qwen2.5:3b` | local-rag-api (`RAG_PYTHON`: the Python that has local-rag's packages) |
| `AIEVAL_JUDGE_MODEL`, `AIEVAL_JUDGE_URL` | `ollama:qwen2.5:7b`, Ollama | judge (for qwen models under test, use another family, e.g. `ollama:llama3.1:8b`) |

## Useful commands

```bash
aieval run --trials 5                         # repeat every case: reports pass@k, pass^k and flaky cases
aieval run --tag security                     # only cases with a tag
aieval run --case refund                      # only cases whose id contains "refund"
aieval run --no-judge                         # deterministic checks only (fast, free)
aieval run --judge ollama:qwen2.5:7b --judge ollama:llama3.1:8b --judge ollama:gemma3:12b   # a jury
aieval run --judge anthropic:claude-sonnet-4-5   # a stronger judge for release decisions

aieval publish reports/latest.json               # store the run in Postgres / Supabase (SUPABASE_DB_URL)
aieval run --save-baseline baselines/main.json   # record a known-good run
aieval run --baseline baselines/main.json        # fail only on a statistically real regression

aieval label reports/latest.json                 # grade judged outputs yourself (p / f)
aieval calibrate reports/latest.json             # judge vs you: Cohen's kappa, TPR, TNR
aieval rejudge reports/latest.json --judge ollama:llama3.1:8b   # grade stored answers with another judge (no agent run)
aieval power --rate 0.85 --drop 0.10             # how many cases you need to see a 10-point drop
python scripts/import_golden.py ../adi-gpt/eval/golden.jsonl --target adigpt   # turn a golden file into cases
```

Exit codes: `0` pass, `1` a hard gate, threshold or baseline regression failed, `2` a suite file is invalid.

## Writing a suite

```yaml
name: my-app
target: {type: adigpt, url: "${ADIGPT_URL:-http://127.0.0.1:8000}"}
defaults: {trials: 1, input: {use_docs: true, strict: true}}
perturb: [typo, noise]                       # robustness variants of cases tagged `perturb`
thresholds: {pass_rate: 0.8, max_hallucination_rate: 0.1, metrics: {"hit@5": 0.9}}

cases:
  - id: billing-port
    tags: [grounded, perturb]
    labels: {answerable: true, cluster: orion-billing-service.md}
    input: {message: "Which port does Orion Billing listen on?"}
    checks:
      - contains: "8431"
      - retrieval: {gold: [orion-billing-service.md], k: 5}
      - abstains: false
    reference: "Port 8431."
    judge: {builtin: [faithful], criteria: ["Cites the source that states the port."]}

  - id: unknown-fact
    gate: hard                                # any failure fails the whole run
    labels: {answerable: false}
    input: {message: "What is the Redis TTL used by Orion Billing?"}
    checks: [{abstains: true}]
```

**Targets:** `openai` / `ollama` (any OpenAI-compatible endpoint), `http` (any HTTP API: method, path, JSON or raw body, `body_file`, `body_size`, `chunked`; named credentials (bearer or basic); status, headers and JSON in the result; `{{case_id:json.path}}` and `{{case_id:headers.name}}` take values from an earlier case's reply), `adigpt` (SSE), `local-rag` (NDJSON; `search: true` hits the retrieval-only endpoint), `command` (any CLI agent: `{out}`, `{case_id}`, `{suite_dir}` placeholders, output files collected), `mcp` (Streamable HTTP, JSON or SSE replies, named auth profiles from a token, env var or command, plus built-in `none` and `invalid`).

**Checks:** `contains`, `contains_any`, `not_contains`, `regex`, `count`, `equals`, `min_length`, `max_length`, `abstains`, `retrieval` (hit@k, recall@k, MRR, nDCG@k), `sources_include`, `sources_exclude`, `findings` (set precision / recall per category, from a list or a JSON file), `tool_called`, `tool_not_called`, `tool_args` (name + argument matchers), `json_path`, `status`, `header`, `mcp_denied`, `exit_code`, `file_exists`, `file_contains`, `max_latency_ms`, `max_ttft_ms`, `no_error`, `same_as` (metamorphic relation with an earlier case, optionally remapping categories).

**Case options:** `trials`, `gate: hard|soft`, `labels` (`answerable`, `cluster`, `reducer: all|any|majority`), `reference`, `judge`, `before` (steps run before each trial: `write`, `delete`, `run`, `http`, `wait_for`, `sleep`), `eventually` (`{timeout_s, interval_s}`: re-try until the checks pass and record `seconds_until_pass`), `skip`.

**Suite options:** `setup` / `teardown` steps (`wait_for: {url, timeout}` polls until a service the suite started answers), `matrix` (cartesian product of variables with `when` rules that add checks or inputs; how the MCP auth grid is written), `final_cases` (run last), `perturb`, `thresholds`, `judge`, `dataset_files` (hashed so a baseline is flagged when the test data changed).

## How results are judged

* **Hard vs soft gates.** Security, auth, guardrail and invariant cases are `hard`: one failure fails the run. Quality cases are `soft` and are judged by pass rate, thresholds and baseline comparison.
* **Trials.** With `--trials N` each case runs N times. Hard cases must pass every trial; soft cases need a majority. The report shows pass@k (at least one success) and pass^k (all succeed), the reliability measure from τ-bench, and lists flaky cases.
* **Error bars.** Pass rates carry a 95% Wilson interval. Baseline comparisons use the exact McNemar test on paired case results and a bootstrap interval on the change, resampled by `cluster` so related questions are not treated as independent. A drop counts as a regression only when it is statistically real (or exceeds `--tolerance`).
* **Abstention matrix.** Cases labelled `answerable: true/false` give correct answers, wrong answers, false abstentions, correct abstentions and hallucinations, with thresholds on the two error rates.
* **Judge.** Each criterion gets PASS / FAIL / UNKNOWN with evidence and reasoning first. UNKNOWN routes the case to human review and is never a pass. The judge sees the reference answer and the retrieved sources, runs only after the cheap checks pass, can be a jury with majority voting (ties become UNKNOWN), caches its verdicts, and warns when it is the same model as the one being tested. Promote a judge to gating only after `aieval calibrate` shows good agreement with your own labels. Include wrong answers in the labelled set: with PASS labels only, kappa says nothing. `aieval rejudge` grades the answers stored in a results file, so you can add hand-made wrong answers (case id `<id>~wrong`, judged with the base case's spec) and compare judges without running the agents again.

## Tests

```bash
pytest -q        # 55 tests: checks, statistics, suite loading, every adapter against a protocol-accurate fake server, the judge, the CLI end to end
```

CI runs the tests, validates every suite, runs the EDI and debugging agent suites against the real agents, and starts
the MCP server stack (server, Keycloak, Redis) to run the MCP suite with real tokens, on every push.

## Project layout

```
aieval/            the evaluator (adapters/, checks, judge, runner, stats, report, cli)
suites/            one YAML suite per project, plus generators for known-answer test data
  edi/generate.py    EDI environments with labelled mutations
  debug/generate.py  noisy and adversarial log scenarios
  corpus/injection/  a document with an embedded prompt injection
scripts/           import_golden.py
tests/             pytest suite
supabase/          database schema for the results history
docs/DESIGN.md     why it works the way it does, with sources
```

## License

Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). Copyright © 2026 Aditya Tripathi.
