#!/bin/sh
# Fixed container lifecycle: keep bounded /job tmpfs mounted until the
# supervisor copies and inventories its outputs, then the supervisor kills it.
/usr/local/bin/cad /opt/studio/workbench/cad_worker/inside.py "$1"
status=$?
printf '%s\n' "$status" > /job/.status
exec sleep 300
