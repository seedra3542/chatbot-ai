"""A small HTTP client for the Mimir API, used by the Phase 5 live test. Standard library only.

Client.call() sends one JSON request. EventReader reads a Server-Sent Events stream (GET /v1/streams/{id}/events)
with http.client, so the test can stop reading at any point and drop the connection, like a phone losing signal.
Every event gets the time it arrived (time.perf_counter()).
"""
import http.client
import json
import socket
import time
import uuid


def new_cmid():
    return uuid.uuid4().hex


class Client:
    def __init__(self, port, token, host="127.0.0.1", timeout=60):
        self.port = port
        self.token = token
        self.host = host
        self.timeout = timeout

    def call(self, method, path, body=None, headers=None, raw=None, content_type=None, auth=True):
        """(status, data or None, response headers). data is the parsed JSON body, or the raw bytes."""
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        h = dict(headers or {})
        if auth and self.token:
            h["Authorization"] = "Bearer " + self.token
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        elif raw is not None:
            payload = raw
            h["Content-Type"] = content_type or "application/octet-stream"
        try:
            conn.request(method, path, body=payload, headers=h)
            r = conn.getresponse()
            data = r.read()
            ctype = r.getheader("Content-Type") or ""
            if "json" in ctype and data:
                data = json.loads(data)
            return r.status, data, dict(r.getheaders())
        finally:
            conn.close()

    def events(self, stream_id, last_event_id=None, after=None):
        return EventReader(self, stream_id, last_event_id=last_event_id, after=after)


class Event:
    def __init__(self, id, name, data, at):
        self.id = id
        self.name = name
        self.data = data
        self.at = at

    def as_dict(self):
        return {"id": self.id, "name": self.name, "data": self.data, "at": self.at}


class EventReader:
    """Opens the event stream on construction. next_event() returns the next Event (pings and retry lines are
    skipped), or None when the server closed the stream. drop() closes the socket without saying goodbye."""

    def __init__(self, client, stream_id, last_event_id=None, after=None, timeout=300):
        self.conn = http.client.HTTPConnection(client.host, client.port, timeout=timeout)
        h = {"Authorization": "Bearer " + client.token, "Accept": "text/event-stream"}
        if last_event_id is not None:
            h["Last-Event-ID"] = str(last_event_id)
        path = f"/v1/streams/{stream_id}/events"
        if after is not None:
            path += f"?after={after}"
        self.opened_at = time.perf_counter()
        self.conn.request("GET", path, headers=h)
        self.resp = self.conn.getresponse()
        self.status = self.resp.status
        self.retry = None
        self.pings = 0
        if self.status != 200:
            self.body = self.resp.read()
            self.conn.close()

    def next_event(self):
        if self.status != 200:
            return None
        ev_id, name, data = None, "message", []
        while True:
            try:
                raw = self.resp.readline()
            except (OSError, http.client.HTTPException, ValueError):
                return None
            if not raw:
                return None
            line = raw.decode("utf-8").rstrip("\r\n")
            if line == "":
                if data:
                    d = json.loads("\n".join(data))
                    return Event(int(ev_id) if ev_id is not None else None, name, d, time.perf_counter())
                ev_id, name, data = None, "message", []
                continue
            if line.startswith(":"):
                self.pings += 1
                continue
            field, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if field == "id":
                ev_id = value
            elif field == "event":
                name = value
            elif field == "data":
                data.append(value)
            elif field == "retry":
                self.retry = int(value)

    def read_until(self, stop):
        """Read events until stop(event) is true or the stream ends. Returns the list (including the last)."""
        out = []
        while True:
            e = self.next_event()
            if e is None:
                return out
            out.append(e)
            if stop(e):
                return out

    def read_all(self):
        return self.read_until(lambda e: e.name == "done")

    def drop(self):
        """Lose the connection mid-stream (no clean HTTP close)."""
        try:
            sock = self.conn.sock
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.conn.close()

    def close(self):
        self.conn.close()
