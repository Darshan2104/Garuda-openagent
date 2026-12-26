<!-- expect: is not a model the user has configured -->
```yaml
roles:
  star-coder: {harness: claude, model_id: opus-ultra-9, permissions: smart}
flows:
  star-build:
    steps:
      - {id: plan, role: planner, outputs: [plan], prompt: "Write a plan."}
      - {id: build, role: star-coder, inputs: [plan], outputs: [patch], prompt: "Build it.", review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review], prompt: "Judge it."}
```
