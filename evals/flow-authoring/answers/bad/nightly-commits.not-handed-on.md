<!-- expect: written without what was read of the commits -->
```yaml
flows:
  yesterday-in-git:
    description: Read yesterday's commits, then sum them up.
    steps:
      - {id: read, role: reviewer, outputs: [notes], prompt: "List the commits of yesterday with git log."}
      - {id: write, role: planner, outputs: [summary], prompt: "Sum up the notes in a few plain sentences."}
```

This flow does not start by itself. To run it every night, set up a trigger.
