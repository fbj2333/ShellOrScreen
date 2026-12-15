# ShellOrScreen tasks and paper results

ShellOrScreen evaluates personal assistants on a computer in use. This archive contains the 207 scored tasks and the results reported in the [paper](https://arxiv.org/abs/2612.04217). You can inspect the tasks and reproduce Table 2 with a CSV reader. To run a model on the tasks, use the Linux workstation package with the same task IDs.

## Read a task

Start with `release/tasks.jsonl`. Each line gives the user's request, the instance ID, the template ID, and the path to its task definition. Each directory under `benchmark/instances/<template>/<instance>/` contains the task's starting state and its declared reference and wrong routes. The grading specifications are under `src/shellorscreen/spec_grading/`. The main manifest lists all 207 tasks. The representative manifest selects one instance from each of the 61 templates for the prompt comparisons.

## Reproduce Table 2

`release/table2-operations.csv` has one row per model and task. The 15 models each ran all 207 tasks. For each model, average the binary `success` column and multiply by 100 to get its overall success rate. Join the rows to `release/task-groups.csv` on `instance_id` and compute the same percentage within each group for the four group columns.

For step-weighted success, give failed runs zero and score each passed run as `min(1, reference_operations / model_operations)`. Average over all 207 tasks and multiply by 100. These columns count the operations inside batched calls as described in Supplementary Section B.1.

## Inspect the prompt comparisons

`release/scores.csv` contains the archived verdicts for the main experiment, the two additional reasoning configurations, and the prompt interventions. The five intervention conditions are `claude_rule`, `mypcbench_rule`, `L1` (reminder), `L2` (reminder and facts), and `L3` (reminder, facts, and the user's meaning). To recover the unguided baseline, select the main runs with the same instance IDs and model settings. Each intervention condition evaluates seven models across the 61 representative tasks (427 rows per condition); GPT-6.1 Sol uses medium reasoning effort.

`steps` in `scores.csv` and `steps` in `release/reference-steps.json` count calls before expansion. Use `table2-operations.csv` for the paper's step-weighted metric.
