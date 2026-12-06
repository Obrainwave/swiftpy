"""
SwiftPY asynchronous outbound HTTP client package.
"""

from __future__ import annotations

from swiftpy.http.client.batch import HttpBatch
from swiftpy.http.client.exceptions import (
    BatchInProgressException,
    ConnectionException,
    HttpClientException,
    RequestException,
)
from swiftpy.http.client.facade import Http
from swiftpy.http.client.fake import FakeSequence, HttpFake
from swiftpy.http.client.manager import HttpClientManager
from swiftpy.http.client.pending_request import PendingRequest, ReadableStream
from swiftpy.http.client.pool import HttpPool, PooledRequest, PoolPendingRequest
from swiftpy.http.client.request import HttpRequest
from swiftpy.http.client.response import HttpResponse

__all__ = [
    "BatchInProgressException",
    "ConnectionException",
    "FakeSequence",
    "Http",
    "HttpBatch",
    "HttpClientException",
    "HttpClientManager",
    "HttpFake",
    "HttpPool",
    "HttpRequest",
    "HttpResponse",
    "PendingRequest",
    "PoolPendingRequest",
    "PooledRequest",
    "ReadableStream",
    "RequestException",
]
