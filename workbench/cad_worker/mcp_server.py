"""Serve the isolated FreeCAD supervisor as two stateless MCP tools over HTTPS."""

import argparse
import hmac
import json
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import CadWorker, CadWorkerError, MAX_REQUEST
from .mcp import TOOLS, VERSION, token

PARENT = {"type": ["string", "null"], "description": "Base64 FCStd document"}
SCHEMAS = {
    "build": {"parent": PARENT, "program": {"type": "string"}, "checks": {"type": "array"}},
    "inspect": {"parent": {"type": "string", "description": "Base64 FCStd document"}},
}


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def respond(self, status, body=None):
        data = json.dumps(body, separators=(",", ":")).encode() if body is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path != "/mcp":
            return self.respond(404)
        auth = self.headers.get("Authorization", "")
        if self.headers.get("Origin") or not hmac.compare_digest(auth.encode(), self.server.authorization):
            return self.respond(403)
        if self.headers.get_content_type() != "application/json":
            return self.respond(415)
        if self.headers.get("MCP-Protocol-Version", VERSION) != VERSION:
            return self.respond(400)
        if not self.server.slots.acquire(blocking=False):
            return self.respond(503)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_REQUEST:
                return self.respond(413)
            packet = json.loads(self.rfile.read(length))
            if not isinstance(packet, dict) or packet.get("jsonrpc") != "2.0":
                return self.respond(400)
            method = packet.get("method")
            if method == "notifications/initialized" and "id" not in packet:
                return self.respond(202)
            rid = packet.get("id")
            if type(rid) not in (str, int):
                return self.respond(400)
            reply = {"jsonrpc": "2.0", "id": rid}
            if method == "initialize":
                reply["result"] = {"protocolVersion": VERSION, "capabilities": {"tools": {}},
                                   "serverInfo": {"name": "enmesh-freecad", "version": "1"}}
            elif method == "ping":
                reply["result"] = {}
            elif method == "tools/list":
                self.server.worker.check_ready()
                reply["result"] = {"tools": [
                    {"name": name, "inputSchema": {"type": "object", "properties": SCHEMAS[op],
                     "required": list(SCHEMAS[op]), "additionalProperties": False}}
                    for op, name in TOOLS.items()]}
            elif method == "tools/call":
                params = packet.get("params")
                if not isinstance(params, dict):
                    return self.respond(400)
                op = next((op for op, name in TOOLS.items() if name == params.get("name")), None)
                args = params.get("arguments")
                if not op or not isinstance(args, dict) or set(args) != set(SCHEMAS[op]):
                    reply["error"] = {"code": -32602, "message": "Invalid CAD tool or arguments"}
                else:
                    try:
                        value = self.server.worker._request({"operation": op, **args})
                    except CadWorkerError as exc:
                        value = {"ok": False, "error": str(exc)[:500]}
                    reply["result"] = {"content": [{"type": "text", "text": "CAD operation finished."}],
                                       "structuredContent": value, "isError": not value["ok"]}
            else:
                reply["error"] = {"code": -32601, "message": "Method not found"}
            self.respond(200, reply)
        except (ValueError, UnicodeError, socket.timeout):
            self.respond(400)
        except CadWorkerError:
            self.respond(503)
        finally:
            self.server.slots.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    args = parser.parse_args()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.cert, args.key)
    with ThreadingHTTPServer((args.listen, args.port), Handler) as server:
        server.authorization = ("Bearer " + token()).encode()
        server.worker = CadWorker.from_env()
        server.slots = threading.BoundedSemaphore(2)
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        server.serve_forever()


if __name__ == "__main__":
    main()
