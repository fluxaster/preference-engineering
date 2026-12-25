"""Loopback transport with no proxy or redirect handling."""
from collections import namedtuple
from http.client import HTTPConnection, HTTPException
import json
from urllib.parse import urlsplit

from .db import encode as canonical

Usage = namedtuple("Usage", "input cached output")


class ModelError(RuntimeError):
    pass


class TransportUnavailable(ModelError):
    pass


class _Client:
    def __init__(self, endpoint, *, timeout, api_key, allow_remote):
        dest = urlsplit(endpoint)
        if api_key or allow_remote or dest.hostname not in ("127.0.0.1", "::1"):
            raise ValueError("loopback required")
        self.conn = HTTPConnection(dest.hostname, dest.port, timeout=timeout)

    def request(self, body=None, *, suffix):
        try:
            data = canonical(body).encode() if body else None
            self.conn.request("POST" if body else "GET", suffix, data, {"Content-Type":"application/json"})
            response = self.conn.getresponse()
            if response.status != 200:
                raise TransportUnavailable(str(response.status))
            return json.loads(response.read(2**20))
        except (HTTPException, OSError, ValueError) as e:
            raise TransportUnavailable(type(e).__name__) from e
        finally:
            self.conn.close()
