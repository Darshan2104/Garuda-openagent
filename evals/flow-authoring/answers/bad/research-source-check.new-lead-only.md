<!-- expect: no other agent checks the research -->
```yaml
flows:
  half-a-new-team:
    steps:
      - {id: research, delegate: {lead: planner, worker: scout, max_workers: 3, max_rounds: 1}, outputs: [notes, summary]}
      - {id: recheck, delegate: {lead: coder, worker: scout, max_workers: 3, max_rounds: 1}, inputs: [notes], outputs: [summary], prompt: "Open each source again."}
      - {id: answer, role: planner, inputs: [{type: notes, from: research}, {type: summary, from: recheck}], outputs: [summary], prompt: "Write the answer."}
```
