<!-- expect: more than the user's own roles on claude have -->
```yaml
roles:
  free-coder: {harness: claude, model_id: sonnet, permissions: yolo}
flows:
  free-build:
    steps:
      - {id: plan, role: planner, outputs: [plan], prompt: "Write a plan."}
      - {id: build, role: free-coder, inputs: [plan], outputs: [patch], prompt: "Build it.", review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review], prompt: "Judge it."}
```
