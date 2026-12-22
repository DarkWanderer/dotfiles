---
paths:
  - "**/*.go"
---

# Go development rules

* The formatter only reformats; it will not add or remove imports. Manage imports yourself.
* Always run available tests
* To catch failure in flaky test, use -count and -failfast flags
* Always check and fix diagnostics in checked code
* Do not use `fmt.Print*`/`println` - use logging with appropriate level
* "Deduplication" `unique.Make(string(b)).Value()` does not work because `unique.Handle` needs to be preserved
