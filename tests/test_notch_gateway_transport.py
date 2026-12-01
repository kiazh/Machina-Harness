"""The notch authenticates its direct loopback gateway connection."""

import json
import os
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


@contextmanager
def running_server(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Swift gateway client")
def test_notch_gateway_does_not_forward_credentials_and_preserves_http_auth_errors(tmp_path):
    swiftc = shutil.which("swiftc")
    if swiftc is None:
        pytest.skip("Swift compiler unavailable")
    source = Path(__file__).resolve().parents[1] / "notch/Sources/MachinaNotch/GatewayClient.swift"
    fixture = tmp_path / "fixture.swift"
    fixture.write_text(
        """
import Foundation

@main
struct GatewayFixture {
    struct Value: Decodable { let text: String }

    static func main() async throws {
        let profileJSON = #"{"key":"default","name":"Maki","persona":"","autonomyMode":"ask","sharedMemory":false,"paused":false,"createdAt":"2020-01-01T00:00:00.123456+00:00"}"#
        let profile = try JSONDecoder().decode(ResidentProfile.self, from: Data(profileJSON.utf8))
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0)!
        let born = Date(timeIntervalSince1970: 1_577_836_800)
        precondition(profile.ageInDays(at: born.addingTimeInterval(146 * 86_400 + 10),
                                      calendar: calendar) == 146)
        precondition(profile.ageInDays(at: born, calendar: calendar) == 0)
        let changeJSON = #"{"id":"00000000-0000-0000-0000-000000000001","change_id":"demo","title":"Demo","summary":"A change","status":"approved","workspace_root":"/tmp/ws","pr_url":null,"task_count":2,"done_count":1,"running_count":0,"updated_at":null,"approved_at":null,"design":"D","specs":[{"capability":"planning","text":"Spec"}]}"#
        let plan = try JSONDecoder().decode(PlanChange.self, from: Data(changeJSON.utf8))
        precondition(plan.progress == "1/2" && !plan.isDraft)
        precondition(plan.specs?.first?.capability == "planning")
        let taskJSON = #"{"id":"00000000-0000-0000-0000-000000000002","title":"Task","detail":"","status":"review","position":0,"goal_id":null,"goal_status":"active","worker_status":"complete","worker_response":"ok","worker_session_id":null,"acceptance":["It works"],"evidence":""}"#
        let task = try JSONDecoder().decode(PlanTask.self, from: Data(taskJSON.utf8))
        precondition(task.workerFinished && task.acceptance == ["It works"])
        precondition(!LocalGatewayHTTP.accepts(URL(string: "https://example.test")!))
        precondition(!LocalGatewayHTTP.accepts(URL(string: "http://localhost@127.0.0.1:8000")!))
        precondition(LocalGatewayHTTP.accepts(URL(string: "http://[::1]:8000")!))
        let gateway = GatewayClient(baseURL: URL(string: CommandLine.arguments[1])!)
        let ordinary: Value = try await gateway.call("fixture.ok")
        precondition(ordinary.text == "direct")
        try await gateway.setGoal(id: "fixture-goal", status: "paused")
        do {
            try await gateway.setGoal(id: "fixture-goal", status: "active")
            preconditionFailure("The client reported a change that the gateway did not apply")
        } catch GatewayError.rpc(let detail) {
            precondition(detail == "This task is no longer available.")
        }
        for (method, expected) in [("fixture.redirect", 307), ("fixture.unauthorized", 401)] {
            do {
                let _: Value = try await gateway.call(method)
                preconditionFailure("The gateway unexpectedly accepted \\(method)")
            } catch GatewayError.http(let status) {
                precondition(status == expected)
                if status == 401 {
                    precondition(GatewayError.connectionDetail(for: GatewayError.http(status))
                        == "Machina couldn’t verify local access.")
                }
            }
        }
    }
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "gateway-fixture"
    subprocess.run(
        [swiftc, "-swift-version", "6", str(source), str(fixture), "-o", str(binary)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    received = []

    class RedirectTarget(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            received.append(True)
            self.respond()

        def do_GET(self):
            received.append(True)
            self.respond()

        def respond(self):
            body = b'{"result":{"text":"redirected"}}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with running_server(RedirectTarget) as target_port:

        class LocalGateway(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                assert self.path == "/rpc"
                assert self.headers.get("X-Machina-Notch") == "fixture-only-token"
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if request["method"] == "fixture.redirect":
                    self.send_response(307)
                    self.send_header("Location", f"http://127.0.0.1:{target_port}/unexpected")
                    body = b""
                elif request["method"] == "fixture.unauthorized":
                    self.send_response(401)
                    body = b'{"detail":"common unauthorized response"}'
                elif request["method"] == "resident.goal.set":
                    self.send_response(200)
                    assert request["params"]["goalId"] == "fixture-goal"
                    body = json.dumps(
                        {"result": {"changed": request["params"]["status"] == "paused"}}
                    ).encode()
                else:
                    self.send_response(200)
                    body = b'{"result":{"text":"direct"}}'
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with running_server(LocalGateway) as gateway_port:
            env = dict(os.environ)
            env.pop("MACHINA_API_KEY", None)
            env["MACHINA_NOTCH_TOKEN"] = "fixture-only-token"
            result = subprocess.run(
                [str(binary), f"http://127.0.0.1:{gateway_port}"],
                env=env,
                capture_output=True,
                text=True,
                timeout=12,
            )
    assert not received, "The client forwarded a request to another origin"
    assert result.returncode == 0, result.stderr
