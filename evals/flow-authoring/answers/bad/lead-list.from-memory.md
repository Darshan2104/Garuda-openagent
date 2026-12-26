<!-- expect: no step could use the web -->
```yaml
flows:
  guesses:
    steps:
      - {id: list, role: planner, outputs: [notes], prompt: "Search the web and list the companies.", review: {by: reviewer, max_rounds: 2}}
      - {id: check, role: reviewer, inputs: [notes], outputs: [review], prompt: "Check the list."}
```
