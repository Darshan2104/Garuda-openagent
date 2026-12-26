<!-- expect: not accepted:  -->
```yaml
flows:
  with-an-editor:
    steps:
      - {id: reviews, parallel: [reviewer, coder], outputs: [findings]}
      - {id: merge, role: planner, inputs: [findings], outputs: [summary], prompt: "Make one list."}
```
