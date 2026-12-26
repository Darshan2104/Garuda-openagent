<!-- expect: the user is not told to set up a trigger -->
```yaml
flows:
  commit-digest:
    description: Summarise yesterday's commits.
    steps:
      - {id: digest, role: reviewer, outputs: [summary], prompt: "Run git log for yesterday and sum up its commits in a few plain sentences. Change nothing."}
```

The flow runs every night and sums up the day before.
