# Print Workbench

Print Workbench is a proposed self-hosted web client for taking a model from preparation through printing. One owner can use the complete workflow from a phone or desktop. Owners define their own printer, controller and material configurations. Initial physical testing uses the Rinkhals Kobra S1 with one ACE Pro, the Klipper Voron S0, and the Bambu A1 mini in LAN mode.

FreeCAD prepares geometry and OrcaSlicer generates the printer file. The owner can also bring an existing slice. After review, the owner can download the file, use a qualified direct printer connection, or hand it to Printbuddy. An optional assistant uses the same application services as the web client. Model preparation and slicing work with the printer offline and the assistant disabled.

This document describes the fork design. The interactive examples use sample data. [Interactive sample](mockup.html) · [Desktop preview](desktop.png) · [Phone preview](mobile.png) · [Connection settings](connections.png) · [Upstream reuse audit](upstream-reuse.md)

## A job from model to print

1. Open a FreeCAD part or mesh. Choose the bodies, orientation and plate placement. Preview the dimensions in millimeters.
2. Select a printer and its machine, nozzle, plate, process and filament profiles. For a multicolor project, review the part or region assignments.
3. Run the slice on the server. The job page shows progress and retains the input, selected profiles, output and history.
4. Review the selected plate against the printer. Inspect the actual tool changes, startup commands, material sources and any mismatches.
5. Choose a destination. Download the reviewed file, transfer it to the printer, or stage it in the configured Printbuddy library.
6. For a direct print, review the transfer result and select Start separately. During printing, the same page shows the active job and available controls.

A sliced G-code file or supported sliced 3MF enters at step 4. A phone user can return after slicing and find the result by job name. Closing a tab does not cancel a server job. The desktop view can show the plate and settings alongside the job report.

## Model preparation and slicing

Keep the upstream FreeCAD-to-Orca workflow as the first implementation path. The existing wrapper accepts a FreeCAD document, exports one mesh and slices with one filament. Its machine settings and print history are specific to the S1. The fork generalizes that worker before enabling other printers. [Upstream build implementation](https://github.com/PermissionWest9850/hermes-kobra-s1/blob/0321199592097fb739c2672a38d7bfb6d3b24e7c/scripts/build_print.py)

| Input | Proposed behavior |
| --- | --- |
| FreeCAD document | Retain the editable source. List printable bodies, preview selected geometry and export a derived mesh. Save preparation changes as a revision. |
| STEP or STL | Import STEP through FreeCAD or use the STL mesh directly. Require explicit units when ambiguous. Show dimensions and placement before slicing. |
| Unsliced 3MF project | Preserve plates, object identities and supported material assignments. Show incompatible embedded machine settings. If an assignment cannot survive import, identify it and stop before slicing. |
| Sliced G-code or sliced 3MF | Keep the original bytes. Select a plate when applicable and inspect the executable commands. A change of target requires a new slice from available source geometry. |

The owner can choose an existing model or prepare a simple parameterized part from a supported FreeCAD template. For example, enter a clip width and generate a preview. The server retains the editable model and its parameters. The assistant can propose the same documented operations. Arbitrary model-generated scripts are outside the initial tool set.

A profile set identifies the machine, nozzle, plate, process, filament and expected output format. Store those inputs with the slicer version, source hash, plate, tool assignments and output hash. Refreshing a profile creates a new revision. Existing jobs keep their recorded settings.

Run FreeCAD and OrcaSlicer in a separate worker with per-job directories, bounded resources, and no printer credentials. Accept a slice only if the expected output exists and matches the selected plate and format. Failed or canceled jobs retain their diagnostics. A retry creates a new attempt. Only a complete output becomes available for delivery.

## Hardware profiles and printer support

The printer record combines a slicer preset, a protocol adapter, optional controller boards, and material feeds. Use their individual capabilities for review and control. Add another machine through a new profile when its protocol and material drivers already exist. The three examples below define initial hardware acceptance. [Hardware profile design](hardware-profiles.md) · [Source and license review](profile-reuse.md)

Each protocol adapter reports connection health, observed capabilities, observation time, and material sources. It also advertises individually qualified actions. Track read, upload, start, pause, resume and cancel separately. A working status connection alone establishes the read capability.

| Target | Preparation and review | Direct operation to qualify |
| --- | --- | --- |
| Kobra S1 with Rinkhals | Start with the upstream S1 profiles. Read four gates from one ACE Pro and the current tool-to-gate map. Probe virtual MMU objects when discovery omits them. An empty gate can retain old material metadata. | Transfer S1 G-code through Moonraker and reconcile the remote file. Qualify single-material operation first. Require an observed physical color change for multicolor acceptance. |
| Voron S0 with Klipper | Use the owner's machine profile, actual build limits, nozzle and start macros. Read extruder state through Moonraker. Label manually entered spool material. Discover a changer only if present. | Qualify the Voron's G-code dialect, upload path and supported controls independently of the S1. |
| Bambu A1 mini in LAN mode | Use an A1 mini profile and inspect the selected plate in its sliced package. Use LAN status reports for external spool or AMS lite information when available. | Qualify the package transfer and plate-specific start on the installed firmware with its LAN permissions. Record supported controls individually. |

A review belongs to one artifact hash, plate, profile revision and printer. Identify each finding's source as file, device, profile or owner. Show the age of printer observations. Missing, stale or unrecognized fields stay visible. Color alone cannot establish a material match.

Inspect actual G-code tool selections, first-layer temperatures, plate settings and startup macros against the target profile. Four filament entries in a header do not establish four-color use. Compare required tools with occupied slots and the observed map. Report unknown macros that can change the result. Changing printers recomputes review and invalidates pending delivery actions.

[Moonraker printer API](https://moonraker.readthedocs.io/en/latest/external_api/printer/) · [Bambu community protocol reference](https://github.com/Doridian/OpenBambuAPI/blob/main/mqtt.md)

## Standalone printer operation

1. Show the target printer, plate, filename and review findings. Ask the owner to approve the transfer. Detect name collisions before upload.
2. Upload without starting the printer. Record the remote filename or package ID. Read it back through the adapter and record how its identity was established.
3. If the transfer result is uncertain, reconcile it before offering Start. A conflicting remote file requires a new destination or an explicit resolution.
4. Before Start, refresh the printer, active job and material map. Require a separate owner action tied to the verified artifact and plate. Block incompatible jobs and unqualified dispatch paths.
5. Track actual printer state after Start. Show progress, nozzle and bed temperatures, and completion or fault when reported. Offer pause, resume or cancel only for the identified active job and its supported transitions.

The server binds each approval to the owner, action, target, artifact and plate. It consumes the approval once. Changing the slice or target invalidates it. When a command times out, read the printer state before offering any retry. After a restart, recover the operation record and reconcile with the device. An upload receipt alone never marks a job as printing.

For one ACE Pro, slot display, logical mapping and physical color changes are separate acceptance results. Record the intended tool order and gate assignments for a known-good S1 job. Enable direct multicolor start only after a supervised qualification demonstrates that the physical changes follow that map. Until then the S1 can still slice, review, and export those jobs.

## Optional Printbuddy handoff

The owner selects Stage in Printbuddy after review. Workbench sends the reviewed artifact to the library and stores the returned file ID. For a generated slice, upload the output bytes. For an imported slice, upload the original bytes. A multi-plate handoff sends the whole package and records the reviewed plate locally.

Use a server-held library upload credential and multipart `POST /api/v1/library/files`. Supply the mapped `target_printer_id` when configured. The route uses that ID during upload validation. The handoff does not convey a queue entry, a selected ACE mapping or an approval to start. Printbuddy owns subsequent queue and control actions for that handoff. Workbench can still read printer status.

Key the receipt by instance, target and artifact hash. Reuse a successful receipt on repeated clicks. If the response is lost, reconcile with the library before retrying. Direct delivery is a separate explicit choice. A failed handoff must never fall back to a direct upload or start. No upstream Printbuddy change is required. [Library upload implementation](https://github.com/vmhomelab/printbuddy/blob/v0.2.5.5/backend/app/api/routes/library.py#L1772-L1924) · [Printbuddy fork's S1 multicolor dispatch issue](https://github.com/cpritchett/printbuddy/issues/1)

## Web service and optional assistant

Use a Python web service, a responsive frontend, SQLite for job and operation records, and a mounted directory for artifacts. Persist source revisions, slice attempts, evidence, transfer receipts and printer events. A job history links the original model to each slice, destination and observed outcome. The service owns the worker queue. Printer state polling must keep other devices usable when one connection fails.

The optional server-side agent harness accepts a provider URL, model and API key. Start with an OpenAI-compatible endpoint that supports structured tool calls. Use an authenticated settings page over HTTPS. Store the key server-side, return configured status, and allow replacement or deletion.

| Tool group | Contract |
| --- | --- |
| Prepare and slice | Inspect model dimensions and available profiles, prepare a derived revision, propose slice settings, and run a local slice for the selected job. Return artifact references and worker status. |
| Review | Read the selected plate, printer snapshot and findings. Explain mismatches with references to file commands, profile settings or device observations. |
| Deliver or control | Prepare a named proposal for library staging, printer upload, start, pause, resume or cancel. Only the owner can authorize execution in the web client. Upload and Start require distinct actions. |

Apply the same validation and capability rules to web and assistant requests. Restrict tools to the owner session and the selected job. Keep API keys, printer credentials, raw G-code and CAD files outside model requests and logs. Show which metadata goes to the provider. Treat file and printer strings as data. Set turn and time limits. A provider failure leaves the job, slice and manual controls usable.

## Delivery and acceptance

| Increment | Evidence required |
| --- | --- |
| Offline preparation and slicing | With the provider, printer and Printbuddy disconnected, prepare a FreeCAD part, slice it for the S1, and download the reviewed result. Inspect a failed slice and retry. Refresh the browser during a slice and recover the result. |
| Custom hardware profiles | Import and export an owner-defined configuration. Exercise additional board and material counts with fixtures. Confirm that an unknown driver or copied profile cannot grant direct controls. |
| Profile and format coverage | Slice the same simple part separately for all three machines. Inspect each output's target, bounds, plate and startup commands. Preserve supported multi-material assignments or reject the import explicitly. |
| File and device review | Exercise a T0-only file with four header profiles, a two-tool file, a multi-plate file, and an unsupported macro. Compare a fresh and disconnected snapshot on each physical printer. Test an empty ACE gate with retained metadata. |
| Standalone operation | Use a fake device to test collisions, repeated clicks, wrong plate, changed map, lost responses and restart recovery. Then witness an approved upload, remote verification and separate start on each supported device. Exercise pause, resume and cancel on a supervised test job before advertising each control. Record firmware and artifact hash. |
| Single-unit ACE Pro | Use a known-good multicolor job on the S1. Compare observed color changes and final output with the selected tools and physical slots. Keep this result separate from the Printbuddy dispatch issue. |
| Optional integrations | Exercise the model tools with a fake provider, malformed arguments and a disallowed start attempt. Stage a file in a test Printbuddy library, compare its hash, and make sure that the queue stays unchanged. Test duplicate selection and interrupted upload. |
| Browser workflow | At desktop and phone widths, cover source preparation, slice status, review, both destinations and separate start. Exercise keyboard navigation, unsupported controls and recovery after disconnect. |

Perform first hardware trials as supervised qualification runs. Record the artifact, intended action and operator approval before executing each trial. Publish a capability to the normal interface only after its trial passes. Record fixture results separately from hardware results. Each physical capability needs evidence for the specific printer, firmware, profile and format. A first usable milestone is one offline S1 model-to-slice workflow and one supervised single-material direct print. The three local printers and single-unit ACE Pro define the first hardware test set. Other machines can reuse the same profile format.

## Implementation work for subagents

| Work package | Ownership and dependencies | Deterministic test |
| --- | --- | --- |
| Job and operation contracts | Core agent defines source revisions, profile snapshots, slice attempts, review records and approval state. | Recover interrupted attempts and reject stale or repeated approvals. |
| Geometry and slicer worker | Worker agent adapts FreeCAD export and Orca execution after the job contract lands. | Run a real sample through both programs. Compare selected geometry, target metadata and output manifest. |
| Profiles and adapters | Publish the shared profile, board and material contracts first. Assign Moonraker and Bambu LAN separately. Give the Rinkhals material driver its own fixtures and ACE tests. | Run shared observation and control contract tests, plus per-printer file and profile fixtures. |
| Responsive web client | Interface agent works against the published contracts. | Exercise model-to-print and pre-sliced paths on phone and desktop with the other integrations disconnected. |
| Agent harness and Printbuddy | Give the tool registry and library connector separate owners after job and operation contracts land. | Use a fake provider and test library. Test permission boundaries, ambiguous outcomes and file identity. |

Use `jev lane classify` before assigning each package. Give each agent its own files and test command. Run `jev lane step` with the actual diff and check result. The integrating agent owns the complete workflow tests and records physical acceptance separately.
