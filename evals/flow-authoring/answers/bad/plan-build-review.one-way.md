<!-- expect: no reviewer can send the work back -->
```yaml
flows:
  build-and-look:
    steps:
      - {id: plan, role: planner, outputs: [plan], prompt: "Write a plan."}
      - {id: build, role: coder, inputs: [plan], outputs: [patch], prompt: "Build it."}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review], prompt: "Send it back to build if it is not good enough, twice at most."}
```
