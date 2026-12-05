# Enmesh Studio

Describe a single-solid part in the browser, change its editable features, or import a FreeCAD model. Review the measured shape, choose a profile, and slice with OrcaSlicer. Each completed job includes downloadable G-code and a review report.

Enmesh Studio builds on [the original Hermes workflow](https://github.com/PermissionWest9850/hermes-kobra-s1) by PermissionWest9850. The original project established the FreeCAD export and Orca command sequence. This fork adds a local web interface and stores each job's source, selected preset references, generated file, and review result. [License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

## Current workflow

1. Set up the [isolated CAD worker](docs/cad-worker.md). Install OrcaSlicer on the server.
2. Set up the [local Orca catalog](#orca-preset-catalog) or prepare your own Orca presets.
3. Start the server. Open **Settings** and choose **Printer profiles** to save a slicing profile.
4. Choose **Describe a part** to build a model with the assistant. Choose **Import a model** to select an existing single-solid FreeCAD document.
5. Review the selected revision or imported file. For an import, choose **Preview model** to inspect the geometry and dimensions.
6. Choose **Prepare slice** for the model in view. Select a slicer profile, start the slice, and review the result. Open **Jobs** to revisit an earlier slice.

A profile is a small record for one set of slicer inputs. Keep the installed Orca presets as the source of machine and material settings. The first milestone does not need a board or material-system inventory. That inventory can be added when the app reads hardware or controls a printer.

## Requirements

- Python 3.11 or later. Install `requirements-oidc.txt` for OIDC sign-in.
- A Linux container runtime and a local CAD supervisor for design, import, and mesh export. See the [worker setup](docs/cad-worker.md).
- An installed OrcaSlicer command. Supply a matching JSON catalog, exported presets, or existing named profiles.
- A local browser.

FreeCAD and OrcaSlicer are separate programs with their own licenses. This repository does not distribute their binaries or stock presets. Review the terms that apply to your installation and distribution. [FreeCAD license](https://github.com/FreeCAD/FreeCAD/blob/main/LICENSE) · [OrcaSlicer license and web-service note](https://github.com/OrcaSlicer/OrcaSlicer#license)

## Configure and start

Existing installations can keep their `--profiles` file. Each entry names three complete settings files with absolute paths. Enmesh keeps these entries available alongside profiles saved in Settings. New installations can omit this file.

Use a trusted document containing one finished solid. The exporter skips intermediate features in a Part Design body and rejects ambiguous multiple solids.

```json
[
  {
    "id": "example-printer",
    "name": "Example printer",
    "machine": "/path/to/machine.json",
    "process": "/path/to/process.json",
    "filament": "/path/to/filament.json",
    "bed_type": "Textured PEI Plate"
  }
]
```

Run the service on the computer that has FreeCAD and OrcaSlicer. Replace the command paths with the executables on that computer.

```bash
python3 -m workbench \
  --profiles /path/to/profiles.json \
  --data-dir /path/to/jobs \
  --freecad /path/to/FreeCAD \
  --orca /path/to/OrcaSlicer \
  --port 8765
```

Open `http://127.0.0.1:8765/`. Keep the data directory outside the repository. The local server is intended for a trusted user on the same computer. The profile file and job records stay on that computer.

For access from another device, put an HTTPS reverse proxy in front of the server.
Set `--listen` to its private listening address, `--public-origin` to the browser origin, and `--trusted-proxy` to the proxy IP.
Configure the proxy to preserve the browser Host and Origin headers.
If OIDC is disabled, the proxy must authenticate every user before it forwards a request. Enmesh grants the maker role to every accepted request in that mode. The trusted proxy address alone does not authenticate a user.
The `/health` endpoint returns a status for monitoring.

## Orca preset catalog

Use the JSON catalog from the same release as the installed slicer. Point `--catalog-root` at its `resources/profiles` directory. Set `--catalog-version` to its release tag or commit. Services can set `STUDIO_ORCA_CATALOG_ROOT` and `STUDIO_ORCA_CATALOG_VERSION` instead.

Some Orca packages install compiled `.opc` files. For those packages, install the matching JSON catalog in a separate directory. For example, these commands retrieve the preset JSON and upstream notices for Orca 2.5.3. Replace the tag when using another version.

```bash
git clone --depth 1 --branch v2.5.3 --filter=blob:none --no-checkout \
  https://github.com/OrcaSlicer/OrcaSlicer.git orca-catalog
git -C orca-catalog sparse-checkout set --no-cone \
  '/resources/profiles/**/*.json' '/resources/profiles/*.json' '/LICENSE.txt' '/README.md'
git -C orca-catalog checkout --detach v2.5.3
export STUDIO_ORCA_CATALOG_ROOT="$PWD/orca-catalog/resources/profiles"
export STUDIO_ORCA_CATALOG_VERSION=v2.5.3
```

Start Enmesh with the catalog mounted read-only if it runs in a container. The browser reads the local catalog and works offline.

In **Settings → Printer profiles**, choose **Add profile**. Browse for a machine and nozzle, select a process and filament, and save the combination. Choose a default to preselect it for new slices. Makers manage profiles for the workspace. Viewers can review completed jobs.

To use your own settings, import Orca JSON presets for the machine, process, or filament. You can pair a custom process with a catalog machine and filament. An inherited preset needs its parent in the local catalog. With no catalog, import three complete standalone presets. Keep the Enmesh data directory in your backup. It contains saved profiles and each job's settings snapshot.

## Edit a revision in the FreeCAD desktop

Select a revision and choose **Open in FreeCAD**. The desktop opens an editable copy. Use FreeCAD’s normal **Save** command after editing. Enmesh checks the model and adds a child revision to the same project. Return to Enmesh to review the new geometry, continue the conversation, or prepare a slice.

The optional integration connects one maker account to one private desktop. Protect the desktop URL with access rules for that same account. Enmesh and the companion need a shared directory separate from project storage. Both processes must use the same file owner. Only the exchange directory needs to be shared.

| Environment variable | Where to set it | Value |
| --- | --- | --- |
| `ENMESH_DESKTOP_EXCHANGE` | Both processes | Absolute path to the shared directory as seen by each process. |
| `ENMESH_DESKTOP_URL` | Enmesh | HTTPS origin of the browser desktop. |
| `ENMESH_DESKTOP_SUBJECT` | Enmesh with OIDC | The enrolled maker’s verified OIDC `sub` claim for the Enmesh client. |

The local loopback server uses a local identity. A reverse-proxy deployment requires OIDC for desktop editing. Install the companion in the desktop’s FreeCAD profile and restart FreeCAD. [Desktop setup](desktop/README.md)

## OIDC sign-in and roles

OpenID Connect (OIDC) lets a trusted identity provider sign users in. Configure these settings on the server for an HTTPS deployment. Keep the client secret in a file outside the repository. Register `https://studio.example.com/auth/callback` as the exact callback URL with the provider. Replace the example origin with the address that users open.
Install the Python dependencies with `python3 -m pip install -r requirements-oidc.txt` before you start the OIDC server.

| Setting | Value |
| --- | --- |
| `STUDIO_OIDC_ISSUER` | The provider's issuer URL. |
| `STUDIO_OIDC_CLIENT_ID` | The registered OIDC client ID. |
| `STUDIO_OIDC_CLIENT_SECRET_FILE` | Absolute path to the file containing the client secret. |
| `STUDIO_OIDC_VIEWER_GROUP` | Provider group allowed to review saved designs and jobs. |
| `STUDIO_OIDC_MAKER_GROUP` | Provider group allowed to create and revise designs, use the assistant, and slice. |

The maker role also has viewer access. A user outside both groups cannot open the studio. Assign only your account to the maker group for a single-user installation. The server enforces these roles on requests. Interface controls reflect the current role. OIDC users share the same saved designs and jobs in this release, so group membership grants access to that shared data.

Use Authentik or another OIDC provider that sends the user's groups in its verified ID token. Give the application its own client and exact callback URL. Start sign-in at `/auth/login`. Sign out ends the local Enmesh session. It does not end the identity provider's session. Local loopback use does not need an identity provider.
Enmesh sessions last one hour from sign-in. Group membership changes take effect after a new sign-in or when the session expires. Enmesh checks the ID token at sign-in and does not store or refresh provider tokens.

Run the full test suite, including OIDC checks, after installing `requirements-oidc.txt`.

```bash
python3 -m unittest discover -s tests
```

## Review report

The report identifies the source file, selected profile, generated artifact, and file hashes. It shows tool choices and relevant settings found in the generated G-code. Review the output against your actual printer and material before printing. A complete slice shows that FreeCAD and OrcaSlicer produced a file. The report does not establish physical printer behavior.

A failed export or slice remains visible in its job record. Retry a transient failure with the saved source and preset snapshots. For a changed model or preset, submit a new job. The reviewed file is available for download or transfer to a configured Printbuddy library.

## Design a part with the assistant

Set `OPENAI_API_KEY` in the server environment before you start the application. You can supply the key from your password manager. The assistant uses `gpt-6.2-sol` by default. To select another OpenAI model that supports image inputs and structured outputs, set `OPENAI_MODEL`.

Connect the web service to a local worker with `STUDIO_CAD_SOCKET`, or choose a [hosted FreeCAD service](docs/cad-worker.md#connect-to-a-hosted-freecad-service) in Settings. Keep the provider key in the web service. A file import requires the worker and works without a provider key.

1. Describe the purpose of the part and its important dimensions. Answer any questions in the same conversation.
2. Review the measured preview, editable features, and dimension results. Download the FreeCAD document to inspect it in detail.
3. Select a revision and describe a feature to add, remove, or change. You can return to that design while the worker runs.
4. Select the revision you want to slice. Choose **Prepare slice**, select a profile, and start the slice. Download the G-code from the job review.

The provider receives recent messages, the design brief, and selected modeling context. This can include feature names, dimensions, and earlier modeling code. The provider also receives monochrome views of the candidate and the selected parent when available. It uses those views for review and repairs. Model files, slicer profiles, and G-code stay local. [Assistant design](docs/conversational-cad.md) · [Workspace design](docs/design-workspace.md)

## Development and credit

To run the optional mobile UI regression, install Playwright for Python and its WebKit browser, then run `python3 tests/ui_browser.py`.

Read the [design and milestone scope](docs/design.md). Run the focused tests with `python3 -m unittest discover -s tests`. See [contribution instructions](CONTRIBUTING.md) and the [AI use policy](AI_POLICY.md) before opening a pull request. The inherited code and its author retain the MIT notice in [LICENSE](LICENSE). [Third-party notices](THIRD_PARTY_NOTICES.md) list external tools and the material this fork derives from the upstream project.

### Save a revision to Manyfold

Set `STUDIO_MANYFOLD_ORIGIN` to the HTTPS origin of your Manyfold instance. Set
`STUDIO_MANYFOLD_TOKEN_FILE` to a restricted file that contains a bearer token
with Manyfold's `upload` and `write` scopes. The token stays on the server.

Set the destination as Manyfold's default library. Keep Manyfold's per-upload
library selector off for API v0. New models inherit Manyfold's default
visibility. Set that default to Private if the library contains private work.

Select a revision and choose **Save to Manyfold**. Enmesh sends the editable
FreeCAD document and an STL preview as one model. The model link opens in
Manyfold. If the preview is empty at first, wait for Manyfold to process the files.

Enmesh records the returned link on the revision. If Manyfold's response is
lost after model creation starts, check the destination library before you
retry. This prevents a second model when the first save already succeeded.

[Manyfold API sources](https://github.com/manyfold3d/manyfold/tree/v0.154.4/spec/requests/api/v0)

### Save a slice to Printbuddy

Set `STUDIO_PRINTBUDDY_ORIGIN` to the Printbuddy API server’s origin. Set
`STUDIO_PRINTBUDDY_PUBLIC_ORIGIN` to the origin that users open in their
browsers. Use the same value for both if one address serves both purposes.
Use HTTPS for a network installation. Local testing supports HTTP on loopback.

If Printbuddy requires authentication, set `STUDIO_PRINTBUDDY_TOKEN_FILE` to a
restricted file containing an API key with library read and upload access.
The server reads the key. Users sign in to Printbuddy with their own accounts
to view saved files.

In a ready job, choose **Save to Printbuddy**. Enmesh reads back the saved
G-code and compares its SHA-256 checksum with the job report. Once they
match, choose **Open in Printbuddy** to review the file. You can return to
the link from job history. Queueing and printing are separate actions.

If an upload loses its reply, check the Printbuddy library and choose
**Save to Printbuddy** again. Enmesh looks for the same file and verifies its
contents before it shows the link. If the upload is still unconfirmed, the
job stays available for download.

[Printbuddy library API](https://github.com/vmhomelab/printbuddy/blob/26f4a0a41d12b634ee67258e48f76c1b79f7d6f5/backend/app/api/routes/library.py)
