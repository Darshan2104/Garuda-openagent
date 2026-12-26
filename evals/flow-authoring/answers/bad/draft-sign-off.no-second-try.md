<!-- expect: not written again with the reason -->
```yaml
flows:
  one-chance:
    steps:
      - {id: draft, role: planner, outputs: [notes], prompt: "Write the draft."}
      - {id: approve, signoff: {artifact: notes, max_rounds: 0}}
      - {id: final, role: planner, inputs: [notes], outputs: [summary], prompt: "Write the final version."}
```
