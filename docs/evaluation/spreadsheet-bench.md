# SpreadsheetBench

Run the SpreadsheetBench tasks against Garuda's native harness through Harbor.

SpreadsheetBench is an eval-only Harbor target; it does not add a core Garuda product feature.

## Before you start

Install the evaluation extras and set a provider API key, as for
[Terminal-Bench](terminal-bench.md#run-it-yourself-native-loop).

## Run it

```bash
harbor run -d spreadsheet-bench@1.0 \
  --agent garuda.eval.harbor_adapter:GarudaHarborAgent \
  --model openrouter/deepseek/deepseek-v4-flash-0731
harbor run -c garuda/eval/benchmarks/spreadsheet/job.yaml
```

The same Harbor agent is used as Terminal-Bench. Task images and office tooling must be supplied by the dataset/container, for example LibreOffice, Python, or openpyxl. Trials write ATIF trajectories under `agent/trajectory.json`.

## Next steps

<div class="grid cards" markdown>

-   :material-console: **Terminal-Bench**

    ---

    Results, and the same Harbor agent on terminal tasks.

    [:octicons-arrow-right-24: Terminal-Bench](terminal-bench.md)

-   :material-file-document-outline: **PDF and OfficeQA**

    ---

    Document reading and structured extraction.

    [:octicons-arrow-right-24: PDF and OfficeQA](pdf-officeqa.md)

-   :material-chart-box-outline: **Evaluation**

    ---

    Trajectories, ablations and offline evidence.

    [:octicons-arrow-right-24: Evaluation](index.md)

</div>
