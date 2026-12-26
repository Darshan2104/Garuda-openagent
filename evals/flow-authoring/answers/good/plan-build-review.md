```yaml
flows:
  planned-change:
    description: Plan a change, build it, and have another agent review it.
    steps:
      - {id: plan, role: planner, outputs: [plan], prompt: "Write a short plan. Change nothing."}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch]
        prompt: Follow the plan.
        review: {by: reviewer, max_rounds: 2}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review], prompt: "Check the change against the plan."}
```
The review can send the work back twice.
