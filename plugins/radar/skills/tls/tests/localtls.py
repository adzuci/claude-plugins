"""Test helper: small TLS and TCP servers on 127.0.0.1 for the tests and for recording fixtures. Not used by the skill."""
import os
import socket
import ssl
import subprocess
import threading
import time
import warnings

V = {"1.0": ssl.TLSVersion.TLSv1, "1.1": ssl.TLSVersion.TLSv1_1, "1.2": ssl.TLSVersion.TLSv1_2, "1.3": ssl.TLSVersion.TLSv1_3}
RESPONSE = (b"HTTP/1.1 200 OK\r\nStrict-Transport-Security: max-age=31536000\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")


def make_cert(openssl, folder, name, kind="ec", days=365):
    """Self-signed test certificate in a temp folder. Returns (cert path, key path)."""
    cert, key = os.path.join(folder, "%s-%s-%d.crt" % (name, kind, days)), os.path.join(folder, "%s-%s-%d.k" % (name, kind, days))
    alg = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256"] if kind == "ec" else ["-newkey", "rsa:2048"]
    subprocess.run([openssl, "req", "-x509"] + alg + ["-nodes", "-keyout", key, "-out", cert, "-days", str(days),
                    "-subj", "/CN=" + name, "-addext", "subjectAltName=DNS:" + name],
                   check=True, capture_output=True, stdin=subprocess.DEVNULL)
    return cert, key


class LocalTLS:
    """Threaded TLS server that counts connections. hang=True accepts TCP and never answers."""

    def __init__(self, cert=None, key=None, lo="1.2", hi="1.3", groups=None, hang=False):
        self.hang, self.connections, self.active, self.max_active = hang, 0, 0, 0
        self.lock, self.stop = threading.Lock(), threading.Event()
        self.ctx = None
        if not hang:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.minimum_version, ctx.maximum_version = V[lo], V[hi]
                ctx.set_ciphers("ALL:@SECLEVEL=0")
                ctx.load_cert_chain(cert, key)
                if groups:
                    ctx.set_groups(groups)
            self.ctx = ctx
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with self.lock:
                self.connections += 1
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            if self.hang:
                conn.settimeout(30)
                while conn.recv(4096):      # hold the connection open, silent, until the client gives up
                    pass
                return
            conn.settimeout(5)
            tls = self.ctx.wrap_socket(conn, server_side=True)
            if tls.recv(4096):
                tls.sendall(RESPONSE)
            time.sleep(0.05)
            tls.close()
        except (OSError, ssl.SSLError):
            pass
        finally:
            with self.lock:
                self.active -= 1
            try:
                conn.close()
            except OSError:
                pass

    def close(self):
        self.stop.set()
        self.sock.close()
