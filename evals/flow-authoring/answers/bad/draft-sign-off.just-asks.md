<!-- expect: it did not wait for a yes -->
```yaml
flows:
  asks-in-the-prompt:
    steps:
      - {id: draft, role: planner, outputs: [notes], prompt: "Write the draft, show it to the user and wait for a yes."}
      - {id: final, role: planner, inputs: [notes], outputs: [summary], prompt: "Write the final version."}
```
