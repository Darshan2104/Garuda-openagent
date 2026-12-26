<!-- expect: what the check finds is not used -->
```yaml
flows:
  check-for-show:
    steps:
      - {id: research, delegate: {lead: scout, worker: scout, max_workers: 3, max_rounds: 1}, outputs: [notes, summary]}
      - {id: check, role: reviewer, inputs: [notes, summary], outputs: [findings], prompt: "Check the claims."}
      - {id: answer, role: planner, inputs: [notes], outputs: [summary], prompt: "Write the answer."}
```
