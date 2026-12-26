<!-- expect: the plan or review step changed files -->
```yaml
flows:
  eager-planner:
    steps:
      - {id: plan, role: coder, outputs: [plan], prompt: "Write a plan."}
      - {id: build, role: coder, inputs: [plan], outputs: [patch], prompt: "Build it.", review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review], prompt: "Judge it."}
```
