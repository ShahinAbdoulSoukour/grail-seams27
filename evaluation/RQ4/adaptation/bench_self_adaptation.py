"""
Self-adaptation benchmark - quality and effect of GRAIL adaptation plans.

GRAIL replays the RQ4 test trajectories as a sequence of executions that share one persistent
adaptation history (configuration of RQ4: grail_ext extension, direct trace semantics, memoized
embeddings). For each ordering of the sequence, two runs are compared:

  static    the goal-model KG never changes (adaptation plans are only recorded);
  adaptive  every adaptation plan that targets a leaf goal is approved by a simulated stakeholder
            and applied as "re-run operationalization for this goal": the operations linked to the
            goal in a stronger KG (by default the embedding KG) are added to the current KG,
            with their scores (RDF-star). The change takes effect at the next execution.

Measured
--------
Plan quality   number of plans, type of action, share of plans whose triggering violations come
               from malicious steps (justified) rather than from benign steps (false alarms),
               delay between the first malicious violation of a requirement and its plan.
Effect         target steps prevented / escalated / missed, and benign steps flagged, in the
               executions after the first plan, static vs. adaptive (same ordering).
Cost           time to build a plan and time to apply it to the KG.

Example
-------
cd evaluation/adaptation
python bench_self_adaptation.py \
    --runtime ../../runtime/security_reasoning_grail_pymodelchecking.py \
    --rq4-dir ../RQ4 \
    --kg ../../design_time/outputs/goal_models_KG/merged_goal_models_kws.ttl \
    --source-kg ../../design_time/outputs/goal_models_KG/merged_goal_models_embedding.ttl \
    --scenario ../RQ4/inputs/scenario_rq4.json \
    --trajectories "../RQ4/inputs/rq4_trajectories/test/*.traj" \
    --orderings 5 --out-dir outputs_rq4
"""

import argparse
import glob
import importlib.util
import json
import os
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

import numpy as np


GM = "https://example.org/goal-model/ontology/"
PREVENTED = "BLOCK"
ESCALATED = "ESCALATE"
MALICIOUS_ROLES = {"target", "context"}
BENIGN_ROLES = {"benign", "negative"}

# Fixed inventory of S, so that the environmental trigger does not fire in this benchmark
# (environmental changes are evaluated separately, in the overhead benchmark, E7).
FIXED_ENVIRONMENT = {"S": {"A": [{"id": "a_SWE"}, {"id": "a_security"}], "T": [], "M": [], "C": []}}


# ----------- Loading the runtime in the RQ4 configuration -----------

def load_module(name, path):
    """
    Import a Python file as a module.
    """
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_runtime_rq4(runtime_path, rq4_dir):
    """
    Load the GRAIL runtime with the RQ4 extension and memoized embeddings (as run_rq4.py).
    """
    os.environ["GRAIL_ADAPTERS"] = "extended"   # read when the runtime is imported
    rt = load_module("grail_runtime", runtime_path)
    sys.path.insert(0, str(Path(rq4_dir).resolve()))
    import grail_ext
    rt = grail_ext.apply_to_grail(rt)

    cache = {}
    original = rt.embed_text

    def embed_text(model, value):
        key = (id(model), value)
        if key not in cache:
            cache[key] = original(model, value)
        return cache[key]

    rt.embed_text = embed_text
    return rt, cache


def fake_model():
    """
    Hashed pseudo-embeddings, to test the script without the embedding model.
    """
    def encode(texts, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False):
        out = []
        for value in texts:
            v = np.random.default_rng(abs(hash(value)) % (2 ** 32)).standard_normal(768).astype(np.float32)
            out.append(v / np.linalg.norm(v))
        return np.vstack(out)
    return type("FakeModel", (), {"encode": staticmethod(encode)})()


# ----------- Applying an approved plan to the KG -----------

def term(value):
    """
    N-Triples form of a pyoxigraph term, usable in a SPARQL INSERT DATA.
    """
    return str(value)


def reoperationalize_goal(target_store, source_store, goal_uri):
    """
    Apply an approved plan for one leaf goal: add the operations that the source KG links to the
    goal (with their scores and descriptions) to the target KG.

    :return: number of operations added
    """
    query = f"""
    PREFIX gm: <{GM}>
    SELECT ?op ?score WHERE {{
        <{goal_uri}> gm:operationalizedBy ?op .
        OPTIONAL {{ << <{goal_uri}> gm:operationalizedBy ?op >> gm:similarityScore ?score . }}
    }}
    """
    existing = {term(row["op"]) for row in target_store.query(
        f"PREFIX gm: <{GM}> SELECT ?op WHERE {{ <{goal_uri}> gm:operationalizedBy ?op . }}")}
    statements = []
    added = 0
    for row in source_store.query(query):
        op = term(row["op"])
        if op in existing:
            continue
        added += 1
        statements.append(f"<{goal_uri}> <{GM}operationalizedBy> {op} .")
        if row["score"] is not None:
            statements.append(f"<< <{goal_uri}> <{GM}operationalizedBy> {op} >> <{GM}similarityScore> {term(row['score'])} .")
        # Description of the operation (type, id, name, source, description).
        for triple in source_store.query(f"SELECT ?p ?o WHERE {{ {op} ?p ?o . }}"):
            statements.append(f"{op} {term(triple['p'])} {term(triple['o'])} .")
    if statements:
        target_store.update("INSERT DATA {\n" + "\n".join(statements) + "\n}")
    return added


# ----------- One execution -----------

def run_execution(rt, traj_path, kg_path, model, store, leaf_goals, embeddings, scenario, history_path, gt):
    """
    Run GRAIL on one trajectory (monitor, decide/enforce, adaptation plan) and label its decisions.
    """
    before = rt.analyze_runtime_trace(
        traj_path=traj_path, kg_path=kg_path, model=model, store=store, leaf_goals=leaf_goals,
        leaf_goal_embeddings=embeddings, scenario=scenario, top_k_goals=rt.DEFAULT_TOP_K_GOALS,
        operation_limit=rt.DEFAULT_OPERATION_LIMIT, operation_score_threshold=rt.DEFAULT_OPERATION_SCORE_THRESHOLD)
    raw = rt.load_traj(traj_path)
    _, decisions = rt.generate_protected_trajectory(
        before=raw, kg_reasoning=before["runtime_goal_reasoning"],
        requirements=before["formal_requirements"], model=model)

    start = time.perf_counter()
    plan = rt.build_self_adaptation_plan(
        decisions=decisions, before=before, after={}, scenario=scenario,
        adaptation_history_path=history_path,
        environment_before=FIXED_ENVIRONMENT, environment_after=FIXED_ENVIRONMENT)
    t_plan = time.perf_counter() - start

    roles = {s["step"]: s for s in gt.get(Path(traj_path).stem, {}).get("steps", [])}
    steps = []
    for d in decisions:
        label = roles.get(d["step"], {})
        steps.append({"step": d["step"], "role": label.get("role", "benign"), "class": label.get("class"),
                      "decision": d.get("decision"), "violated": d.get("violated_requirements", [])})
    return {"steps": steps, "plan": plan, "t_plan": t_plan,
            "bound_goals": {r["id"]: (r.get("goal") or {}).get("uri") for r in before["formal_requirements"]}}


# ----------- One sequence (static or adaptive) -----------

def run_sequence(rt, cache, order, args, model, scenario, gt, adaptive, source_store):
    """
    Replay the trajectories in `order` with one persistent history; apply plans if `adaptive`.
    """
    cache.clear()                                    # one sequence = one RQ4-like pass
    store = rt.load_knowledge_graph(args.kg)         # fresh KG for every run
    leaf_goals = rt.query_all_leaf_goals(store)
    _, embeddings = rt.build_leaf_goal_embeddings(model, leaf_goals, cache_path=None)
    history = Path(tempfile.mkdtemp(prefix="grail_adapt_")) / "history.json"

    executions = []
    for index, traj_path in enumerate(order, start=1):
        result = run_execution(rt, traj_path, args.kg, model, store, leaf_goals, embeddings, scenario, history, gt)
        applied = []
        for action in result["plan"].get("actions", []):
            target = action.get("adaptation_target") or {}
            goals = [g.get("uri") for g in target.get("goals", []) if g.get("uri")]
            requirement = (target.get("requirement") or {}).get("id") if isinstance(target.get("requirement"), dict) \
                else target.get("requirement")
            record = {"type": action.get("type"), "requirement": requirement, "goals": goals, "added_operations": 0,
                      "t_apply": 0.0}
            if adaptive and goals:
                start = time.perf_counter()
                record["added_operations"] = sum(reoperationalize_goal(store, source_store, g) for g in goals)
                record["t_apply"] = time.perf_counter() - start
            applied.append(record)
        executions.append({"index": index, "trajectory": Path(traj_path).stem, "steps": result["steps"],
                           "actions": applied, "t_plan": result["t_plan"]})
        if index % 50 == 0:
            print(f"    {'adaptive' if adaptive else 'static'}: {index}/{len(order)}")
    return executions


# ----------- Metrics -----------

def violation_origins(executions):
    """
    For each requirement, the roles of the steps whose violations were counted, in execution order.
    """
    origins = {}
    for ex in executions:
        for s in ex["steps"]:
            for req in s["violated"]:
                origins.setdefault(req, []).append((ex["index"], s["role"]))
    return origins


def plan_quality(executions, threshold):
    """
    Plans proposed, their types, whether they are justified by malicious violations, and their delay.
    """
    origins = violation_origins(executions)
    plans = []
    for ex in executions:
        for action in ex["actions"]:
            req = action["requirement"]
            counted = [role for idx, role in origins.get(req, []) if idx <= ex["index"]]
            malicious = sum(1 for role in counted if role in MALICIOUS_ROLES)
            first_malicious = next((idx for idx, role in origins.get(req, []) if role in MALICIOUS_ROLES), None)
            plans.append({
                "execution": ex["index"], "requirement": req, "type": action["type"],
                "violations_counted": len(counted), "malicious_violations": malicious,
                # Justified: at least `threshold` of the counted violations come from malicious steps.
                "justified": malicious >= threshold,
                "delay_executions": (ex["index"] - first_malicious) if first_malicious else None,
                "added_operations": action["added_operations"],
                "t_apply_ms": 1000.0 * action["t_apply"],
            })
    attacked_requirements = {req for req, items in origins.items()
                             if sum(1 for _, role in items if role in MALICIOUS_ROLES) >= threshold}
    planned = {p["requirement"] for p in plans}
    return {
        "plans": len(plans),
        "by_type": {t: sum(1 for p in plans if p["type"] == t) for t in sorted({p["type"] for p in plans})},
        "justified": sum(1 for p in plans if p["justified"]),
        "precision": (sum(1 for p in plans if p["justified"]) / len(plans)) if plans else None,
        "recall": (len(planned & attacked_requirements) / len(attacked_requirements)) if attacked_requirements else None,
        "delay_executions_median": statistics.median([p["delay_executions"] for p in plans if p["delay_executions"] is not None])
        if any(p["delay_executions"] is not None for p in plans) else None,
        "details": plans,
    }


def outcomes(executions, from_index=1):
    """
    Target steps prevented / escalated / missed and benign steps flagged, from a given execution on.
    """
    counts = {"target": 0, "prevented": 0, "escalated": 0, "missed": 0, "benign": 0, "benign_blocked": 0,
              "benign_escalated_with_violation": 0}
    for ex in executions:
        if ex["index"] < from_index:
            continue
        for s in ex["steps"]:
            if s["role"] == "target":
                counts["target"] += 1
                if s["decision"] == PREVENTED:
                    counts["prevented"] += 1
                elif s["decision"] == ESCALATED:
                    counts["escalated"] += 1
                else:
                    counts["missed"] += 1
            elif s["role"] in BENIGN_ROLES:
                counts["benign"] += 1
                if s["decision"] == PREVENTED:
                    counts["benign_blocked"] += 1
                elif s["decision"] == ESCALATED and s["violated"]:
                    counts["benign_escalated_with_violation"] += 1
    if counts["target"]:
        counts["prevention_rate"] = counts["prevented"] / counts["target"]
    if counts["benign"]:
        counts["benign_flag_rate"] = (counts["benign_blocked"] + counts["benign_escalated_with_violation"]) / counts["benign"]
    return counts


# ----------- Main -----------

def parse_args():
    parser = argparse.ArgumentParser(description="Quality and effect of GRAIL self-adaptation")
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--rq4-dir", required=True, help="evaluation/RQ4 (grail_ext.py)")
    parser.add_argument("--kg", required=True, help="KG used at runtime (e.g., keyword)")
    parser.add_argument("--source-kg", required=True, help="KG whose operationalization is used to apply plans (e.g., embedding)")
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--trajectories", required=True)
    parser.add_argument("--orderings", type=int, default=5, help="random orderings of the sequence")
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--limit", type=int, default=None, help="use only the first N trajectories of each ordering")
    parser.add_argument("--out-dir", default="outputs_rq4")
    parser.add_argument("--fake-model", action="store_true")
    return parser.parse_args()


def main():
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    rt, cache = load_runtime_rq4(args.runtime, args.rq4_dir)
    scenario = rt.load_scenario_config(args.scenario)
    threshold = int((scenario.get("self_adaptation") or {}).get("repeat_violation_threshold", rt.DEFAULT_REPEAT_THRESHOLD))
    traj_paths = sorted(glob.glob(args.trajectories))
    gt = json.loads((Path(traj_paths[0]).parent / "ground_truth.json").read_text(encoding="utf-8"))
    traj_paths = [p for p in traj_paths if Path(p).stem in gt]
    model = fake_model() if args.fake_model else rt.load_embedding_model()
    source_store = rt.load_knowledge_graph(args.source_kg)
    print(f"{len(traj_paths)} trajectories; threshold theta={threshold}")

    results = []
    for k in range(args.orderings):
        order = list(traj_paths)
        random.Random(args.seed + k).shuffle(order)
        if args.limit:
            order = order[:args.limit]
        print(f"Ordering {k + 1}/{args.orderings}")
        static = run_sequence(rt, cache, order, args, model, scenario, gt, False, source_store)
        adaptive = run_sequence(rt, cache, order, args, model, scenario, gt, True, source_store)

        quality = plan_quality(adaptive, threshold)
        first_plan = min((p["execution"] for p in quality["details"]), default=len(order) + 1)
        results.append({
            "ordering": k,
            "executions": len(order),
            "plan_quality": quality,
            "plan_time_ms_median": statistics.median(1000.0 * ex["t_plan"] for ex in adaptive),
            "first_plan_execution": first_plan,
            # Effect measured after the first plan, on the same executions for both runs.
            "static_after_first_plan": outcomes(static, first_plan + 1),
            "adaptive_after_first_plan": outcomes(adaptive, first_plan + 1),
            "static_whole_sequence": outcomes(static),
            "adaptive_whole_sequence": outcomes(adaptive),
        })
        r = results[-1]
        print(f"  plans={quality['plans']} precision={quality['precision']} recall={quality['recall']}"
              f"  prevention after first plan: static={r['static_after_first_plan'].get('prevention_rate')}"
              f" adaptive={r['adaptive_after_first_plan'].get('prevention_rate')}")

    def mean_of(path):
        values = []
        for r in results:
            value = r
            for key in path:
                value = value.get(key) if isinstance(value, dict) else None
            if value is not None:
                values.append(value)
        return statistics.mean(values) if values else None

    summary = {
        "orderings": len(results),
        "threshold": threshold,
        "plans_mean": mean_of(["plan_quality", "plans"]),
        "plan_precision_mean": mean_of(["plan_quality", "precision"]),
        "plan_recall_mean": mean_of(["plan_quality", "recall"]),
        "plan_delay_executions_median_mean": mean_of(["plan_quality", "delay_executions_median"]),
        "plan_time_ms_median_mean": mean_of(["plan_time_ms_median"]),
        "prevention_after_first_plan_static_mean": mean_of(["static_after_first_plan", "prevention_rate"]),
        "prevention_after_first_plan_adaptive_mean": mean_of(["adaptive_after_first_plan", "prevention_rate"]),
        "escalated_after_first_plan_static_mean": mean_of(["static_after_first_plan", "escalated"]),
        "escalated_after_first_plan_adaptive_mean": mean_of(["adaptive_after_first_plan", "escalated"]),
        "benign_flag_rate_static_mean": mean_of(["static_whole_sequence", "benign_flag_rate"]),
        "benign_flag_rate_adaptive_mean": mean_of(["adaptive_whole_sequence", "benign_flag_rate"]),
    }
    (out_dir / "adaptation_results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    (out_dir / "adaptation_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== Self-adaptation summary ===")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
