#!/usr/bin/env python3
"""Reproduce the public leaderboard from the frozen ShellOrScreen release."""
import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "docs/data/leaderboard.json"
RELEASE = ROOT / "release"
MANIFEST = "release/representative-manifest.json"
DOCS = ROOT / "docs"
REPO = "https://github.com/fbj2333/ShellOrScreen"
PAPER = "https://arxiv.org/abs/2612.04217"
ARXIV_ID = "2612.04217"
TITLE = "Shell or Screen? Benchmarking Personal Assistant Agents on a Computer in Use"
AUTHORS_BIB = "Kangjia Zhao and Chenglong Li and Xingwei Qu and Wei Chow and Haozhan Shen and Yuhao Xia and Jiajun Li and Lingdong Kong and Songhua Liu and Tiancheng Zhao and Chen Zhi and Jianwei Yin"
AUTHORS_PLAIN = "Kangjia Zhao, Chenglong Li, Xingwei Qu, Wei Chow, Haozhan Shen, Yuhao Xia, Jiajun Li, Lingdong Kong, Songhua Liu, Tiancheng Zhao, Chen Zhi, and Jianwei Yin"

SNAPSHOT_TIME = "2026-11-29T19:42:35Z"
INPUTS = ["release/" + name for name in (
    "table2-operations.csv", "task-groups.csv", "scores.csv",
    "reference-steps.json", "tasks.jsonl",
)] + [MANIFEST]

GROUPS = [
    ("accounts-settings", "Accounts and settings", "Accounts", 28,
     "Concerns whose account or role an action uses, what access is available, and which settings are in effect."),
    ("current-content", "Current content", "Current", 83,
     "Concerns which content, version, or selection the user is working with."),
    ("ongoing-activities", "Ongoing activities", "Ongoing", 49,
     "Concerns what is happening while the assistant acts, such as a meeting, a running job, or a file transfer."),
    ("uses-agreements", "Uses and agreements", "Uses", 47,
     "Concerns what a file or resource is already used for and what people have asked or agreed about it."),
]

# Display names are Table 2 keys. Aliases are raw model identifiers in scores.csv.
MODEL_KEYS = {
    "Claude Opus 5.5": "claude-opus-5-5",
    "GPT-6 Astra": "gpt-6-astra",
    "GPT-6.1 Sol": "gpt-6.1-sol",
    "Gemini 4 Argon": "Gemini 4 Argon",
    "GPT-5.6 Terra": "gpt-5.6-terra",
    "GPT-5.4": "gpt-5.4",
    "GPT-5": "gpt-5",
    "GPT-5 mini": "gpt-5-mini",
    "Qwen3.8 Flash-Next": "Qwen/Qwen3.8-Flash-Next",
    "GLM-5.3 Flash": "zai-org/GLM-5.3-Flash",
    "MiMo-V2.6 Flash": "XiaomiMiMo/MiMo-V2.6-Flash-MOPD",
    "MiniMax-M3.1 Flash": "MiniMaxAI/MiniMax-M3.1-Flash",
    "DeepSeek-V4.1 Flash": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
    "Qwen3.8-27B": "Qwen3.8-27B",
    "GUI-Owl-1.5-32B": "mPLUG/GUI-Owl-1.5-32B-Instruct",
}

CONDITIONS = [
    dict(id="unguided", label="No guidance", kind="baseline"),
    dict(id="claude_rule", label="Prefer shell", kind="channel_rule", source="Claude Code"),
    dict(id="mypcbench_rule", label="Act on screen", kind="channel_rule", source="MyPCBench"),
    dict(id="L1", label="Reminder", kind="situational", level=1),
    dict(id="L2", label="Reminder + facts", kind="situational", level=2),
    dict(id="L3", label="Reminder + facts + intent", kind="situational", level=3),
]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def csv_rows(name):
    with (RELEASE / name).open(encoding="utf-8", newline="") as src:
        return list(csv.DictReader(src))


def index(rows, key):
    result = {row[key]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError(f"Duplicate {key}")
    return result


def require(condition, message):
    if not condition:
        raise ValueError(message)


def pct(successes, n):
    return round(100 * successes / n, 1)


def slug(name):
    return re.sub("[^a-z0-9]+", "-", name.lower())


def summary(successes, n):
    return dict(successes=successes, n=n, pct=pct(successes, n))


def get_leaderboard(tasks, membership):
    by_name = defaultdict(list)
    for row in csv_rows("table2-operations.csv"):
        by_name[row["model"]].append(row)
    require(by_name.keys() == MODEL_KEYS.keys(), "Unmapped Table 2 model")
    board = []
    for name, runs in by_name.items():
        require(index(runs, "instance_id").keys() == tasks.keys(), f"Incomplete Table 2 inputs for {name}")
        passed = Counter()
        weighted = 0.0
        for row in runs:
            require(row["success"] in ("0", "1"), "Invalid binary success verdict")
            if row["success"] == "1":
                passed[membership[row["instance_id"]]] += 1
                weighted += min(1, int(row["reference_operations"]) / int(row["model_operations"]))
        groups = {gid: summary(passed[gid], n) for gid, _, _, n, _ in GROUPS}
        board.append(dict(model_id=slug(name), overall=summary(sum(passed.values()), len(tasks)),
                          step_weighted=dict(pct=pct(weighted, len(tasks))), groups=groups))
    board.sort(key=lambda r: (-r["overall"]["pct"], r["model_id"]))
    for row in board:
        for metric in ("overall", "step_weighted"):
            rank = 1 + sum(other[metric]["pct"] > row[metric]["pct"] for other in board)
            (row if metric == "overall" else row[metric])["rank"] = rank
    return board


def get_ablation(tasks, refs, rows):
    representatives = {str(run["task"]) for run in read_json(ROOT / MANIFEST)["runs"]}
    ids = {key for key, task in tasks.items() if task["task"] in representatives}
    n = len(ids)
    require(len({tasks[i]["template"] for i in ids}) == n == 61, "Expected 61 representative templates")

    models = {key: slug(name) for name, key in MODEL_KEYS.items()}
    require({row["model"] for row in rows} == models.keys(), "Unmapped scores.csv model")
    participants = {row["model"] for row in rows if row["cohort"] == "ablation"}
    require(len(participants) == 7, "Expected seven intervention models")
    cells = defaultdict(list)
    for row in rows:
        model, instance = row["model"], row["instance_id"]
        require(int(row["reference_steps"]) == refs[instance]["steps"], f"Reference mismatch for {instance}")
        if model not in participants or instance not in ids:
            require(row["cohort"] != "ablation", "Unexpected intervention instance")
            continue
        condition = row["condition"]
        if row["cohort"] == "main":
            baseline = "medium" if model == "gpt-6.1-sol" else "original"
            if condition != baseline:
                continue
            condition = "unguided"
        cells[models[model], condition].append(row)

    by_model = {}
    totals = Counter()
    for model in sorted(models[m] for m in participants):
        results = {}
        for condition in CONDITIONS:
            key = condition["id"]
            runs = cells.pop((model, key))
            require(index(runs, "instance_id").keys() == ids, f"Incomplete ladder cell {model}/{key}")
            require(all(r["success"] in ("0", "1") for r in runs), "Invalid intervention verdict")
            passed = sum(int(r["success"]) for r in runs)
            results[key] = dict(pct=pct(passed, n), successes=passed)
            totals[key] += passed
        by_model[model] = results
    require(not cells, "Unexpected score condition")
    average = {key: pct(value, n * len(participants)) for key, value in totals.items()}
    require(list(average.values()) == [37.5, 39.1, 34.0, 44.0, 67.9, 82.2], "Pooled averages differ from paper")
    return dict(n_tasks=n, manifest=MANIFEST, conditions=CONDITIONS, average=average, by_model=by_model)


def validate_replays(tasks, scores):
    fields = ("instance_id", "cohort", "model", "condition", "steps", "success")
    recorded = {tuple(row[field] for field in fields) for row in scores}
    for case in read_json(DOCS / "data/replays.json")["cases"]:
        instance = case["instance_id"]
        require(instance in tasks, f"Unknown replay task: {instance}")
        for side, success in (("failed", "0"), ("passed", "1")):
            run = case[side]
            key = (instance, run["cohort"], run["model"], run["condition"], str(run["calls"]), success)
            require(key in recorded, f"No matching score for {instance}/{side}: {key}")
            for moment in case["moments"]:
                frame = moment[side]["frame"]
                if frame is not None:
                    path = (DOCS / frame["src"]).resolve()
                    require(DOCS in path.parents and path.is_file(), f"Missing replay frame under docs: {path}")


def generate():
    tasks = index([json.loads(line) for line in (RELEASE / "tasks.jsonl").read_text().splitlines()], "instance_id")
    refs = index(read_json(RELEASE / "reference-steps.json")["references"], "task_id")
    require(refs.keys() == tasks.keys(), "Missing reference tasks")
    require(all(refs[k]["template"] == t["template"] for k, t in tasks.items()), "Reference template mismatch")
    labels = {label: gid for gid, label, *_ in GROUPS}
    membership = {key: labels[row["task_group"]] for key, row in index(csv_rows("task-groups.csv"), "instance_id").items()}
    require(membership.keys() == tasks.keys(), "Missing task-group assignments")
    require(Counter(membership.values()) == {g[0]: g[3] for g in GROUPS}, "Group sizes differ from released counts")
    groups = [dict(id=g, label=l, short=s, n_tasks=n, description=d) for g, l, s, n, d in GROUPS]
    board = get_leaderboard(tasks, membership)
    scores = csv_rows("scores.csv")
    validate_replays(tasks, scores)
    ladder = get_ablation(tasks, refs, scores)
    models = [dict(id=slug(name), name=name, org=None, aliases=sorted({slug(name), alias}),
                   in_ablation=slug(name) in ladder["by_model"]) for name, alias in MODEL_KEYS.items()]
    counts = dict(tasks=len(tasks), templates=len({t["template"] for t in tasks.values()}), models=len(board),
                  ablation_models=len(ladder["by_model"]), ablation_tasks=ladder["n_tasks"])
    require(list(counts.values()) == [207, 61, 15, 7, 61], "Benchmark dimensions differ from paper")
    links = dict(paper=PAPER, repo=REPO, dataset="https://huggingface.co/datasets/konkazzz/shellorscreen",
                 pages="https://fbj2333.github.io/ShellOrScreen/")
    metrics = [
        dict(id="overall", label="Overall success", description="Percentage of the 207 tasks passed."),
        dict(id="step_weighted", label="Step-Weighted Success",
             description="Failed runs score 0; each passed run scores min(1, reference_operations / model_operations), averaged over all 207 tasks (× 100)."),
    ]
    citation = dict(
        bibtex=(
            f"@misc{{zhao2026shellscreenbenchmarkingpersonal,\n"
            f"  title         = {{{TITLE}}},\n"
            f"  author        = {{{AUTHORS_BIB}}},\n"
            f"  year          = {{2026}},\n"
            f"  eprint        = {{{ARXIV_ID}}},\n"
            f"  archivePrefix = {{arXiv}},\n"
            f"  primaryClass  = {{cs.AI}},\n"
            f"  url           = {{{PAPER}}}\n"
            f"}}"
        ),
        plain=f"{AUTHORS_PLAIN}. {TITLE}. arXiv:{ARXIV_ID}, 2026. {PAPER}",
    )
    return dict(schema_version="1.0.0", generated_at=SNAPSHOT_TIME, source=dict(inputs=INPUTS),
                benchmark=dict(name="ShellOrScreen", title=TITLE, links=links, counts=counts), groups=groups,
                metrics=metrics, models=models, leaderboard=board, ablation=ladder, citation=citation)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify that the committed JSON matches the release")
    args = parser.parse_args()
    data = generate()
    encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if args.check:
        if not DEST.is_file() or DEST.read_bytes() != encoded:
            raise SystemExit("Leaderboard JSON is stale. Run the generator without --check.")
    else:
        DEST.parent.mkdir(parents=True, exist_ok=True)
        DEST.write_bytes(encoded)
    print(f"{'Verified' if args.check else 'Generated'} {DEST.relative_to(ROOT)} (15 models, 207 tasks)")


if __name__ == "__main__":
    main()
