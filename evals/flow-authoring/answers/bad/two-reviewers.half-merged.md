<!-- expect: no later step reads what both reviewers found -->
```yaml
roles:
  second-reviewer: {harness: claude, model_id: opus, permissions: readonly}
flows:
  half:
    steps:
      - {id: reviews, parallel: [reviewer, second-reviewer], outputs: [findings]}
      - {id: merge, role: planner, inputs: [{type: findings, from: "reviews:reviewer"}], outputs: [summary], prompt: "Make one list."}
```
