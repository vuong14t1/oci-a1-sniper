"""Try to launch an Oracle Cloud Ampere A1 instance; notify Telegram on success.

All credentials come from environment variables (GitHub Secrets):
  OCI_USER, OCI_TENANCY, OCI_FINGERPRINT, OCI_REGION, OCI_KEY (PEM text),
  OCI_SUBNET_ID, SSH_PUBKEY, TG_TOKEN, TG_CHAT
Exit codes: 0 = created / already exists / no capacity (try later), 1 = unexpected error.
Writes "created=true" to $GITHUB_OUTPUT when an instance exists, so the workflow can disable itself.
"""
import json
import os
import sys
import time
import urllib.request

import oci

NAME = os.environ.get("INSTANCE_NAME", "vps-a1-sg")
OCPUS = float(os.environ.get("OCPUS", "4"))
MEMORY_GB = float(os.environ.get("MEMORY_GB", "24"))
BOOT_GB = int(os.environ.get("BOOT_GB", "100"))
SHAPE = "VM.Standard.A1.Flex"


def tg(text):
    token, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT")
    if not token or not chat:
        print("Telegram not configured; message:", text)
        return
    data = json.dumps({"chat_id": chat, "text": text}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=data, headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:  # notification failure must not hide the result
        print("Telegram send failed:", e)


def mark_created():
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write("created=true\n")


def main():
    config = {
        "user": os.environ["OCI_USER"],
        "tenancy": os.environ["OCI_TENANCY"],
        "fingerprint": os.environ["OCI_FINGERPRINT"],
        "region": os.environ.get("OCI_REGION", "ap-singapore-1"),
        "key_content": os.environ["OCI_KEY"],
    }
    oci.config.validate_config(config)
    tenancy = config["tenancy"]
    compute = oci.core.ComputeClient(config)
    network = oci.core.VirtualNetworkClient(config)
    identity = oci.identity.IdentityClient(config)

    # Never create a second machine.
    for inst in compute.list_instances(tenancy, display_name=NAME).data:
        if inst.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            print(f"Instance {NAME} already exists ({inst.lifecycle_state}); nothing to do.")
            mark_created()
            return 0

    ad = identity.list_availability_domains(tenancy).data[0].name
    images = compute.list_images(
        tenancy, operating_system="Canonical Ubuntu", operating_system_version="24.04",
        shape=SHAPE, sort_by="TIMECREATED", sort_order="DESC").data
    if not images:
        print("No Ubuntu 24.04 image found for", SHAPE)
        return 1
    image = images[0]

    details = oci.core.models.LaunchInstanceDetails(
        compartment_id=tenancy,
        availability_domain=ad,
        display_name=NAME,
        shape=SHAPE,
        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=OCPUS, memory_in_gbs=MEMORY_GB),
        source_details=oci.core.models.InstanceSourceViaImageDetails(
            image_id=image.id, boot_volume_size_in_gbs=BOOT_GB),
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=os.environ["OCI_SUBNET_ID"], assign_public_ip=True),
        metadata={"ssh_authorized_keys": os.environ["SSH_PUBKEY"]},
    )
    try:
        inst = compute.launch_instance(details).data
    except oci.exceptions.ServiceError as e:
        msg = (e.message or "").lower()
        if e.status in (500, 429) or "capacity" in msg or "too many" in msg:
            print(f"No capacity yet ({e.status} {e.code}): {e.message}")
            return 0
        print(f"Launch failed: {e.status} {e.code} {e.message}")
        tg(f"⚠️ Oracle A1: lỗi bất thường khi tạo VPS: {e.status} {e.code} {e.message}")
        return 1

    mark_created()
    print("Launched", inst.id)
    ip = "(chưa có)"
    for _ in range(30):  # wait up to ~5 min for RUNNING + public IP
        time.sleep(10)
        state = compute.get_instance(inst.id).data.lifecycle_state
        atts = compute.list_vnic_attachments(tenancy, instance_id=inst.id).data
        if state == "RUNNING" and atts:
            vnic = network.get_vnic(atts[0].vnic_id).data
            if vnic.public_ip:
                ip = vnic.public_ip
                break
    tg(f"✅ Đã tạo được VPS Oracle {NAME} ({SHAPE} {OCPUS:g} OCPU / {MEMORY_GB:g} GB, "
       f"Ubuntu 24.04, {BOOT_GB} GB) ở {config['region']}.\nPublic IP: {ip}\n"
       f"SSH: ssh -i ~/.ssh/oracle_vps_ed25519 ubuntu@{ip}\nWorkflow sẽ tự tắt.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
