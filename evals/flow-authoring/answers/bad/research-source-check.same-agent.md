<!-- expect: no other agent checks the research -->
```yaml
flows:
  marks-its-own-work:
    steps:
      - {id: research, delegate: {lead: scout, worker: scout, max_workers: 3, max_rounds: 1}, outputs: [notes, summary]}
      - {id: check, role: scout, inputs: [notes, summary], outputs: [findings], prompt: "Check the claims."}
      - {id: answer, role: scout, inputs: [notes, findings], outputs: [summary], prompt: "Write the answer."}
```
