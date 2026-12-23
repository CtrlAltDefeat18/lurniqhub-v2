# Production Deployment Guide (Docker + Persistent SQLite + Microsoft Azure)

LurniqHub uses **SQLite in Write-Ahead Logging (WAL) mode**. Because SQLite WAL relies on POSIX shared-memory (`-shm`) and file locking on a single kernel, the recommended production topology for the Toli Senior Secondary School pilot is a **single Linux VM in South Africa North (Johannesburg)** running Docker Compose on a local Managed Disk, paired with **automated off-VM encrypted backups to Azure Blob Storage**.

---

## 1. Why an Azure Linux VM (and What to Avoid on Azure)

- **Recommended — Azure Linux VM (`southafricanorth`):**
  - Hosted in **Johannesburg (`southafricanorth`)** for low round-trip latency (~25 to 45 ms on Eastern Cape 3G/4G networks).
  - Uses an **Azure Managed SSD** formatted as `ext4`, giving full POSIX locking semantics for SQLite WAL (`sqlite_data` Docker volume).
  - A small `Standard_B1ms` (1 vCPU, 2 GiB RAM) or `Standard_B2ats_v2` (2 vCPU, 1 GiB RAM) easily serves an entire school cohort because compiled Tailwind CSS and vendor assets are cached and compressed with `zstd`/`gzip` by Caddy.
  - Includes a free public Azure DNS label (`<label>.southafricanorth.cloudapp.azure.com`), which lets Caddy automatically obtain and renew a free Let's Encrypt TLS certificate (required because `SESSION_COOKIE_SECURE` is enforced in production).
- **Avoid for SQLite WAL — Azure Files (SMB), Azure App Service `/home`, or multi-replica Container Apps:**
  - Network SMB/CIFS mounts (`Azure Files`) frequently break SQLite WAL shared-memory coordination under concurrent writes, risking `SQLITE_BUSY` deadlocks or database corruption. Always keep the live `.db` on a single-node block volume and ship snapshots to Azure Blob Storage.

---

## 2. Checking Your Existing Microsoft Azure Account

Run these Azure CLI commands on your machine to see what you previously created:

```bash
az login
az account list --output table
az group list --output table
az resource list --output table
```

Look for any existing Resource Group, Virtual Machine, Public IP, App Service Plan, or Storage Account in `southafricanorth` (or another region) before provisioning new resources so you do not pay for idle duplicates.

---

## 3. Provisioning on Azure (`southafricanorth`)

### Step A — Resource Group & VM (if you do not already have a VM)

```bash
RG="rg-lurniqhub-prod"
LOC="southafricanorth"
VM="vm-lurniqhub-prod"
DNS_LABEL="lurniqhub-pilot"   # produces lurniqhub-pilot.southafricanorth.cloudapp.azure.com

az group create --name "$RG" --location "$LOC"

az vm create \
  --resource-group "$RG" \
  --name "$VM" \
  --location "$LOC" \
  --image Ubuntu2404 \
  --size Standard_B1ms \
  --admin-username azureuser \
  --generate-ssh-keys \
  --public-ip-sku Standard \
  --public-ip-address-dns-name "$DNS_LABEL" \
  --storage-sku StandardSSD_LRS \
  --os-disk-size-gb 30

az vm open-port --resource-group "$RG" --name "$VM" --port 80 --priority 1010
az vm open-port --resource-group "$RG" --name "$VM" --port 443 --priority 1020
```

### Step B — Optional Off-VM Backup Container in Azure Blob Storage

Create a private Blob container in `southafricanorth` and generate a write/create SAS URL for the `backup` container:

```bash
STG="stglurniqhubbackups"   # must be globally unique, 3-24 lowercase letters/digits

az storage account create \
  --name "$STG" \
  --resource-group "$RG" \
  --location "$LOC" \
  --sku Standard_LRS \
  --kind StorageV2 \
  --min-tls-version TLS1_2 \
  --allow-blob-public-access false

az storage container create \
  --account-name "$STG" \
  --name sqlite-backups \
  --auth-mode login

# Generate a container SAS token with Create + Write permissions only (no delete/list needed)
EXPIRY=$(date -u -d "+180 days" '+%Y-%m-%dT%H:%MZ')
SAS=$(az storage container generate-sas \
  --account-name "$STG" \
  --name sqlite-backups \
  --permissions cw \
  --https-only \
  --expiry "$EXPIRY" \
  --auth-mode login \
  -o tsv)

echo "https://${STG}.blob.core.windows.net/sqlite-backups?${SAS}"
```

_(Note: on macOS `bsd date`, replace `date -u -d "+180 days"` with `date -u -v+180d`.)_

---

## 4. Deploying the Stack on the VM

SSH into the VM (`ssh azureuser@lurniqhub-pilot.southafricanorth.cloudapp.azure.com`), install Docker Engine + Compose plugin, clone the repo, and configure `.env`:

```bash
sudo apt-get update && sudo apt-get install -y ca-certificates curl git
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
newgrp docker

git clone https://github.com/CtrlAltDefeat18/lurniqhub-v2.git
cd lurniqhub-v2
cp .env.example .env
chmod 600 .env
```

Edit `.env`:

```ini
SECRET_KEY=<output of: python3 -c "import secrets; print(secrets.token_urlsafe(48))">
DOMAIN=lurniqhub-pilot.southafricanorth.cloudapp.azure.com
PRIVACY_CONTACT_EMAIL=<your-popia-contact-email>
BACKUP_INTERVAL_SECONDS=21600
BACKUP_RETENTION_DAYS=14
AZURE_STORAGE_CONTAINER_SAS_URL=https://<account>.blob.core.windows.net/sqlite-backups?<sas>
```

Build and start all three containers (`app`, `caddy`, `backup`):

```bash
docker compose up -d --build
docker compose ps
curl -fsS https://lurniqhub-pilot.southafricanorth.cloudapp.azure.com/health
```

---

## 5. Automated Backups & Restore Procedure

### How backups work

- The `backup` service runs `python scripts/backup_sqlite.py --loop` every 6 hours (`21600` seconds).
- It uses SQLite's online `Connection.backup()` API so snapshots are consistent even while learners are completing lessons, runs `PRAGMA integrity_check` on each snapshot, compresses it to `/backups/lurniqhub-YYYYMMDD-HHMMSSZ.db.gz`, uploads to Azure Blob Storage (when `AZURE_STORAGE_CONTAINER_SAS_URL` is configured), and prunes local snapshots older than 14 days.

### Trigger an immediate manual backup

```bash
docker compose exec backup python scripts/backup_sqlite.py
docker compose exec backup ls -lh /backups
```

### Restore from a backup snapshot

```bash
# 1. Stop writers cleanly so WAL files close
docker compose stop app backup

# 2. Decompress the chosen snapshot via the backup container (which mounts /data and /backups)
SNAP="lurniqhub-20261223-060000Z.db.gz"
docker compose run --rm --no-deps --entrypoint sh backup -c "
  rm -f /data/lurniqhub.db-wal /data/lurniqhub.db-shm &&
  gzip -dc /backups/${SNAP} > /data/lurniqhub.db
"

# 3. Bring services back online and verify health
docker compose start app backup
docker compose ps
```
