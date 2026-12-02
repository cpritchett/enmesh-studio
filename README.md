# Enmesh Studio

Describe a rectangular part in the browser or upload a FreeCAD document. The assistant asks for dimensions. FreeCAD builds the model on your computer. Review its dimensions, ask for changes, and choose a revision to slice with OrcaSlicer. Each slice includes downloadable G-code and a review report.

Enmesh Studio builds on [the original Hermes workflow](https://github.com/PermissionWest9850/hermes-kobra-s1) by PermissionWest9850. The original project established the FreeCAD export and Orca command sequence. This fork adds a local web interface and stores each job's source, selected preset references, generated file, and review result. [License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

## Current workflow

1. Install FreeCAD and OrcaSlicer locally. Prepare the machine, process, and filament presets in your OrcaSlicer installation.
2. Add a named profile that points to those three preset files. The profile describes slicing inputs. It contains no printer address or credential.
3. Start the local server and open it in a browser.
4. Upload a FreeCAD document and select a profile. The application exports a mesh, runs OrcaSlicer, and saves the output as one job.
5. Read the review report. Download the generated G-code if the job completed.

A profile is a small record for one set of slicer inputs. Keep the installed Orca presets as the source of machine and material settings. The first milestone does not need a board or material-system inventory. That inventory can be added when the app reads hardware or controls a printer.

## Requirements

- Python 3.11 or later. Install `requirements-oidc.txt` for OIDC sign-in.
- An installed FreeCAD command that can open a `.FCStd` document and export a mesh.
- An installed OrcaSlicer command with machine, process, and filament preset files.
- A local browser.

FreeCAD and OrcaSlicer are separate programs with their own licenses. This repository does not distribute their binaries or stock presets. Review the terms that apply to your installation and distribution. [FreeCAD license](https://github.com/FreeCAD/FreeCAD/blob/main/LICENSE) · [OrcaSlicer license and web-service note](https://github.com/OrcaSlicer/OrcaSlicer#license)

## Configure and start

Create a JSON file with one or more local preset references. Each entry points to complete machine, process and filament settings in JSON format. Use absolute paths. If a preset inherits settings, resolve the parent chain before use. Some Orca installations ship binary preset caches. For those versions, use matching preset sources from the Orca release or your own resolved settings. Keep these files outside the public checkout. [Orca preset catalog](https://github.com/OrcaSlicer/OrcaSlicer/tree/v2.5.3/resources/profiles)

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

A failed export or slice remains visible in its job record. Retry a transient failure with the saved source and preset snapshots. For a changed model or preset, submit a new job. The first milestone stops at a downloadable reviewed file. Future printer and material integrations will use separate hardware tests.

## Design a part with the assistant

Set `OPENAI_API_KEY` in the server environment before you start the application. You can supply the key from your password manager. The assistant uses `gpt-4.1-mini` by default. To select another OpenAI model that supports structured outputs, set `OPENAI_MODEL`.

1. Open the local interface and describe a rectangular plate. Include the length, width, and thickness.
2. For two holes, give their diameter and center spacing. The builder places the pair along the length and centers it on the plate.
3. Review the measured top view and the thickness. Ask for a change to create another editable revision.
4. Select a revision and slicer profile. Choose **Slice this revision** to produce its review and G-code.

The assistant supports plain plates and plates with two circular through holes. OpenAI receives the recent conversation and the selected dimensions. FreeCAD documents, printer profiles, and G-code stay on the server. You can use the upload workflow without an API key. [Design scope](docs/design.md)

## Development and credit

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
