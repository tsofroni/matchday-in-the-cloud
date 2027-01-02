"""Shared test setup: fake AWS credentials and Powertools settings, never real AWS."""

import os
from pathlib import Path

os.environ.update(
    {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SECURITY_TOKEN": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_DEFAULT_REGION": "eu-central-1",
        "AWS_REGION": "eu-central-1",
        "POWERTOOLS_TRACE_DISABLED": "true",
        "POWERTOOLS_SERVICE_NAME": "test",
        "POWERTOOLS_METRICS_NAMESPACE": "MatchdayTest",
    }
)
os.environ.pop("AWS_PROFILE", None)
# CDK tests synthesize CoreStack with a stub instead of the real commentary layer (make layers).
os.environ["MATCHDAY_COMMENTARY_LAYER"] = str(
    Path(__file__).parent / "fixtures" / "commentary_layer_stub"
)
