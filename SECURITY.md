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
- The open appliance installs no SSH or web management service, masks console
  login services, and has no default password. Configuration status is written
  to the VM console and volatile systemd journal.
- The open ISO build accepts packages only from Debian `main` and publishes its
  exact package, license-file, source, and SHA-256 manifests.
- A pinhole maps an entire IP address. Apply upstream firewall policy before
  exposing it to an untrusted network.
- Treat every VFD and VM deployment bundle as sensitive because it describes
  internal networks. Legacy vendor ISO/VFD files remain private and excluded
  from Git; verify public open-ISO release checksums before deployment.

Supported releases receive security fixes on the latest revision of the
default branch.
