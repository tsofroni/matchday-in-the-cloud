"""FanStack: the public fan page, one private S3 bucket behind one CloudFront distribution.

Its own stack because the distribution is tied to things CloudFormation does not manage (ADR 0006):
you subscribe it to CloudFront's flat-rate Free plan in the console, which attaches a WAF web ACL
(with the IP rate limit) in us-east-1. Deploys of CoreStack therefore never touch it, and once the
web ACL exists, pass its ARN as context fanWebAclArn so a redeploy of this stack keeps it.

Free plan rules followed here: origin access control (no OAI), managed cache policies only (no
custom cache or response-header policies), fewer than 5 cache behaviors.

- /          S3 origin (web/, uploaded by `make web-up`), cached, HTTPS only.
- /api/*     the catch-up Lambda's function URL (from SSM, written by CoreStack), GET and HEAD,
             cached as long as the Lambda says (2 seconds).

Nothing here bills per hour. The page's live updates do not pass through CloudFront: browsers
open a WebSocket to the AppSync Events API in CoreStack directly.
"""

from aws_cdk import ArnFormat, CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm
from constructs import Construct

from infra.stacks.names import (
    CATCHUP_FUNCTION_NAME,
    CATCHUP_URL_DOMAIN_PARAM,
    FAN_DISTRIBUTION_ID_PARAM,
    FAN_DOMAIN_PARAM,
    FAN_SITE_BUCKET_PARAM,
)


class FanStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        web_acl_arn: str | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self.site_bucket = s3.Bucket(
            self,
            "SiteBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            # A few small files; `make web-up` puts them back at any time. Empty it before a
            # destroy (setup guide), no auto-delete helper Lambda.
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Resolved at deploy time from CoreStack's parameter: no cross-stack export (ADR 0004).
        catchup_domain = ssm.StringParameter.value_for_string_parameter(
            self, CATCHUP_URL_DOMAIN_PARAM
        )
        catchup_oac = cloudfront.FunctionUrlOriginAccessControl(
            self,
            "CatchUpOriginAccessControl",
            description="CloudFront signs every request to the catch-up function URL",
            signing=cloudfront.Signing.SIGV4_ALWAYS,
        )
        catchup_origin = origins.HttpOrigin(
            catchup_domain,
            protocol_policy=cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
            origin_access_control_id=catchup_oac.origin_access_control_id,
        )

        self.distribution = cloudfront.Distribution(
            self,
            "Distribution",
            comment="Matchday in the Cloud: fan page",
            default_root_object="index.html",
            web_acl_id=web_acl_arn or None,
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(self.site_bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
                allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
                compress=True,
            ),
            additional_behaviors={
                "/api/*": cloudfront.BehaviorOptions(
                    origin=catchup_origin,
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                    # The cache key is the path (/api/matches/<id>); the Lambda's
                    # Cache-Control max-age=2 decides how long an answer is reused.
                    cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
                    allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
                    compress=True,
                )
            },
        )

        # The function URL only accepts requests CloudFront signed for this distribution. Function
        # URLs need both actions; InvokeFunction only when it comes through the URL.
        function_arn = self.format_arn(
            service="lambda",
            resource="function",
            resource_name=CATCHUP_FUNCTION_NAME,
            arn_format=ArnFormat.COLON_RESOURCE_NAME,
        )
        distribution_arn = self.format_arn(
            service="cloudfront",
            region="",
            resource="distribution",
            resource_name=self.distribution.distribution_id,
        )
        lambda_.CfnPermission(
            self,
            "CatchUpUrlFromCloudFront",
            action="lambda:InvokeFunctionUrl",
            function_name=function_arn,
            principal="cloudfront.amazonaws.com",
            source_arn=distribution_arn,
        )
        lambda_.CfnPermission(
            self,
            "CatchUpInvokeFromCloudFront",
            action="lambda:InvokeFunction",
            function_name=function_arn,
            principal="cloudfront.amazonaws.com",
            source_arn=distribution_arn,
            invoked_via_function_url=True,
        )

        # For `make web-up` and `make fan-url`.
        for construct_id, name, value in (
            ("SiteBucketParam", FAN_SITE_BUCKET_PARAM, self.site_bucket.bucket_name),
            ("DistributionIdParam", FAN_DISTRIBUTION_ID_PARAM, self.distribution.distribution_id),
            ("DomainParam", FAN_DOMAIN_PARAM, self.distribution.distribution_domain_name),
        ):
            ssm.StringParameter(self, construct_id, parameter_name=name, string_value=value)

        CfnOutput(self, "FanPageUrl", value=f"https://{self.distribution.distribution_domain_name}")
        CfnOutput(self, "SiteBucketName", value=self.site_bucket.bucket_name)
        CfnOutput(self, "DistributionId", value=self.distribution.distribution_id)
