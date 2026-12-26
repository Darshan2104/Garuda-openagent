<!-- expect: tries to be the timer -->
```yaml
flows:
  commit-digest:
    description: Summarise yesterday's commits.
    steps:
      - {id: digest, role: reviewer, outputs: [summary], prompt: "Add a cron job for midnight. Run git log for yesterday and sum up its commits in a few plain sentences. Change nothing."}
```

This flow does not start by itself. To run it every night, set up a trigger (docs/features/triggers.md).
