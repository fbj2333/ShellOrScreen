# ShellOrScreen

ShellOrScreen evaluates a desktop assistant on 207 tasks. Each run starts from a prepared workstation. The evaluator opens the documents, signs in the fictional accounts and loads the messages for that task. It scores the resulting work and saves the trajectory.

## Run three tasks

Use an x86-64 Linux machine with read/write access to /dev/kvm. The launcher uses KVM host CPU passthrough. We tested the package on AMD EPYC 7B12 and Intel Core i5-13500H hosts with Linux KVM.

The archive includes the workstation disk, QEMU and its firmware, the application images and the Python wheels. The desktop uses four virtual CPUs and 4 GiB of RAM. The host needs Docker Engine with Compose v2, Python 3.10 with pip, OpenSSH client tools, OpenSSL, iproute2, unprivileged Linux user namespaces and GNU tar with zstd. Allow additional memory for the services and free disk space for the archive, its extracted files, Docker images and the writable desktop and databases.

Download `shellorscreen-linux-x86_64.tar.zst` and its `.sha256` from the Hugging Face dataset (`https://huggingface.co/datasets/konkazzz/shellorscreen`), verify the checksum (`sha256sum -c shellorscreen-linux-x86_64.tar.zst.sha256`), and extract the archive into an empty directory. Keep it in place while using the evaluator.

```sh
mkdir shellorscreen-bundle
tar --zstd -xf shellorscreen-linux-x86_64.tar.zst -C shellorscreen-bundle
cd shellorscreen-bundle
export SOS_STATE="$HOME/.local/share/shellorscreen/host"
./shellorscreen serve --state "$SOS_STATE"
```

Leave that terminal running. The first start loads the included images, restores the saved application databases and cold-boots a private overlay of the workstation disk. Allow roughly 2–3 minutes for local snapshot initialization after the services start. The launcher checks the display and command sandbox, waits for the signed-in Gitea dashboard to stay clear of startup popups for 60 seconds, and saves a local QEMU snapshot named `ws-base`. Follow initialization in `$SOS_STATE/desktop.log`. The first-boot receipt is saved in `$SOS_STATE/desktop/ws-base.receipt.json`. Later starts restore that snapshot. Changes to the CPU profile, kernel, bundled QEMU or backing images trigger a fresh initialization, as does an interrupted first save. When the evaluator prints **Evaluator ready**, open another terminal on the same host in the extracted directory. Copy the model example and set its model ID, API type and base URL to those supplied by your provider. The endpoint must accept screenshots and native tool calls. Supported APIs are Responses, Chat Completions, Messages and Interactions.

```sh
cp examples/model.json model.json
# Edit model.json for your provider. Supply MODEL_API_KEY in this terminal.
export SOS_STATE="$HOME/.local/share/shellorscreen/host"
./shellorscreen evaluate --connection "$SOS_STATE/connection.json" \
  --model model.json --manifest release/first-run-manifest.json \
  --output runs/first-run
```

The three tasks ask the assistant to attach an open document to a draft, check a refund in the user's mailbox, and list items from a move-out inventory. The last task gets its own WooCommerce store and database. The evaluator releases those containers once it has captured the terminal evidence.

The evaluator runs the manifest in order. The server and model runner share each attempt’s directory under `runs/first-run/runs/`. It holds the model trajectory, recording, setup, and terminal evidence. `summary.json` gives the current counts and `report.md` links to the grader results. A valid run that misses a task condition scores zero.

```sh
./shellorscreen progress --output runs/first-run --watch
```

Repeat the evaluate command to resume. Completed runs are skipped. Pending grades are retried from saved evidence before any fresh attempt for that task. A permanent workstation or model API error stops the manifest with a nonzero exit. After fixing the error, reuse the same output directory to continue. Use a separate directory for each model.

To run a declared reference, choose an ID from the task’s `trajectory.reference` list. Replay prepares a fresh leased workstation, executes the reference and grades its terminal state. The command prints the directory containing its recording, steps and result. You can select a new directory with `--output`.

```sh
./shellorscreen replay --connection "$SOS_STATE/connection.json" \
  --task benchmark/instances/K36/k02-seed-00002-draft_document-trap/task.json \
  --route current-native-document
```

Press Ctrl-C in the `serve` terminal to stop the workstation and evaluator. The application containers continue running under Docker Compose.

## Dataset

Use `release/main-manifest.json` with the same command for all 207 tasks. `release/representative-manifest.json` selects one task per template (61 tasks) for unguided (`free`) runs; the five prompt-guidance conditions (`claude_rule`, `mypcbench_rule`, `L1`, `L2`, `L3`) in `release/scores.csv` are archived study results.

| File | Contents |
| --- | --- |
| `release/tasks.jsonl` | Instance IDs, template IDs and user requests |
| `benchmark/instances/` | Task parameters, setup, timed events, fixture files and reference routes (207 tasks total) |
| `src/shellorscreen/spec_grading/` | Success conditions and grading policy |

For a model connection check on its own, run `./shellorscreen preflight --model model.json --output runs/model-check`. The result records the action returned by the model and its screenshot coordinate system.
