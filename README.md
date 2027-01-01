# SAD-DAB Payloads — Custom PS5 Payload Manager Source

Auto-updating custom repository for **[PS5 Payload Manager (`pldmgr`)](https://github.com/itsPLK/ps5-payload-manager)**, built with GitHub Actions and hosted on GitHub Pages.

## Add This Source in `pldmgr`

Paste this URL into **PS5 Payload Manager**:

```text
https://sad-dab.github.io/ps5-payload-source/payloads.json
```

1. Open the **Payload Manager** dashboard.
2. Go to **Settings** (gear icon) → **Manage Sources** *(enable **Multiple Payload Sources** if shown in your version)*.
3. Click **Add Source**, paste the URL above, and confirm.

Whenever any tracked repo publishes a new release (including **pre-releases**), GitHub Actions rebuilds `payloads.json` and `icons.json` automatically every **10 minutes** — and immediately whenever you edit `sources.json` or trigger the workflow manually.

## Included Starter Payloads

| Payload | Repo | Asset | Category |
| :--- | :--- | :--- | :--- |
| **yt2k** | `SAD-DAB/yt2k` | `ytm-stream.elf` | Media |
| **AnyPad PS5 (14.xx Unofficial)** | `SAD-DAB/AnyPad-PS5-14xx-unofficial` | `*.elf` | Utilities |
| **Tailscale (14.xx Unofficial)** | `SAD-DAB/ps5-tailscale-14.xx` | `tailscale-*.elf` | Networking |
| **ElKerninoStuff (kstuff-ng 14.xx)** | `Fenix46/kstuff-ng-14.xx` | `kstuff.elf` | System |
| **ElNino Autoloader (eymenhuda Fork)** | `eymenhuda/elnino-autoloader` | `eymenhuda-elninoautoloader.elf` | Exploits & Loaders |
| **kstuff-ng 14.xx (EchoStretch)** | `EchoStretch/kstuff-ng` | `kstuff-*14*.elf` | System |
| **FGNG (LSFG 4.0)** | `Swordpdf/ps5-fgng` | `ps5-fg-ng-*-lsfg4.elf` | Graphics |

## Manually Add a New Payload

Edit [`sources.json`](sources.json) directly on GitHub (pencil icon → **Commit changes**). The workflow runs automatically and publishes your updated catalog in ~30 seconds.

### Option 1: Track a GitHub Repo (Auto-Updates)

```json
{
  "id": "my-payload",
  "name": "My Payload",
  "repo": "owner/repo-name",
  "asset": "*.elf",
  "category": "Tools",
  "author": "owner",
  "description": "Short description shown in Payload Manager.",
  "icon_key": "my-payload",
  "icon": "https://raw.githubusercontent.com/owner/repo-name/main/icon.png",
  "include_prereleases": true
}
```

- `asset` supports exact filenames or globs (`*.elf`, `tailscale-*.elf`). If omitted, the first `.elf` (or `.bin`) asset is chosen automatically.
- `include_prereleases` defaults to `true` (via `default_include_prereleases`). Set it to `false` on any entry to track stable releases only.
- `tag` (optional) pins a specific release tag if you ever want to freeze an entry.
- `details_url` is populated automatically from the repo's README (`raw.githubusercontent.com`). Set `"details_url": null` to omit.
- `checksum` (SHA-256) is read from GitHub's release asset digest, sidecar `.sha256` / `SHA256SUMS.txt`, or computed automatically if neither exists.
- `icon` can be:
  - an `https://` URL to a PNG/JPEG/SVG,
  - a local repo path like `"icons/my-payload.svg"`, or
  - `{ "repo": "owner/repo", "path": "assets/icon.png" }`.
  All icons are automatically resized/compressed to fit `pldmgr`'s `12,288`-character data-URI limit.

### Option 2: Add a Direct `.elf`/`.bin` URL

```json
{
  "id": "direct-tool",
  "name": "Direct Tool",
  "url": "https://example.com/tool.elf",
  "filename": "tool.elf",
  "version": "v1.0.0",
  "category": "Tools",
  "description": "Direct-hosted payload binary."
}
```

If `checksum` is omitted, the workflow downloads the binary to calculate its SHA-256 and reads `Last-Modified` for `last_update` (set `"compute_checksum": false` to skip downloading).

## Trigger an Immediate Update

Open **Actions → Update PS5 Payload Catalog → Run workflow** to refresh on demand instead of waiting for the 10-minute schedule.

## License & Notes

- This catalog **does not** re-host payload binaries — it links directly to each upstream release with SHA-256 verification.
- Per `pldmgr` rules, custom sources cannot supply `id: "pldmgr"` self-updates.
- Each upstream payload remains under its own license.
