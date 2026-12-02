# The operator supplies a FreeCAD-capable base by immutable image reference.
# The base must expose /usr/local/bin/cad, a Python command with FreeCAD,
# Part, Sketcher, Mesh and MeshPart importable. No application secrets enter it.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY --chown=65534:65534 workbench/cad_worker/inside.py workbench/cad_worker/measurements.py workbench/cad_worker/audit.py workbench/cad_worker/launch.sh workbench/cad_worker/collect.py /opt/studio/workbench/cad_worker/
COPY --chown=65534:65534 workbench/cad_worker/PartDesign.py /opt/studio/PartDesign.py
USER 65534:65534
ENTRYPOINT []
