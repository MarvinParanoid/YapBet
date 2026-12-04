"""TEST-ONLY SMTP relay for the disposable deploy test stack: STARTTLS, AUTH PLAIN, accepts every message and
appends one JSON line (recipient count, authenticated, encrypted) to stdout.  Stdlib only; never used in production."""

import base64
import json
import socket
import ssl
import threading

CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
CTX.load_cert_chain("/sink/ca.pem", "/sink/key.pem")


def session(raw: socket.socket) -> None:
    raw.settimeout(15)
    conn, enc, user, rcpts = raw, False, None, 0
    try:
        f = conn.makefile("rwb", buffering=0)
        say = lambda t: f.write(t.encode() + b"\r\n")  # noqa: E731
        say("220 smtpsink ESMTP")
        while True:
            line = f.readline().decode().rstrip("\r\n")
            if not line:
                return
            cmd = line.upper()
            if cmd.startswith("EHLO"):
                for e in ("250-smtpsink", "250-SIZE 1000000") + (("250-AUTH PLAIN",) if enc else ("250-STARTTLS",)):
                    say(e)
                say("250 8BITMIME")
            elif cmd == "STARTTLS":
                say("220 go ahead")
                f.close()
                conn = CTX.wrap_socket(conn, server_side=True)
                f, enc = conn.makefile("rwb", buffering=0), True
            elif cmd.startswith("AUTH PLAIN"):
                user = base64.b64decode(line.split(" ", 2)[2]).decode().split("\0")[1]
                say("235 ok")
            elif cmd.startswith("MAIL FROM"):
                rcpts = 0
                say("250 ok")
            elif cmd.startswith("RCPT TO"):
                rcpts += 1
                say("250 ok")
            elif cmd == "DATA":
                say("354 end with <CRLF>.<CRLF>")
                while f.readline() not in (b".\r\n", b""):
                    pass
                print(json.dumps({"delivered": rcpts, "auth": user is not None, "tls": enc}), flush=True)
                say("250 queued")
            elif cmd == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")
    except (OSError, ssl.SSLError):
        return
    finally:
        conn.close()


srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("0.0.0.0", 2525))
srv.listen(8)
print("smtpsink listening", flush=True)
while True:
    c, _ = srv.accept()
    threading.Thread(target=session, args=(c,), daemon=True).start()
