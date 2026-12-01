# Contributing to Enmesh Studio

Enmesh Studio is a public fork of [the original Hermes workflow](https://github.com/PermissionWest9850/hermes-kobra-s1). Contributions to the application and its documentation are welcome. Read [the license](LICENSE), [third-party notices](THIRD_PARTY_NOTICES.md), and [AI use policy](AI_POLICY.md) before you submit a change.

## Discuss and build

Open an issue for a new printer protocol, slicer integration, or material system. Describe the device or format, the public API it exposes, and how you can test it. For a small fix, a pull request can serve as the discussion.

Keep a change focused. Include a test for a bug or new behavior when an existing test cannot cover it. Run the relevant local tests and report the result in the pull request. If you cannot run a hardware test, state which printer actions remain untested. Fixture data establishes parser behavior. A printer action needs a separate hardware result before the application can claim support for it.

Provide a short description of the source, output, and review result for a slicing change. Include the slicer version and the selected preset names. Remove user names, printer addresses, device serial numbers, API keys, and private models from logs and fixtures. Use synthetic data or documented public samples in the repository.

## License and attribution

The inherited source carries the original MIT copyright notice. Keep that notice when you copy or modify its files. State the origin, version or commit, and license of outside code or profile data in the pull request. Add the required notice before merging copied material. Check the license of each file, because a project's main license can differ from a file's own notice.

FreeCAD and OrcaSlicer run as external programs. Do not include their binaries, source code, or stock presets in a pull request. If a change needs to distribute any of them, discuss its license terms and source delivery before adding the files. A link to a public API or a test fixture does not grant permission to copy implementation code.

## Review

The maintainer reviews changes for behavior, license compliance, and public release safety. Explain the scope and the checks you ran. Keep pull requests open until the affected code and documentation agree. The maintainer can ask for a smaller change or for a repeatable test case.
