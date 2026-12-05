# Keeping job output in check

**The idea:** keep a job's output from filling a disk, on the gate machine or in a target's `job_dir`, by rotating or capping it in a way that still lets `read_output`, `search_output` and `wait_job` work, and notify a person when a job's output or a disk grows past a set point.

**Why it waits:** in the first release a job's output has no size limit and is bounded only by its `timeout_s`, as decision 54 in [decisions.md](../architecture/decisions.md) records. Rotating a job's output with a system tool such as `logrotate` breaks a running job and hides a finished one from the agent, so this needs a design of its own. Notifications may share their design with [alerts](alerts.md).
