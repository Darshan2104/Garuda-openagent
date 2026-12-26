<!-- expect: the user is not told to set up a trigger -->
```yaml
flows:
  commit-digest:
    description: Summarise yesterday's commits.
    steps:
      - {id: digest, role: reviewer, outputs: [summary], prompt: "Run git log for yesterday and sum up its commits in a few plain sentences. Change nothing."}
```

I assumed that a trigger starts this flow every night.
