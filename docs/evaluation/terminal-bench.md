# Terminal-Bench via Harbor

See how Garuda scores on Terminal-Bench with a plan → build → review flow, and run the benchmark yourself.

[Terminal-Bench](https://www.tbench.ai/) tasks ask an agent to finish a real
job in a Linux container; a hidden grader then runs its own tests. Garuda runs
these tasks through [Harbor](https://github.com/laude-institute/harbor). This
page reports Garuda's results with its own plan → build → review flow, then
shows how to run the benchmark yourself.

## Results: plan → build → review on a Claude subscription

Each task ran as a Garuda flow on Claude Code with a subscription login (no
API key): **Opus 5.5** planned and reviewed, **Sonnet 5.5** wrote the code.
A Harbor agent outside this repository started `garuda flow run` for each task
and handed the container back to Harbor's grader.

| Dataset | Graded | Passed | Pass rate | Not graded |
|---|---:|---:|---:|---|
| Terminal-Bench 2.1 | 76 of 81 run | 72 | **94.7%** | 5 hit the grader's timeout on a slow CPU; 8 not run (need more RAM or CPUs) |
| terminal-bench@5 | 57 of 66 | 28 | **49.1%** (42.4% over all 66) | 9 not run: 3 need a GPU, 6 need 16 GB RAM or more |

**Terminal-Bench 2.1.** 81 tasks were run at about $66 of reported usage
cost. The only genuine agent failures were `dna-insert` and
`protein-assembly`, both on runs where Claude fell back to Opus 5 under a
safeguard (6 trials ran on that fallback; `vulnerable-secret` was one of them
and passed). Five tasks are ungraded because the grader hit its
timeout on the test machine's slow CPU. Two QEMU tasks count as failures among
the 76 graded: their grader's package is gone from its mirror. Three tasks whose grading failed on the network were
re-run and passed.

**terminal-bench@5.** 28 of 57 graded tasks passed. Counting the 9 tasks
that were not run as failures, the rate over the full set is 28 of 66
(42.4%). The runs were split across two machines:

| Where | Passed |
|---|---:|
| dev1, Linux container with 5 GB RAM and 4 CPUs | 16 of 31 |
| Mac, Colima VM with 8 CPUs and 11 GB RAM (x86 through Rosetta) | 11 of 24 |
| Re-grades | 1 of 2 |

!!! note "What the runs taught us"
    The main weakness was the reviewer: it approved work that the hidden tests
    then rejected. It approved 28 of the 29 failed terminal-bench@5 tasks,
    including 12 of the 13 failures on the Mac. A review
    is a second opinion, not verification, which is why Garuda keeps the two
    apart ([Acceptance checks](../harness/budgets-and-checks.md#acceptance-checks)).

## Run it yourself (native loop)

The adapter in this repository, `garuda.eval.harbor_adapter:GarudaHarborAgent`,
runs Garuda's **native harness** with a provider API key, not a flow:

```bash
pip install -e ".[eval]"
export OPENROUTER_API_KEY=...
harbor run -d terminal-bench@2.0 \
  --agent garuda.eval.harbor_adapter:GarudaHarborAgent \
  --model openrouter/deepseek/deepseek-v4-flash-0731 \
  --n-concurrent 4
```

Or use the bundled configuration:

```bash
harbor run -c garuda/eval/benchmarks/terminal_bench/job.yaml
```

Each trial writes `agent/trajectory.json` (ATIF-v1.7) and `agent/events.jsonl`.
Common agent kwargs are `agent_profile`, `max_turns` and `permission_mode`.
The bundled job uses the `harbor` profile with `yolo` permissions, which is
safe only because each trial runs in a disposable container.

For a model-agnostic, Docker-free pre-flight, use the ablation runner
described in [Evaluation](index.md). It grades workspace output independently
of the agent's self-report.

## Next steps

<div class="grid cards" markdown>

-   :material-chart-box-outline: **Evaluation**

    ---

    Trajectories, ablations and offline evidence.

    [:octicons-arrow-right-24: Evaluation](index.md)

-   :material-rocket-launch: **Your first flow**

    ---

    The plan → build → review flow used for these results.

    [:octicons-arrow-right-24: Start](../workflows/first-flow.md)

-   :material-table: **SpreadsheetBench**

    ---

    Spreadsheet tasks through the same Harbor agent.

    [:octicons-arrow-right-24: SpreadsheetBench](spreadsheet-bench.md)

-   :material-file-document-outline: **PDF and OfficeQA**

    ---

    Document reading and structured extraction.

    [:octicons-arrow-right-24: PDF and OfficeQA](pdf-officeqa.md)

</div>
