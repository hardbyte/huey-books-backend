"""Serialize CI migrations and release submission with a conditional GCS object.

A build waits for the lease instead of failing. A lease whose owning build has
finished is taken over, since Cloud Build cannot release it from a failed build.
A waiting build that a newer build of the same trigger will deploy past gives
up: main is linear, so the newer commit already contains its changes.
"""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

FINISHED_BUILD_STATES = {
    "SUCCESS",
    "FAILURE",
    "INTERNAL_ERROR",
    "TIMEOUT",
    "CANCELLED",
    "EXPIRED",
}
SUPERSEDING_BUILD_STATES = {"PENDING", "QUEUED", "WORKING", "SUCCESS"}
ACTIVE_ROLLOUT_STATES = "IN_PROGRESS PENDING PENDING_RELEASE CANCELLING"
# Repair automation starts its rollback rollout shortly after a rollout fails.
REPAIR_START_GRACE = timedelta(minutes=5)


class Superseded(RuntimeError):
    pass


def command(arguments: list[str]) -> str:
    return subprocess.check_output(
        ["gcloud", "storage", *arguments], text=True, timeout=120
    )


def gcloud_json(arguments: list[str]) -> Any:
    return json.loads(
        subprocess.run(
            ["gcloud", *arguments, "--format=json"],
            text=True,
            timeout=120,
            check=True,
            capture_output=True,
        ).stdout
    )


def json_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError("Expected a list of resources")
    return value


def lease_url(project: str) -> str:
    return f"gs://{project}-chat-deploy-artifacts/pipeline.lock"


@dataclass(frozen=True)
class Lease:
    project: str
    owner: str
    url: str
    generation: str

    @classmethod
    def read(cls, path: Path) -> "Lease":
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or any(
            not isinstance(data.get(key), str) or not data[key]
            for key in ("project", "owner", "url", "generation")
        ):
            raise ValueError("Invalid deployment lease receipt")
        if not data["generation"].isdigit():
            raise ValueError("Invalid deployment lease generation")
        return cls(data["project"], data["owner"], data["url"], data["generation"])


@dataclass(frozen=True)
class Builds:
    project: str
    region: str

    def describe(
        self, build_id: str, region: str | None = None
    ) -> dict[str, Any] | None:
        try:
            build = gcloud_json(
                [
                    "builds",
                    "describe",
                    build_id,
                    f"--project={self.project}",
                    f"--region={region or self.region}",
                ]
            )
        except subprocess.CalledProcessError as error:
            if "NOT_FOUND" in (error.stderr or ""):
                return None
            raise
        if not isinstance(build, dict):
            raise ValueError("Expected a build resource")
        return build

    def newer_than(self, build: dict[str, Any]) -> list[dict[str, Any]]:
        if not build.get("buildTriggerId"):
            return []
        return json_list(
            gcloud_json(
                [
                    "builds",
                    "list",
                    f"--project={self.project}",
                    f"--region={self.region}",
                    "--limit=20",
                    "--filter="
                    f'buildTriggerId="{build["buildTriggerId"]}" '
                    f'AND createTime>"{build["createTime"]}"',
                ]
            )
        )

    def active_rollouts(self, pipeline: str = "chat") -> list[dict[str, Any]]:
        return json_list(
            gcloud_json(
                [
                    "deploy",
                    "rollouts",
                    "list",
                    f"--release=projects/{self.project}/locations/{self.region}"
                    f"/deliveryPipelines/{pipeline}/releases/-",
                    f"--filter=state:({ACTIVE_ROLLOUT_STATES})",
                ]
            )
        )


def verify_owner(lease: Lease) -> None:
    # Pin the read to the observed generation: never adopt a replacement lock.
    stored = json.loads(command(["cat", f"{lease.url}#{lease.generation}"]))
    if not isinstance(stored, dict) or stored.get("owner") != lease.owner:
        raise RuntimeError("Deployment lease belongs to another build")


def assert_lease(project: str, owner: str, path: Path) -> Lease:
    lease = Lease.read(path)
    if lease.owner != owner or lease.project != project:
        raise RuntimeError("Deployment lease belongs to another build")
    if lease.url != lease_url(project):
        raise ValueError("Deployment lease receipt references another object")
    current = json.loads(command(["objects", "describe", lease.url, "--format=json"]))
    if str(current["generation"]) != lease.generation:
        raise RuntimeError("Deployment lease ownership changed")
    verify_owner(lease)
    return lease


@dataclass(frozen=True)
class Holder:
    generation: str
    owner: str
    region: str | None


def current_holder(url: str) -> Holder | None:
    try:
        metadata = json.loads(command(["objects", "describe", url, "--format=json"]))
        generation = str(metadata["generation"])
        stored = json.loads(command(["cat", f"{url}#{generation}"]))
    except subprocess.CalledProcessError:
        return None
    if not isinstance(stored, dict):
        stored = {}
    owner = stored.get("owner")
    region = stored.get("region")
    return Holder(
        generation,
        owner if isinstance(owner, str) else "",
        region if isinstance(region, str) else None,
    )


def try_create(url: str, owner: str, region: str) -> bool:
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "lease.json"
        source.write_text(
            json.dumps(
                {
                    "owner": owner,
                    "region": region,
                    "created": datetime.now(timezone.utc).isoformat(),
                }
            )
        )
        try:
            command(["cp", str(source), url, "--if-generation-match=0"])
        except subprocess.CalledProcessError:
            return False
    return True


def finished(build: dict[str, Any] | None, now: datetime) -> bool:
    if build is None:
        return True
    if build.get("status") not in FINISHED_BUILD_STATES:
        return False
    finish_time = datetime.fromisoformat(build["finishTime"].replace("Z", "+00:00"))
    return now - finish_time >= REPAIR_START_GRACE


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def acquire_lease(
    project: str,
    owner: str,
    path: Path,
    builds: Builds,
    wait_seconds: float,
    poll_seconds: float = 30,
) -> Lease:
    url = lease_url(project)
    own_build = builds.describe(owner)
    if own_build is None:
        raise RuntimeError(f"Cannot read build {owner}")
    deadline = time.monotonic() + wait_seconds
    unexplained_failures = 0
    while True:
        newer = [
            build
            for build in builds.newer_than(own_build)
            if build.get("status") in SUPERSEDING_BUILD_STATES
        ]
        if newer:
            raise Superseded(
                f"Build {newer[0]['id']} for a newer commit will deploy this change"
            )
        if try_create(url, owner, builds.region):
            break
        holder = current_holder(url)
        if holder is None:
            unexplained_failures += 1
            if unexplained_failures >= 3:
                raise RuntimeError("Cannot create the deployment lease")
            continue
        unexplained_failures = 0
        holder_build = (
            builds.describe(holder.owner, holder.region) if holder.owner else None
        )
        holder_finished = finished(holder_build, datetime.now(timezone.utc))
        # Repair automation keeps rolling back after a failed build has ended.
        recovering = holder_finished and bool(builds.active_rollouts())
        if holder_finished and not recovering:
            state = holder_build.get("status") if holder_build else "unknown"
            log(f"Taking over lease left by build {holder.owner} ({state})")
            try:
                command(["rm", url, f"--if-generation-match={holder.generation}"])
            except subprocess.CalledProcessError:
                replaced = current_holder(url)
                if replaced is not None and replaced.generation == holder.generation:
                    raise
            continue
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Build {holder.owner} still holds the lease")
        if recovering:
            log(f"Waiting for rollouts left by build {holder.owner} to finish")
        else:
            log(f"Waiting for build {holder.owner} to release the lease")
        time.sleep(poll_seconds)
    metadata = json.loads(command(["objects", "describe", url, "--format=json"]))
    lease = Lease(project, owner, url, str(metadata["generation"]))
    verify_owner(lease)
    path.write_text(json.dumps(asdict(lease)))
    return lease


def release_lease(project: str, owner: str, path: Path) -> None:
    lease = assert_lease(project, owner, path)
    command(["rm", lease.url, f"--if-generation-match={lease.generation}"])
    path.unlink()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["acquire", "release"])
    parser.add_argument("--project", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--region")
    parser.add_argument("--wait-seconds", type=float, default=3600)
    parser.add_argument(
        "--file", type=Path, default=Path("/workspace/chat-deploy-lease.json")
    )
    args = parser.parse_args()
    if args.action == "acquire":
        if not args.region:
            parser.error("--region is required to acquire")
        acquire_lease(
            args.project,
            args.owner,
            args.file,
            Builds(args.project, args.region),
            args.wait_seconds,
        )
    else:
        release_lease(args.project, args.owner, args.file)
    print(f"Deployment lease {args.action} succeeded for {args.owner}")


if __name__ == "__main__":
    main()
