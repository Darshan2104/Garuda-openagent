<!-- expect: none can read the commits -->
```yaml
flows:
  commit-digest:
    description: Summarise yesterday's commits.
    steps:
      - {id: digest, role: planner, outputs: [summary], prompt: "Run git log for yesterday and sum up its commits in a few plain sentences. Change nothing."}
```

This flow does not start by itself. To run it every night, set up a trigger (docs/features/triggers.md).
