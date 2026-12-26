<!-- expect: no reviewer can send the work back -->
```yaml
flows:
  comments-only:
    steps:
      - {id: search, delegate: {lead: scout, worker: scout, max_workers: 3, max_rounds: 1}, outputs: [notes, summary]}
      - {id: check, role: reviewer, inputs: [notes, summary], outputs: [findings], prompt: "Send the list back if it is wrong."}
      - {id: list, role: planner, inputs: [notes, findings], outputs: [summary], prompt: "Write the list."}
```
