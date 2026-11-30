# Print Workbench

Print Workbench is a proposed self-hosted web client for reviewing a sliced job against a specific printer. It serves one owner on a phone or desktop. The first release targets the Kobra S1 with Rinkhals, the Klipper Voron S0, and the Bambu A1 mini in LAN mode.

An owner can inspect files, compare filament requirements, and save a review without connecting a model provider. An optional assistant can explain a report or prepare an action for the owner to review. The proposed Printbuddy integration uses its existing library API.

[Interactive sample](mockup.html) · [Upstream reuse audit](upstream-reuse.md) · [Desktop preview](desktop.png) · [Phone preview](mobile.png) · [Provider configuration preview](connections.png)

## The first job

1. Select a printer. Show the connection type, last successful observation, and current capabilities.
2. Import a sliced G-code or supported sliced 3MF file. Retain the original bytes and their hash.
3. For a multi-plate file, select a plate. Show its target machine, nozzle, required tools, and available filament metadata.
4. Compare the selected plate with the printer. Show each finding with its source and observation time.
5. If a finding needs explanation, ask the assistant from the report. Keep the job and printer visible.
6. Save the report. If Printbuddy is configured, offer a separate action to stage the original file in its library.

On mobile, use a single-column job review, reachable printer selection, touch-sized controls, and labeled material swatches. On desktop, show job evidence and printer observations together. Settings and the assistant are secondary views.

## Printer adapters

An adapter translates one printer protocol into shared observations. Each printer has its own identity, credentials and last-known state. Bind each review to one printer ID, one file hash, and one plate. Switching printers recomputes the comparison.

| Printer | Connection | What the first release can compare |
| --- | --- | --- |
| Kobra S1 with Rinkhals | Moonraker and the Rinkhals extension | Detect a single ACE unit, then read four gates, occupancy, material, color and the current tool-to-gate map. Probe virtual MMU objects when discovery omits them. An empty gate can retain old material metadata. |
| Voron S0 with Klipper | Operator-configured Moonraker URL and optional authentication | Discover extruders and printer state. Take nozzle and build limits from a verified profile or available configuration. Accept owner-entered spool material when sensors cannot identify it. Discover optional changers separately. |
| Bambu A1 mini in LAN mode | Per-device LAN address, serial and access code. Use the firmware's local MQTT status interface. | Read available device and filament reports. Show the external spool or AMS lite trays only when supported by the observation. Firmware or LAN permissions can limit fields. Exercise the actual firmware during acceptance. |

A capability can be supported, absent, or unknown. A timeout marks historical observations as stale. The core must preserve unknown values for identity, nozzle, material, and slot occupancy. Display the origin of each value as device, file, profile, or owner. Color alone cannot establish a material match. Device-specific raw fields stay in the adapter.

Each adapter implements three read operations: discover capabilities, read a printer snapshot, and report connection health. The snapshot has an observation time and a list of material sources. A material source can represent an external spool, an extruder, or a numbered feeder slot. A missing field stays unknown. The review service consumes this contract without branching on model names. Adding another printer requires an adapter or a compatible existing protocol and a new fixture.

[Moonraker printer API](https://moonraker.readthedocs.io/en/latest/external_api/printer/) · [Bambu community protocol reference](https://github.com/Doridian/OpenBambuAPI/blob/main/mqtt.md)

## File review

- Read actual tool selections from the selected plate's G-code. Record first use, tool changes, and unsupported commands that can affect the result. A four-profile slicer header alone cannot prove a four-color print.
- Inspect sliced 3MF packages with bounded archive reads. Preserve plate boundaries and printer dialect. Return “needs review” for unsliced projects, unsupported package layouts, or ambiguous tool-changing macros.
- Apply the printer's observed map only when available. A single-spool printer can still review a single-tool job. A suggested mapping is a preview. Switching printers preserves the original file and flags an incompatible machine profile. The app never converts a Kobra job into a Bambu or Voron job by changing its target.
- Report mismatch, unknown, or consistent for each comparison. Only report consistency for fields the tool can establish. A successful review describes the observed inputs at that time.
- Store the original and report separately. A report records parser version, file hash, printer, plate, snapshot time, required tools and evidence for each finding.

## Server and agent harness

Use one Python web service, a responsive web frontend, SQLite for metadata, and a mounted directory for artifacts. Run the job inspector as ordinary application code. The UI and assistant call the same report service. Version one can use status polling with an explicit refresh. Keep connection failures local to each printer.

The agent harness is a server-side loop that gives a model selected tools and returns their results to the conversation. Start with one provider adapter for an OpenAI-compatible chat endpoint with structured tool calls. The user supplies the base URL, model and API key. A local endpoint can use the same adapter if it supports that contract. Other providers can implement the same interface.

| Tool or action | Contract |
| --- | --- |
| Read job evidence | Return plate metadata, tool uses, warnings and source references for the selected file. |
| Read printer snapshot | Return capability-filtered state for the selected printer. Include age and field origins. |
| Compare job and printer | Run the same deterministic comparison used by the review screen. |
| Propose staging | Prepare a proposal with file hash, plate context, destination instance and target printer. The UI displays it for owner confirmation. |

The browser submits the provider key once through an authenticated settings page over HTTPS. The server stores it in a protected secret store and returns only configured status. Permit replacement and deletion. Keep printer access codes, provider keys, CAD files, 3MF archives and raw G-code outside model requests and logs. Show the configured provider and the categories of evidence sent before first use.

Bind each tool call to the selected job, printer and owner session. Validate arguments on the server. Treat file comments and printer strings as data. The model can request the named tools only. Stop after a configurable turn and time budget. On provider timeout, invalid output or missing credentials, preserve the report and offer retry. An approval belongs to one proposed action and expires when its target changes.

Test against a fake provider before testing with an owner's key. Cover valid tool calls, malformed arguments, budget exhaustion, connection failure, and a fabricated instruction embedded in a filename. Acceptance requires the ordinary review flow to work with the provider disconnected.

## Optional Printbuddy staging

Configure an instance URL, library-upload credential and optional target printer ID per printer. Use the existing multipart library upload route. Display the destination and file before sending. Staging ends when Printbuddy returns the library record. Use a local receipt keyed by destination instance, target printer and file hash to prevent accidental repeat submissions. If the server loses the upload response, inspect the destination library before retrying.

Printer monitoring, tool mapping changes, filament motion and print start are distinct operations. Version one delivers review and library staging. Multicolor dispatch is a separate project tracked on the Printbuddy fork. [Library upload implementation](https://github.com/vmhomelab/printbuddy/blob/v0.2.5.5/backend/app/api/routes/library.py) · [Dispatch tracking issue](https://github.com/cpritchett/printbuddy/issues/1)

## Delivery and acceptance

| Increment | Exit test |
| --- | --- |
| File inspection and web review | Desktop and mobile show the same findings for a T0-only file with four profiles, a two-tool file, and an unsupported macro. Browser refresh preserves the review. |
| Three printer adapters | Compare read-only results with each physical printer. On the S1, test an empty gate with retained metadata. On the Voron, test a manual spool declaration. On the A1 mini, record the actual firmware, LAN access and reported spool capabilities. Disconnect each printer and verify its stale state. |
| Optional assistant | Explain a mismatch with references to actual findings. Run the fake-provider cases above. Confirm from the request payload that only the selected evidence leaves the server. |
| Optional Printbuddy handoff | Stage a supported file in a test library. Verify its hash, receipt, and unchanged print queue. Exercise duplicate selection, revoked credentials and an interrupted upload. |

Start with a sanitized fixture for each protocol. An earlier Printbuddy test observed S1 ACE telemetry. This fork still needs its own hardware acceptance on all three printers. The mockups use illustrative data. Optional FreeCAD export and headless slicing can follow after the review flow supports existing sliced files.


## Implementation work for subagents

| Work package | Owner and dependencies | Deliverable and deterministic test |
| --- | --- | --- |
| File inspector and common contract | One core agent starts first. | Publish a versioned report and printer snapshot schema. Compare expected reports against single-tool, multi-tool, multi-plate and unknown fixtures. |
| Printer adapters | Assign one agent per protocol after the core contract lands. The S1 adapter can extend shared Moonraker reads. | Each agent owns its adapter and fixtures. Run the same contract tests for fresh, partial, stale and disconnected states. Compare output with the device during hardware acceptance. |
| Responsive client | One interface agent uses the published fixtures. | Cover printer switching, unknown material, manual spool entry, failed connections and saved reviews. Exercise touch and keyboard paths at phone and desktop widths. |
| Assistant | One agent owns the provider adapter and tool registry after the report service lands. | Test the tool loop with a fake provider. Inspect outgoing fields. Test refusal of an unavailable tool and invalidation of a proposal after a printer switch. |
| Printbuddy connector | One integration agent owns library staging after the artifact store lands. | Exercise the library API against a test instance. Match the stored file and receipt to the reviewed artifact. |

Before delegating each package, use `jev lane classify` with the current task. Give the selected agent its own files and test command. Use `jev lane step` with the diff and test results after each cycle. The integrating agent owns cross-printer browser tests and records hardware evidence separately.
