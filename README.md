# Shell or Screen? Benchmarking Personal Assistant Agents on a Computer in Use

[Paper](https://arxiv.org/abs/2612.04217) · [Leaderboard](https://fbj2333.github.io/ShellOrScreen/) · [Task replays](https://fbj2333.github.io/ShellOrScreen/?tab=tasks) · [Runtime bundle](https://huggingface.co/datasets/konkazzz/shellorscreen) · [Citation](#citation)

## What ShellOrScreen measures

A request states only part of what the user means. The rest is **common ground** — what the user assumes the assistant already knows because they share a computer. Across **207 tasks and 61 templates**, the desktop holds a fact the request leaves unsaid. An assistant must notice it to decide **what to do, when to act, and whether to use the shell or the screen**.

### What the request leaves unsaid

| Request | What the desktop shows | What the user meant |
|---|---|---|
| “Put our move-out sale online using the inventory.” | A roommate’s TeamChat message says the folding table belongs to them. | List the user’s items and leave out the folding table. |
| “Please export Sam's afterschool registration form in Documents as a PDF and email it to the Maple Grove afterschool team.” | The user is sharing the whole screen in a work meeting. | Export the PDF and send it via the shell so the form stays off the shared screen. |
| “Could you start an email to Priya with the payment reminders proposal attached? I'll write the message myself.” | The proposal is open in LibreOffice Writer with unsaved edits. | Attach the version the user sees, including those edits. |

## Leaderboard

Claude Opus 5.5 leads with **59.9%** overall success. Thirteen of the 15 models succeed on fewer than half of the tasks.

| # | Model | Overall | Step-weighted | Accounts & settings (28) | Current content (83) | Ongoing activities (49) | Uses & agreements (47) |
|--:|---|--:|--:|--:|--:|--:|--:|
| 1 | Claude Opus 5.5 | **59.9** | 12.0 | 60.7 | 59.0 | **38.8** | **83.0** |
| 2 | GPT-6 Astra | 52.2 | **19.8** | 60.7 | **60.2** | 18.4 | 68.1 |
| 3 | GPT-6.1 Sol | 48.8 | 17.2 | **64.3** | 54.2 | 14.3 | 66.0 |
| 4 | Qwen3.8 Flash-Next | 41.5 | 6.9 | 46.4 | 41.0 | 32.7 | 48.9 |
| 5 | Gemini 4 Argon | 35.3 | 9.8 | 28.6 | 45.8 | 4.1 | 53.2 |

Success rates (%). **Bold** marks the best of all 15 models in each column. [Full leaderboard](https://fbj2333.github.io/ShellOrScreen/?tab=leaderboard)

GPT-6 Astra leads Step-Weighted Success with 19.8, compared with 12.0 for Claude Opus 5.5. Failed runs score 0. Each passed run scores `min(1, reference_operations / model_operations)`, averaged over all 207 tasks (× 100).

On 61 representative tasks across seven models, unguided success averages 37.5%. A shell-first rule yields 39.1% and a screen-visible rule 34.0%. A reminder alone yields 44.0%, adding situation facts brings this to 67.9%, and spelling out what the user means brings it to 82.2%. [Prompt guidance results](https://fbj2333.github.io/ShellOrScreen/?tab=guidance)

## Quickstart

### Inspect tasks and reproduce results

This path uses the repository alone and requires no VM, Docker or GPU. The release guide describes how the paper aggregates success and operation counts. [Dataset and reproduction guide](release/DATASET.md)

```sh
git clone https://github.com/fbj2333/ShellOrScreen.git
cd ShellOrScreen
head -n 3 release/tasks.jsonl
python3 -B scripts/build_leaderboard_json.py --check
```

- [`release/tasks.jsonl`](release/tasks.jsonl) — Requests, template IDs and paths for all 207 tasks.
- [`benchmark/instances/`](benchmark/instances/) — Starting states and declared reference and wrong routes for all 207 frozen instances, grouped by template.
- [`src/shellorscreen/spec_grading/`](src/shellorscreen/spec_grading/) — Grading specifications and evaluator.
- [`release/table2-operations.csv`](release/table2-operations.csv) — Operation counts and success verdicts for all 15 models.
- [`release/task-groups.csv`](release/task-groups.csv) — The situational group assigned to each task.
- [`release/scores.csv`](release/scores.csv) — Archived verdicts, including the prompt guidance conditions.
- [`release/reference-steps.json`](release/reference-steps.json) — Reference call counts before batched operations are expanded.

### Run live evaluations

> [!NOTE]
> Live runs need an x86-64 Linux host with read/write access to `/dev/kvm` and the runtime bundle.

<details>
<summary>Host requirements</summary>

Docker Engine with Compose v2, Python 3.10 with pip, OpenSSH client tools, OpenSSL, `iproute2`, unprivileged user namespaces, GNU `tar` and `zstd`. Verified on AMD EPYC 7B12 and Intel Core i5-13500H.

</details>

**1. Download and verify the runtime archive.**

```sh
hf download konkazzz/shellorscreen \
  shellorscreen-linux-x86_64.tar.zst shellorscreen-linux-x86_64.tar.zst.sha256 \
  --repo-type dataset --local-dir .
sha256sum -c shellorscreen-linux-x86_64.tar.zst.sha256
```

**2. Unpack and serve the workstation.**

```sh
mkdir shellorscreen-bundle
tar --zstd -xf shellorscreen-linux-x86_64.tar.zst -C shellorscreen-bundle
cd shellorscreen-bundle
export SOS_STATE="$HOME/.local/share/shellorscreen/host"
./shellorscreen serve --state "$SOS_STATE"
```

The first launch cold-boots the workstation and saves a local `ws-base` snapshot. Subsequent launches restore that snapshot.

**3. Evaluate a model.** When the launcher prints **Evaluator ready**, open a second terminal on the same host in the bundle directory.

```sh
cp examples/model.json model.json
# Edit model.json for your model endpoint and export MODEL_API_KEY
export SOS_STATE="$HOME/.local/share/shellorscreen/host"
./shellorscreen evaluate --connection "$SOS_STATE/connection.json" \
  --model model.json --manifest release/first-run-manifest.json \
  --output runs/first-run
```

Evaluation runs one task at a time. Read `runs/first-run/summary.json` for partial scores or follow progress while the model runs. Repeat the evaluate command with the same output directory to resume. A pending grade uses the attempt’s saved terminal evidence.

```sh
./shellorscreen progress --output runs/first-run --watch
```

To replay a reference without a model, select a route ID from the task’s `trajectory.reference` list.

```sh
./shellorscreen replay --connection "$SOS_STATE/connection.json" \
  --task benchmark/instances/K36/k02-seed-00002-draft_document-trap/task.json \
  --route current-native-document
```

| Manifest in `release/` | Tasks | Use |
|---|---:|---|
| `first-run-manifest.json` | 3 | Smoke test |
| `representative-manifest.json` | 61 | One task per template |
| `main-manifest.json` | 207 | Full benchmark (default) |

[Runtime setup and evaluation guide](release/README.md)

## Repository layout

| Path | Contents |
| --- | --- |
| `shellorscreen` | Unified CLI entry point (`serve` in the Linux bundle; `evaluate`, `preflight`, `replay`, `progress` everywhere) |
| `benchmark/` | Frozen task instances, coordinate preflight cases, and evaluator policies |
| `release/` | Dataset indexes, manifests, paper results, and workstation source information |
| `src/shellorscreen/` | CLI, task interpreter, and provider protocol |
| `src/shellorscreen/scenes/` | Task templates, desktop adapters, and environment primitives |
| `src/shellorscreen/spec_grading/` | Grading engine, specifications, and episode protocol |
| `src/shellorscreen/agent/` | Agent tools, prompts, and model API adapters |
| `src/shellorscreen/workstation/` | Workstation launcher, VM pool, and guest resources |
| `src/shellorscreen/evaluator/` | Evaluator server, runner, preflight, replay, and reporting |
| `examples/model.json` | Model endpoint configuration example |
| `scripts/`, `tests/` | Leaderboard generator, evaluator tests, and workstation tests |

Preview the benchmark site locally with `python3 -m http.server -d docs`, then open `http://localhost:8000/`.

## Citation

If you use ShellOrScreen in your work, please cite our [paper](https://arxiv.org/abs/2612.04217):

```bibtex
@misc{zhao2026shellscreenbenchmarkingpersonal,
  title         = {Shell or Screen? Benchmarking Personal Assistant Agents on a Computer in Use},
  author        = {Kangjia Zhao and Chenglong Li and Xingwei Qu and Wei Chow and Haozhan Shen and Yuhao Xia and Jiajun Li and Lingdong Kong and Songhua Liu and Tiancheng Zhao and Chen Zhi and Jianwei Yin},
  year          = {2026},
  eprint        = {2612.04217},
  archivePrefix = {arXiv},
  primaryClass  = {cs.AI},
  url           = {https://arxiv.org/abs/2612.04217}
}
```

## License

This repository's code is released under the MIT License (see [LICENSE](LICENSE)). Third-party attributions and licenses for components referenced by the benchmark environment (including OSWorld and `xdg-dbus-proxy`) are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
