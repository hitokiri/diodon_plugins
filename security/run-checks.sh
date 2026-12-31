#!/bin/sh
set -u

if [ ! -f diodon_common.py ]; then
  echo "Uso: docker run --rm -v <ruta-del-repo>:/workspace diodon-security"
  exit 2
fi

cd /workspace
status=0

echo "==> osv-scanner (OSV.dev: advisories de dependencias pip)"
if ls requirements*.txt Pipfile.lock poetry.lock pdm.lock uv.lock 2>/dev/null | grep -q .; then
  osv-scanner scan source -r . || status=1
else
  echo "    (el repo aún no tiene manifiestos pip: nada que auditar por ahora)"
fi

echo ""
echo "==> semgrep (análisis estático de seguridad, Python)"
if [ "${SEMGREP_GATE:-0}" = "1" ]; then
  semgrep scan --config p/python --config p/security-audit --quiet --error \
    --exclude='diodon-plugins-ref/*' --exclude='test/probe/*' --exclude='test/probe2/*' || status=1
else
  semgrep scan --config p/python --config p/security-audit --quiet \
    --exclude='diodon-plugins-ref/*' --exclude='test/probe/*' --exclude='test/probe2/*' || true
fi

echo ""
if [ "$status" -eq 0 ]; then
  echo "security-check: OK"
else
  echo "security-check: FALLÓ (ver hallazgos arriba)"
fi
exit "$status"