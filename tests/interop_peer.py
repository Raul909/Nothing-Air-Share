"""Peer for the Kotlin<->Python interop test (ProtoTest.interopWithPython).

    interop_peer.py server <port> <pin>   act as the Mac: accept a session, a file
                                          transfer and a wrong-PIN attempt
    interop_peer.py client <port> <pin>   act as the Mac sending a file to the phone
"""

import io
import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import airshare_proto as p  # noqa: E402


def serve(port, pin):
    secret = p.pin_secret(pin)
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    print("READY", flush=True)

    conn, _ = srv.accept()
    ch, purpose = p.server_handshake(conn, secret)
    assert purpose == p.PURPOSE_SESSION, purpose
    hello = ch.recv_json()
    assert hello == {"type": "hello", "name": "kotlin"}, hello
    ch.send_json({"type": "hello", "name": "python"})
    conn.close()

    conn, _ = srv.accept()
    ch, purpose = p.server_handshake(conn, secret)
    assert purpose == p.PURPOSE_FILE, purpose
    offer = ch.recv_json()
    ch.send_json({"type": "accept"})
    sha = p.receive_file_data(ch, offer["size"], io.BytesIO())
    ch.send_json({"type": "saved", "name": sha})
    conn.close()

    conn, _ = srv.accept()
    try:
        p.server_handshake(conn, secret)
        raise SystemExit("wrong PIN was accepted")
    except p.AuthError:
        pass
    conn.close()


def send(port, pin):
    payload = os.urandom(512 * 1024 + 9)
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        ch = p.client_handshake(s, p.pin_secret(pin), p.PURPOSE_FILE)
        result = p.send_file(ch, io.BytesIO(payload), "p.bin", len(payload), "python")
    if not result.ok:
        raise SystemExit(f"transfer failed: {result}")
    print("SENT OK", flush=True)


if __name__ == "__main__":
    mode, port, pin = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    serve(port, pin) if mode == "server" else send(port, pin)
