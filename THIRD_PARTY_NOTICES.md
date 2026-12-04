# Third-party notices

## Original fork source

Enmesh Studio derives from [the original Hermes workflow](https://github.com/PermissionWest9850/hermes-kobra-s1) by PermissionWest9850. The original repository established the local FreeCAD export and OrcaSlicer command workflow. Retained or adapted source and documentation carry the original MIT copyright and permission notice in [LICENSE](LICENSE). New application code uses that license unless a file states another license. Keep the original notice with substantial copies of inherited files.

## FreeCAD

[FreeCAD](https://github.com/FreeCAD/FreeCAD) is an external application used for model export. Its source is licensed under LGPL-2.1-or-later. This repository calls an installed FreeCAD command. It does not include FreeCAD source or binaries. The user's model files remain under the terms chosen by their owner. [FreeCAD license](https://github.com/FreeCAD/FreeCAD/blob/main/LICENSE)

## OrcaSlicer

The optional worker recipe installs Debian's FreeCAD package when the operator builds an image. The image includes the Debian packages and their copyright files under `/usr/share/doc`. The repository distributes the recipe. Review the included package notices before redistributing an image.

[OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer) is an external slicer. Its source is licensed under AGPL-3.0. OrcaSlicer also states its interpretation of use behind a web server in its README. This repository calls an installed OrcaSlicer command and reads local preset data that the operator supplies. It does not include OrcaSlicer source, binaries, or stock preset files. Distributors must review the terms of the OrcaSlicer version that they install or bundle. [OrcaSlicer license](https://github.com/OrcaSlicer/OrcaSlicer/blob/482ea00a1b78f7656bd2b91ee817d3d88ae69642/LICENSE.txt) · [OrcaSlicer README license section](https://github.com/OrcaSlicer/OrcaSlicer/blob/482ea00a1b78f7656bd2b91ee817d3d88ae69642/README.md#license)

The preset browser reads vendor manifests and settings from an operator-installed catalog. It resolves selections and stores private copies with local slicing jobs. The browser and importer use original Enmesh code. The tests use synthetic preset data. Catalog names identify their respective upstream authors and vendors. Importing a preset does not grant redistribution rights. Review the upstream notices before publishing a profile, a catalog, or an image that includes them. [Catalog at v2.5.3](https://github.com/OrcaSlicer/OrcaSlicer/tree/v2.5.3/resources/profiles) · [Versioned license](https://github.com/OrcaSlicer/OrcaSlicer/blob/v2.5.3/LICENSE.txt) · [Upstream web-service notice](https://github.com/OrcaSlicer/OrcaSlicer/blob/v2.5.3/README.md#license)

## OIDC Python dependencies

[Authlib](https://github.com/authlib/authlib) provides OIDC client and token validation functions. The OIDC installation uses Authlib 1.9.10 under the BSD 3-Clause license. [Authlib license at v1.9.10](https://github.com/authlib/authlib/blob/v1.9.10/LICENSE)

[Requests](https://github.com/psf/requests) provides HTTP requests for that client. The OIDC installation uses Requests 2.x under Apache License 2.0. [Requests license](https://github.com/psf/requests/blob/v2.32.4/LICENSE)

[joserfc](https://github.com/authlib/joserfc) verifies token signatures. Enmesh uses version 1.8.0 under the BSD 3-Clause license. [joserfc license](https://github.com/authlib/joserfc/blob/1.8.0/LICENSE)

## Product names

This is an independent community project. The names FreeCAD and OrcaSlicer identify tools used by the workflow. Their project teams do not endorse this fork. The original repository name identifies the source of inherited work.
