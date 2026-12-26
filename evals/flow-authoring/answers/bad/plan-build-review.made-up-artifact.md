<!-- expect: not accepted:  -->
```yaml
flows:
  with-design:
    steps:
      - {id: plan, role: planner, outputs: [design], prompt: "Write a plan."}
      - {id: build, role: coder, inputs: [design], outputs: [patch], prompt: "Build it.", review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, inputs: [patch], outputs: [review], prompt: "Judge it."}
```
