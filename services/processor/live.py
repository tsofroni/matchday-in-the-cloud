"""Publishing to the AppSync Events API: the processor's last hop towards the fan page.

One HTTP POST per message to https://{http domain}/event, signed with SigV4 (service "appsync")
using the function's own role. The channel namespace accepts IAM for publishing only; browsers
subscribe with the public API key and cannot publish (ADR 0006).

No SDK call exists for this yet, so the request is built with botocore's signer and sent with
urllib, both already in the Lambda runtime.
"""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable
from typing import Any

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

TIMEOUT_SECONDS = 2


class LivePublishError(RuntimeError):
    """AppSync did not accept the message."""


def _urlopen(request: urllib.request.Request, timeout: float) -> bytes:
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 (https only)
        return response.read()


class LivePublisher:
    def __init__(
        self,
        http_domain: str | None,
        *,
        region: str | None = None,
        credentials=None,
        opener: Callable[[urllib.request.Request, float], bytes] = _urlopen,
    ):
        self.http_domain = http_domain
        self.region = region or os.environ.get("AWS_REGION", "eu-central-1")
        self._credentials = credentials
        self._opener = opener

    @property
    def enabled(self) -> bool:
        return bool(self.http_domain)

    def _signed_request(self, body: bytes) -> urllib.request.Request:
        url = f"https://{self.http_domain}/event"
        credentials = self._credentials or boto3.Session().get_credentials()
        aws_request = AWSRequest(
            method="POST",
            url=url,
            data=body,
            headers={"Content-Type": "application/json", "Host": self.http_domain},
        )
        SigV4Auth(credentials.get_frozen_credentials(), "appsync", self.region).add_auth(
            aws_request
        )
        return urllib.request.Request(
            url, data=body, headers=dict(aws_request.headers.items()), method="POST"
        )

    def publish(self, channel: str, message: dict[str, Any]) -> bool:
        """Send one message to the channel. False if publishing is switched off (no domain)."""
        if not self.enabled:
            return False
        body = json.dumps(
            {"channel": channel, "events": [json.dumps(message, separators=(",", ":"))]},
            separators=(",", ":"),
        ).encode()
        response = json.loads(self._opener(self._signed_request(body), TIMEOUT_SECONDS) or b"{}")
        if response.get("failed"):
            raise LivePublishError(f"AppSync rejected the message: {response['failed']}")
        return True
