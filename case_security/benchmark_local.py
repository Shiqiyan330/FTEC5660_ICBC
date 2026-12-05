"""Measure local metadata transport and document preflight as separate stages."""

import argparse
import concurrent.futures
import hashlib
import hmac
import http.client
import json
import math
import os
import platform
import secrets
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .policy import CasePolicy


CASE = "benchmark-case"
PATH = f"/v1/cases/{CASE}/ingest/check"
BODY = b'{"file_type":"pdf","size_bytes":12345}'
RESULT = {"decision": "eligible", "reason": "local_preflight_required", "forwarded": False}
FIXTURES = ("Simulation3031_Credit_Assessment.docx", "03031.pdf", "0303_financials.xlsx")


def metadata_check(payload, authorization, token):
    token_digest = hashlib.sha256(token).digest()
    scheme, _, supplied = authorization.partition(" ")
    if scheme.casefold() != "bearer" or not hmac.compare_digest(hashlib.sha256(supplied.encode()).digest(), token_digest):
        return 401
    if len(payload) > 4096:
        return 413
    try:
        data = json.loads(payload)
    except ValueError:
        return 400
    if not isinstance(data, dict) or set(data) != {"file_type", "size_bytes"}:
        return 400
    if data["file_type"] not in ("pdf", "docx", "xlsx"):
        return 415
    size = data["size_bytes"]
    if type(size) is not int or not 1 <= size <= 32 << 20:
        return 413
    return 200


def summarize(samples, elapsed):
    ordered = sorted(samples)
    return {"requests": len(samples), "requests_per_second": round(len(samples) / elapsed, 1), **{
        name: round(ordered[math.ceil(quantile * len(samples)) - 1] / 1e6, 4)
        for name, quantile in (("p50_ms", .50), ("p95_ms", .95), ("p99_ms", .99))
    }}


def measure(workers, requests_per_worker, measure_worker):
    barrier = threading.Barrier(workers + 1)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = [pool.submit(measure_worker, barrier, requests_per_worker) for _ in range(workers)]
        started = time.perf_counter()
        barrier.wait(timeout=10)
        samples = [sample for job in jobs for sample in job.result()]
        return summarize(samples, time.perf_counter() - started)


def python_server(token):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.request.settimeout(5)
            super().setup()

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "-1"))
            if self.path != PATH or self.headers.get("Content-Type") != "application/json" or not 0 <= size <= 4096:
                self.send_error(400)
                return
            status = metadata_check(self.rfile.read(size), self.headers.get("Authorization", ""), token)
            if status != 200:
                self.send_error(status)
                return
            content = (json.dumps(RESULT, separators=(",", ":")) + "\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_):
            # Discard the request line and match the audit-only benchmark output.
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    return server, worker


def metadata_http(port, token):
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token.decode()}

    def run(barrier, count):
        with Connection(port) as connection:
            connection.connect()
            barrier.wait(timeout=10)
            samples = []
            for _ in range(count):
                started = time.perf_counter_ns()
                connection.request("POST", PATH, BODY, headers)
                response = connection.getresponse()
                data = json.loads(response.read())
                if response.status != 200 or data != RESULT:
                    raise RuntimeError("unexpected_metadata_response")
                samples.append(time.perf_counter_ns() - started)
            return samples

    return run


class Connection(http.client.HTTPConnection):
    def __init__(self, port):
        super().__init__("127.0.0.1", port, timeout=5)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def metadata_direct(token):
    auth = "Bearer " + token.decode()

    def run(barrier, count):
        barrier.wait(timeout=10)
        samples = []
        for _ in range(count):
            started = time.perf_counter_ns()
            if metadata_check(BODY, auth, token) != 200:
                raise RuntimeError("unexpected_metadata_response")
            samples.append(time.perf_counter_ns() - started)
        return samples

    return run


def wait_ready(port, process):
    for _ in range(25):
        if process.poll() is not None:
            raise RuntimeError("gateway_exited")
        try:
            with Connection(port) as connection:
                connection.request("GET", "/healthz")
                response = connection.getresponse()
                if response.status == 200 and json.loads(response.read())["reason"] == "shadow_mode":
                    return
        except (ConnectionError, socket.timeout):
            time.sleep(.1)
    raise RuntimeError("gateway_readiness_timeout")


def file_preflight(source_root, repeats=20):
    policy = CasePolicy(CASE, source_root, FIXTURES)
    results = {}
    for name in FIXTURES:
        policy.read_file(name)
        started = time.perf_counter()
        samples = []
        for _ in range(repeats):
            before = time.perf_counter_ns()
            policy.read_file(name)
            samples.append(time.perf_counter_ns() - before)
        results[Path(name).suffix.lstrip(".")] = {
            "bytes": policy.resolve_file(name).stat().st_size,
            **summarize(samples, time.perf_counter() - started),
        }
    content = "Reporting period FY2026; customer service: review-team@example.test; current ratio: 1.50."
    text_check = lambda: policy.review_text(content)
    text_check()
    before = time.perf_counter()
    samples = []
    for _ in range(1000):
        started = time.perf_counter_ns()
        text_check()
        samples.append(time.perf_counter_ns() - started)
    return {"pinned_public_files": results, "synthetic_text": summarize(samples, time.perf_counter() - before)}


def benchmark(gateway, workers, iterations):
    token = secrets.token_urlsafe(32).encode()
    with socket.socket() as allocated:
        allocated.bind(("127.0.0.1", 0))
        port = allocated.getsockname()[1]
    environment = dict(os.environ, TRACECRED_GATEWAY_CASE=CASE,
                       TRACECRED_GATEWAY_TOKEN=token.decode(), TRACECRED_GATEWAY_PORT=str(port))
    environment.pop("TRACECRED_GATEWAY_PROVIDER_ALIASES", None)
    with subprocess.Popen([str(gateway.resolve())], env=environment, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0) as process:
        server = reference_thread = None
        try:
            wait_ready(port, process)
            server, reference_thread = python_server(token)
            routes = {"go_shadow_http": metadata_http(port, token),
                      "python_reference_http": metadata_http(server.server_port, token),
                      "python_direct_check": metadata_direct(token)}
            results = {}
            for concurrency in workers:
                summaries = {}
                for label, route in routes.items():
                    measure(concurrency, min(50, iterations), route)
                    summaries[label] = measure(concurrency, iterations, route)
                results[str(concurrency)] = summaries
            return results
        finally:
            if server:
                server.shutdown()
                server.server_close()
                reference_thread.join(timeout=5)
            process.terminate()
            process.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", type=Path, required=True, help="locally built Go shadow binary")
    parser.add_argument("--iterations", type=int, default=500)
    parser.add_argument("--workers", nargs="+", type=int, default=[1, 4, 8])
    parser.add_argument("--source-root", type=Path, default=Path("data"))
    args = parser.parse_args()
    if not 10 <= args.iterations <= 25_000 or any(not 1 <= count <= 8 for count in args.workers):
        parser.error("--iterations must be 10–25000 and each concurrency must be 1–8")
    output = {
        "scope": "loopback keep-alive HTTP metadata, direct validation, and warm file preflight",
        "python": platform.python_version(), "os": platform.system(), "logical_cores": os.cpu_count(),
        "payload_bytes": len(BODY), "requests_per_worker": args.iterations,
        "metadata": benchmark(args.gateway, args.workers, args.iterations),
        "preflight": file_preflight(args.source_root),
    }
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
