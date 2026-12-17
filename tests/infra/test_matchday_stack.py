"""MatchdayStack is empty in Phase 0; it must synthesize and stay in eu-central-1."""

import aws_cdk as cdk
from aws_cdk.assertions import Template

from infra.app import build_app


def test_matchday_stack_synthesizes_empty_in_frankfurt():
    app = build_app(cdk.App(context={"budgetEmail": "test@example.com"}))
    stack = app.node.find_child("MatchdayStack")

    assert stack.region == "eu-central-1"
    assert Template.from_stack(stack).to_json().get("Resources", {}) == {}
