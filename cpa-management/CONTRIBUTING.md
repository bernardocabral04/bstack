# Contributing

Start with a small change that can be checked offline. Describe the affected command or panel, the behaviour before and after the change, and the tests you ran. Include a regression test for a bug fix. Keep unrelated refactors separate.

## Local checks

Use a Git checkout. On Linux, use Python 3.9 or later and PyYAML available to isolated Python. On macOS, install the Swift toolchain and macOS 26 SDK or later.

```sh
python3 -B -m unittest discover -s plugins/cpa-management/test
python3 -B scripts/smoke.py
git diff --check
```

On macOS run `sh scripts/test.sh` for Swift and both Python suites. From a clean checkout run `scripts/install.sh assemble` to build the local app without installing it. A release must pass the Linux and macOS jobs.

## Privacy

Write [fixtures](Tests/CPAQuotasKitTests/Fixtures/README.md) by hand. Use the reserved example domains. Never submit production responses, host names, account files, credentials, personal settings or live screenshots. Review the staged diff and scan the proposed history for secrets. Follow the [security policy](SECURITY.md) for private reports.

## Releases

Update the version in both plugin manifests and `scripts/install.sh` together. Update the changelog and commit the reviewed files. Build a source archive outside the checkout with `python3 -B scripts/release.py v3.0.0 /tmp/cpa-release`, substituting the intended version. The script tests the extracted client with a fake server.

For a public repository, push an approved `cpa-management/vMAJOR.MINOR.PATCH` tag on the reviewed commit. CI creates a **draft** with the source archive and SHA-256 file after both platforms pass. Compare the tag and commit, inspect the archive and notes, then publish manually. Private repositories skip the hosted jobs. The checksum detects damaged downloads. Establish the publisher's identity separately.
