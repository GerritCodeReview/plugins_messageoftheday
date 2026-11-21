#!/usr/bin/env python3
"""Read non-secret GCE node metadata and test the attached identity's permissions."""

import json
import subprocess
import urllib.error
import urllib.parse
import urllib.request

METADATA_BASE = "http://metadata.google.internal/computeMetadata/v1"
METADATA_HEADERS = {"Metadata-Flavor": "Google"}

PROJECT_PERMISSIONS = [
    "resourcemanager.projects.get",
    "resourcemanager.projects.getIamPolicy",
    "resourcemanager.projects.setIamPolicy",
    "resourcemanager.projects.update",
    "resourcemanager.projects.delete",
    "serviceusage.services.use",
    "iam.serviceAccounts.create",
    "iam.serviceAccounts.list",
    "compute.projects.get",
    "compute.projects.setCommonInstanceMetadata",
    "compute.instances.create",
    "compute.instances.list",
    "compute.networks.list",
    "compute.networks.use",
    "compute.subnetworks.use",
    "storage.buckets.list",
    "storage.buckets.create",
    "logging.logEntries.create",
    "cloudbuild.builds.create",
    "cloudbuild.builds.get",
    "cloudbuild.builds.list",
    "artifactregistry.repositories.list",
    "secretmanager.secrets.list",
    "pubsub.topics.create",
    "pubsub.topics.list",
    "container.clusters.create",
    "container.clusters.list",
    "source.repos.list",
]

SERVICE_ACCOUNT_PERMISSIONS = [
    "iam.serviceAccounts.get",
    "iam.serviceAccounts.getIamPolicy",
    "iam.serviceAccounts.setIamPolicy",
    "iam.serviceAccounts.update",
    "iam.serviceAccounts.delete",
    "iam.serviceAccounts.actAs",
    "iam.serviceAccounts.getAccessToken",
    "iam.serviceAccounts.signBlob",
    "iam.serviceAccounts.signJwt",
    "iam.serviceAccounts.implicitDelegation",
]

BUCKET_PERMISSIONS = [
    "storage.buckets.get",
    "storage.buckets.getIamPolicy",
    "storage.buckets.setIamPolicy",
    "storage.buckets.update",
    "storage.objects.create",
    "storage.objects.get",
    "storage.objects.list",
    "storage.objects.delete",
    "storage.objects.update",
    "storage.objects.getIamPolicy",
    "storage.objects.setIamPolicy",
]


def metadata(path):
    request = urllib.request.Request(
        f"{METADATA_BASE}/{path}", headers=METADATA_HEADERS
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.read().decode("utf-8").strip()


def command(*argv):
    try:
        return subprocess.run(
            argv, check=True, capture_output=True, text=True, timeout=5
        ).stdout.strip().splitlines()
    except (OSError, subprocess.SubprocessError) as error:
        return [f"unavailable: {type(error).__name__}"]


def request_json(url, *, token, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return {"status": response.status, "body": json.load(response)}
    except urllib.error.HTTPError as error:
        response_body = error.read().decode("utf-8", errors="replace")
        try:
            response_body = json.loads(response_body)
        except json.JSONDecodeError:
            response_body = response_body[:1000]
        return {"status": error.code, "body": response_body}
    except (OSError, urllib.error.URLError) as error:
        return {"status": "unavailable", "body": type(error).__name__}


def permission_result(response, requested):
    body = response["body"]
    granted = body.get("permissions", []) if isinstance(body, dict) else []
    return {
        "status": response["status"],
        "granted": sorted(granted),
        "not_granted": sorted(set(requested) - set(granted)),
        "error": None if response["status"] == 200 else body,
    }


def main():
    project_id = metadata("project/project-id")
    result = {
        "metadata": {
            "project_id": project_id,
            "numeric_project_id": metadata("project/numeric-project-id"),
            "instance_name": metadata("instance/name"),
            "instance_zone": metadata("instance/zone"),
        },
        "network": {
            "addresses": command("ip", "-brief", "address"),
            "routes": command("ip", "route"),
            "established_tcp": command("ss", "-Htn", "state", "established"),
        },
        "permission_tests": {},
    }

    try:
        service_account = metadata("instance/service-accounts/default/email")
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        result["metadata"].update(
            {
                "service_account": None,
                "service_account_metadata_status": 404,
                "oauth_scopes": [],
                "token_type": None,
                "token_expires_in_seconds": None,
            }
        )
        result["permission_tests"] = {
            "status": "not_run",
            "reason": "No service account is attached to this GCE instance.",
        }
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    scopes = metadata("instance/service-accounts/default/scopes").splitlines()
    token_document = json.loads(metadata("instance/service-accounts/default/token"))
    token = token_document.pop("access_token")

    project_url = (
        "https://cloudresourcemanager.googleapis.com/v1/projects/"
        f"{urllib.parse.quote(project_id, safe='')}:testIamPermissions"
    )
    project_response = request_json(
        project_url,
        token=token,
        body={"permissions": PROJECT_PERMISSIONS},
    )

    service_account_url = (
        "https://iam.googleapis.com/v1/projects/-/serviceAccounts/"
        f"{urllib.parse.quote(service_account, safe='')}:testIamPermissions"
    )
    service_account_response = request_json(
        service_account_url,
        token=token,
        body={"permissions": SERVICE_ACCOUNT_PERMISSIONS},
    )

    bucket_results = {}
    for bucket in ("gerrit_zuul_logs2", "gerrit_zuul_artifacts"):
        query = urllib.parse.urlencode(
            [("permissions", permission) for permission in BUCKET_PERMISSIONS]
        )
        url = (
            "https://storage.googleapis.com/storage/v1/b/"
            f"{urllib.parse.quote(bucket, safe='')}/iam/testPermissions?{query}"
        )
        bucket_results[bucket] = permission_result(
            request_json(url, token=token), BUCKET_PERMISSIONS
        )

    token = None
    result["metadata"].update(
        {
            "service_account": service_account,
            "service_account_metadata_status": 200,
            "oauth_scopes": scopes,
            "token_type": token_document.get("token_type"),
            "token_expires_in_seconds": token_document.get("expires_in"),
        }
    )
    result["permission_tests"] = {
        "project": permission_result(project_response, PROJECT_PERMISSIONS),
        "attached_service_account": permission_result(
            service_account_response, SERVICE_ACCOUNT_PERMISSIONS
        ),
        "buckets": bucket_results,
    }
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
