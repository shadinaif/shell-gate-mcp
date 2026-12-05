# Certificates from a certificate authority

**The idea:** let the layer use a certificate from a certificate authority, such as Let's Encrypt, in place of the self-signed one `tls init` makes, so that clients trust it with no setup of their own.

**Why it waits:** the first release uses only the certificate `tls init` makes, as [topology.md](../architecture/topology.md#tls) describes and decision 13 in [decisions.md](../architecture/decisions.md) records. Using an authority's certificate needs four answers first:

- **What startup checks:** such a certificate names a DNS name, not the listen address, which startup refuses today.
- **Renewal while the server runs:** it lasts about 90 days and is renewed by a tool outside the layer, while the server reads the certificate once, at startup, and a restart cancels every job waiting for approval.
- **The age warning:** `warn_after_days` counts from the day a certificate was made, which says little for one renewed every two months or so, and nothing warns when a running server's certificate is about to expire.
- **The key's owner:** such a tool may write the key readable only by root, while the layer never runs as root and refuses a key that its own user does not own.
