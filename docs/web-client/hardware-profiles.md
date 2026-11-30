# Hardware profiles

An owner can configure a printer by combining a machine preset, a connection, and the hardware attached to it. Two printers of the same model can use different nozzles, boards, or filament systems. Two different machines can use the same Moonraker adapter. The model name is a label. The adapter and observed capabilities determine behavior.

## What a profile contains

| Component | Responsibility |
| --- | --- |
| Printer instance | A stable local ID and owner-chosen name identify a physical machine. Reference the native Orca machine preset, local overrides, and expected output format. Select compatible process and filament presets for each job. |
| Connection and firmware | Select a registered adapter by protocol, such as Moonraker or Bambu LAN. Keep the endpoint and credential reference on the instance. Record firmware family and observed version separately. A file-only instance can prepare jobs offline. |
| Controller inventory | Record zero or more named controllers. An MCU is a microcontroller on a board. A Klipper host can report its main MCU and additional named MCUs. Keep the object name, reported chip or build information, and observed version when available. Allow a manual board label. |
| Material system | Describe an external spool, a manual feed, or one or more material units. Each unit has its own ID, driver, and list of physical inputs. A multi-material unit (MMU) can route different filaments to a tool. Keep logical tool assignments separate from physical slots, extruders, and occupancy. |
| Observations and qualification | Timestamp each device reading and identify its origin. Keep declared hardware, observed hardware, and witnessed test results separate. Record which actions passed on which combination of device, firmware, material system and output format. |

Klipper is firmware, Moonraker provides its API, and a controller board runs MCU code. A Bambu LAN connection can provide job and material status while exposing no board inventory. Neither a slicer profile nor an unknown MCU blocks basic file preparation. Board flashing, pin configuration, and firmware installation are outside this workflow.

A missing material report means unknown. An explicitly absent feeder and a disconnected feeder are different states. Use stable unit and slot IDs, including the unit ID when slot numbers repeat. Support sparse slots and a separate external feed. Preserve unknown fields from newer profile revisions during a compatible round trip. Disable unsupported operations while keeping the rest of the profile readable.

## Reuse a component on another printer

Give each reusable machine, material-unit and controller-board profile a stable ID and revision. A board profile can declare an owner-defined model, controller family, and expected role, such as mainboard or toolhead. A material-unit profile can declare its driver, its expected inputs and optional capabilities. An instance binds each component to its local object name or unit ID. Live readings and physical test results belong to that instance.

This example shows a hypothetical profile for a custom machine. It illustrates the file format for owner-defined components.

```yaml
schema_version: 1
name: Workshop printer
machine_preset: "Workshop CoreXY / 0.4 mm"
connection_driver: moonraker
firmware_family: klipper
controllers:
  - {profile: "workshop/mainboard@1", binding: "mcu"}
  - {profile: "workshop/toolboard@2", binding: "mcu head"}
material_units:
  - {id: rear, profile: "workshop/manual-spool@1"}
```

On import, resolve component references against the local catalog. Keep unresolved references visible. An owner can change a board while retaining the same machine and material profiles. The next discovery compares the new declaration with the observed inventory. The same design also accepts a printer with an opaque controller and no reported material unit.

## Configure a printer

1. Choose a preset or start an empty profile. Give the printer an instance name and select its connection type.
2. Link an installed Orca machine preset or import an owner-created preset. Preserve native inheritance and compatibility. Record its source revision and resolved content fingerprint.
3. Discover available hardware using read-only calls. Offer manual entries where the protocol cannot report a field. Show which entries came from the owner.
4. Compare declared and observed hardware. Surface conflicts, stale readings and missing dependencies. Never silently replace the declared setup.
5. Save a versioned revision. Export portable profile references and local overrides. Exclude credentials, LAN addresses, serial numbers and live snapshots from shareable exports. Bind a new instance to its local connection after import.

Use versioned, declarative data for profiles. Accept local names and references to installed presets or registered drivers. Imported profiles cannot install code, define executable hooks or grant printer actions. Let Orca resolve its own preset inheritance. The application stores the resolved job inputs and any missing parent or compatibility error.

For example, an owner can duplicate a single-spool Moonraker profile, link a different machine preset, and add an optional toolhead board. That requires data entry if the same adapters already cover the hardware. A genuinely new protocol or feeder requires a driver that converts its observations to the shared format. Drivers can ship with the application until a separate packaging mechanism is needed.

## Initial test inventory

| Available printer | First physical test | Fields that must remain open |
| --- | --- | --- |
| Kobra S1 with Rinkhals and one ACE Pro | Inspect four gates and the reported tool map. Test empty gates with retained material metadata. Qualify a witnessed color change separately. | Four is the slot count for this unit. Additional units, alternate maps and MCU details require their own evidence. |
| Voron S0 with Klipper | Use its actual Orca preset and Moonraker endpoint. Enumerate exposed MCU objects and compare the saved inventory with their reports. Exercise manual spool entry. | Discover the board count, chip names, macros and available feeders on this machine. |
| Bambu A1 mini in LAN mode | Read job and material reports on the installed firmware. Qualify the selected plate and LAN controls separately. | Keep board inventory opaque unless exposed. Show AMS lite only when observed or explicitly declared, with the origin visible. |

These are seed configurations and hardware acceptance targets. The mockup's three jobs illustrate those targets. A saved custom profile can support offline preparation and compatible reads before its direct controls have physical evidence. Adding an instance never inherits another printer's qualification.

## Contract tests before expanding hardware support

- Round-trip two differently named machines through the same Moonraker adapter. Change the board inventory on one and confirm that the other remains independent.
- Exercise unknown and multiple MCUs, a manual spool, a disconnected feeder, and a synthetic two-unit setup with repeated slot numbers. Vary the gate count and tool order. Synthetic fixtures test representation only.
- Import a profile that references an unavailable driver or missing Orca parent preset. Keep the profile editable and explain exactly which operation is unavailable.
- Change hardware or profile revisions after a review. Preserve historical snapshots, invalidate affected approvals, and require fresh evidence for affected direct actions.
- Run shared adapter tests against all three local setups. Add physical tests for other machines only when someone has hardware to qualify them.

[GitHub reuse decisions](profile-reuse.md) · [Product spec](README.md)
