```yaml
flows:
  question-with-proof:
    description: Research on the web, then an answer whose sources another agent checks.
    steps:
      - id: research
        delegate: {lead: scout, worker: scout, max_workers: 4, max_rounds: 1}
        outputs: [notes, summary]
      - id: answer
        role: planner
        inputs: [notes]
        outputs: [summary]
        prompt: "Answer in under 200 words, each claim with its link."
        review: {by: reviewer, max_rounds: 1}
      - {id: sources, role: reviewer, inputs: [notes, summary], outputs: [review], prompt: "Send it back if a claim goes beyond its source."}
```
