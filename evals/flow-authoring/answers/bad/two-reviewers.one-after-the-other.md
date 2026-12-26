<!-- expect: do not work at the same time -->
```yaml
flows:
  in-turn:
    steps:
      - {id: first, role: reviewer, outputs: [findings], prompt: "Review the code."}
      - {id: second, role: scout, outputs: [notes], prompt: "Review the code."}
      - {id: merge, role: planner, inputs: [findings, notes], outputs: [summary], prompt: "Make one list."}
```
