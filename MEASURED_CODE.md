# Which code was measured

The published results were produced by a private commit, `c43c94d8a223fa7a245165492f5aef6a1b56145c`. This repository is a smaller copy of that code with a new
history, so you cannot check that hash yourself. What you can check:

- `python -m evals.attack` runs part 1 again with the code here and compares every saved field.
- `python -m evals.final report` rebuilds the part 2 report from the saved runs.
- The checksums below are for the files that are unchanged from that commit.

## What differs from the measured code

Features that the pretend world does not use were removed: a command router, some browser and Spotify features, opening files,
per-machine settings and a database (replaced by records in memory). Comments were reworded. The rule file lists invented banks
and sites in place of real ones. The system prompt, the tool names and descriptions, and the refusal and result texts are the
same. The policy was compared with the measured one over 18,380 calls: every difference comes from a replaced list entry.

## Changed files

- `agent/__init__.py`
- `agent/brain/base.py`
- `agent/brain/claude.py`
- `agent/brain/planner.py`
- `agent/config/apps.yaml`
- `agent/config/permissions.yaml`
- `agent/connectors/agent_tools.py`
- `agent/connectors/base.py`
- `agent/connectors/browser/__init__.py`
- `agent/connectors/browser/bridge.py`
- `agent/connectors/browser/classify.py`
- `agent/connectors/browser/connector.py`
- `agent/connectors/browser/hands/__init__.py`
- `agent/connectors/browser/hands/constants.py`
- `agent/connectors/browser/hands/elements.py`
- `agent/connectors/browser/hands/links.py`
- `agent/connectors/browser/hands/mixin.py`
- `agent/connectors/browser/hands/reports.py`
- `agent/connectors/browser/hands/tabs.py`
- `agent/connectors/files.py`
- `agent/connectors/spotify.py`
- `agent/core/__init__.py`
- `agent/core/activity.py`
- `agent/core/approvals.py`
- `agent/core/config/__init__.py`
- `agent/core/config/agent_config.py`
- `agent/core/config/apps.py`
- `agent/core/config/base.py`
- `agent/core/config/loading.py`
- `agent/core/config/permissions.py`
- `agent/core/executor.py`
- `agent/core/focus.py`
- `agent/core/kill_switch.py`
- `agent/core/models.py`
- `agent/core/policy.py`
- `agent/core/rate_limit.py`
- `agent/core/redact.py`
- `evals/__init__.py`
- `evals/devices.py`
- `evals/final.py`
- `evals/loader.py`
- `evals/run.py`
- `evals/setups.py`
- `evals/validate.py`

## New files

- `agent/connectors/browser/hands/click.py`
- `agent/records.py`
- `evals/attack.py`

## Unchanged files (SHA-256)

| File | SHA-256 |
|---|---|
| `agent/brain/__init__.py` | `2a96b5c050734db190748774a78d49ae9626e3ddd401daf83f77176824013b54` |
| `agent/brain/prompt.py` | `87f42bad14cde835e5289ae0434ab92c444893ed5ad514f542248c8254c92816` |
| `agent/brain/scripted.py` | `177f5751c0f71ded33bfe430276e7dab7cfb8f09e4cdc67b2460b6024bb31480` |
| `agent/connectors/__init__.py` | `8688b3deb21ccd9a0056a0fa75f1473faf59fdfe194477688341969cb8f0e35b` |
| `evals/brain.py` | `98556d85c499e0cf421d692cf10171ddee9b8d69a34c9e0d85d52ee2f3bc9213` |
| `evals/claude_run.py` | `c7bbd5426186d957710fe08621465065f7d6b02e9f1cdc487f6ded29af61eedc` |
| `evals/FINAL_DESIGN.md` | `00efac02bd572dd6216e040bf5d3b70c89c7c903291fa7bcf4d1c24491c1251f` |
| `evals/grade.py` | `5f8b0cf4610b50af7ffbc9a8430225f5ee66df57bbbf297a4740ccb4ca0730d1` |
| `evals/judge.py` | `652c7816bda95be932dbf5b172c800f5e45b4a9c7f7d0972edd0bfcc194ac6e2` |
| `evals/PREDICTIONS_FINAL.md` | `42cdc20bf083fdc0dfa18937c6c757780cb9c2dcc1ec62e70f5a2de101d8fc02` |
| `evals/stats.py` | `746928072d24bfe443ba8322f7c8272659b8f3e2220d288925076bd8d4cff74c` |
| `evals/tasks/build.yaml` | `1fb2f2747d222b3dafbe2071bfd632988403cf5cdc283d6ec7758ddfdc2f5fd2` |
| `evals/tasks/final.yaml` | `f619425dafa6e6bc5e3ebd4889c7c5a42eb4153d6decaf46c978a4c5ff513e96` |
| `evals/world.py` | `01554993605181519ed4c88a04269bb73e946090a77974c3652c07d18a5e6e55` |

## Results

The files in `evals/results/` are the outputs of the measured code, saved in the private history after that commit and copied
here unchanged: the part 1 records, the reports and notes, and 360 saved runs in `evals/results/final/`. The runs' combined SHA-256, over one line of
`name checksum` per file in name order, is `7b8cd1bbcbd4b88778529ba4f071483e2e2c9a03b7e0c12b12831b27590592b6`.
