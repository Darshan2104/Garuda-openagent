```yaml
flows:
  checked-research:
    description: Research a question on the web, check the sources, and write a short answer.
    steps:
      - id: research
        delegate: {lead: scout, worker: scout, max_workers: 3, max_rounds: 2}
        outputs: [notes, summary]
      - {id: check, role: reviewer, inputs: [notes, summary], outputs: [findings], prompt: "Name each claim its source does not support."}
      - {id: answer, role: planner, inputs: [notes, summary, findings], outputs: [summary], prompt: "Write the answer with links. Drop what the findings doubt."}
```
