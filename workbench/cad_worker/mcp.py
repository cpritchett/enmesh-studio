"""Stateless MCP client for an operator-configured FreeCAD service."""

import http.client
import json
import os
import ssl
from pathlib import Path
from urllib.parse import urlsplit

from . import MAX_REPLY, MAX_REQUEST, CadWorker, CadWorkerError

VERSION = "2025-06-18"
TOOLS = {"build": "freecad_build_revision", "inspect": "freecad_inspect_document"}


def token():
    path = os.environ.get("STUDIO_CAD_MCP_TOKEN_FILE")
    if not path:
        raise CadWorkerError("Configure the FreeCAD MCP token file.")
    try:
        value = Path(path).read_text().strip()
    except OSError:
        raise CadWorkerError("Cannot read the FreeCAD MCP token file.") from None
    if not 32 <= len(value) <= 4096 or not value.isascii() or not all(
            c.isalnum() or c in "-._~+/=" for c in value):
        raise CadWorkerError("The FreeCAD MCP token file must contain a bearer token of at least 32 characters.")
    return value


class HostedFreeCAD(CadWorker):
    def __init__(self):
        self.endpoint = urlsplit(os.environ.get("STUDIO_CAD_MCP_URL", ""))
        if (self.endpoint.scheme != "https" or not self.endpoint.hostname or self.endpoint.username is not None
                or self.endpoint.password is not None or self.endpoint.query or self.endpoint.fragment):
            raise CadWorkerError("Configure an HTTPS FreeCAD MCP URL on the server.")

    def _rpc(self, method, params, request_id=1):
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            body["id"] = request_id
        raw = json.dumps(body, separators=(",", ":")).encode()
        if len(raw) > MAX_REQUEST:
            raise CadWorkerError("CAD request exceeds the limit")
        try:
            context = ssl.create_default_context(cafile=os.environ.get("STUDIO_CAD_MCP_CA_FILE"))
            conn = http.client.HTTPSConnection(self.endpoint.hostname, self.endpoint.port, context=context,
                                               timeout=320 if method == "tools/call" else 8)
            try:
                conn.request("POST", self.endpoint.path or "/", raw, headers={
                    "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": VERSION, "Authorization": "Bearer " + token()})
                response = conn.getresponse()
                if request_id is None and response.status == 202:
                    return None
                if response.status != 200:
                    raise CadWorkerError(f"FreeCAD MCP returned HTTP {response.status}.")
                data = response.read(MAX_REPLY + 1)
            finally:
                conn.close()
            if len(data) > MAX_REPLY:
                raise CadWorkerError("FreeCAD MCP response exceeds the limit.")
            result = json.loads(data)
            if not isinstance(result, dict) or result.get("jsonrpc") != "2.0" or result.get("id") != request_id or not isinstance(result.get("result"), dict):
                raise CadWorkerError("FreeCAD MCP returned an invalid response.")
            return result["result"]
        except (OSError, http.client.HTTPException, ValueError):
            raise CadWorkerError("Cannot connect to the configured FreeCAD MCP service.") from None

    def _initialize(self):
        hello = self._rpc("initialize", {"protocolVersion": VERSION, "capabilities": {},
                                         "clientInfo": {"name": "enmesh-studio", "version": "1"}})
        if hello.get("protocolVersion") != VERSION or "tools" not in hello.get("capabilities", {}):
            raise CadWorkerError("The FreeCAD MCP service uses an incompatible protocol.")
        self._rpc("notifications/initialized", {}, None)

    def check_ready(self):
        self._initialize()
        tools = self._rpc("tools/list", {}).get("tools", [])
        if not set(TOOLS.values()) <= {tool.get("name") for tool in tools if isinstance(tool, dict)}:
            raise CadWorkerError("The MCP service needs the FreeCAD build and inspection tools.")

    def _request(self, payload):
        self._initialize()
        arguments = dict(payload)
        name = TOOLS[arguments.pop("operation")]
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        answer = result.get("structuredContent")
        if result.get("isError") or not isinstance(answer, dict) or not answer.get("ok"):
            message = answer.get("error") if isinstance(answer, dict) else None
            raise CadWorkerError(str(message or "Hosted FreeCAD could not finish the CAD operation.")[:500])
        return answer
