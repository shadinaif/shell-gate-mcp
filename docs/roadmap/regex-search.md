# Regular expressions in `search_output`

**The idea:** let `search_output` take a regular expression as well as plain text, for searches such as "a line starting with `E:` or `W:`".

**Why it waits:** a regular expression from the agent runs on the gate machine, and Python's `re` has no time limit, so a pattern such as `(a+)+$` over a long line can keep the layer busy for minutes. Plain text is enough for the first release.

**A design already discussed:** run the search in a separate process with a time limit, the way a validator runs, and refuse the search with that reason when the limit is reached. A regular expression engine without backtracking, such as RE2, which the layer already uses for the patterns in commands' schemas, is another way to make every search finish in time.
