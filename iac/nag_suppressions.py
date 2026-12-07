"""
Centralized cdk-nag suppressions for all stacks.

Suppressions are resource-scoped (by construct path) so that new resources
added to a stack are NOT automatically covered — the PR gate will catch them.

Each suppression documents the reason and whether the finding is:
  - ACCEPTED: The current configuration is intentional and appropriate.
  - TODO: Should be addressed in a future ticket.
"""

from dataclasses import dataclass

from aws_cdk import Acknowledgment, CfnResource, Stack, Validations
from stacks.guardduty import GuardDutyStack

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ACCEPTED = "ACCEPTED"
TODO = "TODO"

# cdk-nag v3 validates after CDK turns cross-stack references into imports, so a finding on
# a common-stack bucket names its export rather than `<LogicalId.Arn>`.
_CONFIG_BUCKET_EXPORT = (
    "mermaid-api-infra-common:ExportsOutputFnGetAttMermaidApiConfigBucketB28062CDArn29E225B7"
)
_IMAGE_BACKUP_BUCKET_EXPORT = (
    "mermaid-api-infra-common:"
    "ExportsOutputFnGetAttMermaidImageProcessingBackupBucket138A6358ArnF8DFD753"
)


@dataclass(frozen=True)
class NagPackSuppression:
    """A cdk-nag finding to acknowledge (cdk-nag v3 removed its own NagPackSuppression).

    `applies_to` lists granular findings (e.g. "Action::s3:List*"); each becomes its own
    `id[finding]` acknowledgment, which v3 matches by exact string.
    """

    id: str
    reason: str
    applies_to: list[str] | None = None


def _suppress_by_path(
    stack: Stack,
    path: str,
    suppressions: list[NagPackSuppression],
) -> None:
    """Acknowledge findings on a specific construct by its path relative to the stack.

    Keeps cdk-nag v2's add_resource_suppressions_by_path semantics: `path` may name the
    L1 resource or its L2 parent (`<path>/Resource`), only that L1 is acknowledged, and an
    unmatched path raises so stale suppressions fail synth.
    """
    full_path = f"{stack.stack_name}/{path}"
    matches = [
        construct
        for construct in stack.node.find_all()
        if full_path in (construct.node.path, f"{construct.node.path}/Resource")
    ]
    if not matches:
        raise ValueError(
            f'Suppression path "/{full_path}" did not match any resource. This can occur when a '
            "resource does not exist or if a suppression is applied before a resource is created."
        )
    for construct in matches:
        resource = construct.node.default_child or construct
        if not CfnResource.is_cfn_resource(resource):
            continue
        for suppression in suppressions:
            rule_ids = (
                [f"{suppression.id}[{finding}]" for finding in suppression.applies_to]
                if suppression.applies_to
                else [suppression.id]
            )
            for rule_id in rule_ids:
                Validations.of(resource).acknowledge(
                    Acknowledgment(id=rule_id, reason=suppression.reason)
                )


def _path_exists(stack: Stack, path: str) -> bool:
    """True if a construct exists at `path` (slash-separated) relative to the stack.

    Used to gate suppressions for *optional* resources — e.g. the Slack Chatbot
    config, which is only created when both Slack workspace and channel IDs are
    set. Without this guard, cdk-nag raises "suppression path did not match any
    resource" and synth fails whenever Slack is unconfigured.
    """
    node = stack
    for segment in path.split("/"):
        child = node.node.try_find_child(segment)
        if child is None:
            return False
        node = child
    return True


# ---------------------------------------------------------------------------
# GithubAccessStack
# ---------------------------------------------------------------------------


def suppress_github_access(stack: Stack) -> None:
    _suppress_by_path(
        stack,
        "GithubAccessRole/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM4",
                reason=f"{TODO}: GithubAccessRole uses AdministratorAccess — "
                "scope down to specific CDK deployment permissions.",
                applies_to=[
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/AdministratorAccess",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "GithubPrReadPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: the PR CI role runs `cdk diff --method=template`, "
                "which reads deployed templates/stacks across all stacks. CloudFormation "
                "read actions are not resource-scopable, so they use Resource '*'; these "
                "are read-only Describe/GetTemplate/List actions, no change-set or data "
                "access.",
                applies_to=[
                    "Action::cloudformation:Describe*",
                    "Action::cloudformation:List*",
                    "Resource::*",
                    "Resource::arn:aws:ssm:us-east-1:554812291621:" "parameter/cdk-bootstrap/*",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "ClassifierReleaseMlflowPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: sagemaker-mlflow exposes no resource-level "
                "ARNs; the release role is scoped liberally to the project's "
                "SageMaker-Studio MLflow apps by design.",
                applies_to=["Action::sagemaker-mlflow:*", "Resource::*"],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "MermaidClassifierReleaseRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: release-role S3 access is prefix-scoped to "
                "dev-datamermaid-sm-data/mlflow/* (read) and "
                "mermaid-config/classifier/* (read+write); the object-level and "
                "ListBucket wildcards are the minimal set the CDK grants emit.",
                applies_to=[
                    "Action::s3:GetObject*",
                    "Action::s3:GetBucket*",
                    "Action::s3:List*",
                    "Action::s3:PutObject*",
                    "Action::s3:DeleteObject*",
                    "Action::s3:Abort*",
                    "Resource::arn:aws:s3:::dev-datamermaid-sm-data/mlflow/*",
                    "Resource::arn:aws:s3:::mermaid-config/classifier/*",
                ],
            ),
        ],
    )

    _suppress_by_path(
        stack,
        "InferenceImagePushPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: ecr:GetAuthorizationToken does not support "
                "resource-level permissions — Resource::* is required by the ECR API.",
                applies_to=["Resource::*"],
            ),
        ],
    )

    _suppress_by_path(
        stack,
        "SegmentationImagePushPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: ecr:GetAuthorizationToken does not support "
                "resource-level permissions — Resource::* is required by the ECR API.",
                applies_to=["Resource::*"],
            ),
        ],
    )


# ---------------------------------------------------------------------------
# CommonStack
# ---------------------------------------------------------------------------


def suppress_common(stack: Stack) -> None:
    # --- Secrets Manager ---
    for secret_path in ["DBCredentialsSecret/Resource", "ReportS3UserSecret/Resource"]:
        _suppress_by_path(
            stack,
            secret_path,
            [
                NagPackSuppression(
                    id="AwsSolutions-SMG4",
                    reason=f"{TODO}: Configure automatic rotation for this secret.",
                ),
            ],
        )

    # --- RDS ---
    _suppress_by_path(
        stack,
        "PostgresRdsV2/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-RDS2",
                reason=f"{TODO}: Enable storage encryption on the RDS instance. "
                "May require a migration for the existing database.",
            ),
            NagPackSuppression(
                id="AwsSolutions-RDS3",
                reason=f"{TODO}: Evaluate multi-AZ for high availability. "
                "Currently single-AZ to manage costs.",
            ),
            NagPackSuppression(
                id="AwsSolutions-RDS11",
                reason=f"{ACCEPTED}: Port obfuscation provides minimal security "
                "benefit; the database is in a private isolated subnet.",
            ),
        ],
    )

    _suppress_by_path(
        stack,
        "PostgresRdsV2/MonitoringRole/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM4",
                reason=f"{ACCEPTED}: AmazonRDSEnhancedMonitoringRole is the AWS policy "
                "for publishing Enhanced Monitoring metrics, attached by CDK.",
                applies_to=[
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AmazonRDSEnhancedMonitoringRole",
                ],
            ),
        ],
    )

    # --- CDK LogRetention Lambda (sets the RDS log export's retention) ---
    # The id hash is CDK's (checked on aws-cdk-lib 2.237.1); re-check on CDK upgrades.
    _suppress_by_path(
        stack,
        "LogRetentionaae0aa3c5b4d4f87b02d85b201efdd8a/ServiceRole/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM4",
                reason=f"{ACCEPTED}: AWSLambdaBasicExecutionRole is the standard "
                "managed policy for Lambda logging, generated by CDK.",
                applies_to=[
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "LogRetentionaae0aa3c5b4d4f87b02d85b201efdd8a/ServiceRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: CDK's LogRetention handler sets retention on log "
                "groups it does not create, so its policy is not resource-scoped.",
                applies_to=["Resource::*"],
            ),
        ],
    )

    # --- S3 Buckets ---
    s3_bucket_paths = [
        "MermaidApiBackupBucket/Resource",
        "MermaidApiConfigBucket/Resource",
        "MermaidApiDataBucket/Resource",
    ]
    for bucket_path in s3_bucket_paths:
        _suppress_by_path(
            stack,
            bucket_path,
            [
                NagPackSuppression(
                    id="AwsSolutions-S1",
                    reason=f"{TODO}: Enable server access logging on this S3 bucket.",
                ),
            ],
        )

    # mermaid-image-processing is intentionally public-read (card 2263): in dev
    # it is the image bucket the API serves to the UI as unsigned URLs, so the
    # objects must be anonymously GET-able. S2 (block public access) is therefore
    # suppressed by design; public access is granted by an out-of-band bucket
    # policy (not managed by CDK — S3 allows only one policy per bucket and CFN
    # cannot create one over an existing one), and public ACLs stay blocked.
    # S10 (TLS-only bucket policy) is suppressed too: CDK cannot attach enforce_ssl
    # here, so TLS-only access lives in the same out-of-band policy instead.
    _suppress_by_path(
        stack,
        "MermaidImageProcessingBackupBucket/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-S1",
                reason=f"{TODO}: Enable server access logging on this S3 bucket.",
            ),
            NagPackSuppression(
                id="AwsSolutions-S2",
                reason=(
                    "Intentional: this bucket serves images to the UI as unsigned "
                    "public URLs (AWS_QUERYSTRING_AUTH=False). Public access is "
                    "granted by an out-of-band bucket policy; public ACLs remain "
                    "blocked."
                ),
            ),
            NagPackSuppression(
                id="AwsSolutions-S10",
                reason=(
                    f"{ACCEPTED}: TLS-only access is enforced by the "
                    "DenyInsecureTransport statement (aws:SecureTransport=false) "
                    "in the bucket's out-of-band policy, added 2026-11-25 (card "
                    "2263). CDK cannot manage that policy, so enforce_ssl is not "
                    "set here."
                ),
            ),
        ],
    )

    # --- KMS ---
    _suppress_by_path(
        stack,
        "ecsExecKmsKey/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-KMS5",
                reason=f"{TODO}: Enable automatic key rotation on the ECS exec KMS key.",
            ),
        ],
    )

    # --- ASG Instance role (CDK-managed ECS instance policy) ---
    _suppress_by_path(
        stack,
        "AsgInstance/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: Wildcard permissions are generated by CDK "
                "for the ECS container instance role (ecs:Submit*, Resource::*).",
                applies_to=[
                    "Action::ecs:Submit*",
                    "Resource::*",
                ],
            ),
        ],
    )

    # --- ASG ---
    _suppress_by_path(
        stack,
        "ASG2/ASG",
        [
            NagPackSuppression(
                id="AwsSolutions-EC26",
                reason=f"{TODO}: Enable EBS encryption on the ASG launch template.",
            ),
            NagPackSuppression(
                id="AwsSolutions-AS3",
                reason=f"{TODO}: Configure SNS notifications for all ASG scaling events.",
            ),
        ],
    )

    # --- CDK-managed ASG drain-hook Lambda ---
    _suppress_by_path(
        stack,
        "ASG2/DrainECSHook/Function/ServiceRole/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM4",
                reason=f"{ACCEPTED}: AWSLambdaBasicExecutionRole is the standard "
                "managed policy for Lambda logging, generated by CDK.",
                applies_to=[
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "ASG2/DrainECSHook/Function/ServiceRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: Wildcard permissions for the drain-hook Lambda "
                "are CDK-generated to manage the ASG lifecycle.",
                applies_to=[
                    "Resource::*",
                    "Resource::arn:<AWS::Partition>:autoscaling:us-east-1:554812291621:autoScalingGroup:*:autoScalingGroupName/<ASG2ASG5BFD3F19>",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "ASG2/DrainECSHook/Function/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-L1",
                reason=f"{ACCEPTED}: The drain-hook Lambda runtime is managed by "
                "the CDK ECS construct and auto-updated on CDK upgrades.",
            ),
        ],
    )

    # --- ASG Lifecycle SNS Topic ---
    _suppress_by_path(
        stack,
        "ASG2/LifecycleHookDrainHook/Topic/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-SNS3",
                reason=f"{TODO}: Add aws:SecureTransport condition to the SNS topic policy.",
            ),
        ],
    )

    # --- ALB ---
    _suppress_by_path(
        stack,
        "AlbLogsBucket/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-S1",
                reason=f"{ACCEPTED}: This bucket only receives ALB log delivery; "
                "server access logs of a log bucket add little.",
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "MermaidApiLoadBalancer/SecurityGroup/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-EC23",
                reason=f"{ACCEPTED}: The ALB is internet-facing and must allow "
                "inbound traffic from 0.0.0.0/0 on ports 80/443.",
            ),
        ],
    )

    # --- VPC Flow Logs ---
    # Optional (ENABLE_VPC_FLOW_LOGS): when disabled these constructs do not exist, so
    # gate each suppression on the construct to let synth complete (and cdk-nag then
    # reports VPC7 on Vpc/Resource).
    if _path_exists(stack, "VpcFlowLogsAccessLogsBucket/Resource"):
        _suppress_by_path(
            stack,
            "VpcFlowLogsAccessLogsBucket/Resource",
            [
                NagPackSuppression(
                    id="AwsSolutions-S1",
                    reason=f"{ACCEPTED}: This bucket IS the access logs target — enabling "
                    "server access logging on it would be circular.",
                ),
            ],
        )

    if _path_exists(stack, "VpcFlowLogsRole/DefaultPolicy/Resource"):
        _suppress_by_path(
            stack,
            "VpcFlowLogsRole/DefaultPolicy/Resource",
            [
                NagPackSuppression(
                    id="AwsSolutions-IAM5",
                    reason=f"{ACCEPTED}: logs:CreateLogGroup and logs:DescribeLogGroups do not "
                    "support resource-level permissions; Resource::* is required by CloudWatch Logs.",
                    applies_to=["Resource::*"],
                ),
                NagPackSuppression(
                    id="AwsSolutions-IAM5",
                    reason=f"{ACCEPTED}: Log-stream wildcard (<LogGroup.Arn>:*) is required for "
                    "VPC Flow Logs to create and write to individual log streams.",
                    applies_to=["Resource::<VpcFlowLogsGroupC5F6A8C5.Arn>:*"],
                ),
            ],
        )

    if _path_exists(stack, "AthenaRole/DefaultPolicy/Resource"):
        _suppress_by_path(
            stack,
            "AthenaRole/DefaultPolicy/Resource",
            [
                NagPackSuppression(
                    id="AwsSolutions-IAM5",
                    reason=f"{ACCEPTED}: S3 object-level actions (GetObject/ListBucket) require "
                    "the /* wildcard on the VPC flow logs bucket.",
                    applies_to=["Resource::<VpcFlowLogsBucket3B29CF33.Arn>/*"],
                ),
                NagPackSuppression(
                    id="AwsSolutions-IAM5",
                    reason=f"{ACCEPTED}: Glue table wildcard is required to query all tables in "
                    "the vpc_flow_logs database via Athena.",
                    applies_to=[
                        "Resource::arn:aws:glue:us-east-1:554812291621:table/<VpcFlowLogsDatabase>/*"
                    ],
                ),
                NagPackSuppression(
                    id="AwsSolutions-IAM5",
                    reason=f"{ACCEPTED}: S3 object-level actions on Athena results bucket require "
                    "the /* wildcard to read/write/delete individual query result objects.",
                    applies_to=["Resource::<AthenaResultsBucket879938FA.Arn>/*"],
                ),
                NagPackSuppression(
                    id="AwsSolutions-IAM5",
                    reason=f"{ACCEPTED}: Athena reads ALB access log objects under the "
                    "access/ prefix of the ALB logs bucket; S3 object reads need the wildcard.",
                    applies_to=["Resource::<AlbLogsBucket9F12F2B8.Arn>/access/*"],
                ),
            ],
        )

    # --- CICD Bot / CDK Role Policy ---
    _suppress_by_path(
        stack,
        "CDKRolePolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: Wildcard on cdk-* roles is required for CDK "
                "bootstrapped deployments via the CICD_Bot user.",
                applies_to=[
                    "Resource::arn:aws:iam::554812291621:role/cdk-*",
                ],
            ),
        ],
    )

    # --- Report S3 User Policy ---
    _suppress_by_path(
        stack,
        "ReportS3UserPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: Wildcard on object key (/*) is required for "
                "the report user to read/write objects in the data bucket.",
                applies_to=[
                    "Resource::<MermaidApiDataBucket2DE33120.Arn>/*",
                ],
            ),
        ],
    )

    # --- Cost Anomaly Detection SNS topic ---
    _suppress_by_path(
        stack,
        "CostAlertsTopic/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-SNS2",
                reason=f"{TODO}: Encrypt the cost alerts SNS topic with a KMS CMK.",
            ),
            NagPackSuppression(
                id="AwsSolutions-SNS3",
                reason=f"{TODO}: Add aws:SecureTransport condition to the cost alerts SNS topic policy.",
            ),
        ],
    )


# ---------------------------------------------------------------------------
# StaticSiteStack
# ---------------------------------------------------------------------------


def suppress_static_site(stack: Stack) -> None:
    # --- S3 Bucket ---
    for path in ["Bucket/Resource", "Bucket/Policy/Resource"]:
        _suppress_by_path(
            stack,
            path,
            [
                NagPackSuppression(
                    id="AwsSolutions-S1",
                    reason=f"{TODO}: Enable server access logging on the static site bucket.",
                ),
                # S10 (aws:SecureTransport) is now satisfied: the bucket sets
                # enforce_ssl=True (card 2263), so the suppression is removed.
            ],
        )

    # --- CloudFront Distribution ---
    _suppress_by_path(
        stack,
        "Distribution/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-CFR1",
                reason=f"{ACCEPTED}: Geo restrictions are not required — "
                "MERMAID is a global marine-data platform.",
            ),
            NagPackSuppression(
                id="AwsSolutions-CFR2",
                reason=f"{TODO}: Evaluate adding AWS WAF to the CloudFront distribution.",
            ),
            NagPackSuppression(
                id="AwsSolutions-CFR3",
                reason=f"{TODO}: Enable CloudFront access logging.",
            ),
            NagPackSuppression(
                id="AwsSolutions-CFR7",
                reason=f"{TODO}: Migrate from Origin Access Identity (OAI) to "
                "Origin Access Control (OAC).",
            ),
        ],
    )


# ---------------------------------------------------------------------------
# ApiStack
# ---------------------------------------------------------------------------

# IAM5 findings on every API task role, dev and prod alike.
_API_TASK_ROLE_IAM5_SHARED = [
    "Action::s3:Abort*",
    "Action::s3:DeleteObject*",
    "Action::s3:GetBucket*",
    "Action::s3:GetObject*",
    "Action::s3:List*",
    # ECS Exec: ssmmessages:*Channel and logs:DescribeLogGroups don't support resource scoping.
    "Resource::*",
    "Resource::arn:<AWS::Partition>:logs:us-east-1:554812291621:log-group:mermaid-api-infra-common:ExportsOutputRefECSExecLogGroup95B1C6C87E932D48:*",
    "Resource::mermaid-api-infra-common:ExportsOutputFnGetAttMermaidApiBackupBucket3C31FBC2ArnD4FB466E/*",
    f"Resource::{_CONFIG_BUCKET_EXPORT}/*",
    "Resource::mermaid-api-infra-common:ExportsOutputFnGetAttMermaidApiDataBucket2DE33120ArnC9BE6B76/*",
    f"Resource::{_IMAGE_BACKUP_BUCKET_EXPORT}/*",
    f"Resource::{_IMAGE_BACKUP_BUCKET_EXPORT}/mermaid/*",
]

# Per-env findings, kept apart so a dev role granted a prod bucket (or the reverse) fails synth.
_API_TASK_ROLE_IAM5_BY_ENV = {
    "dev": [
        # settings.dev: image classification bucket and prefix
        "Resource::arn:<AWS::Partition>:s3:::mermaid-image-processing/mermaid/*",
        "Resource::dev-mermaid-static-site:ExportsOutputFnGetAttBucket83908E77Arn063C8555/*",
    ],
    "prod": [
        # settings.prod: image classification bucket and its test prefix
        "Resource::arn:<AWS::Partition>:s3:::coral-reef-training/mermaid/*",
        "Resource::arn:<AWS::Partition>:s3:::mermaid-image-processing/mermaid-production-test/*",
        "Resource::prod-mermaid-static-site:ExportsOutputFnGetAttBucket83908E77Arn063C8555/*",
    ],
}


def _api_task_role_iam5(env_id: str) -> NagPackSuppression:
    return NagPackSuppression(
        id="AwsSolutions-IAM5",
        reason=f"{ACCEPTED}: Wildcard permissions are generated by CDK grant helpers "
        "(grant_read_write, grant_send_messages) and scoped to specific bucket/log-group ARNs. "
        "Resource::* is the ECS Exec grant (ssmmessages channels, logs:DescribeLogGroups), "
        "which has no resource-level scoping.",
        applies_to=_API_TASK_ROLE_IAM5_SHARED + _API_TASK_ROLE_IAM5_BY_ENV[env_id],
    )


_API_ECS2_SUPPRESSION = NagPackSuppression(
    id="AwsSolutions-ECS2",
    reason=f"{ACCEPTED}: Only non-sensitive configuration values "
    "(ENV_ID, BRANCH_NAME, queue URLs, etc.) are passed as "
    "environment variables. Secrets use Secrets Manager.",
)


def _api_exec_role_iam5(env_id: str) -> NagPackSuppression:
    return NagPackSuppression(
        id="AwsSolutions-IAM5",
        reason=f"{ACCEPTED}: Execution role wildcard (Resource::*) is CDK-generated "
        "for pulling ECR images and reading Secrets Manager.",
        applies_to=[
            "Resource::*",
            f"Resource::arn:<AWS::Partition>:logs:us-east-1:554812291621:log-group:/mermaid/{env_id}/api:*",
        ],
    )


def suppress_api(stack: Stack, env_id: str) -> None:
    # Task definition groups: each has TaskRole, Resource, and ExecutionRole paths
    task_def_ids = [
        "ScheduledBackupTaskDef",
        "SummaryCacheTaskDef",
        "ApiTaskDefinition",
        "General/Worker/QueueProcessingTaskDef",
        "ImageProcess/Worker/QueueProcessingTaskDef",
    ]

    _xray_iam4 = NagPackSuppression(
        id="AwsSolutions-IAM4",
        reason=f"{ACCEPTED}: AWSXRayDaemonWriteAccess is the least-privilege AWS managed "
        "policy for X-Ray tracing; no customer-managed equivalent exists.",
        applies_to=[
            "Policy::arn:<AWS::Partition>:iam::aws:policy/AWSXRayDaemonWriteAccess",
        ],
    )

    for td in task_def_ids:
        # Task role: IAM4 for X-Ray managed policy, IAM5 wildcards from CDK grants
        _suppress_by_path(stack, f"{td}/TaskRole/Resource", [_xray_iam4])
        _suppress_by_path(
            stack, f"{td}/TaskRole/DefaultPolicy/Resource", [_api_task_role_iam5(env_id)]
        )
        # Task definition resource (ECS2 - env vars)
        _suppress_by_path(stack, f"{td}/Resource", [_API_ECS2_SUPPRESSION])
        # Execution role default policy (IAM5 - ECR/Secrets wildcard)
        _suppress_by_path(
            stack, f"{td}/ExecutionRole/DefaultPolicy/Resource", [_api_exec_role_iam5(env_id)]
        )

    # Scheduled backup events role
    _suppress_by_path(
        stack,
        "ScheduledBackupTaskDef/EventsRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: Events role wildcard is CDK-generated for "
                "launching scheduled ECS tasks in the cluster.",
                applies_to=[
                    "Resource::arn:<AWS::Partition>:ecs:us-east-1:*:task/mermaid-api-infra-common:ExportsOutputRefEC2MermaidApiCluster980EA2CECCF8D37A/*",
                ],
            ),
        ],
    )

    # --- SQS Queues (General + ImageProcess workers) ---
    for worker_id in ["General", "ImageProcess"]:
        for queue_path in ["ECSWorker/DLQ/Resource", "ECSWorker/Queue/Resource"]:
            _suppress_by_path(
                stack,
                f"{worker_id}/{queue_path}",
                [
                    NagPackSuppression(
                        id="AwsSolutions-SQS4",
                        reason=f"{TODO}: Add aws:SecureTransport condition to the SQS queue policy.",
                    ),
                ],
            )
        _suppress_by_path(
            stack,
            f"{worker_id}/ECSWorker/Topic/Resource",
            [
                NagPackSuppression(
                    id="AwsSolutions-SNS3",
                    reason=f"{TODO}: Add aws:SecureTransport condition to the SNS topic policy.",
                ),
            ],
        )

    # --- MonitoringAlerts SNS topic ---
    _suppress_by_path(
        stack,
        "Alerts/AlertsTopic/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-SNS2",
                reason=f"{TODO}: Encrypt the alerts SNS topic with a KMS CMK.",
            ),
            NagPackSuppression(
                id="AwsSolutions-SNS3",
                reason=f"{TODO}: Add aws:SecureTransport condition to the alerts SNS topic policy.",
            ),
        ],
    )

    # --- Chatbot Slack channel role ---
    # The Slack Chatbot config (and its role/policy) is only created when both
    # Slack workspace and channel IDs are configured, so gate these suppressions
    # on the resource actually existing.
    if _path_exists(stack, "Alerts/SlackChannelConfigurationRole/Resource"):
        _suppress_by_path(
            stack,
            "Alerts/SlackChannelConfigurationRole/Resource",
            [
                NagPackSuppression(
                    id="AwsSolutions-IAM4",
                    reason=f"{ACCEPTED}: AmazonQDeveloperAccess is an AWS managed policy with no "
                    "customer-managed equivalent for Amazon Q Developer in Slack.",
                    applies_to=[
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/AmazonQDeveloperAccess",
                    ],
                ),
            ],
        )
        _suppress_by_path(
            stack,
            "Alerts/SlackObservabilityPolicy/Resource",
            [
                NagPackSuppression(
                    id="AwsSolutions-IAM5",
                    reason=f"{ACCEPTED}: Observability read actions (cloudwatch:Get*, ecs:List*, etc.) "
                    "operate on account-wide resources by design — CloudWatch metrics and ECS services "
                    "cannot be scoped to a single ARN without breaking Describe/List semantics.",
                    applies_to=[
                        "Action::cloudformation:Describe*",
                        "Action::cloudformation:Get*",
                        "Action::cloudformation:List*",
                        "Action::cloudwatch:Describe*",
                        "Action::cloudwatch:Get*",
                        "Action::cloudwatch:List*",
                        "Action::ecs:Describe*",
                        "Action::ecs:List*",
                        "Action::logs:Describe*",
                        "Action::logs:Get*",
                        "Action::logs:List*",
                        "Action::rds:Describe*",
                        "Action::rds:List*",
                        "Action::sns:Get*",
                        "Action::sns:List*",
                        "Action::sqs:Get*",
                        "Action::sqs:List*",
                        "Resource::*",
                    ],
                ),
            ],
        )


# ---------------------------------------------------------------------------
# SagemakerStack (dev only)
# ---------------------------------------------------------------------------


def suppress_sagemaker(stack: Stack, prefix: str) -> None:
    # --- SageMaker Execution Role (jobs + MLflow Apps) ---
    _suppress_by_path(
        stack,
        f"{prefix}SagemakerExecutionRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: Wildcard permissions are generated by CDK "
                "grant helpers and scoped to specific bucket ARNs and prefixes.",
                applies_to=[
                    "Action::s3:Abort*",
                    "Action::s3:DeleteObject*",
                    "Action::s3:GetBucket*",
                    "Action::s3:GetObject*",
                    "Action::s3:List*",
                    "Resource::<devDataBucket68DD117A.Arn>/mlflow/*",
                    "Resource::<devDataBucket68DD117A.Arn>/runs/*",
                    "Resource::<devICDatasetsBucket2F2808E0.Arn>/*",
                    "Resource::<devICDatasetsBucket2F2808E0.Arn>/datasets/*/*/features/*",
                    "Resource::<devICDatasetsBucket2F2808E0.Arn>/features/*",
                    "Resource::<devSourcesBucket702F0A74.Arn>/*",
                    "Resource::arn:aws:s3:::coral-reef-training/mermaid/*",
                    "Resource::arn:aws:s3:::mermaid-config/classifier/*",
                    "Resource::arn:aws:s3:::mermaid-mlflow/*",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "SagemakerJobRuntimePolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: ecr:GetAuthorizationToken and "
                "cloudwatch:PutMetricData have no resource-level ARNs (PutMetricData "
                "is limited by a namespace condition). Other wildcards are scoped to "
                "the mermaid-*-jobs ECR repos, the SageMaker job log groups, the "
                "account's MLflow Apps, and the Hugging Face token secret.",
                applies_to=[
                    "Resource::*",
                    "Resource::arn:aws:ecr:<AWS::Region>:<AWS::AccountId>:repository/mermaid-*-jobs",
                    "Resource::arn:aws:logs:<AWS::Region>:<AWS::AccountId>:log-group:/aws/sagemaker/TrainingJobs:*",
                    "Resource::arn:aws:logs:<AWS::Region>:<AWS::AccountId>:log-group:/aws/sagemaker/ProcessingJobs:*",
                    "Resource::arn:aws:sagemaker:<AWS::Region>:<AWS::AccountId>:mlflow-app/*",
                    "Resource::arn:aws:secretsmanager:<AWS::Region>:<AWS::AccountId>:secret:mermaid-segmentation/hf-token-*",
                ],
            ),
        ],
    )

    # --- SageMaker Studio UI role ---
    _suppress_by_path(
        stack,
        "SagemakerStudioUiPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: Read-only Studio UI access. List, Search and "
                "logs:DescribeLogGroups have no resource-level ARNs. Other wildcards "
                "are scoped to Studio domain/user-profile/space/app, training and "
                "processing jobs and their log groups, and the account's "
                "MLflow Apps.",
                applies_to=[
                    "Resource::*",
                    "Resource::arn:aws:sagemaker:<AWS::Region>:<AWS::AccountId>:domain/*",
                    "Resource::arn:aws:sagemaker:<AWS::Region>:<AWS::AccountId>:user-profile/*",
                    "Resource::arn:aws:sagemaker:<AWS::Region>:<AWS::AccountId>:space/*",
                    "Resource::arn:aws:sagemaker:<AWS::Region>:<AWS::AccountId>:app/*",
                    "Resource::arn:aws:sagemaker:<AWS::Region>:<AWS::AccountId>:training-job/*",
                    "Resource::arn:aws:sagemaker:<AWS::Region>:<AWS::AccountId>:processing-job/*",
                    "Resource::arn:aws:sagemaker:<AWS::Region>:<AWS::AccountId>:mlflow-app/*",
                    "Resource::arn:aws:logs:<AWS::Region>:<AWS::AccountId>:log-group:/aws/sagemaker/TrainingJobs:*",
                    "Resource::arn:aws:logs:<AWS::Region>:<AWS::AccountId>:log-group:/aws/sagemaker/ProcessingJobs:*",
                ],
            ),
        ],
    )

    # --- Shared Mermaid SageMaker launcher role's inline policies ---
    # ECR / SageMaker / Logs / S3 wildcards are scoped to specific repos
    # (mermaid-*-jobs), Training+Processing jobs in this account, the
    # /aws/sagemaker/* CloudWatch log groups, and the runs/* prefix of
    # the SageMaker data bucket. Required by the launcher scripts to
    # pull the job image, submit Training/Processing jobs, tail logs,
    # and read/write run data.
    for policy_path in [
        "MermaidSagemakerLauncherEcrPolicy/Resource",
        "MermaidSagemakerLauncherSagemakerPolicy/Resource",
        "MermaidSagemakerLauncherLogsPolicy/Resource",
        "MermaidSagemakerLauncherPassRolePolicy/Resource",
        f"{prefix}MermaidSagemakerLauncherRole/DefaultPolicy/Resource",
    ]:
        _suppress_by_path(
            stack,
            policy_path,
            [
                NagPackSuppression(
                    id="AwsSolutions-IAM5",
                    reason=f"{ACCEPTED}: Wildcards are scoped to mermaid-*-jobs "
                    "ECR repos, SageMaker Training+Processing jobs in this account, "
                    "/aws/sagemaker/* CloudWatch log groups, and the runs/* prefix "
                    "of the SageMaker data bucket.",
                    applies_to=[
                        "Action::s3:Abort*",
                        "Action::s3:DeleteObject*",
                        "Action::s3:GetBucket*",
                        "Action::s3:GetObject*",
                        "Action::s3:List*",
                        "Action::sagemaker-mlflow:*",
                        "Resource::*",
                        "Resource::<devDataBucket68DD117A.Arn>/runs/*",
                        "Resource::arn:aws:ecr:<AWS::Region>:<AWS::AccountId>:repository/mermaid-*-jobs",
                        "Resource::arn:aws:logs:<AWS::Region>:<AWS::AccountId>:log-group:/aws/sagemaker/*",
                        "Resource::arn:aws:logs:<AWS::Region>:<AWS::AccountId>:log-group:/aws/sagemaker/*:*",
                        "Resource::arn:aws:sagemaker:<AWS::Region>:<AWS::AccountId>:processing-job/*",
                        "Resource::arn:aws:sagemaker:<AWS::Region>:<AWS::AccountId>:training-job/*",
                    ],
                ),
            ],
        )

    # --- SageMaker S3 Buckets ---
    for bucket_path in [
        f"{prefix}SourcesBucket/Resource",
        f"{prefix}DataBucket/Resource",
        f"{prefix}ICDatasetsBucket/Resource",
    ]:
        _suppress_by_path(
            stack,
            bucket_path,
            [
                NagPackSuppression(
                    id="AwsSolutions-S1",
                    reason=f"{TODO}: Enable server access logging on this SageMaker S3 bucket.",
                ),
            ],
        )


# ---------------------------------------------------------------------------
# InferenceStack
# ---------------------------------------------------------------------------


def suppress_inference(stack: Stack, image_resource_wildcards: list[str]) -> None:
    """Suppress the inference Lambda's IAM findings.

    image_resource_wildcards are the per-env `Resource::<bucket>/<prefix>*` strings the
    image-bucket grants produce; each env passes its own so a wildcard on any other
    resource stays unsuppressed and fails the synth gate.
    """
    # --- Lambda execution role: AWSLambdaBasicExecutionRole managed policy ---
    _suppress_by_path(
        stack,
        "PyspacerInferenceFunction/ServiceRole/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM4",
                reason=f"{ACCEPTED}: AWSLambdaBasicExecutionRole is the standard "
                "managed policy for Lambda logging; no customer-managed equivalent exists.",
                applies_to=[
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                ],
            ),
        ],
    )

    # --- Lambda execution role default policy: CDK-generated S3 grant wildcards ---
    _suppress_by_path(
        stack,
        "PyspacerInferenceFunction/ServiceRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: xray:PutTraceSegments / xray:PutTelemetryRecords do not "
                "support resource-level permissions, so Resource::* is required by the X-Ray API "
                "(added by Lambda tracing=ACTIVE).",
                applies_to=["Resource::*"],
            ),
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: s3 action wildcards on the function's bucket grants "
                "(GetObject*/GetBucket*/List* from grant_read, Abort* from grant_put) "
                "are CDK-generated; grant_put enumerates its PutObject actions and "
                "grants no DeleteObject*.",
                applies_to=[
                    "Action::s3:GetObject*",
                    "Action::s3:GetBucket*",
                    "Action::s3:List*",
                    "Action::s3:Abort*",
                ],
            ),
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: classifier/* key prefix on the config bucket "
                "is intentional — the Lambda reads versioned classifier model files "
                "from this prefix at runtime. Read-only: the prefix holds pickles the "
                "legacy lane unpickles, so write access would be code execution.",
                applies_to=[
                    f"Resource::{_CONFIG_BUCKET_EXPORT}/classifier/*",
                ],
            ),
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: the object wildcard on each image-bucket grant is "
                "CDK-generated and confined to that bucket's own key prefix; every image "
                "bucket is read-write, including the foreign coral-reef-training bucket, "
                "whose bucket policy grants this function's exact name a matching put "
                "statement.",
                applies_to=image_resource_wildcards,
            ),
        ],
    )


# ---------------------------------------------------------------------------
# CloudTrailStack
# ---------------------------------------------------------------------------


def suppress_cloudtrail(stack: Stack) -> None:
    _suppress_by_path(
        stack,
        "CloudTrailBucket/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-S1",
                reason=f"{TODO}: Enable server access logging on the CloudTrail S3 bucket.",
            ),
        ],
    )


# ---------------------------------------------------------------------------
# GuardDutyStack
# ---------------------------------------------------------------------------


def suppress_guardduty(stack: GuardDutyStack) -> None:
    # --- CreateGuardDutySLR Lambda ---
    _suppress_by_path(
        stack,
        "CreateGuardDutySLR/ServiceRole/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM4",
                reason=f"{ACCEPTED}: AWSLambdaBasicExecutionRole is the standard managed policy "
                "for Lambda CloudWatch logging; no customer-managed equivalent exists.",
                applies_to=[
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "CreateGuardDutySLR/ServiceRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: iam:CreateServiceLinkedRole and guardduty:UpdateDetector "
                "do not support resource-level scoping; Resource::* is required.",
                applies_to=["Resource::*"],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "CreateGuardDutySLR/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-L1",
                reason=f"{ACCEPTED}: Runtime is PYTHON_3_13 (latest); cdk-nag may lag behind "
                "the actual latest runtime release.",
            ),
        ],
    )

    # --- CDK custom resource provider framework Lambda ---
    _suppress_by_path(
        stack,
        "GuardDutySLRProvider/framework-onEvent/ServiceRole/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM4",
                reason=f"{ACCEPTED}: AWSLambdaBasicExecutionRole on CDK-generated provider "
                "framework Lambda; no customer-managed equivalent.",
                applies_to=[
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "GuardDutySLRProvider/framework-onEvent/ServiceRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: CDK-generated provider framework policy; wildcard on "
                "the onEvent Lambda ARN is required for invoking the custom resource handler.",
                applies_to=[
                    "Resource::<CreateGuardDutySLRB46D1706.Arn>:*",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "GuardDutySLRProvider/framework-onEvent/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-L1",
                reason=f"{ACCEPTED}: CDK custom resource provider framework Lambda; "
                "runtime is managed by CDK and updated on CDK version upgrades.",
            ),
        ],
    )

    # --- GuardDuty service role ---
    _suppress_by_path(
        stack,
        "GuardDutyServiceRole/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM4",
                reason=f"{ACCEPTED}: AmazonGuardDutyFullAccess_v2 is the AWS-managed policy "
                "required for GuardDuty malware protection plan operations; no scoped equivalent exists.",
                applies_to=[
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/AmazonGuardDutyFullAccess_v2",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "GuardDutyServiceRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: EventBridge rule ARNs cannot be pre-determined at deploy time; "
                "Resource::* is required for GuardDuty to manage its own event rules. "
                "S3 object wildcards (bucket/*) are scoped to the specific protected buckets.",
                applies_to=[
                    "Action::s3:GetObject*",
                    "Resource::*",
                    *(f"Resource::arn:aws:s3:::{b}/*" for b in stack.s3_buckets),
                ],
            ),
        ],
    )

    # --- EC2 instance role (SSM + CloudWatch agent) ---
    _suppress_by_path(
        stack,
        "EC2SSMRole/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM4",
                reason=f"{ACCEPTED}: AmazonSSMManagedInstanceCore and CloudWatchAgentServerPolicy "
                "are standard managed policies for EC2 SSM and CloudWatch agent; "
                "no customer-managed equivalents exist.",
                applies_to=[
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/AmazonSSMManagedInstanceCore",
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/CloudWatchAgentServerPolicy",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "EC2SSMRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: guardduty:CreateDetector and UpdateDetector do not "
                "support resource-level scoping; Resource::* is required.",
                applies_to=["Resource::*"],
            ),
        ],
    )

    # --- ECS execution role ---
    _suppress_by_path(
        stack,
        "ECSExecRole/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM4",
                reason=f"{ACCEPTED}: AmazonECSTaskExecutionRolePolicy is the standard managed "
                "policy for ECS task execution; no customer-managed equivalent exists.",
                applies_to=[
                    "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy",
                ],
            ),
        ],
    )
    _suppress_by_path(
        stack,
        "ECSExecRole/DefaultPolicy/Resource",
        [
            NagPackSuppression(
                id="AwsSolutions-IAM5",
                reason=f"{ACCEPTED}: guardduty:CreateDetector and UpdateDetector do not "
                "support resource-level scoping; Resource::* is required.",
                applies_to=["Resource::*"],
            ),
        ],
    )


# ---------------------------------------------------------------------------
# Main entry point — call from app.py after all stacks are created.
# ---------------------------------------------------------------------------


def apply_all(
    gh_access_stack: Stack,
    common_stack: Stack,
    dev_static_site_stack: Stack,
    prod_static_site_stack: Stack,
    dev_api_stack: Stack,
    prod_api_stack: Stack,
    dev_sagemaker_stack: Stack,
    dev_inference_stack: Stack,
    prod_inference_stack: Stack,
    cloudtrail_stack: Stack | None = None,
    guardduty_stack: GuardDutyStack | None = None,
) -> None:
    suppress_github_access(gh_access_stack)
    suppress_common(common_stack)

    for static_stack in [dev_static_site_stack, prod_static_site_stack]:
        suppress_static_site(static_stack)

    suppress_api(dev_api_stack, env_id="dev")
    suppress_api(prod_api_stack, env_id="prod")

    suppress_sagemaker(dev_sagemaker_stack, prefix="dev")

    if cloudtrail_stack:
        suppress_cloudtrail(cloudtrail_stack)
    if guardduty_stack:
        suppress_guardduty(guardduty_stack)

    # Each env's image-bucket grants resolve to different resource ARNs: dev reads and
    # writes the in-account image-processing bucket, prod reads and writes both
    # coral-reef-training and the in-account image-processing bucket's test prefix.
    suppress_inference(
        dev_inference_stack,
        image_resource_wildcards=[
            f"Resource::{_IMAGE_BACKUP_BUCKET_EXPORT}/mermaid/*",
        ],
    )
    suppress_inference(
        prod_inference_stack,
        image_resource_wildcards=[
            "Resource::arn:<AWS::Partition>:s3:::coral-reef-training/mermaid/*",
            f"Resource::{_IMAGE_BACKUP_BUCKET_EXPORT}/mermaid-production-test/*",
        ],
    )
