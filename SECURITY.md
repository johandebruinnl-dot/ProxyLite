# Security policy

## Reporting a vulnerability

Please report security issues privately through the repository's GitHub
Security Advisory page. Do not open a public issue containing credentials,
private keys, production addresses, deployment logs, or configuration images.

## Security boundaries

- The configurator listens on `127.0.0.1` and is not designed to be exposed as
  a network service.
- Deployment credentials are read from the process environment or native
  command-line tools; they are not written into JSON profiles or bundles.
- Generated VFDs lock appliance accounts and omit the reusable SSH material
  found in the original configuration image.
- A pinhole maps an entire IP address. Apply upstream firewall policy before
  exposing it to an untrusted network.
- Treat vendor ISO/VFD files and all VM deployment artifacts as sensitive local
  files. They are intentionally excluded from Git.

Supported releases receive security fixes on the latest revision of the
default branch.
