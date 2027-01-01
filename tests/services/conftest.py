"""Fixtures shared by the service tests: moto S3 and DynamoDB, and a processor on top."""

from tests.services.test_processor import aws, events, processor  # noqa: F401
