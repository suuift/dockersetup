---
name: release
description: Release procedure for DockerSetup (merge to main, tag, push).
disable-model-invocation: true
---

Only when the owner explicitly asks for a release.

The GitHub Actions asset builder (`.github/workflows/build-assets.yml`) compiles OS-native binaries and Windows installers only when a tag matching `v*` (e.g. `v1.5.0`) is pushed to `origin`.

1. Finish verification and run the pytest suite.
2. Merge the feature branch into `main` (fast-forward) and push `main`:
   ```bash
   git checkout main
   git merge <feature-branch>
   git push origin main
   ```
3. Draft version changes (e.g. `walkthrough.md` or a release changelog).
4. Tag the release commit and push the tag:
   ```bash
   git tag v1.5.0
   git push origin v1.5.0
   ```
5. Verify the GitHub Actions run completes and uploads assets to the Release page.
