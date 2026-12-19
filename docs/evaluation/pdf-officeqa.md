# PDF and OfficeQA evaluation

Run document-reading benchmarks against Garuda's native harness through Harbor.

PDF and OfficeQA targets are eval-only Harbor adapters. They exercise document reading and structured extraction in a task-provided environment.

## Before you start

Install the evaluation extras and set a provider API key, as for
[Terminal-Bench](terminal-bench.md#run-it-yourself-native-loop).

## Run it

```bash
harbor run -d officeqa@1.0 \
  --agent garuda.eval.harbor_adapter:GarudaHarborAgent \
  --model openrouter/deepseek/deepseek-v4-flash-0731
harbor run -c garuda/eval/benchmarks/pdf/job.yaml
```

Use a vision-capable model or task artifacts with extracted text when PDFs are not plain text. Enable `image_read` in a custom profile when a task exposes screenshots.

## Next steps

<div class="grid cards" markdown>

-   :material-table: **SpreadsheetBench**

    ---

    Spreadsheet tasks through the same Harbor agent.

    [:octicons-arrow-right-24: SpreadsheetBench](spreadsheet-bench.md)

-   :material-file-pdf-box: **Read PDFs and spreadsheets**

    ---

    Use the same document tools in an ordinary run.

    [:octicons-arrow-right-24: Tutorial](../use-cases/explore.md#read-pdfs-and-spreadsheets)

-   :material-chart-box-outline: **Evaluation**

    ---

    Trajectories, ablations and offline evidence.

    [:octicons-arrow-right-24: Evaluation](index.md)

</div>
