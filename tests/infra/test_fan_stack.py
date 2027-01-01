"""FanStack: private site bucket behind CloudFront, within the flat-rate Free plan's rules."""

import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from infra.app import build_app

# AWS managed cache policy "CachingOptimized"; the Free plan allows managed policies only.
CACHING_OPTIMIZED = "658327ea-f89d-4fab-a63d-7e88639e58f6"


def fan_template(**context) -> Template:
    app = build_app(cdk.App(context={"budgetEmail": "test@example.com", **context}))
    return Template.from_stack(app.node.find_child("FanStack"))


@pytest.fixture(scope="module")
def template() -> Template:
    return fan_template()


def distribution_config(template: Template) -> dict:
    (distribution,) = template.find_resources("AWS::CloudFront::Distribution").values()
    return distribution["Properties"]["DistributionConfig"]


def test_only_bucket_distribution_and_wiring(template):
    types = sorted({r["Type"] for r in template.to_json()["Resources"].values()})
    assert types == [
        "AWS::CloudFront::Distribution",
        "AWS::CloudFront::OriginAccessControl",
        "AWS::Lambda::Permission",
        "AWS::S3::Bucket",
        "AWS::S3::BucketPolicy",
        "AWS::SSM::Parameter",
    ]


def test_site_bucket_is_private_and_tls_only(template):
    template.has_resource_properties(
        "AWS::S3::Bucket",
        {
            "PublicAccessBlockConfiguration": {
                "BlockPublicAcls": True,
                "BlockPublicPolicy": True,
                "IgnorePublicAcls": True,
                "RestrictPublicBuckets": True,
            }
        },
    )
    policy = json.dumps(template.find_resources("AWS::S3::BucketPolicy"))
    assert "aws:SecureTransport" in policy
    assert "cloudfront.amazonaws.com" in policy


def test_both_origins_use_origin_access_control_and_no_oai(template):
    template.resource_count_is("AWS::CloudFront::CloudFrontOriginAccessIdentity", 0)
    origin_types = sorted(
        oac["Properties"]["OriginAccessControlConfig"]["OriginAccessControlOriginType"]
        for oac in template.find_resources("AWS::CloudFront::OriginAccessControl").values()
    )
    assert origin_types == ["lambda", "s3"]
    origins = distribution_config(template)["Origins"]
    assert len(origins) == 2
    assert all("OriginAccessControlId" in origin for origin in origins)


def test_only_managed_cache_policies(template):
    template.resource_count_is("AWS::CloudFront::CachePolicy", 0)
    template.resource_count_is("AWS::CloudFront::ResponseHeadersPolicy", 0)
    template.resource_count_is("AWS::CloudFront::OriginRequestPolicy", 0)
    config = distribution_config(template)
    behaviors = [config["DefaultCacheBehavior"], *config["CacheBehaviors"]]
    assert {b["CachePolicyId"] for b in behaviors} == {CACHING_OPTIMIZED}
    assert all(b["ViewerProtocolPolicy"] == "redirect-to-https" for b in behaviors)
    assert len(behaviors) <= 5


def test_api_path_goes_to_the_catchup_url_read_only(template):
    config = distribution_config(template)
    (api,) = config["CacheBehaviors"]
    assert api["PathPattern"] == "/api/*"
    assert sorted(api["AllowedMethods"]) == ["GET", "HEAD"]
    catchup = next(o for o in config["Origins"] if o["Id"] == api["TargetOriginId"])
    assert catchup["CustomOriginConfig"]["OriginProtocolPolicy"] == "https-only"
    # The domain comes from CoreStack's SSM parameter, resolved at deploy time.
    assert "catchup-url-domain" in json.dumps(template.to_json()["Parameters"])
    assert config["DefaultRootObject"] == "index.html"


def test_only_this_distribution_may_invoke_the_catchup_url(template):
    permissions = template.find_resources("AWS::Lambda::Permission")
    actions = sorted(p["Properties"]["Action"] for p in permissions.values())
    assert actions == ["lambda:InvokeFunction", "lambda:InvokeFunctionUrl"]
    for permission in permissions.values():
        props = permission["Properties"]
        assert props["Principal"] == "cloudfront.amazonaws.com"
        assert "distribution/" in json.dumps(props["SourceArn"])
        assert "function:matchday-catchup" in json.dumps(props["FunctionName"])
    invoke = next(p for p in permissions.values() if p["Properties"]["Action"].endswith("Function"))
    assert invoke["Properties"]["InvokedViaFunctionUrl"] is True


def test_web_acl_is_kept_only_when_given():
    assert "WebACLId" not in distribution_config(fan_template())
    arn = "arn:aws:wafv2:us-east-1:111111111111:global/webacl/CreatedByCloudFront-x/abc"
    assert distribution_config(fan_template(fanWebAclArn=arn))["WebACLId"] == arn


def test_no_cross_stack_references_and_no_custom_resources(template):
    text = json.dumps(template.to_json())
    assert "Fn::ImportValue" not in text
    assert "Custom::" not in text


def test_names_for_make_web_up_are_in_ssm(template):
    names = sorted(
        p["Properties"]["Name"] for p in template.find_resources("AWS::SSM::Parameter").values()
    )
    assert names == [
        "/matchday/fan-distribution-id",
        "/matchday/fan-domain",
        "/matchday/fan-site-bucket-name",
    ]


def test_project_tag_on_the_distribution(template):
    template.has_resource_properties(
        "AWS::CloudFront::Distribution",
        {"Tags": Match.array_with([{"Key": "project", "Value": "matchday"}])},
    )
