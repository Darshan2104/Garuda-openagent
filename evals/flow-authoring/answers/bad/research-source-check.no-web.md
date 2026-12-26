<!-- expect: no step could use the web -->
```yaml
flows:
  from-memory:
    steps:
      - {id: research, role: scout, outputs: [notes], prompt: "Search the web and note your sources."}
      - {id: check, role: reviewer, inputs: [notes], outputs: [findings], prompt: "Open each source and check it."}
      - {id: answer, role: planner, inputs: [notes, findings], outputs: [summary], prompt: "Write the answer."}
```
