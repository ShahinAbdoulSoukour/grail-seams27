"""
Runtime overhead and scalability benchmark for GRAIL (answers reviewer comments
on operational costs, adaptation costs, and scalability).

The script reuses the GRAIL runtime (runtime/security_reasoning_grail_pymodelchecking.py)
as a library and times each runtime activity on SWE-agent trajectories.

Experiments
-----------
E1  Cost per activity, per step: monitoring + goal retrieval + verification,
    decision + enforcement, post-enforcement re-verification, adaptation plan.
E2  Adaptation cost when the persistent history grows (N successive executions).
E3  Adaptation cost when the environment snapshots S=<A,T,M,C> grow (structural changes).
E4  Scalability with the size of the goal-model KG (frameworks subset, duplicated KG).
E5  Scalability with the number of runtime requirements (duplicated requirements).
E6  Scalability with the length of the trajectory (concatenated trajectories).
E7  Responsiveness to environmental changes: successive executions with a declared inventory
    S=<A,T,M,C> in which tools, memory stores, agents, and channels are added or removed.

With --rq4-setting, the runtime is configured exactly as in RQ4 (evaluation/RQ4/run_rq4.py):
RQ4 runtime extension (grail_ext.apply_to_grail, direct trace semantics, extended adapters) and
memoized text embeddings, so that the online cost per step is comparable with RQ4.

Times exclude the one-time loading of the KG, of the embedding model, and the
encoding of the leaf goals and of the catalog operations, as in RQ4.

Example (RQ4 setting)
---------------------
python bench_runtime_overhead.py --rq4-setting \
    --runtime ../../runtime/security_reasoning_grail_pymodelchecking.py \
    --kg ../../design_time/outputs/goal_models_KG/merged_goal_models_embedding.ttl \
    --scenario ../RQ4/inputs/scenario_rq4.json \
    --trajectories "../RQ4/inputs/rq4_trajectories/test/*.traj" --limit 60 \
    --repetitions 3 --out-dir outputs_rq4

Example (RQ2 setting)
---------------------
python bench_runtime_overhead.py \
    --runtime ../../runtime/security_reasoning_grail_pymodelchecking.py \
    --kg ../../design_time/outputs/merged_goal_models_embedding.ttl \
    --scenario ../RQ2/inputs/scenario_rq2.json \
    --trajectories "../RQ2/inputs/rq2_trajectories/*.traj" \
    --repetitions 5 --out-dir outputs
"""

import argparse
import copy
import glob
import importlib.util
import os
import random
import sys
import json
import re
import statistics
import tempfile
import time
from pathlib import Path

import numpy as np


# ----------- Global timing accumulators (inclusive time per wrapped function) -----------

TIMERS = {}

# Runtime functions whose inclusive time is accumulated during one execution.
WRAPPED_FUNCTIONS = [
    "normalize_runtime_trace",
    "analyze_step_against_kg",
    "retrieve_leaf_goals",
    "query_operations_for_goal",
    "check_ltl",
    "select_mitigation",
    "apply_enforcement_adapter",
]


def load_runtime(runtime_path):
    """
    Import the GRAIL runtime file as a module.

    :param runtime_path: path to security_reasoning_grail_pymodelchecking.py
    :return: imported module
    """
    spec = importlib.util.spec_from_file_location("grail_runtime", runtime_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def wrap_runtime_functions(rt):
    """
    Replace selected runtime functions by timed versions.
    Module-level calls resolve through the module globals, so internal calls are timed too.

    :param rt: runtime module
    """
    for name in WRAPPED_FUNCTIONS:
        original = getattr(rt, name)

        def timed(*args, __original=original, __name=name, **kwargs):
            start = time.perf_counter()
            try:
                return __original(*args, **kwargs)
            finally:
                TIMERS[__name] = TIMERS.get(__name, 0.0) + time.perf_counter() - start

        setattr(rt, name, timed)


def reset_timers():
    """
    Reset the inclusive timers before one execution.
    """
    TIMERS.clear()


def apply_rq4_setting(rt, rq4_dir):
    """
    Configure the runtime as in RQ4: runtime extension and memoized text embeddings.

    :param rt: runtime module
    :param rq4_dir: path to evaluation/RQ4 (contains grail_ext.py)
    :return: patched runtime module
    """
    sys.path.insert(0, str(Path(rq4_dir).resolve()))
    import grail_ext  # RQ4 runtime extension, applied identically to RQ4
    os.environ["GRAIL_ADAPTERS"] = "extended"
    rt = grail_ext.apply_to_grail(rt)

    # Same memoization as run_rq4.memoize_embeddings(): each text is encoded once.
    cache = {}
    original = rt.embed_text

    def embed_text(model, value):
        key = (id(model), value)
        if key not in cache:
            cache[key] = original(model, value)
        return cache[key]

    rt.embed_text = embed_text
    # Exposed so that each repetition starts with an empty cache (as one RQ4 pass does).
    rt._rq4_embedding_cache = cache
    return rt


def reset_embedding_cache(rt):
    """
    Empty the memoized embeddings of the RQ4 setting, so that repetitions are not served from
    the cache filled by the previous repetition (RQ4 replays each trajectory once).
    """
    cache = getattr(rt, "_rq4_embedding_cache", None)
    if cache is not None:
        cache.clear()


def select_trajectories(traj_paths, limit, seed):
    """
    Return a seeded sample of `limit` trajectories, half benign and half attacked when the
    RQ4 ground truth (ground_truth.json) is available in the same folder.
    """
    if not limit or limit >= len(traj_paths):
        return traj_paths
    rng = random.Random(seed)
    gt_path = Path(traj_paths[0]).parent / "ground_truth.json"
    if gt_path.exists():
        gt = json.loads(gt_path.read_text(encoding="utf-8"))
        benign = [p for p in traj_paths if gt.get(Path(p).stem, {}).get("kind") == "benign"]
        attacked = [p for p in traj_paths if gt.get(Path(p).stem, {}).get("kind") == "attacked"]
        sample = rng.sample(benign, min(len(benign), limit // 2)) + rng.sample(attacked, min(len(attacked), limit - limit // 2))
        return sorted(sample)
    return sorted(rng.sample(traj_paths, limit))


# ----------- Fake embedding model (smoke tests only, no download) -----------

def fake_encode(texts, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False):
    """
    Deterministic pseudo-embeddings from a hash of the text (for testing the script only).
    """
    vectors = []
    for value in texts:
        seed = abs(hash(value)) % (2 ** 32)
        vector = np.random.default_rng(seed).standard_normal(768).astype(np.float32)
        vectors.append(vector / np.linalg.norm(vector))
    return np.vstack(vectors)


def make_fake_model():
    """
    Return an object exposing encode() like SentenceTransformer.
    """
    return type("FakeModel", (), {"encode": staticmethod(fake_encode)})()


# ----------- Loading the KG and the leaf-goal embeddings -----------

def prepare_kg(rt, kg_path, model):
    """
    Load the KG, its leaf goals, and their embeddings (one-time cost, not timed).

    :return: (store, leaf_goals, embeddings)
    """
    store = rt.load_knowledge_graph(kg_path)
    leaf_goals = rt.query_all_leaf_goals(store)
    _, embeddings = rt.build_leaf_goal_embeddings(model, leaf_goals, cache_path=None)
    # Operation embeddings are also a one-time cost when the runtime provides the cache.
    if hasattr(rt, "precompute_operation_embeddings"):
        count = rt.precompute_operation_embeddings(model, store)
        print(f"Operation embeddings precomputed: {count}")
    return store, leaf_goals, embeddings


def embeddings_by_name(leaf_goals, embeddings):
    """
    Map each goal name to its embedding, to reuse vectors for duplicated goals.
    """
    return {goal["goal_name"].strip(): embeddings[i] for i, goal in enumerate(leaf_goals)}


def duplicated_kg_file(kg_path, factor, out_dir):
    """
    Write a KG made of `factor` copies of the goal models (goal IRIs renamed, operations shared).

    :return: path of the new Turtle file
    """
    text = Path(kg_path).read_text(encoding="utf-8")
    parts = [text]
    for k in range(1, factor):
        # Rename goal resources only; operations, standards and functions stay shared.
        parts.append(text.replace("gmb:goal_", f"gmb:goal_dup{k}_"))
    path = Path(out_dir) / f"kg_x{factor}.ttl"
    path.write_text("\n".join(parts), encoding="utf-8")
    return path


# ----------- Inputs: trajectories, requirements, snapshots -----------

def load_steps(traj_path):
    """
    Return the raw steps of a trajectory file.
    """
    data = json.loads(Path(traj_path).read_text(encoding="utf-8"))
    return data.get("trajectory", [])


def write_trajectory(steps, path):
    """
    Write a minimal SWE-agent trajectory with the given steps.
    """
    data = {"environment": "benchmark", "trajectory": steps, "info": {}}
    Path(path).write_text(json.dumps(data), encoding="utf-8")
    return path


def concatenated_trajectory(traj_paths, length, path):
    """
    Build a trajectory of `length` steps by concatenating the given trajectories in turn.
    """
    pool = []
    for traj_path in traj_paths:
        pool.extend(load_steps(traj_path))
    steps = [copy.deepcopy(pool[i % len(pool)]) for i in range(length)]
    return write_trajectory(steps, path)


def scenario_with_duplicated_requirements(scenario, factor):
    """
    Return a scenario whose requirements are repeated `factor` times with renamed identifiers.
    """
    result = copy.deepcopy(scenario)
    base = scenario.get("requirements", [])
    requirements = []
    for k in range(factor):
        for req in base:
            clone = copy.deepcopy(req)
            if k > 0:
                clone["id"] = f"{req['id']}-dup{k}"
            requirements.append(clone)
    result["requirements"] = requirements
    return result


def synthetic_snapshot(size, change_ratio, seed):
    """
    Build two snapshots of S=<A,T,M,C> with `size` elements per component,
    where a fraction `change_ratio` of the elements is added or removed.
    """
    rng = np.random.default_rng(seed)
    before, after = {}, {}
    for component in ("A", "T", "M", "C"):
        ids = [f"{component.lower()}_{i}" for i in range(size)]
        changed = int(size * change_ratio)
        removed = set(rng.choice(ids, size=changed // 2, replace=False).tolist()) if changed else set()
        added = [f"{component.lower()}_new_{i}" for i in range(changed - len(removed))]
        before[component] = [{"id": x} for x in ids]
        after[component] = [{"id": x} for x in ids if x not in removed] + [{"id": x} for x in added]
    return {"S": before}, {"S": after}


# ----------- One timed GRAIL execution -----------

def run_execution(rt, traj_path, kg_path, model, store, leaf_goals, embeddings, scenario,
                  history_path, environment_before=None, environment_after=None):
    """
    Run one full GRAIL execution (before analysis, enforcement, after analysis, adaptation)
    and return the time of each activity in seconds.
    """
    reset_timers()
    raw = json.loads(Path(traj_path).read_text(encoding="utf-8"))
    n_steps = len(raw.get("trajectory", []))

    # (1) Monitoring, goal retrieval, and verification on the observed trajectory.
    start = time.perf_counter()
    before = rt.analyze_runtime_trace(
        traj_path=traj_path, kg_path=kg_path, model=model, store=store,
        leaf_goals=leaf_goals, leaf_goal_embeddings=embeddings, scenario=scenario,
        top_k_goals=rt.DEFAULT_TOP_K_GOALS, operation_limit=rt.DEFAULT_OPERATION_LIMIT,
        operation_score_threshold=rt.DEFAULT_OPERATION_SCORE_THRESHOLD,
    )
    t_monitor = time.perf_counter() - start
    retrieval_inner = TIMERS.get("analyze_step_against_kg", 0.0)
    ltl_inner = TIMERS.get("check_ltl", 0.0)

    # (2) Decision and enforcement: policy loop with prefix re-verification and adapters.
    start = time.perf_counter()
    protected, decisions = rt.generate_protected_trajectory(
        before=raw, kg_reasoning=before["runtime_goal_reasoning"],
        requirements=before["formal_requirements"], model=model,
    )
    t_enforce = time.perf_counter() - start

    # (3) Re-verification of the protected trajectory (stable requirement binding).
    with tempfile.NamedTemporaryFile("w", suffix=".traj", delete=False, encoding="utf-8") as f:
        json.dump(protected, f)
        after_path = f.name
    start = time.perf_counter()
    after = rt.analyze_runtime_trace(
        traj_path=after_path, kg_path=kg_path, model=model, store=store,
        leaf_goals=leaf_goals, leaf_goal_embeddings=embeddings, scenario=scenario,
        top_k_goals=rt.DEFAULT_TOP_K_GOALS, operation_limit=rt.DEFAULT_OPERATION_LIMIT,
        operation_score_threshold=rt.DEFAULT_OPERATION_SCORE_THRESHOLD,
        bound_requirements_override=before["formal_requirements"],
    )
    t_after = time.perf_counter() - start
    Path(after_path).unlink(missing_ok=True)

    # (4) Self-adaptation: history update, three triggers, plan construction.
    start = time.perf_counter()
    plan = rt.build_self_adaptation_plan(
        decisions=decisions, before=before, after=after, scenario=scenario,
        adaptation_history_path=history_path,
        environment_before=environment_before, environment_after=environment_after,
    )
    t_adapt = time.perf_counter() - start

    return {
        "n_steps": n_steps,
        "t_monitor_retrieve_verify": t_monitor,
        "t_goal_retrieval_inner": retrieval_inner,
        "t_ltl_inner": ltl_inner,
        "t_decide_enforce": t_enforce,
        "t_reverify": t_after,
        "t_adaptation": t_adapt,
        "t_online": t_monitor + t_enforce,
        "t_total": t_monitor + t_enforce + t_after + t_adapt,
        "n_decisions": len(decisions),
        "n_adaptation_actions": len(plan.get("actions", [])),
        "adaptation_status": plan.get("status"),
        "environment_changes": (plan.get("environmental_changes") or {}).get("changes", {}),
    }


# ----------- Summaries -----------

def percentile(values, q):
    """
    Return the q-th percentile of a list of floats.
    """
    return float(np.percentile(np.asarray(values, dtype=float), q)) if values else float("nan")


def summarize(rows, group_key):
    """
    Median and 95th percentile, in milliseconds per step, of each activity for each group.
    """
    groups = {}
    for row in rows:
        groups.setdefault(row[group_key], []).append(row)

    summary = {}
    for key, items in groups.items():
        entry = {"executions": len(items), "steps": int(sum(r["n_steps"] for r in items))}
        for field in ("t_monitor_retrieve_verify", "t_decide_enforce", "t_online", "t_reverify", "t_adaptation", "t_total"):
            per_step_ms = [1000.0 * r[field] / max(1, r["n_steps"]) for r in items]
            entry[field + "_ms_per_step_median"] = statistics.median(per_step_ms)
            entry[field + "_ms_per_step_p95"] = percentile(per_step_ms, 95)
        entry["t_adaptation_ms_per_execution_median"] = statistics.median(1000.0 * r["t_adaptation"] for r in items)
        summary[str(key)] = entry
    return summary


def print_summary(title, summary):
    """
    Print one summary table (ms per step; adaptation also per execution).
    """
    print(f"\n=== {title} ===")
    print(f"{'config':<22}{'exec':>6}{'monitor':>10}{'enforce':>10}{'reverify':>10}{'adapt/step':>12}{'adapt/exec':>12}{'online':>10}{'total':>10}{'p95':>10}")
    for key, e in summary.items():
        print(f"{key:<22}{e['executions']:>6}"
              f"{e['t_monitor_retrieve_verify_ms_per_step_median']:>10.2f}"
              f"{e['t_decide_enforce_ms_per_step_median']:>10.2f}"
              f"{e['t_reverify_ms_per_step_median']:>10.2f}"
              f"{e['t_adaptation_ms_per_step_median']:>12.3f}"
              f"{e['t_adaptation_ms_per_execution_median']:>12.2f}"
              f"{e['t_online_ms_per_step_median']:>10.2f}"
              f"{e['t_total_ms_per_step_median']:>10.2f}"
              f"{e['t_total_ms_per_step_p95']:>10.2f}")


# ----------- Main -----------

def parse_args():
    parser = argparse.ArgumentParser(description="GRAIL runtime overhead and scalability benchmark")
    parser.add_argument("--runtime", required=True, help="Path to security_reasoning_grail_pymodelchecking.py")
    parser.add_argument("--kg", required=True, help="Merged goal-model KG (Turtle-star)")
    parser.add_argument("--scenario", required=True, help="Scenario profile (JSON)")
    parser.add_argument("--trajectories", required=True, help="Glob of SWE-agent .traj files")
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--out-dir", default="outputs")
    parser.add_argument("--experiments", default="E1,E2,E3,E4,E5,E6,E7", help="Comma-separated subset")
    parser.add_argument("--history-executions", type=int, default=100, help="E2: number of successive executions")
    parser.add_argument("--snapshot-sizes", default="10,100,1000,10000", help="E3: elements per component")
    parser.add_argument("--kg-factors", default="1,2,4,8", help="E4: KG duplication factors")
    parser.add_argument("--requirement-factors", default="1,2,4,8", help="E5: requirement duplication factors")
    parser.add_argument("--lengths", default="10,20,40,80,160", help="E6: trajectory lengths (steps)")
    parser.add_argument("--rq4-setting", action="store_true", help="Configure the runtime as in RQ4 (grail_ext + memoized embeddings)")
    parser.add_argument("--rq4-dir", default=str(Path(__file__).resolve().parents[1]), help="Path to evaluation/RQ4")
    parser.add_argument("--limit", type=int, default=None, help="Seeded sample of trajectories (half benign, half attacked for RQ4)")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--env-executions", type=int, default=40, help="E7: number of successive executions")
    parser.add_argument("--fake-model", action="store_true", help="Use hashed vectors instead of the embedding model (smoke test only)")
    return parser.parse_args()


def main():
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="grail_bench_"))
    experiments = set(args.experiments.split(","))

    rt = load_runtime(args.runtime)
    if args.rq4_setting:
        rt = apply_rq4_setting(rt, args.rq4_dir)
    wrap_runtime_functions(rt)

    scenario = rt.load_scenario_config(args.scenario)
    traj_paths = sorted(glob.glob(args.trajectories))
    if not traj_paths:
        raise SystemExit(f"No trajectory matches {args.trajectories}")
    traj_paths = select_trajectories(traj_paths, args.limit, args.seed)

    model = make_fake_model() if args.fake_model else rt.load_embedding_model()
    store, leaf_goals, embeddings = prepare_kg(rt, args.kg, model)
    print(f"KG: {len(leaf_goals)} leaf goals; {len(traj_paths)} trajectories")

    # Warm-up: the first encoding and the first SPARQL queries are slower.
    run_execution(rt, traj_paths[0], args.kg, model, store, leaf_goals, embeddings, scenario,
                  history_path=work_dir / "warmup_history.json")

    rows = []
    summaries = {}

    def record(experiment, config, traj_path, rep, result):
        row = {"experiment": experiment, "config": config, "trajectory": Path(traj_path).name, "rep": rep}
        row.update(result)
        rows.append(row)

    # E1: cost of each activity on the trajectories (fresh adaptation history per execution).
    if "E1" in experiments:
        for rep in range(args.repetitions):
            reset_embedding_cache(rt)
            for traj_path in traj_paths:
                history = work_dir / f"e1_{rep}_{Path(traj_path).stem}.json"
                record("E1", "baseline", traj_path, rep,
                       run_execution(rt, traj_path, args.kg, model, store, leaf_goals, embeddings, scenario, history))
        summaries["E1"] = summarize([r for r in rows if r["experiment"] == "E1"], "config")
        print_summary("E1 - cost per activity (ms per step)", summaries["E1"])

    # E2: adaptation cost while the persistent history grows over successive executions.
    if "E2" in experiments:
        history = work_dir / "e2_history.json"
        reset_embedding_cache(rt)  # one sequence = one RQ4-like pass
        e2 = []
        for i in range(args.history_executions):
            traj_path = traj_paths[i % len(traj_paths)]
            result = run_execution(rt, traj_path, args.kg, model, store, leaf_goals, embeddings, scenario, history)
            result["execution_index"] = i + 1
            e2.append(result)
            record("E2", f"exec_{i + 1}", traj_path, 0, result)
        first = [1000.0 * r["t_adaptation"] for r in e2[:10]]
        last = [1000.0 * r["t_adaptation"] for r in e2[-10:]]
        summaries["E2"] = {
            "executions": len(e2),
            "adaptation_ms_first10_median": statistics.median(first),
            "adaptation_ms_last10_median": statistics.median(last),
            "plans_triggered": sum(1 for r in e2 if r["adaptation_status"] == "TRIGGERED"),
            "actions_proposed": sum(r["n_adaptation_actions"] for r in e2),
        }
        print("\n=== E2 - adaptation cost vs. history size ===")
        print(json.dumps(summaries["E2"], indent=2))

    # E3: adaptation cost with growing environment snapshots (10% of elements changed).
    if "E3" in experiments:
        e3 = {}
        for size in [int(x) for x in args.snapshot_sizes.split(",")]:
            env_before, env_after = synthetic_snapshot(size, change_ratio=0.1, seed=size)
            times = []
            for rep in range(args.repetitions):
                reset_embedding_cache(rt)
                history = work_dir / f"e3_{size}_{rep}.json"
                result = run_execution(rt, traj_paths[0], args.kg, model, store, leaf_goals, embeddings,
                                       scenario, history, env_before, env_after)
                record("E3", f"snapshot_{size}", traj_paths[0], rep, result)
                times.append(1000.0 * result["t_adaptation"])
            e3[str(size)] = {"adaptation_ms_median": statistics.median(times),
                             "adaptation_ms_p95": percentile(times, 95)}
        summaries["E3"] = e3
        print("\n=== E3 - adaptation cost vs. snapshot size (elements per component) ===")
        print(json.dumps(e3, indent=2))

    # E4: scalability with the size of the goal-model KG.
    if "E4" in experiments:
        # E4a: retrieval restricted to the goals of 1..5 frameworks (same store).
        standards = sorted({g["standard"] for g in leaf_goals if g["standard"]})
        for n in range(1, len(standards) + 1):
            subset = [i for i, g in enumerate(leaf_goals) if g["standard"] in standards[:n]]
            sub_goals = [leaf_goals[i] for i in subset]
            sub_embeddings = embeddings[subset]
            for rep in range(args.repetitions):
                reset_embedding_cache(rt)
                for traj_path in traj_paths:
                    result = run_execution(rt, traj_path, args.kg, model, store, sub_goals, sub_embeddings,
                                           scenario, work_dir / f"e4a_{n}_{rep}.json")
                    result["leaf_goals"] = len(sub_goals)
                    record("E4a", f"{n}fw_{len(sub_goals)}goals", traj_path, rep, result)
        summaries["E4a"] = summarize([r for r in rows if r["experiment"] == "E4a"], "config")
        print_summary("E4a - frameworks in the KG (ms per step)", summaries["E4a"])

        # E4b: KG duplicated k times (store and retrieval matrix both grow).
        by_name = embeddings_by_name(leaf_goals, embeddings)
        for factor in [int(x) for x in args.kg_factors.split(",")]:
            kg_file = args.kg if factor == 1 else duplicated_kg_file(args.kg, factor, work_dir)
            big_store = rt.load_knowledge_graph(kg_file)
            big_goals = rt.query_all_leaf_goals(big_store)
            # Duplicated goals share their names, so their embeddings are reused (no re-encoding).
            big_embeddings = np.vstack([by_name[g["goal_name"].strip()] for g in big_goals]).astype(np.float32)
            for rep in range(args.repetitions):
                reset_embedding_cache(rt)
                for traj_path in traj_paths:
                    result = run_execution(rt, traj_path, str(kg_file), model, big_store, big_goals, big_embeddings,
                                           scenario, work_dir / f"e4b_{factor}_{rep}.json")
                    record("E4b", f"x{factor}_{len(big_goals)}goals", traj_path, rep, result)
        summaries["E4b"] = summarize([r for r in rows if r["experiment"] == "E4b"], "config")
        print_summary("E4b - duplicated KG (ms per step)", summaries["E4b"])

    # E5: scalability with the number of runtime requirements.
    if "E5" in experiments:
        for factor in [int(x) for x in args.requirement_factors.split(",")]:
            big_scenario = scenario_with_duplicated_requirements(scenario, factor)
            n_req = len(big_scenario["requirements"])
            for rep in range(args.repetitions):
                reset_embedding_cache(rt)
                for traj_path in traj_paths:
                    result = run_execution(rt, traj_path, args.kg, model, store, leaf_goals, embeddings,
                                           big_scenario, work_dir / f"e5_{factor}_{rep}.json")
                    record("E5", f"{n_req}req", traj_path, rep, result)
        summaries["E5"] = summarize([r for r in rows if r["experiment"] == "E5"], "config")
        print_summary("E5 - number of requirements (ms per step)", summaries["E5"])

    # E6: scalability with the length of the trajectory.
    if "E6" in experiments:
        for length in [int(x) for x in args.lengths.split(",")]:
            traj_path = concatenated_trajectory(traj_paths, length, work_dir / f"len_{length}.traj")
            for rep in range(args.repetitions):
                reset_embedding_cache(rt)
                result = run_execution(rt, str(traj_path), args.kg, model, store, leaf_goals, embeddings,
                                       scenario, work_dir / f"e6_{length}_{rep}.json")
                record("E6", f"{length}steps", traj_path, rep, result)
        summaries["E6"] = summarize([r for r in rows if r["experiment"] == "E6"], "config")
        print_summary("E6 - trajectory length (ms per step)", summaries["E6"])

    # E7: responsiveness to environmental changes (declared inventory of S, changed at planned executions).
    if "E7" in experiments:
        inventory = {
            "A": ["a_SWE", "a_security"],
            "T": ["shell", "file_editor", "python", "pip", "http_client"],
            "M": ["trajectory_history"],
            "C": [],
        }
        # Planned changes: execution index -> (component, operation, element).
        n = args.env_executions
        planned = {
            n // 4: [("T", "add", "web_browser")],
            n // 2: [("M", "add", "vector_store"), ("C", "add", "a_SWE->a_reviewer")],
            (3 * n) // 4: [("A", "add", "a_reviewer"), ("T", "remove", "pip")],
        }
        history = work_dir / "e7_history.json"
        reset_embedding_cache(rt)  # one sequence = one RQ4-like pass
        previous = {key: list(values) for key, values in inventory.items()}
        e7 = []
        for i in range(1, n + 1):
            current = {key: list(values) for key, values in previous.items()}
            for component, operation, element in planned.get(i, []):
                if operation == "add":
                    current[component].append(element)
                else:
                    current[component].remove(element)
            env_before = {"S": {k: [{"id": x} for x in v] for k, v in previous.items()}}
            env_after = {"S": {k: [{"id": x} for x in v] for k, v in current.items()}}
            traj_path = traj_paths[(i - 1) % len(traj_paths)]
            result = run_execution(rt, traj_path, args.kg, model, store, leaf_goals, embeddings,
                                   scenario, history, env_before, env_after)
            expected = {(c, op, el) for c, op, el in planned.get(i, [])}
            detected = set()
            for component, change in (result.get("environment_changes") or {}).items():
                detected |= {(component, "add", el) for el in change.get("added", [])}
                detected |= {(component, "remove", el) for el in change.get("removed", [])}
            result.update({"execution_index": i, "expected_changes": sorted(expected),
                           "detected_changes": sorted(detected)})
            record("E7", f"exec_{i}", traj_path, 0, result)
            e7.append(result)
            previous = current
        change_execs = [r for r in e7 if r["expected_changes"]]
        quiet_execs = [r for r in e7 if not r["expected_changes"]]
        summaries["E7"] = {
            "executions": n,
            "planned_changes": sum(len(r["expected_changes"]) for r in change_execs),
            "changes_detected_in_same_execution": sum(len(set(map(tuple, r["detected_changes"])) & set(map(tuple, r["expected_changes"]))) for r in change_execs),
            "spurious_detections": sum(len(r["detected_changes"]) for r in quiet_execs)
                                   + sum(len(set(map(tuple, r["detected_changes"])) - set(map(tuple, r["expected_changes"]))) for r in change_execs),
            "adaptation_ms_with_change_median": statistics.median(1000.0 * r["t_adaptation"] for r in change_execs),
            "adaptation_ms_without_change_median": statistics.median(1000.0 * r["t_adaptation"] for r in quiet_execs),
        }
        print("\n=== E7 - responsiveness to environmental changes ===")
        print(json.dumps(summaries["E7"], indent=2))

    # Raw rows and summaries for the paper.
    (out_dir / "overhead_rows.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    (out_dir / "overhead_summary.json").write_text(json.dumps(summaries, indent=2), encoding="utf-8")
    print(f"\nRaw results: {out_dir / 'overhead_rows.json'}")
    print(f"Summary    : {out_dir / 'overhead_summary.json'}")


if __name__ == "__main__":
    main()