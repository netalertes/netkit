#!/usr/bin/env bash
# Genera dist/netkit-<versión>.zip listo para subir a Polar. Pasa los tests antes.
set -euo pipefail
cd "$(dirname "$0")"
VER=$(cat VERSION)
if grep -n '\[TU NOMBRE\|\[EMAIL DE CONTACTO\]\|{{GITHUB}}' README.md LICENSE; then
  echo "Quedan marcadores sin rellenar (arriba): corrígelos antes de generar el zip"; exit 1
fi
python3 -m unittest discover -s tests -q > /tmp/netkit-tests.log 2>&1 || { cat /tmp/netkit-tests.log; exit 1; }
rm -rf dist && mkdir -p dist/netkit-$VER
cp -r README.md LICENSE .gitignore CHANGELOG.md VERSION requirements.txt inventory.example.csv \
      backup_configs.py inventory.py mass_change.py compare_configs.py audit_config.py containerlab_inventory.py netbox_sync.py examples tests dist/netkit-$VER/
find dist -name __pycache__ -prune -exec rm -rf {} +
(cd dist && zip -qr netkit-$VER.zip netkit-$VER && rm -rf netkit-$VER)
echo "Listo: dist/netkit-$VER.zip"
