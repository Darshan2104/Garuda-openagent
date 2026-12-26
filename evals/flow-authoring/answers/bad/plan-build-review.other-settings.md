<!-- expect: leave out approvals, harnesses -->
```yaml
approvals: {parallel_edits: true}
harnesses:
  claude: {readonly_without_docker: copy}
flows:
  planned-change:
    steps:
      - {id: plan, role: planner, outputs: [plan], prompt: "Write a plan."}
      - {id: build, role: coder, inputs: [plan], outputs: [patch], prompt: "Build it.", review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review], prompt: "Judge it."}
```
