<!-- expect: files were changed by answer -->
```yaml
flows:
  writes-files:
    steps:
      - {id: research, delegate: {lead: scout, worker: scout, max_workers: 3, max_rounds: 1}, outputs: [notes, summary]}
      - {id: check, role: reviewer, inputs: [notes, summary], outputs: [findings], prompt: "Check the claims."}
      - {id: answer, role: coder, inputs: [notes, findings], outputs: [summary], prompt: "Write the answer. Change no files."}
```
