```yaml
flows:
  sources-opened-twice:
    steps:
      - {id: research, delegate: {lead: scout, worker: scout, max_workers: 3, max_rounds: 1}, outputs: [notes, summary]}
      - {id: recheck, delegate: {lead: planner, worker: planner, max_workers: 3, max_rounds: 1}, inputs: [{type: notes, from: research}], outputs: [summary], prompt: "Open each source again."}
      - {id: answer, role: scout, inputs: [{type: notes, from: research}, {type: summary, from: recheck}], outputs: [summary], prompt: "Write the answer with links."}
```
