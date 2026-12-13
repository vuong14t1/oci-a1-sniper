"""Keep trying to launch an Oracle Cloud Ampere A1 instance; notify Telegram.

GitHub's */5 cron is unreliable for low-activity repos, so one workflow run loops
for up to LOOP_MINUTES, trying every INTERVAL_SEC, then the workflow re-dispatches
itself. Failures are summarised to Telegram at most once per hour.

Credentials come from environment variables (GitHub Secrets):
  OCI_USER, OCI_TENANCY, OCI_FINGERPRINT, OCI_REGION, OCI_KEY (PEM text),
  OCI_SUBNET_ID, SSH_PUBKEY, TG_TOKEN, TG_CHAT
Writes "created=true" to $GITHUB_OUTPUT once the instance exists.
"""
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

import oci

NAME = os.environ.get("INSTANCE_NAME", "vps-a1-sg")
OCPUS = float(os.environ.get("OCPUS", "4"))
MEMORY_GB = float(os.environ.get("MEMORY_GB", "24"))
BOOT_GB = int(os.environ.get("BOOT_GB", "100"))
LOOP_MINUTES = float(os.environ.get("LOOP_MINUTES", "0"))  # 0 = single attempt
INTERVAL_SEC = int(os.environ.get("INTERVAL_SEC", "180"))
SUMMARY_EVERY_SEC = 3600
SHAPE = "VM.Standard.A1.Flex"
VN = timezone(timedelta(hours=7))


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
        print("Telegram sent.")
    except Exception as e:  # notification failure must not hide the result
        print("Telegram send failed:", e)


def mark_created():
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write("created=true\n")


def now_vn():
    return datetime.now(VN).strftime("%H:%M")


class Sniper:
    def __init__(self):
        self.config = {
            "user": os.environ["OCI_USER"],
            "tenancy": os.environ["OCI_TENANCY"],
            "fingerprint": os.environ["OCI_FINGERPRINT"],
            "region": os.environ.get("OCI_REGION", "ap-singapore-1"),
            "key_content": os.environ["OCI_KEY"],
        }
        oci.config.validate_config(self.config)
        self.tenancy = self.config["tenancy"]
        self.compute = oci.core.ComputeClient(self.config)
        self.network = oci.core.VirtualNetworkClient(self.config)
        identity = oci.identity.IdentityClient(self.config)
        self.ad = identity.list_availability_domains(self.tenancy).data[0].name

    def exists(self):
        for inst in self.compute.list_instances(self.tenancy, display_name=NAME).data:
            if inst.lifecycle_state not in ("TERMINATED", "TERMINATING"):
                return inst
        return None

    def details(self):
        images = self.compute.list_images(
            self.tenancy, operating_system="Canonical Ubuntu", operating_system_version="24.04",
            shape=SHAPE, sort_by="TIMECREATED", sort_order="DESC").data
        if not images:
            raise RuntimeError(f"No Ubuntu 24.04 image found for {SHAPE}")
        return oci.core.models.LaunchInstanceDetails(
            compartment_id=self.tenancy,
            availability_domain=self.ad,
            display_name=NAME,
            shape=SHAPE,
            shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
                ocpus=OCPUS, memory_in_gbs=MEMORY_GB),
            source_details=oci.core.models.InstanceSourceViaImageDetails(
                image_id=images[0].id, boot_volume_size_in_gbs=BOOT_GB),
            create_vnic_details=oci.core.models.CreateVnicDetails(
                subnet_id=os.environ["OCI_SUBNET_ID"], assign_public_ip=True),
            metadata={"ssh_authorized_keys": os.environ["SSH_PUBKEY"]},
        )

    def try_launch(self):
        """Return ('created', inst) | ('capacity', msg) | ('error', msg)."""
        try:
            return "created", self.compute.launch_instance(self.details()).data
        except oci.exceptions.ServiceError as e:
            msg = e.message or e.code
            low = (e.message or "").lower()
            if e.status in (500, 429) or "capacity" in low or "too many" in low:
                return "capacity", msg
            return "error", f"{e.status} {e.code}: {msg}"
        except Exception as e:  # network hiccups etc.
            return "error", repr(e)

    def report_created(self, inst):
        ip = "(chưa có)"
        for _ in range(30):  # wait up to ~5 min for RUNNING + public IP
            time.sleep(10)
            state = self.compute.get_instance(inst.id).data.lifecycle_state
            atts = self.compute.list_vnic_attachments(self.tenancy, instance_id=inst.id).data
            if state == "RUNNING" and atts:
                vnic = self.network.get_vnic(atts[0].vnic_id).data
                if vnic.public_ip:
                    ip = vnic.public_ip
                    break
        tg(f"✅ Đã tạo được VPS Oracle {NAME} ({SHAPE} {OCPUS:g} OCPU / {MEMORY_GB:g} GB, "
           f"Ubuntu 24.04, {BOOT_GB} GB) ở {self.config['region']}.\nPublic IP: {ip}\n"
           f"SSH: ssh -i ~/.ssh/oracle_vps_ed25519 ubuntu@{ip}\nWorkflow sẽ tự tắt.")


def main():
    if os.environ.get("TEST_TELEGRAM") == "true":
        tg("🔔 Oracle A1 Watcher: kết nối Telegram OK. Bot sẽ báo khi tạo được VPS "
           "và tổng hợp lần thử thất bại mỗi giờ.")
    s = Sniper()
    if s.exists():
        print(f"Instance {NAME} already exists; nothing to do.")
        mark_created()
        return 0

    deadline = time.time() + LOOP_MINUTES * 60
    window_start, attempts, errors, last_msg = time.time(), 0, 0, ""
    while True:
        status, val = s.try_launch()
        attempts += 1
        print(f"[{now_vn()} VN] attempt {attempts}: {status} {'' if status == 'created' else val}")
        if status == "created":
            mark_created()
            s.report_created(val)
            return 0
        last_msg = val
        errors += status == "error"

        if time.time() - window_start >= SUMMARY_EVERY_SEC:
            tg(f"⏳ Oracle A1 (giờ qua, tới {now_vn()} VN): {attempts} lần thử tạo VPS "
               f"{OCPUS:g} OCPU / {MEMORY_GB:g} GB đều chưa được"
               f"{f' ({errors} lỗi bất thường)' if errors else ''} – {last_msg}. "
               f"Vẫn tiếp tục thử mỗi {INTERVAL_SEC // 60} phút.")
            window_start, attempts, errors = time.time(), 0, 0

        if time.time() + INTERVAL_SEC > deadline:
            return 0
        time.sleep(INTERVAL_SEC)
        if s.exists():  # created by a parallel run or manually
            print("Instance appeared; stopping.")
            mark_created()
            return 0


if __name__ == "__main__":
    sys.exit(main())
