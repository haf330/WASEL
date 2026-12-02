#!/usr/bin/env bash
# Create the playground VM once (docs/hosting.md). Needs the Azure CLI, signed in with
# `az login`. Creating the VM spends Azure credit (Standard_B2s: 2 vCPU, 4 GB, about
# USD 30 a month; set WASEL_VM_SIZE=Standard_B1ms for 2 GB at about half that).
#
#   deploy/azure/create-vm.sh <dns-label> [region]
#
# The site's address becomes https://<dns-label>.<region>.cloudapp.azure.com
set -euo pipefail

label="${1:?Usage: deploy/azure/create-vm.sh <dns-label> [region]}"
region="${2:-westeurope}"
group="${WASEL_RESOURCE_GROUP:-wasel-playground}"
size="${WASEL_VM_SIZE:-Standard_B2s}"
here="$(cd "$(dirname "$0")" && pwd)"

az group create --name "$group" --location "$region" --output none
az vm create \
  --resource-group "$group" \
  --name wasel-playground \
  --image Ubuntu2404 \
  --size "$size" \
  --admin-username wasel \
  --generate-ssh-keys \
  --public-ip-sku Standard \
  --public-ip-address-dns-name "$label" \
  --os-disk-size-gb 30 \
  --custom-data "$here/cloud-init.yml" \
  --output none
# SSH (22) is opened by `az vm create`; the web needs 80 (certificate check) and 443.
az vm open-port --resource-group "$group" --name wasel-playground --port 80,443 --priority 900 --output none

echo "VM ready: wasel@${label}.${region}.cloudapp.azure.com"
echo "Next: scripts/deploy-azure.sh --first wasel@${label}.${region}.cloudapp.azure.com"
