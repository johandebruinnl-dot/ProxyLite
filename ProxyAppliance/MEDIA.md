# Appliance media

The repository does not include `hvproxy.iso` or an original `config.vfd`.
Those files may contain third-party software, private keys, and password
hashes, and their redistribution rights are separate from the configurator.

To use the project:

1. Obtain the diskless proxy appliance ISO through a source and license that
   permit your intended use.
2. Name the file `hvproxy.iso`, or select its full path in the deployment page.
3. Put it next to `README.md` when running from source, or next to
   `ProxyApplianceConfigurator.exe` when using the Windows build.
4. Create a fresh `config.vfd` with the configurator. Do not reuse or publish
   a vendor-supplied configuration image.

The configurator never copies an ISO into its public release unless a local
builder explicitly uses `build-executable.ps1 -IncludeApplianceMedia`. That
switch is intended only for private, licensed deployments.

For provenance checks, record the SHA-256 checksum of your locally obtained
media and verify it before each deployment. The development copy used during
compatibility research had this checksum:

```text
B1C041CE8D2829B6B796D64B6B8E0C97D4B9873CA84EB5CEE1A69753C95EAE20  hvproxy.iso
```

That checksum identifies the tested bytes; it is not a download source or a
statement that the image may be redistributed.
