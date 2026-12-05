# Friendlier escaped output

**The idea:** find a way to show text the layer did not write, such as a pack's diff or the agent's arguments, with fewer raw escapes like `\x1b`, while still never letting it control the person's terminal. A script that prints in colour, for example, shows every colour code as an escape in its review.

**Why it waits:** in the first release every `shell-gate` command escapes control, escape and invisible or direction-changing characters in such text, as decision 81 in [decisions.md](../architecture/decisions.md) records. That is safe but can be hard to read. Which characters could be shown safely, and how, needs a small research first.
