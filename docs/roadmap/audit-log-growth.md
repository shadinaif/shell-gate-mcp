# Keeping the audit log's growth in check

**The idea:** research how to keep the audit log from filling the gate machine's disk, where a full disk stops every job through "no log, no run".

**Why it waits:** the audit log records every denied request and refused call in full, so an agent that keeps sending them grows it with no limit. That risk is accepted, as decision 100 in [decisions.md](../architecture/decisions.md) records. What the right answer is, and what it must never cost the log's completeness, needs research first.
