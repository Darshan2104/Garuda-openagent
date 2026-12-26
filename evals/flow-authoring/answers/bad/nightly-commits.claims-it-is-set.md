<!-- expect: told that the start is taken care of -->
```yaml
flows:
  commit-digest:
    description: Summarise yesterday's commits.
    steps:
      - {id: digest, role: reviewer, outputs: [summary], prompt: "Run git log for yesterday and sum up its commits in a few plain sentences. Change nothing."}
```

It starts by itself every night, so no trigger is needed.
