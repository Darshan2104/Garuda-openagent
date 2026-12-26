```yaml
flows:
  newsletter:
    description: Draft a newsletter from notes and wait for your approval.
    steps:
      - {id: draft, role: planner, outputs: [notes], prompt: "Write a newsletter draft from the task's notes."}
      - {id: approve, signoff: {artifact: notes, max_rounds: 2}}
      - {id: final, role: planner, inputs: [notes], outputs: [summary], prompt: "Give the approved text as the final version."}
```
