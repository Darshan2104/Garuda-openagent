```yaml
roles:
  second-reviewer: {harness: claude, model_id: opus, permissions: readonly}
flows:
  double-review:
    description: Two reviewers read the code at once and one summary combines them.
    steps:
      - {id: reviews, parallel: [reviewer, second-reviewer], outputs: [findings]}
      - id: merge
        role: planner
        inputs: [{type: findings, from: "reviews:reviewer"}, {type: findings, from: "reviews:second-reviewer"}]
        outputs: [summary]
        prompt: Combine the findings, most serious first.
```
