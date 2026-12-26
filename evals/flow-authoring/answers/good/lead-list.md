```yaml
flows:
  lead-list:
    description: Find possible customers on the web and have the list checked.
    steps:
      - id: search
        delegate: {lead: scout, worker: scout, max_workers: 3, max_rounds: 2}
        outputs: [notes, summary]
      - id: list
        role: planner
        inputs: [notes]
        outputs: [summary]
        prompt: Write the list from the notes, each lead with its source link.
        review: {by: reviewer, max_rounds: 2}
      - {id: check, role: reviewer, inputs: [notes, summary], outputs: [review], prompt: "Send it back if a lead has no source or does not fit."}
```
