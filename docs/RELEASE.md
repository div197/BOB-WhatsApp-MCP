# Release & Publication Runbook (`v0.1.0`)

This guide documents every verification, packaging, attribution, and publication step for cutting a reproducible public release of **BOB WhatsApp MCP** (`div197/BOB-WhatsApp-MCP`).

---

## 1. Pre-Release Integrity Checklist

1. Confirm working tree and remote sync are clean (`git status -s` empty, up to date with `origin/main`).
2. Confirm [VERSION](VERSION) (`0.1.0`), [pyproject.toml](pyproject.toml), [server.json](server.json), [CHANGELOG.md](CHANGELOG.md), and [CITATION.cff](CITATION.cff) share the exact target release version.
3. Run the full offline synthetic & cross-platform verification gate:
   ```sh
   (cd bridge && gofmt -l . && CGO_ENABLED=0 GOOS=darwin go vet ./... && CGO_ENABLED=0 GOOS=linux go vet ./... && CGO_ENABLED=0 GOOS=windows go vet ./... && CGO_ENABLED=0 go test -count=1 ./...)
   uv run python scripts/verify-all.py
   ```
4. Confirm zero private state/data exists anywhere in git history:
   ```sh
   git rev-list --all --objects | awk '{print $2}' | sort -u | rg '\.(db|sqlite|token|key|bobenc|gpg|ogg|opus|jpg|pdf)$|runtime\.json|profile\.json'
   ```

---

## 2. Build Cross-OS Wheels, Standalone Binaries & Source Tarball

Run the offline packager to build and cryptographically verify all 6 target platforms (`darwin/{amd64,arm64}`, `linux/{amd64,arm64}`, `windows/{amd64,arm64}`), pure binary-free `.tar.gz` sdist, `CHECKSUMS.txt`, and `RELEASE_SUMMARY.json`:

```sh
uv run python scripts/release-local.py --out dist/release
```

After generation:
- Inspect `dist/release/CHECKSUMS.txt` and `dist/release/RELEASE_SUMMARY.json`.
- Update `InstallerUrl` and `InstallerSha256` inside [packaging/winget/div197.BOBWhatsAppMCP.yaml](../packaging/winget/div197.BOBWhatsAppMCP.yaml) and release tag/URL in [packaging/homebrew/bob-whatsapp-mcp.rb](../packaging/homebrew/bob-whatsapp-mcp.rb).

---

## 3. Publish Public Repository & GitHub Release

1. Ensure repository visibility is set appropriately (`gh repo edit div197/BOB-WhatsApp-MCP --visibility public`).
2. Tag and push the release commit:
   ```sh
   git tag -a v0.1.0 -m "BOB WhatsApp MCP v0.1.0 — Universal Cross-Platform Release"
   git push origin v0.1.0
   ```
3. Upload all wheels, binaries, sdist, and `CHECKSUMS.txt` cleanly:
   ```sh
   gh release create v0.1.0 dist/release/*.whl dist/release/*.tar.gz dist/release/CHECKSUMS.txt dist/release/RELEASE_SUMMARY.json dist/release/binaries/* \
     --title "v0.1.0 — BOB WhatsApp MCP Universal Foundation" \
     --notes-file CHANGELOG.md
   ```
   Once attached, both [install.sh](../scripts/install.sh) and [install.ps1](../scripts/install.ps1) automatically resolve and SHA-256 verify the matching OS/architecture wheel from `v0.1.0` even on machines without Go installed.
4. Optional distribution channels:
   - **PyPI:** `uv publish dist/release/*.whl dist/release/*.tar.gz`
   - **OCI / Docker:** `docker buildx build --platform linux/amd64,linux/arm64 -t ghcr.io/div197/bob-whatsapp-mcp:0.1.0 -t ghcr.io/div197/bob-whatsapp-mcp:latest --push .`
   - **MCP Registry:** publish [server.json](../server.json) after PyPI/OCI publication.
