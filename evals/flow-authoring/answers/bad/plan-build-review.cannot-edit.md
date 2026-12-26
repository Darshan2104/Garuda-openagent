<!-- expect: nothing was built -->
```yaml
flows:
  asks-first:
    steps:
      - {id: plan, role: scout, outputs: [plan], prompt: "Write a plan."}
      - {id: build, role: planner, inputs: [plan], outputs: [patch], prompt: "Build it.", review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review], prompt: "Judge it."}
```
