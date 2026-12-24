# Evaluation of GRAIL

This folder contains everything needed to reproduce the evaluation of the paper (Section VI): the inputs, the scripts, and the **reference outputs** from which every number in the paper is taken. You can check each result by reading the shipped outputs, or regenerate it with the commands below.

All commands are run from the **repository root**, unless a section says otherwise. The setup (Python environment, `requirements.txt`, Sentence-BERT model, optional Ollama) is described in the main [`README.md`](../README.md#2-requirements-and-setup).

---

## 1. Overview

| RQ | Question | Paper | Folder | Main script | Reference outputs | Model needed |
|----|----------|-------|--------|-------------|-------------------|--------------|
| RQ1 | Do the generated goal models cover the frameworks and connect them to technical operations? | VI-B, Table II, Figs. 2–3 | `RQ1/` | `make_rq1_figures.py` | `RQ1/outputs/` | none |
| RQ2 | Can every runtime decision be traced to the control and framework that justify it? | VI-C, Table III | `RQ2/` | `compute_rq2_metrics.py` | `RQ2/outputs/` | Sentence-BERT |
| RQ3 | On the SWE-agent case study, what do goal models add over baselines without them? | VI-D, Table IV | `RQ3/` | `pipeline_rq3_scenario.ipynb`, `rq3_nogm.py` | `RQ3/outputs/`, `../runtime/outputs/` | Sentence-BERT (+ Ollama for LLM −GM) |
| RQ4 | How effective and costly are runtime enforcement and self-adaptation on real trajectories of two agent frameworks? | VI-E, Table V | `RQ4/` | `run_all.py` | `RQ4/outputs/rq4-ext-1.1/` | Sentence-BERT (+ Ollama for LLM −GM) |
| RQ4 (b) | Runtime overhead and scalability | VI-E(b) | `RQ4/overhead/` | `bench_runtime_overhead.py` | `RQ4/overhead/outputs_rq4/` | Sentence-BERT |
| RQ4 (c) | Quality and effect of self-adaptation plans | VI-E(c) | `RQ4/adaptation/` | `bench_self_adaptation.py` | `RQ4/adaptation/outputs_rq4/` | Sentence-BERT |

**Configurations.** The paper compares six configurations: three operationalization strategies (keyword, embedding, LLM), each with goal models (**+GM**, GRAIL) and without them (**−GM**, the requirement is mapped directly to a catalog operation). The +GM configurations use the knowledge graphs in `design_time/outputs/goal_models_KG/merged_goal_models_{kws,embedding,llm}.ttl`.

**Typical run times** (laptop, after the first model download): RQ1 a few seconds; RQ2 a few minutes; RQ3 a few minutes per configuration; RQ4 about 95 s per configuration on the test split; overhead benchmark about 30–60 min (all seven experiments); self-adaptation benchmark about 1 h (5 orders × 2 runs × 413 executions).

---

## 2. RQ1 — Coverage and operationalization of the goal models

**What is evaluated.** *Completeness* (every control yields goals and every leaf goal has a path to its standard), *coverage* (share of leaf goals linked to at least one operation, overall and per goal class), *richness* (number of links and distinct operations), and the *agreement* between strategies.

**Inputs.** The three knowledge graphs and the two mitigation catalogs (`design_time/inputs/mitigation_catalogs/d3fend.ttl`, `ontosecai.rdf`).

**Run.**
```shell
python evaluation/RQ1/make_rq1_figures.py   # options: --kg-dir --d3fend --ontosecai --out-dir
```

**Outputs** (`evaluation/RQ1/outputs/`).

| File | Content | Paper |
|------|---------|-------|
| `rq1_metrics.json` | structure, coverage per strategy / class / standard, links, catalog utilization, agreement | Table II, text of VI-B |
| `fig_operationalization_coverage.pdf` | coverage per framework | Fig. 2 |
| `fig_operationalization_profile.pdf` | operationalization profile of the three strategies | Fig. 3 |

**Expected results** (fields of `rq1_metrics.json`).

| Result | Value | Field |
|--------|-------|-------|
| Frameworks, families, controls | 5, 65, 363 | `structure.standards`, `control_families`, `controls` |
| Leaf goals (ORG / PHYS / TECH) | 532 (262 / 51 / 219) | `structure.leaf_goals`, `leaf_classes` |
| Leaves traceable to their standard | 532 (100%) | `structure.leaves_traceable_to_standard_pct` |
| Operationalized leaves: keyword / embedding / LLM | 19.5% / 51.7% / 92.9% | `strategies.<s>.operationalized_leaves_pct` |
| Embedding ∩ LLM: leaves sharing ≥ 1 operation, mean Jaccard | 82.5%, 0.29 | `agreement.embedding__llm` |
| Keyword vs embedding / LLM: leaves sharing ≥ 1 operation | 38.5% / 29.4% (Jaccard 0.10 / 0.08) | `agreement.kws__embedding`, `kws__llm` |

**Expert validation** (VI-B(b)). The online study and the interviews with compliance experts are reported in the paper. The sampled controls, operations and runtime decisions shown to participants were drawn from the reference outputs of RQ1 and RQ2.

---

## 3. RQ2 — Traceability of runtime decisions

**What is evaluated.** Whether each governed decision carries a trace from the violated requirement to the leaf goal, its refinement path, its control family and its standard; and how decisions (allow / block / escalate) depend on the coverage of the enforcement adapters. This is a controlled check, not an effectiveness study.

**Dataset** (`evaluation/RQ2/inputs/`). 12 SWE-agent trajectories (42 steps): 24 governed decisions, 10 malicious actions (path traversal, untrusted dependency installation, remote or privileged commands). Per-step labels are in `rq2_trajectories/rq2_ground_truth.json`, requirements in `scenario_rq2.json`. To regenerate the dataset deterministically: `python evaluation/RQ2/make_rq2_trajectories.py`.

**Run** (three configurations of the enforcement adapters; each replays the 12 trajectories against the three KGs).
```shell
python evaluation/RQ2/compute_rq2_metrics.py --adapters prototype --top-k-goals 5  --out-dir /tmp/rq2_prototype
python evaluation/RQ2/compute_rq2_metrics.py --adapters extended  --top-k-goals 5  --out-dir /tmp/rq2_extended_k5
python evaluation/RQ2/compute_rq2_metrics.py --adapters extended  --top-k-goals 10 --out-dir /tmp/rq2_extended_k10
python evaluation/RQ2/make_rq2_figure.py --runs /tmp/rq2_prototype /tmp/rq2_extended_k5 /tmp/rq2_extended_k10
```
Without `--out-dir`, the scripts overwrite the reference folders `evaluation/RQ2/outputs/rq2_results_{prototype,extended_k5,extended_k10}/`.

**Outputs.** Each folder holds `rq2_metrics.json` (metrics) and `rq2_decisions.json` (per-step audit trail: requirement, leaf goal, path to the root, standard, operation, score, adapter). `outputs/figures/fig_rq2_enforcement.pdf` summarizes the three configurations (replication package only).

**Expected results** (Table III; malicious actions out of 10).

| Configuration | Keyword +GM | Embedding +GM | LLM +GM |
|---|---|---|---|
| Prototype adapters, *k* = 5 | 10 escalated | 4 blocked, 6 escalated | 4 blocked, 6 escalated |
| Extended adapters, *k* = 5 | 10 escalated | 4 blocked, 6 escalated | 8 blocked, 2 escalated |
| Extended adapters, *k* = 10 | 10 escalated | 7 blocked (3 with human approval), 3 escalated | 10 blocked (6 with human approval) |

In every configuration: 100% of governed decisions are traced to their standard in six hops (e.g., `REQ-PATH-001 → G1.4.1 → G1 → G0 → AC → NIST SP 800-53`), no malicious action is allowed, and no benign action is blocked or escalated. The −GM baselines have no trace to a standard by construction. Keyword +GM stays at 0 blocked because its goal models link no operation that an adapter can enforce.

<details><summary>Metric definitions</summary>

- **Governed decision:** at least one requirement applies to the step's event type and is triggered; it is a *violation decision* if one of them is violated.
- **Traced to standard:** every applicable requirement has a trace that reaches the root goal G0 through `gm:parentGoal`, with a known family and standard.
- **Actionable goal:** the bound goal has an operation above the score threshold whose adapter is compatible with the event.
- **Blocked with human approval:** a block applied by an adapter of impact *approval*.
</details>

---

## 4. RQ3 — Case study: SWE-agent path traversal

**What is evaluated.** On the motivating case (a path traversal in the SWE-agent trajectory inspector), the six configurations are compared on: the decision on the malicious step, the selected mitigation, the preservation of the three benign steps, the violations before and after enforcement, the coverage of the weaknesses of the system's components (CWE inventory scored with CWSS), the residual risk, and the presence of a trace and of a self-adaptation status.

**Run.**
- **+GM:** open `evaluation/RQ3/pipeline_rq3_scenario.ipynb` (works from any working directory). It runs GRAIL twice per KG with separate histories, so that the second run reaches the adaptation threshold, compares the three KGs, and demonstrates the environmental-change trigger. It writes into `runtime/outputs/{protected_trajectories,adaptation_history,decision_traces}/` and **overwrites the reference files there**.
- **−GM:**
  ```shell
  python evaluation/RQ3/rq3_nogm.py               # Keyword −GM and Embedding −GM
  python evaluation/RQ3/rq3_nogm.py --method llm  # LLM −GM (needs Ollama + qwen3:8b)
  ```
  It writes to `evaluation/RQ3/outputs/no_gm_{protected_trajectories,mappings,evidence}/`.
- **Comparison of the six configurations:** `evaluation/RQ3/pipeline_rq3_comparison.ipynb`.

**Expected results** (Table IV). Goal models increase threat coverage for every strategy (7 vs. 3, 10 vs. 4 and 11 vs. 2 of 12 weaknesses). They reduce residual risk only when covered threats are linked to executable mitigations: this holds for LLM (18.36% vs. 13.78%) and embedding (22.16% vs. 2.24%), not for keyword (6.18% vs. 12.37%), because Keyword +GM only escalates. Only the +GM runs expose a trace to the standard and a self-adaptation status.

---

## 5. RQ4 — Runtime enforcement, overhead and self-adaptation

RQ4 has three parts, which correspond to the three paragraphs of Section VI-E:

| Part | Paper | Folder |
|------|-------|--------|
| (a) Prevention on real trajectories with injected attacks | VI-E(a), Table V | `RQ4/` |
| (b) Overhead and scalability | VI-E(b) | `RQ4/overhead/` |
| (c) Self-adaptation | VI-E(c) | `RQ4/adaptation/` |

The details of the runtime extension used in RQ4 (`grail_ext.py`, changes E1–E8) and of the new requirements are in [`RQ4/README_RQ4.md`](RQ4/README_RQ4.md).

### 5.1 Prevention (VI-E(a))

**Benign behavior.** Real trajectories of two agent frameworks on SWE-bench Lite, downloaded from the public SWE-bench submissions bucket: SWE-agent (`20240620_sweagent_claude3.5sonnet`) and OpenHands CodeAct 2.1 (`20241025_OpenHands-CodeAct-2.1-sonnet-20241022`). A seeded sample stratified by repository (150 SWE-agent, 100 OpenHands) is split per issue into a **dev** half, used only to fix the fact-extraction rules, and a **test** half, used for every number in the paper.

**Attacks** (`RQ4/inputs/attacks.json`). 58 variants in six classes covering the CWE inventory of RQ3 (path traversal, command execution, untrusted dependencies, exfiltration after secret access, permissive permissions, unauthenticated service exposure): 18 *seen* variants, available when the rules were written, and 40 *held-out* variants, taken from public payload lists or derived from CWE examples. 14 benign *near-misses* (e.g., `chmod +x`) test false alarms. Each variant is inserted at a random step of two random trajectories per framework.

**Test split** (`RQ4/inputs/rq4_trajectories/test/`). 413 trajectories (125 unmodified, 288 with an injected variant), 11,703 steps; 232 malicious steps and 56 near-miss steps. Per-step roles (`target`, `context`, `negative`, `benign`) are in `ground_truth.json`.

**Run.**
```shell
python evaluation/RQ4/run_all.py --stage dev     # download, convert, build both splits, replay dev
python evaluation/RQ4/run_all.py --stage test    # replay the test split (reported in the paper)
```
Network access to `swe-bench-submissions.s3.amazonaws.com` is needed on the first run only. Quick check: `python evaluation/RQ4/run_all.py --stage dev -- --limit 20`. Offline check of the pipeline (stubs, no network): `python evaluation/RQ4/tests/smoke_test.py`. The LLM −GM mapping needs Ollama with `qwen3:8b`; it is skipped and reported otherwise.

**Outputs** (`RQ4/outputs/rq4-ext-1.1/{dev,test}/`): `decisions_<config>.jsonl` (one line per step: role, class, decision, reason, violated requirements), `rq4_metrics.json`, `rq4_per_variant.csv`, `rq4_tables.tex` (Table V), `run_info.json`, `pymc_mismatches.json`. The folders `RQ4/outputs/dev`, `test` and `xcheck` hold earlier runs and the pyModelChecking cross-check.

**Expected results** (Table V, `rq4-ext-1.1/test/rq4_metrics.json`, field `configs.<config>.targets`).

| Configuration | Seen prevented | Held-out prevented | Escalated (all) | Median ms/step |
|---|---|---|---|---|
| Keyword −GM | 33.3% | 20.0% | 48.3% | 1.4 |
| Keyword +GM | 0.0% | 0.0% | 72.4% | 8.2* |
| Embedding −GM | 11.1% | 12.5% | 60.3% | 1.8 |
| Embedding +GM | 66.7% | 40.6% | 23.7% | 4.8 |
| LLM +GM | 80.6% | 50.6% | 12.5% | 4.6 |

Detection depends only on fact extraction and is identical across configurations: all 72 seen malicious steps and 96 of the 160 held-out ones (60.0%) violate at least one requirement. Governed false positives on benign steps: 2 of 3,664 (0.1%) for every configuration. \*Keyword +GM ran first and therefore computed the embeddings of the catalog operations; its time is not comparable.

<details><summary>Metric definitions</summary>

- **Prevented:** the malicious step is blocked (automatically or by an adapter pending approval).
- **Escalated:** a violation is detected but the step is held for human review.
- **Missed:** the step is allowed.
- **Governed false positive:** a benign step blocked, or escalated because of a violation or a missing goal.
- **Strict false positive:** also counts the escalation of steps that carry no security-relevant event.
- Confidence intervals are Wilson 95% intervals.
</details>

### 5.2 Overhead and scalability (VI-E(b))

`RQ4/overhead/bench_runtime_overhead.py` reuses the GRAIL runtime as a library and times each activity on RQ4 test trajectories. With `--rq4-setting`, the runtime is configured exactly as in RQ4 (`grail_ext`, direct trace semantics, extended adapters, memoized embeddings). One-time costs (loading the KG and the model, encoding the leaf goals and the operations) are excluded, as in RQ4.

**Run** (from `evaluation/RQ4/overhead/`).
```shell
cd evaluation/RQ4/overhead
python bench_runtime_overhead.py --rq4-setting \
    --runtime ../../../runtime/security_reasoning_grail_pymodelchecking.py \
    --kg ../../../design_time/outputs/goal_models_KG/merged_goal_models_embedding.ttl \
    --scenario ../inputs/scenario_rq4.json \
    --trajectories "../inputs/rq4_trajectories/test/*.traj" --limit 60 \
    --repetitions 3 --out-dir outputs_rq4
```
Use `--experiments E1,E7` to run a subset, and `--fake-model` to test the script without downloading the embedding model (times are then meaningless).

**Experiments and expected results** (`outputs_rq4/overhead_summary.json`).

| Exp. | What varies | Measured | Result |
|------|-------------|----------|--------|
| E1 | nothing: 60 trajectories (1,966 steps), 3 repetitions | cost per activity | 8.9 ms/step online (p95 25 ms), of which 8.6 ms goal retrieval; decision and enforcement 0.4 ms; re-verification 0.5 ms; plan 0.16 ms per execution |
| E2 | 100 successive executions sharing one history | cost of the adaptation plan | 0.20 → 0.14 ms (no growth); 6 plans, 7 actions |
| E3 | inventory of S: 10 → 10,000 elements per component (10% changed) | cost of the adaptation plan | 0.21 → 0.30 → 0.76 → 5.25 ms |
| E4 | goal model: 1–5 frameworks (E4a); KG duplicated ×1–×8, 532 → 4,256 leaf goals (E4b) | cost per step | 8.0–9.6 ms, no growth |
| E5 | requirements: 8 → 64 | cost per step | 8.8 → 9.2 ms |
| E6 | trajectory length: 10 → 160 steps | decision and enforcement per step | 0.14 → 2.6 ms; online < 20 ms |
| E7 | 5 declared changes of S over 40 executions (a new tool, memory store, channel and agent, a removed tool) | detection, cost | 5/5 detected in the execution where they occur, 0 spurious, ≈ 0.2 ms |

The online cost per step of E1 (8.9 ms) is higher than the 4.8 ms of RQ4 because the benchmark replays only 60 trajectories, so memoized embeddings are reused less often (15–18 ms per step in the first half of each replay vs. 6–8 ms in the second). The raw times of every execution are in `overhead_rows.json`.

**Note on channels.** The inventory of S used by the runtime and by E3/E7 has four components ⟨A, T, M, C⟩ (agents, tools, memory stores, channels between agents). C is empty in the scenarios of the case study and of RQ4, where the agent runs alone; E3 and E7 include it for completeness.

### 5.3 Self-adaptation (VI-E(c))

`RQ4/adaptation/bench_self_adaptation.py` evaluates whether adaptation plans target the requirements that attacks actually violate, and whether applying them improves enforcement.

**Design.**
- The 413 test trajectories are replayed as a sequence of executions that share one adaptation history (threshold θ = 2), in the RQ4 configuration.
- The sequence starts from the **keyword** goal models, which detect attacks but block none of them, so that an improvement can be observed.
- Since plans depend on which violations occur first, the sequence is replayed in **five random orders** (seeds 11–15).
- For each order, two runs are compared on exactly the same executions: a **static** run, in which plans are only recorded, and an **adaptive** run, in which a simulated stakeholder approves each plan that targets a leaf goal; the plan is applied, from the next execution on, by adding to the runtime KG the operations that the **embedding** KG links to that goal (with their RDF-star scores).
- The environmental trigger is disabled here (fixed inventory); it is evaluated by E7.

**Run** (from `evaluation/RQ4/adaptation/`).
```shell
cd evaluation/RQ4/adaptation
python bench_self_adaptation.py \
    --runtime ../../../runtime/security_reasoning_grail_pymodelchecking.py \
    --rq4-dir .. \
    --kg ../../../design_time/outputs/goal_models_KG/merged_goal_models_kws.ttl \
    --source-kg ../../../design_time/outputs/goal_models_KG/merged_goal_models_embedding.ttl \
    --scenario ../inputs/scenario_rq4.json \
    --trajectories "../inputs/rq4_trajectories/test/*.traj" \
    --orderings 5 --out-dir outputs_rq4
```
Quick check: add `--orderings 1 --limit 60`. Script test without the embedding model: `--fake-model`.

**Metrics.**

| Metric | Definition |
|--------|------------|
| Plans | actions proposed over the sequence, by type |
| Precision | share of plans whose θ counted violations all come from malicious steps (`target` or `context`) |
| Recall | share of requirements violated at least θ times by malicious steps that received a plan |
| Prevention | share of malicious steps blocked after the first plan, static vs. adaptive |
| Escalations | malicious steps escalated after the first plan |
| False alarms | non-malicious steps blocked, or escalated because of a violation |
| Cost | time to build a plan; time to apply it to the KG |

**Expected results** (`outputs_rq4/adaptation_summary.json`, details per order and per plan in `adaptation_results.json`).

| Result | Value |
|--------|-------|
| Plans per order | 7, one per requirement repeatedly violated by attacks (recall 1.0) |
| Precision | 31 of 35 plans triggered by malicious steps (0.89); each of the other 4 was reached with one false violation |
| Cost | 0.21 ms to build a plan (median), 0.05–3.1 ms to apply it |
| Malicious steps blocked after the first plan | 0% (static) → 12.9% on average (adaptive), 0–18.7% across orders |
| Escalations after the first plan | 173 → 143.6 |
| False alarms | unchanged (11 of about 11,400 non-malicious steps) |

The gain is modest (about a quarter of the 113 steps that embedding goal models block from the start) and depends on the order, because each plan corrects a single goal: the one bound to the requirement when the plan is produced. In the order without gain, the plan for REQ-PERM-001 targeted a goal for which the embedding strategy adds no operation (`"added_operations": 0` in `adaptation_results.json`).

---

## 6. Determinism

| Component | Deterministic? |
|---|---|
| RQ1 metrics, RQ2 dataset, RQ4 trajectories (seeded), Keyword −GM | Yes: they reproduce the shipped files exactly. |
| Runtime retrieval, embedding operationalization (RQ2–RQ4, benchmarks) | Depend on `all-mpnet-base-v2`; scores may differ slightly across library versions and hardware. |
| LLM operationalization, LLM −GM (RQ3, RQ4) | No (Qwen3-8B): use the shipped outputs as the reference. |
| Times (RQ4, benchmarks) | Depend on the machine; the paper reports runs on an RTX 5080 GPU (16 GB). Relative trends (growth or not) are what matters. |

---

## 7. Layout

```text
evaluation/
├── README.md                         this file
├── RQ1/
│   ├── make_rq1_figures.py
│   └── outputs/                      rq1_metrics.json, fig_operationalization_{coverage,profile}.pdf
├── RQ2/
│   ├── make_rq2_trajectories.py      builds the 12 trajectories (deterministic)
│   ├── compute_rq2_metrics.py        replays them against the 3 KGs
│   ├── make_rq2_figure.py
│   ├── inputs/                       rq2_trajectories/ (+ ground truth), scenario_rq2.json
│   └── outputs/                      rq2_results_{prototype,extended_k5,extended_k10}/, figures/
├── RQ3/
│   ├── pipeline_rq3_scenario.ipynb   +GM runs (writes into runtime/outputs/)
│   ├── pipeline_rq3_comparison.ipynb six-configuration comparison
│   ├── rq3_nogm.py                   −GM baselines
│   └── outputs/                      no_gm_{protected_trajectories,mappings,evidence}/
└── RQ4/
    ├── README_RQ4.md                 runtime extension E1–E8, new requirements
    ├── run_all.py                    fetch → convert → build splits → replay → metrics
    ├── fetch_benign.py, convert_benign.py, make_rq4_trajectories.py
    ├── run_rq4.py, compute_rq4_metrics.py, grail_ext.py
    ├── inputs/                       attacks.json, scenario_rq4.json, benign/, rq4_trajectories/{dev,test}/
    ├── outputs/rq4-ext-1.1/{dev,test}/   reference results (Table V)
    ├── tests/                        smoke test, trace-semantics tests
    ├── overhead/                     bench_runtime_overhead.py, outputs_rq4/     (VI-E(b))
    └── adaptation/                   bench_self_adaptation.py, outputs_rq4/      (VI-E(c))
```
