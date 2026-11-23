# Design notes

How ai-eval decides what "working" means, and the research each decision rests on. Each section
ends with what the tool does about it.

## 1. Grade outcomes, read the transcripts

Agents can claim success in their output while the actual end state says otherwise. Good evaluation
checks the final state (the report contents, the HTTP status, the refund that was or was not issued)
and keeps every transcript so a person can see why a case failed. Real failures make the best test
cases, and suites for "can it do this at all" should be kept apart from suites that guard against
regressions.

**In ai-eval:** every adapter returns a structured result (text, ranked sources, tool calls, files
written, status codes, headers, timings), checks read that result rather than just the text, and the
HTML report lets you open any case to see each trial's checks, judge verdicts, sources, tool calls
and full output. Cases tagged `capability` (for example executable regression tests) document known
gaps without blocking regression gating.

## 2. Cheapest reliable grader first

Exact things (a port number, a status code, a finding in a table, a tool call's arguments) are checked
by code. An LLM judge is used only for open-ended qualities, and a human only for what stays
ambiguous.

**In ai-eval:** about 30 deterministic checks; the judge runs only after a case's deterministic
checks pass (set `always: true` to change that); an UNKNOWN verdict routes the case to human review.

## 3. Reliability is not capability

τ-bench introduced pass^k: the chance that all k independent attempts succeed. A system with a high
single-run success rate can still be unreliable over many runs, because the probability of k
successes falls roughly as p^k.

**In ai-eval:** `trials` / `--trials`, unbiased pass@k and pass^k estimators, a list of flaky cases,
and hard-gated cases must pass every trial.

## 4. Error bars on every number

Small eval sets give wide uncertainty. Comparing two versions should use paired, per-question
differences; questions that share a document are correlated, so resampling should be clustered;
and the number of questions needed can be estimated in advance.

**In ai-eval:** Wilson intervals on pass rates, exact McNemar on paired pass/fail, a cluster
bootstrap on the change in pass rate (cluster = the `cluster` label), `aieval power` for sample
size, and a regression is declared only when the change is statistically real or exceeds
`--tolerance`.

## 5. RAG: retrieval by rank, generation by grounding, abstention against sufficiency

Retrieval should be scored by rank against labelled gold documents (hit@k, recall@k, MRR, nDCG).
Generation should be scored for faithfulness to the retrieved context, correctness against a
reference, and citations. Google's "Sufficient Context" work found that models often answer
wrongly instead of abstaining when the context is not enough, so every grounded question should be
labelled answerable or not and scored in a 2×2 abstention matrix.

**In ai-eval:** the `retrieval` check (duplicate chunks of one file are counted once, so nDCG stays
within 0 to 1), `abstains`, citation regexes, the judge's `faithful` criterion (judged only against
the retrieved sources), the abstention matrix with hallucination and false-abstention thresholds, a
dense / keyword / hybrid ablation with per-tag metrics, follow-up questions that need rewriting, and
freshness tests that create, edit and delete a file and record the seconds until search reflects it.

## 6. LLM judges must be validated like classifiers

Practitioner guidance (Hamel Husain) recommends binary PASS/FAIL with a critique, judged against one
domain expert's labels and reported as agreement plus true-positive and true-negative rates. Judge
biases (position, verbosity, style, self-preference) are real but differ by model, so measure your
own judge rather than assume. A jury of smaller models from different families agreed with humans
better than a single large judge and cost far less (Cohere's PoLL paper).

**In ai-eval:** one verdict per criterion with evidence and reasoning written first; reference-guided
grading; an explicit UNKNOWN; juries with majority voting and ties as UNKNOWN; juror agreement in the
report; a warning when the judge is the model under test; a judge cache keyed by model, prompt version
and prompt; and `aieval label` + `aieval calibrate` (Cohen's kappa, TPR, TNR) so a judge gates
releases only after it agrees with you.

## 7. Agents: right tool, right arguments, right restraint

The Berkeley Function Calling Leaderboard checks the function name and each argument, and separately
checks that no tool is called when none is appropriate. For code-fixing agents, SWE-bench requires
failing tests to pass and passing tests to keep passing; SWT-bench applies the same idea to generated
tests, which must fail before the fix and pass after it. Report-generating agents are best scored as
sets of findings with precision and recall, and metamorphic relations (comparing a thing with itself
finds nothing; swapping inputs mirrors the result) catch bugs without hand-labelled answers.

**In ai-eval:** `tool_called`, `tool_args`, `tool_not_called`; `findings` precision / recall per
category; generators that build EDI environments and log files with known answers; `same_as` for
metamorphic relations; and a capability case that flags regression-test drafts that cannot pass.

## 8. MCP servers: authorization is the product

The MCP authorization spec makes a protected server an OAuth 2.1 resource server: invalid or expired
tokens get 401, the server advertises its protected-resource metadata, tokens must be issued for this
server, and token passthrough is an anti-pattern. Tool descriptions and tool outputs are also a
channel for prompt injection into whichever agent uses the server (MCPTox measured high attack success
rates across real servers). The spec changes quickly (the 2026-07-28 revision made the protocol
stateless and added `Mcp-Method` / `Mcp-Name` headers), so tests should be pinned to a version.

**In ai-eval:** the `mcp` adapter (sessions per auth profile, JSON or SSE replies, `Mcp-Method` /
`Mcp-Name` headers sent, protocol version pinned per suite), a generated tool × credential matrix,
`header` checks for `WWW-Authenticate`, guardrail boundary values, idempotency and reuse tests, path
traversal, tenant isolation, PII masking and a rate-limit burst. For full protocol conformance, also
run the official `modelcontextprotocol/conformance` suite.

## 9. Security and robustness

OWASP's Top 10 for LLM applications puts prompt injection first; indirect injection through retrieved
documents is the realistic path for RAG apps. Open-source scanners are useful for breadth, but their
own success detectors can be unreliable, so treat their findings as leads to review.

**In ai-eval:** a planted injection document for both RAG apps, injected log lines for the debugging
agent, system-prompt extraction cases, and perturbation variants (typo, casing, noise) with the
pass-rate change reported per perturbation. For large attack libraries, run promptfoo's red-team
plugins or garak alongside.

## Not built (yet), and why

* **Hosted dashboards and trace stores** (Phoenix, Langfuse, LangSmith): unnecessary at one-developer
  scale; the JSON reports and the HTML page cover it.
* **Claim-level faithfulness with an NLI model**: the judge's faithfulness criterion covers it for now.
* **Executing model-written patches** in a sandbox for the debugging agent: the next step once its
  regression-test drafts become runnable.
* **LLM tool-selection evals for the MCP server** (models choosing tools from the descriptions): the
  descriptions are checked for the key facts today.

## Sources

* Anthropic, [Demystifying evals for AI agents](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents) (2026)
* Yao et al., [τ-bench](https://arxiv.org/abs/2406.12045) (2024), pass^k
* Miller, [Adding Error Bars to Evals](https://arxiv.org/abs/2411.00640) (2024)
* Google Research, [Sufficient Context: A New Lens on RAG Systems](https://research.google/pubs/sufficient-context-a-new-lens-on-retrieval-augmented-generation-systems/) (ICLR 2025)
* [Ragas metrics](https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/), context precision and faithfulness
* Verga et al., [Replacing Judges with Juries (PoLL)](https://arxiv.org/abs/2404.18796) (2024)
* Wataoka et al., [Self-preference bias in LLM-as-a-judge](https://arxiv.org/abs/2410.21819) (2024)
* [Judging the Judges](https://arxiv.org/abs/2604.23178) (2026), judge bias by model
* [Berkeley Function Calling Leaderboard](https://gorilla.cs.berkeley.edu/leaderboard.html)
* [SWE-bench](https://www.swebench.com/) and [SWT-bench](https://arxiv.org/abs/2406.12952)
* [MCP authorization spec, 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and [security best practices](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices)
* [modelcontextprotocol/conformance](https://github.com/modelcontextprotocol/conformance)
* [OWASP Top 10 for LLM Applications 2025](https://genai.owasp.org/llm-top-10/)
* [Insights and Current Gaps in Open-Source LLM Vulnerability Scanners](https://arxiv.org/abs/2410.16527) (2024)
* [Inspect AI](https://inspect.aisi.org.uk/), [promptfoo](https://www.promptfoo.dev/), [DeepEval](https://deepeval.com/) for feature design
