# Contributing

Contributions to the configurator, deployment adapters, tests, and
documentation are welcome.

1. Do not add appliance ISOs, original VFDs, credentials, private keys, VM
   state, or generated deployment bundles.
2. Run `python -m unittest discover -s ProxyAppliance/tests -v` from the
   repository root.
3. Run `node --check ProxyAppliance/configurator/static/app.js` when changing
   the browser application.
4. Keep the core configurator dependency-free. Build-only tools belong in the
   isolated build script or CI workflow.
5. Document and test platform-specific deployment changes. Live hypervisor
   tests should use disposable lab networks, never production switches.

By contributing, you agree that your contribution is licensed under the MIT
license in this repository. Third-party media remains under its own license.
