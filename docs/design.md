# Local model preparation

The first release accepts a trusted FreeCAD document and applies one named slicing profile. It exports geometry, runs the installed OrcaSlicer, and presents a downloadable artifact with a report. The report records the source, settings and output hashes, executable tool selections, and temperature instructions. Unknown observations stay unknown. A completed slice is ready for review.

## Profile scope

A profile has an ID, a display name, and three settings files: machine, process and filament. Plate type is optional. An installation can have more than one profile for the same machine. Each job copies its settings when submitted. Slicing does not require a network address, printer credentials, controller inventory, or feeder description.

This split follows the native Orca machine, process and filament presets. Printbuddy also keeps connection and provider settings on a printer instance. When a hardware connection is added, its capabilities can be discovered independently of the slicer preset. [Orca preset design](https://github.com/OrcaSlicer/OrcaSlicer/wiki/how_to_create_profiles) · [Printbuddy printer model](https://github.com/vmhomelab/printbuddy/blob/v0.2.5.5/backend/app/models/printer.py)

## Future work

- Support plate-aware review of pre-sliced jobs, part selection and material assignments.
- Add printer observations through protocol adapters. Attach optional controllers and material feeds to an instance when the protocol exposes them. Keep declared hardware separate from observed hardware.
- Allow an owner to stage the reviewed file in a configured Printbuddy library. Record the returned library ID.
- For a qualified direct printer connection, transfer the selected artifact, verify it on the destination, and ask separately before starting.
- Allow an optional API-key assistant to explain the same job evidence and propose actions for the owner to approve.

These capabilities need their own implementation and acceptance tests. A successful offline slice does not qualify a transfer, print start, or material change.

## Match the implementation to existing projects

Printbuddy already accepts model files, offers a browser Slice dialog, and runs OrcaSlicer or Bambu Studio in an optional service. It writes a sliced package to the library. SliceDeck implements a similar standalone web workflow with preset-bundle import, job history, preview, and Moonraker delivery. Compare an exported mesh from this worker with their existing slicing paths before expanding job management. [Printbuddy slicing service](https://github.com/vmhomelab/printbuddy/blob/v0.2.5.5/docs/slicer-sidecar.md) · [SliceDeck implementation](https://github.com/pank85/slicedeck/tree/ee22b7722a08c8274961c8f049c63ed62a39b95c)

The reusable part of this milestone is the native FreeCAD import and its link to review evidence. A future connector can provide geometry to another slicer service and attach a report to the resulting artifact. File identity, selected profiles and command evidence must refer to the exact artifact the destination receives.

## Optional hardware profiles

A printer instance can eventually reference its slicer preset, a protocol adapter, optional controller boards, and material feeds. Each has its own identity and revision. Names provided by an operator serve as labels. A board or feeder remains unknown when a connection cannot identify it. No controller inventory is needed to start slicing.

An adapter can discover more than one MCU (microcontroller) and multiple material units. Record each unit and slot separately from the logical tool map. Keep declared capabilities, live readings, and hardware qualification separate. Replacing a feeder preserves the old review but invalidates pending actions that depend on it.
