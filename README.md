# oci-a1-sniper

GitHub Actions job that retries creating an Oracle Cloud `VM.Standard.A1.Flex`
instance (4 OCPU / 24 GB, Ubuntu 24.04, 100 GB boot) every 5 minutes until
capacity is available, then posts the public IP to Telegram and disables itself.

All credentials live in GitHub Secrets (see `setup_secrets.sh`); nothing secret is in this repo.
