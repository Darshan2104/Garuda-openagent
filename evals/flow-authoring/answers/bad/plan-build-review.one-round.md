<!-- expect: sent back 1 times, not 2 -->
```yaml
flows:
  one-more-try:
    steps:
      - {id: plan, role: planner, outputs: [plan], prompt: "Write a plan."}
      - {id: build, role: coder, inputs: [plan], outputs: [patch], prompt: "Build it.", review: {by: reviewer, max_rounds: 1}}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review], prompt: "Judge it."}
```
